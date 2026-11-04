"""breakwater.k8sbench: analysis math, workload determinism, injector command
construction, and Postgres-backed accounting; plus a local smoke campaign
(worker processes + SIGKILL/SIGSTOP faults, no Kubernetes) and a tiny local
scaling run.

Postgres-backed tests use the conftest throwaway database (skipped if the
server at BW_TEST_DSN is unreachable). The smoke runs take about 1-2 minutes.
"""
import asyncio
import datetime as dt
import json
import random

import asyncpg
import pytest

from breakwater import db
from breakwater.k8sbench import analysis, events, workload
from breakwater.k8sbench.analysis import (Claim, Fault, Result, RunData, TrialRow, percentile,
                                          scaling_efficiency, steady_state, summarize)
from breakwater.k8sbench.backends import (AwsBackend, KindBackend, instance_id_from_provider,
                                          instance_ids_in, network_chaos_manifest, redact_env)
from breakwater.k8sbench.campaign import build_schedule, parse_mix
from breakwater.k8sbench.shell import FakeShell

# ============================================================== pure math


def test_percentile_linear_interpolation():
    xs = [4, 1, 3, 2]
    assert percentile(xs, 0) == 1 and percentile(xs, 100) == 4
    assert percentile(xs, 50) == 2.5
    assert percentile(xs, 95) == pytest.approx(3.85)        # pos 2.85 between 3 and 4
    assert percentile([7], 99) == 7
    assert percentile([], 50) is None
    assert percentile([None, 2.0], 50) == 2.0
    with pytest.raises(ValueError):
        percentile([1], 101)


def test_summarize():
    s = summarize([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
    assert s == {"n": 10, "min": 1.0, "p50": 5.5, "p95": 9.55, "p99": 9.91, "max": 10.0,
                 "mean": 5.5}
    assert summarize([])["n"] == 0 and summarize([])["p99"] is None


def test_scaling_efficiency():
    eff = scaling_efficiency([(1, 10.0), (2, 19.0), (4, 36.0), (8, None)])
    assert eff == {1: 1.0, 2: 0.95, 4: 0.9, 8: None}
    # N0 is the smallest *measured* point
    assert scaling_efficiency([(1, None), (2, 10.0), (4, 15.0)]) == {1: None, 2: 1.0, 4: 0.75}
    assert scaling_efficiency([(1, None)]) == {1: None}


def _lockstep(starts, cycle, per_worker):
    """Workers w0.. start at `starts`, each runs `per_worker` trials of `cycle` s."""
    claims, firsts, results = [], [], []
    for i, s in enumerate(starts):
        for k in range(per_worker):
            claims.append(Claim(s + k * cycle, 1, f"w{i}"))
            firsts.append(s + k * cycle)
            results.append((s + (k + 1) * cycle, f"w{i}"))
    return claims, firsts, results


def test_steady_state_excludes_warmup_and_drain():
    claims, firsts, results = _lockstep([0, 0.25, 0.5, 0.75], 1.0, 10)
    st = steady_state(claims, firsts, results, n_workers=4, warmup_s=1.0)
    # t_full = 0.75 (4th worker's first claim), lo = 1.75; t_empty = 9.75 (last claim)
    assert st["t_full_offset_s"] == 0.75 and st["t_empty_offset_s"] == 9.75
    assert st["window_s"] == 8.0 and st["results_in_window"] == 32
    assert st["throughput_per_s"] == 4.0 and st["window_count_per_s"] == 4.0 and st["ok"]
    # the naive rate (all results / first claim..last result) is diluted by ramp + drain
    assert len(results) / (max(t for t, _ in results) - min(firsts)) < 4.0


def test_steady_state_is_insensitive_to_window_edges():
    # one worker, 1 s cycles: a window edge just before vs just after a completion
    # moves the count-based rate by a whole completion, not the interval rate
    claims, firsts, results = _lockstep([0.0], 1.0, 12)
    early = steady_state(claims, firsts, results, n_workers=1, warmup_s=0.999)
    late = steady_state(claims, firsts, results, n_workers=1, warmup_s=1.001)
    assert early["throughput_per_s"] == late["throughput_per_s"] == 1.0
    assert early["window_count_per_s"] > 1.09 and late["window_count_per_s"] < 1.001


def test_steady_state_flags_missing_workers_and_empty_window():
    claims, firsts, results = _lockstep([0, 0.5], 1.0, 10)
    st = steady_state(claims, firsts, results, n_workers=4, warmup_s=0.0)
    assert st["workers_engaged"] == 2 and not st["ok"] and "only 2 of 4" in st["reason"]
    claims, firsts, results = _lockstep([0, 0.5], 1.0, 1)
    st = steady_state(claims, firsts, results, n_workers=2, warmup_s=1.0)
    assert st["throughput_per_s"] is None and "window empty" in st["reason"]


# ============================================================== accounting / faults (pure)


def _run_fixture() -> RunData:
    run = RunData(experiment_ids=["E"])
    for t, state in (("A", "completed"), ("B", "completed"), ("C", "failed"),
                     ("D", "queued"), ("E", "completed")):
        run.trials[t] = TrialRow(t, state, 0.0, 1)
    run.claims["A"] = [Claim(1.0, 1, "w1")]
    run.claims["B"] = [Claim(2.0, 1, "w1"), Claim(9.5, 2, "w2")]
    run.claims["C"] = [Claim(3.0, 1, "w2"), Claim(5.0, 2, "w2")]
    run.claims["E"] = [Claim(4.0, 1, "w3")]
    run.results["A"] = Result(3.0, 1, "w1", 1.5, False, "pass")
    run.results["B"] = Result(11.0, 2, "w2", 1.0, False, "pass")
    run.results["E"] = Result(6.0, 1, "w3", 1.2, False, "fail")
    run.result_rows.update({"A": 1, "B": 1, "E": 2})          # E: a duplicate ledger row
    run.accepted_events.update({"A": 1, "B": 1, "E": 1})
    run.suppressed_events.update({"B": 1})                    # w1's late B submission
    run.stale_events.update({"B": 1})
    run.reaped[("B", 1)].append(8.5)
    for k, ts in {("A", 1): [3.0], ("B", 1): [8.5, 12.0], ("B", 2): [11.0],
                  ("C", 1): [4.0], ("C", 2): [6.0], ("E", 1): [6.0]}.items():
        run.ends[k] = ts                      # lease-ending events (result/suppress/reap)
    return run


def test_accounting_counts_lost_failed_duplicates():
    acc = analysis.analyze_accounting(_run_fixture())
    assert acc["trials_submitted"] == 5 and acc["results"] == 3
    assert acc["lost"] == 1 and acc["lost_trial_ids"] == ["D"]
    assert acc["failed"] == 1 and acc["unfinished"] == 1
    assert acc["duplicate_results_recorded"] == 1             # E's second row
    assert acc["trials_with_exactly_one_result"] == 2
    assert acc["executions_started"] == 6 and acc["re_executions"] == 2
    assert acc["trials_executed_more_than_once"] == 2
    assert acc["duplicate_executions_completed"] == 1 and acc["submissions"] == 4
    assert acc["stale_submissions"] == 1
    assert acc["executions_per_trial"] == {"0": 1, "1": 2, "2": 2}
    out = analysis.analyze(_run_fixture())
    assert out["checks"] == {"zero_lost": False, "one_result_per_finished_trial": False,
                             "all_trials_finished": False}
    assert out["correct"] is False


def test_latency_definitions():
    lat = analysis.analyze_latency(_run_fixture())
    # e2e = result - created (0): A 3, B 11, E 6
    assert lat["e2e_s"]["n"] == 3 and lat["e2e_s"]["p50"] == 6.0 and lat["e2e_s"]["max"] == 11.0
    # queue wait = first claim - created: A 1, B 2, C 3, E 4
    assert lat["queue_wait_s"]["n"] == 4 and lat["queue_wait_s"]["p50"] == 2.5
    # claim to result uses the winning (worker, epoch) claim: A 2.0, B 1.5, E 2.0
    assert lat["claim_to_result_s"]["p50"] == 2.0 and lat["claim_to_result_s"]["min"] == 1.5
    assert lat["exec_s"]["p50"] == 1.2


def test_fault_recovery_time_and_causes():
    run = _run_fixture()
    run.faults = [Fault(fault_id="pod_kill-01", fault="pod_kill", at=5.0, event_id=1,
                        affected=[{"trial_id": "B", "worker_id": "w1", "epoch": 1},
                                  {"trial_id": "A", "worker_id": "w1", "epoch": 1}],
                        affected_workers=["w1"]),
                  Fault(fault_id="worker_stall-02", fault="worker_stall", at=4.5, event_id=2,
                        affected=[{"trial_id": "E", "worker_id": "w3", "epoch": 1}],
                        affected_workers=["w3"])]
    fa = analysis.analyze_faults(run)
    kill = next(f for f in fa["per_fault"] if f["fault_id"] == "pod_kill-01")
    # A's result (epoch 1) landed at 3.0 < 5.0: already finished, not affected
    assert kill["already_finished_at_injection"] == 1 and kill["affected_trials"] == 1
    assert kill["interrupted_trials"] == 1
    assert kill["recovery_s"]["p50"] == 4.5                     # claim 9.5 - fault 5.0
    assert kill["time_to_result_s"]["p50"] == 6.0               # result 11.0 - 5.0
    assert kill["requeue_causes"] == {"lease_expired": 1}
    stall = next(f for f in fa["per_fault"] if f["fault_id"] == "worker_stall-02")
    assert stall["interrupted_trials"] == 0 and stall["finished_by_original_execution"] == 1
    assert fa["interrupted_trials"] == 1
    assert fa["recovery_s"]["by_type"]["pod_kill"]["max"] == 4.5
    assert fa["recovery_s"]["by_type"]["worker_stall"]["n"] == 0
    assert fa["injected_by_type"] == {"worker_stall": 1, "pod_kill": 1}


def test_fault_resolved_workers_and_effective_snapshot():
    run = _run_fixture()
    run.faults = [Fault(fault_id="spot-01", fault="spot_interruption", at=1.5, event_id=1,
                        resolved_workers=["w1"], effective_at=4.0)]
    f = analysis.analyze_faults(run)["per_fault"][0]
    # at 1.5 w1 held A@1; at 4.0 (effective) w1 held B@1; w2's leases are not affected
    assert {(t["trial_id"], t["epoch"]) for t in f["trials"]} == {("A", 1), ("B", 1)}
    b = next(t for t in f["trials"] if t["trial_id"] == "B")
    assert b["recovery_s"] == 8.0 and b["recovery_from_effective_s"] == 5.5
    assert f["finished_by_original_execution"] == 1 and f["interrupted_trials"] == 1


def test_running_at_reconstructs_leases_from_the_log():
    """The guard against the snapshot race: leases are rebuilt from event times
    (each transaction's start), not from what a READ COMMITTED query could see."""
    run = _run_fixture()
    run.claims["F"] = [Claim(4.98, 1, "w1")]       # claim txn began 20 ms before the fault
    run.claims["G"] = [Claim(5.30, 1, "w1")]       # while the kill command was in flight
    run.claims["H"] = [Claim(8.00, 1, "w1")]       # after the command returned + grace
    for t in ("F", "G", "H"):
        run.trials[t] = TrialRow(t, "completed", 0.0, 2)
    run.claims["F"].append(Claim(12.0, 2, "w2"))
    run.claims["G"].append(Claim(12.5, 2, "w2"))
    got = {(a["trial_id"], a["epoch"]) for a in
           analysis.running_at(run, 5.0, {"w1"}, claimed_until=5.4)}
    assert got == {("B", 1), ("F", 1), ("G", 1)}   # A ended at 3.0; H too late
    assert {(a["trial_id"]) for a in analysis.running_at(run, 5.0, {"w1"})} == {"B", "F"}
    assert {a["trial_id"] for a in analysis.running_at(run, 5.0, None)} >= {"B", "F", "C"}
    # the stored snapshot (what the fault transaction could read) saw only B
    run.faults = [Fault(fault_id="pod_kill-01", fault="pod_kill", at=5.0, event_id=1,
                        applied_at=5.4, affected_workers=["w1"],
                        affected=[{"trial_id": "B", "worker_id": "w1", "epoch": 1}])]
    f = analysis.analyze_faults(run)["per_fault"][0]
    assert f["affected_trials"] == 3 and f["found_only_in_log"] == 2
    assert f["interrupted_trials"] == 3
    assert sorted(t["recovery_s"] for t in f["trials"]) == [4.5, 7.0, 7.5]


def test_lasting_faults_cover_their_whole_window():
    """A partition bites after `kubectl apply` returns and lasts until cleared:
    leases the affected workers claimed meanwhile, then lost, are attributed."""
    run = _run_fixture()
    run.claims["P"] = [Claim(9.0, 1, "w3"), Claim(20.0, 2, "w1")]   # w3 claimed mid-partition
    run.trials["P"] = TrialRow("P", "completed", 0.0, 2)
    run.ends[("P", 1)] = [15.0]                                       # reaped
    run.reaped[("P", 1)] = [15.0]
    part = Fault(fault_id="np", fault="network_partition", at=4.5, event_id=1,
                 applied_at=5.5, cleared_at=19.5, affected_workers=["w3"],
                 params={"seconds": 15})
    kill = Fault(fault_id="pk", fault="pod_kill", at=4.5, event_id=2, applied_at=5.5,
                 affected_workers=["w3"])
    assert analysis.fault_window_end(part) == 19.5 and analysis.fault_window_end(kill) == 7.5
    run.faults = [part, kill]
    fa = {f["fault_id"]: f for f in analysis.analyze_faults(run)["per_fault"]}
    assert {t["trial_id"] for t in fa["np"]["trials"]} == {"E", "P"}
    assert fa["np"]["interrupted_trials"] == 1 and fa["np"]["recovery_s"]["p50"] == 15.5
    assert {t["trial_id"] for t in fa["pk"]["trials"]} == {"E"}       # P claimed at 9 > 7.5


def test_progress_gaps():
    claims = [0.1, 0.2, 3.5, 3.6, 30.0]
    g = analysis.progress_gaps(claims, 0.0, 10.0)
    assert g == {"max_gap_s": 6.4, "first_after_s": 0.1}       # run went on: capped at end
    g = analysis.progress_gaps([0.1, 0.2, 3.5], 0.0, 10.0)
    assert g == {"max_gap_s": 3.3, "first_after_s": 0.1}       # run ended: drain not a gap
    assert analysis.progress_gaps([], 0.0, 1.0) == {"max_gap_s": None, "first_after_s": None}


def test_recovery_groups_keep_db_and_network_faults_apart():
    run = _run_fixture()
    run.faults = [Fault(fault_id="k", fault="pod_kill", at=5.0, event_id=1,
                        affected_workers=["w1"]),
                  Fault(fault_id="d", fault="db_restart", at=3.5, event_id=2)]
    rec = analysis.analyze_faults(run)["recovery_s"]
    assert rec["worker_node_faults"]["n"] == 1 and rec["worker_node_faults"]["max"] == 4.5
    assert rec["by_type"]["db_restart"]["n"] == 2            # B@1 and C@1 were running at 3.5
    assert rec["by_type"]["db_restart"]["max"] == 6.0       # B re-claimed at 9.5
    assert rec["all_faults_including_db_and_network"]["n"] == 3


# ============================================================== workload


def test_workload_is_deterministic_and_accountable():
    a = workload.build_trials("exp", n=200, workload="mix", units=1, seed=7)
    b = workload.build_trials("exp", n=200, workload="mix", units=1, seed=7)
    c = workload.build_trials("exp", n=200, workload="mix", units=1, seed=8)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert [t["task_id"] for t in a] != [t["task_id"] for t in c]
    ids = [t["trial_id"] for t in a]
    assert len(set(ids)) == 200
    assert ids[3] == f"exp/{a[3]['task_id']}/r000003"
    assert all(t["spec"]["task_blob"] and t["spec"]["k8sbench"]["index"] == i
               for i, t in enumerate(a))
    kinds = {t["spec"]["task_blob"]["k8sbench"]["kind"] for t in a}
    assert kinds == {"cpu", "suite"}
    suite = [t for t in a if t["spec"]["task_blob"]["k8sbench"]["kind"] == "suite"]
    assert 70 < len(suite) < 130                                  # suite_fraction 0.5
    assert {t["task_id"] for t in suite} <= set(workload.suite_task_ids())
    cpu_units = {t["spec"]["task_blob"]["k8sbench"]["units"] for t in a if t not in suite}
    assert cpu_units <= {1, 2, 4, 8}
    d = workload.describe(a)
    assert d["trials"] == 200 and sum(d["by_task"].values()) == 200
    env = workload.build_trials("e", n=2, units=1, env={"X": "1"})
    assert env[0]["spec"]["env"] == {"X": "1"}
    with pytest.raises(ValueError):
        workload.build_trials("e", n=0)


def test_cpu_task_solution_matches_expected():
    blob = workload.cpu_task(1)
    ns: dict = {}
    exec(blob["agent"], ns)
    case = blob["cases"][0]
    assert ns["solve"](case["input"]) == case["expected"]
    assert case["input"][1] == workload.ROUNDS_PER_UNIT
    assert workload.cpu_task(3)["k8sbench"]["rounds"] == 3 * workload.ROUNDS_PER_UNIT


def test_io_task_solution_matches_expected():
    blob = workload.io_task(5)
    ns: dict = {}
    exec(blob["agent"], ns)
    case = blob["cases"][0]
    assert ns["solve"](case["input"]) == case["expected"]
    trials = workload.build_trials("e", n=3, workload="io", io_ms=5)
    assert [t["task_id"] for t in trials] == ["io-5ms"] * 3
    assert trials[0]["spec"]["task_blob"]["k8sbench"] == {"kind": "io", "wait_ms": 5}


def test_schedule_and_mix_parsing():
    mix = parse_mix("pod_kill=3, worker_stall=2,node_loss")
    assert mix == {"pod_kill": 3, "worker_stall": 2, "node_loss": 1}
    assert parse_mix("") == {}
    with pytest.raises(ValueError):
        parse_mix("rm_rf=1")
    s1, s2 = build_schedule(mix, 10, 5, seed=1), build_schedule(mix, 10, 5, seed=1)
    assert s1 == s2 and [x["at_s"] for x in s1] == [10, 15, 20, 25, 30, 35]
    assert sorted(x["fault"] for x in s1) == sorted(["pod_kill"] * 3 + ["worker_stall"] * 2
                                                    + ["node_loss"])


# ============================================================== injector commands (no cluster)


def _pods_json(*pods):
    return json.dumps({"items": [
        {"metadata": {"name": n, "uid": n, "labels": {}}, "spec": {"nodeName": node,
         "containers": [{"name": "worker"}], "volumes": vols},
         "status": {"phase": "Running", "containerStatuses": [{"ready": True}]}}
        for n, node, vols in pods]})


def test_kind_commands():
    sh = FakeShell({("kubectl",): ""})
    kb = KindBackend(sh, namespace="breakwater", dsn="postgresql://u:p@h/db")
    kb.kill_worker("breakwater-worker-abc")
    assert sh.calls[-1] == ["kubectl", "--context", "kind-breakwater", "-n", "breakwater",
                            "delete", "pod", "breakwater-worker-abc", "--grace-period=0",
                            "--force", "--wait=false"]
    kb.node_down("breakwater-worker2")
    assert sh.calls[-1] == ["docker", "kill", "breakwater-worker2"]
    kb.node_down("breakwater-worker2", mode="stop")
    assert sh.calls[-1] == ["docker", "stop", "-t", "10", "breakwater-worker2"]
    kb.node_up("breakwater-worker2")
    assert sh.calls[-1] == ["docker", "start", "breakwater-worker2"]


def test_kind_stall_falls_back_to_node_namespace_when_worker_is_pid1():
    sh = FakeShell({
        ("kubectl", "--context", "kind-breakwater", "-n", "breakwater", "exec"): (3, "PID1\n"),
        ("kubectl", "--context", "kind-breakwater", "-n", "breakwater", "get", "pods"):
            _pods_json(("bw-w-1", "breakwater-worker3", [])),
        ("docker",): ""})
    kb = KindBackend(sh, namespace="breakwater", dsn="postgresql://u:p@h/db")
    info = kb.signal_worker("bw-w-1", "SIGSTOP")
    assert info["method"] == "node" and "bw-w-1" in kb.stalled
    assert sh.calls[0][-4:] == ["python", "-c", sh.calls[0][-2], "SIGSTOP"]
    assert sh.calls[-1] == ["docker", "exec", "breakwater-worker3", "pkill", "-STOP", "-f",
                            "[b]reakwater[.]worker.*bw-w-1"]
    kb.signal_worker("bw-w-1", "SIGCONT")
    assert sh.calls[-1][4] == "-CONT" and "bw-w-1" not in kb.stalled


def test_db_restart_never_wipes_an_ephemeral_postgres():
    pg = {"metadata": {"name": "breakwater-postgres"}, "spec": {"selector": {"app": "pg"}}}
    pods = ("kubectl", "--context", "kind-breakwater", "-n", "breakwater", "get", "pods")
    sh = FakeShell({("kubectl", "--context", "kind-breakwater", "-n", "breakwater", "get", "svc"):
                    json.dumps(pg), pods: _pods_json(("pg-0", "n1", [{"name": "d", "emptyDir": {}}])),
                    ("kubectl",): ""})
    kb = KindBackend(sh, namespace="breakwater", dsn="postgresql://u:p@h/db",
                     db_restart_method="pod-delete")
    with pytest.raises(RuntimeError, match="no PersistentVolumeClaim"):
        kb.db_restart()
    # auto on an emptyDir pod: restart the container in place (data survives), never delete
    kb.db_restart_method = "auto"
    info = kb.db_restart()
    assert info["method"] == "container-restart"
    assert sh.calls[-1][5:] == ["exec", "pg-0", "-c", "worker", "--", "sh", "-c", "kill -INT 1"]
    assert not any("delete" in c for c in sh.calls)
    # auto with a PVC: delete the pod
    sh.responses[pods] = _pods_json(
        ("pg-0", "n1", [{"name": "d", "persistentVolumeClaim": {"claimName": "data"}}]))
    assert kb.db_restart()["method"] == "pod-delete"
    assert sh.calls[-1][-4:] == ["delete", "pod", "pg-0", "--wait=false"]


def test_dsn_from_secret_is_not_kept_in_history():
    import base64
    secret = base64.b64encode(b"postgresql://bw:s3cret@breakwater-postgres:5432/bw").decode()
    sh = FakeShell({("kubectl", "--context", "kind-breakwater", "-n", "breakwater", "get",
                     "secret"): secret})
    kb = KindBackend(sh, namespace="breakwater", dsn="postgresql://x@y/z",
                     dsn_secret="breakwater-db", port_forward=False)
    kb.load_dsn_secret()
    assert kb.dsn() == "postgresql://bw:s3cret@breakwater-postgres:5432/bw"
    assert sh.calls[-1][5:] == ["get", "secret", "breakwater-db", "-o", "jsonpath={.data.dsn}"]
    assert all("s3cret" not in (c.stdout or "") for c in sh.history)
    assert "s3cret" not in json.dumps([c.summary() for c in sh.history])


def test_aws_commands():
    nodes = {"items": [{"metadata": {"name": "ip-10-0-1-5", "labels": {}},
                        "spec": {"providerID": "aws:///us-west-2a/i-0abc123def4567890"},
                        "status": {"conditions": [{"type": "Ready", "status": "True"}]}}]}
    sh = FakeShell({
        ("kubectl", "--context", "eks", "get", "nodes"): json.dumps(nodes),
        ("aws", "--region", "us-west-2", "fis", "start-experiment"):
            json.dumps({"experiment": {"id": "EXP123", "state": {"status": "initiating"}}}),
        ("aws", "--region", "us-west-2", "fis", "list-experiment-resolved-targets"):
            json.dumps({"resolvedTargets": [{"resourceType": "aws:ec2:spot-instance",
                        "targetInformation": {"arn": "arn:aws:ec2:us-west-2:1:instance/"
                                                     "i-0abc123def4567890"}}]}),
        ("aws",): "{}"})
    ab = AwsBackend(sh, context="eks", namespace="breakwater", dsn="postgresql://u:p@h/db",
                    region="us-west-2", rds_instance_id="bw-db", rds_force_failover=True)
    t = ab.terminate("ip-10-0-1-5")
    assert t["instance_id"] == "i-0abc123def4567890"
    assert sh.calls[-1] == ["aws", "--region", "us-west-2", "ec2", "terminate-instances",
                            "--instance-ids", "i-0abc123def4567890", "--output", "json"]
    ab.node_loss_method = "force-stop"
    assert ab.terminate("ip-10-0-1-5")["method"] == "force-stop"
    assert sh.calls[-1] == ["aws", "--region", "us-west-2", "ec2", "stop-instances", "--force",
                            "--instance-ids", "i-0abc123def4567890", "--output", "json"]
    info = ab.start_fis("EXT1", {"bw_run": "r1", "bw_fault": "spot-01"})
    assert info["experiment_id"] == "EXP123"
    assert sh.calls[-1][4:9] == ["start-experiment", "--experiment-template-id", "EXT1",
                                 "--tags", "bw_run=r1,bw_fault=spot-01"]
    assert ab.fis_resolved_instances("EXP123") == ["i-0abc123def4567890"]
    assert ab.nodes_of_instances(["i-0abc123def4567890"]) == ["ip-10-0-1-5"]
    ab.db_restart()
    assert sh.calls[-1] == ["aws", "--region", "us-west-2", "rds", "reboot-db-instance",
                            "--db-instance-identifier", "bw-db", "--force-failover",
                            "--output", "json"]
    with pytest.raises(RuntimeError, match="--db-host"):
        AwsBackend(sh, context="eks", namespace="b", dsn="postgresql://u@127.0.0.1/db",
                   rds_instance_id="x").partition_target()
    assert instance_id_from_provider("aws:///eu-west-1b/i-0123456789abcdef0") == \
        "i-0123456789abcdef0"
    assert instance_id_from_provider("kind://docker/breakwater/breakwater-worker") is None
    assert instance_ids_in({"a": ["x i-0aaaaaaaaaaaaaaaa y", {"b": "i-0bbbbbbbb"}]}) == \
        ["i-0aaaaaaaaaaaaaaaa", "i-0bbbbbbbb"]


def test_network_chaos_manifest_and_env_redaction():
    m = network_chaos_manifest("bw-part-1", "breakwater", ["w2", "w1"], 20.4,
                               target_labels={"app": "pg"})
    assert m["kind"] == "NetworkChaos" and m["spec"]["action"] == "partition"
    assert m["spec"]["selector"] == {"pods": {"breakwater": ["w1", "w2"]}}
    assert m["spec"]["duration"] == "20s" and m["spec"]["direction"] == "both"
    assert m["spec"]["target"]["selector"]["labelSelectors"] == {"app": "pg"}
    ext = network_chaos_manifest("p", "breakwater", ["w1"], 5, external_hosts=["db.rds"])
    assert ext["spec"]["direction"] == "to" and ext["spec"]["externalTargets"] == ["db.rds"]
    assert "target" not in ext["spec"]
    # in-cluster Postgres: pods by label AND the Service ClusterIP (kube-proxy DNAT)
    both = network_chaos_manifest("p", "breakwater", ["w1"], 15, target_labels={"app": "pg"},
                                  external_hosts=["10.96.144.60"])
    assert both["spec"]["direction"] == "to"
    assert both["spec"]["externalTargets"] == ["10.96.144.60"]
    assert both["spec"]["target"]["selector"]["labelSelectors"] == {"app": "pg"}
    svc = {"spec": {"selector": {"app": "pg"}, "clusterIP": "10.96.144.60"}}
    sh = FakeShell({("kubectl",): json.dumps(svc)})
    kb = KindBackend(sh, namespace="breakwater", dsn="postgresql://u:p@h/db")
    assert kb.partition_target() == {"target_labels": {"app": "pg"},
                                     "external_hosts": ["10.96.144.60"]}
    with pytest.raises(ValueError):
        network_chaos_manifest("p", "ns", ["w"], 5)
    env = redact_env([{"name": "BW_LEASE_SECONDS", "value": "6"},
                      {"name": "BW_DSN", "valueFrom": {"secretKeyRef": {"name": "breakwater-db"}}},
                      {"name": "BW_S3_SECRET", "value": "hunter2"}])
    assert env == {"BW_LEASE_SECONDS": "6", "BW_DSN": "<secretKeyRef>",
                   "BW_S3_SECRET": "<redacted>"}
    assert events.redact_dsn("postgresql://bw:pw@h:5432/d") == "postgresql://bw:***@h:5432/d"


def test_keda_pin_and_restore():
    so = {"items": [{"metadata": {"name": "breakwater-worker", "annotations": {}},
                     "spec": {"scaleTargetRef": {"name": "breakwater-worker"}}}]}
    sh = FakeShell({("kubectl", "--context", "kind-breakwater", "-n", "breakwater", "get",
                     "scaledobjects.keda.sh"): json.dumps(so), ("kubectl",): ""})
    kb = KindBackend(sh, namespace="breakwater", dsn="postgresql://u:p@h/db")
    kb.pin_workers(8)
    assert ["annotate", "scaledobject", "breakwater-worker",
            "autoscaling.keda.sh/paused-replicas=8", "--overwrite"] == sh.calls[-2][5:]
    assert sh.calls[-1][5:] == ["scale", "deployment", "breakwater-worker", "--replicas=8"]
    kb.unpin()
    assert sh.calls[-1][5:] == ["annotate", "scaledobject", "breakwater-worker",
                                "autoscaling.keda.sh/paused-replicas-"]


# ============================================================== Postgres-backed


def test_percentile_matches_postgres_percentile_cont(pg):
    rng = random.Random(3)
    xs = [rng.expovariate(1.0) for _ in range(257)]

    async def go():
        conn = await asyncpg.connect(pg)
        try:
            return await conn.fetchrow(
                """SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY x) AS p50,
                          percentile_cont(0.95) WITHIN GROUP (ORDER BY x) AS p95,
                          percentile_cont(0.99) WITHIN GROUP (ORDER BY x) AS p99
                   FROM unnest($1::float8[]) AS x""", xs)
        finally:
            await conn.close()
    row = asyncio.run(go())
    for q in (50, 95, 99):
        assert percentile(xs, q) == pytest.approx(row[f"p{q}"], abs=1e-12)


def test_real_queue_fault_accounting(pg):
    """Real claim / reap / submit protocol: a fault on worker A, its trial reaped
    and re-run by C, A's late submission suppressed; one trial never runs."""
    async def go():
        pool = await db.make_pool(pg, min_size=1, max_size=4)
        try:
            await db.create_experiment(pool, "X", "X", {}, [
                {"trial_id": f"X/t/r{i}", "task_id": "t", "replicate": i, "spec": {}}
                for i in range(3)])
            a = await db.claim_trial(pool, "A", lease_seconds=30)
            b = await db.claim_trial(pool, "B", lease_seconds=30)
            rundb = events.RunDb(pg, "run1", ["X"])
            busy = await rundb.busy_workers()
            assert busy == {"A": 1, "B": 1}
            ev = await rundb.record_injection(fault_id="pod_kill-01", fault="pod_kill",
                                              backend="test", target={"name": "A"},
                                              workers=["A"], params={})
            assert [(r["trial_id"], r["worker_id"], r["epoch"]) for r in ev["running"]] == \
                [(a["trial_id"], "A", 1)]
            async with pool.acquire() as conn:   # A dies: its lease runs out
                await conn.execute("UPDATE trials SET lease_expires_at = now() - interval '1 s' "
                                   "WHERE worker_id = 'A'")
            assert len(await db.reap_expired_leases(pool)) == 1
            c = await db.claim_trial(pool, "C", lease_seconds=30)
            assert c["trial_id"] == a["trial_id"] and c["lease_epoch"] == 2
            common = dict(task_id="t", outcome="pass", detail={}, exec_ms=10.0, artifacts=[])
            assert await db.submit_result(pool, trial_id=c["trial_id"], experiment_id="X",
                                          worker_id="C", attempt=2, lease_epoch=2, **common)
            assert not await db.submit_result(pool, trial_id=a["trial_id"], experiment_id="X",
                                              worker_id="A", attempt=1, lease_epoch=1, **common)
            assert await db.submit_result(pool, trial_id=b["trial_id"], experiment_id="X",
                                          worker_id="B", attempt=1, lease_epoch=1, **common)
            await rundb.record("fault_cleared", "pod_kill-01", {"note": "test"})
            async with pool.acquire() as conn:
                fault_at = ev["at"].timestamp()
                claim_at = (await conn.fetchval(
                    "SELECT at FROM events WHERE kind='claimed' AND worker_id='C'")).timestamp()
        finally:
            await pool.close()
        from breakwater.k8sbench.campaign import analyze_run
        return await analyze_run(pg, ["X"], "run1"), fault_at, claim_at

    res, fault_at, claim_at = asyncio.run(go())
    acc = res["accounting"]
    assert acc["trials_submitted"] == 3 and acc["results"] == 2
    assert acc["lost"] == 1 and acc["unfinished"] == 1           # X/t/r2 was never claimed
    assert acc["duplicate_results_recorded"] == 0
    assert acc["duplicate_executions_completed"] == 1 and acc["stale_submissions"] == 1
    assert acc["re_executions"] == 1 and acc["executions_started"] == 3
    f = res["faults"]["per_fault"][0]
    assert f["affected_trials"] == 1 and f["interrupted_trials"] == 1
    assert f["requeue_causes"] == {"lease_expired": 1}
    assert f["recovery_s"]["p50"] == pytest.approx(claim_at - fault_at, abs=1e-4)
    assert f["cleared_after_s"] is not None and f["cleared_after_s"] >= 0
    assert res["invariants"]["X"]["violations"] == {}
    assert res["checks"]["safety_invariants_hold"] and not res["checks"]["zero_lost"]


def test_synthetic_history_exact_numbers(pg):
    """Hand-written rows with fixed timestamps: every derived number is exact."""
    t0 = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    T = lambda s: t0 + dt.timedelta(seconds=s)  # noqa: E731

    async def go():
        conn = await events.connect(pg)
        try:
            await conn.execute("INSERT INTO experiments (experiment_id, name) VALUES ('S','S')")
            for i in range(4):
                await conn.execute(
                    "INSERT INTO trials (trial_id, experiment_id, task_id, state, attempts, "
                    "lease_epoch, created_at) VALUES ($1,'S','t','completed',1,1,$2)",
                    f"S/{i}", T(0))
            ev = []
            for i in range(4):        # claims at 1..4, results at 3..6 (exec 1.5 s)
                ev.append((f"S/{i}", f"w{i % 2}", "claimed", {"epoch": 1}, T(1 + i)))
                ev.append((f"S/{i}", f"w{i % 2}", "result_accepted", {"epoch": 1}, T(3 + i)))
                await conn.execute(
                    "INSERT INTO results (trial_id, experiment_id, task_id, outcome, exec_ms, "
                    "worker_id, attempt, lease_epoch, submitted_at) "
                    "VALUES ($1,'S','t','pass',1500,$2,1,1,$3)", f"S/{i}", f"w{i % 2}", T(3 + i))
            # S/3: claimed by w1 at 4, a fault at 4.5, reaped, re-claimed by w0 at 11.75,
            # result from the re-claim at 13; plus a second accepted event (bogus) on S/2
            ev += [("S/3", "w1", "requeued", {"epoch": 1}, T(10.5)),
                   ("S/3", "w0", "claimed", {"epoch": 2}, T(11.75)),
                   ("S/2", "w0", "result_accepted", {"epoch": 1}, T(5.5))]
            await conn.execute("UPDATE results SET submitted_at=$1, lease_epoch=2, "
                               "worker_id='w0' WHERE trial_id='S/3'", T(13))
            await conn.execute("UPDATE trials SET lease_epoch=2, attempts=2 WHERE trial_id='S/3'")
            for tid, w, kind, p, at in ev:
                await conn.execute("INSERT INTO events (experiment_id, trial_id, worker_id, kind, "
                                   "payload, at) VALUES ('S',$1,$2,$3,$4,$5)", tid, w, kind, p, at)
            await conn.execute(
                "INSERT INTO events (experiment_id, kind, payload, at) VALUES "
                "('S','fault_injected',$1,$2)",
                {"run_id": "R", "fault_id": "worker_stall-01", "fault": "worker_stall",
                 "affected_workers": ["w1"],
                 "running": [{"trial_id": "S/3", "worker_id": "w1", "epoch": 1}]}, T(4.5))
            run = await analysis.load_run(conn, ["S"], "R")
        finally:
            await conn.close()
        return analysis.analyze(run, n_workers=None)

    res = asyncio.run(go())
    f = res["faults"]["per_fault"][0]
    assert f["recovery_s"]["p50"] == 7.25                       # 11.75 - 4.5
    assert f["time_to_result_s"]["p50"] == 8.5                  # 13 - 4.5
    assert f["requeue_causes"] == {"lease_expired": 1}
    lat = res["latency"]
    assert lat["e2e_s"]["p50"] == 4.5 and lat["e2e_s"]["max"] == 13.0   # 3,4,5,13
    assert lat["queue_wait_s"]["p50"] == 2.5                    # 1,2,3,4
    assert lat["exec_s"]["p99"] == 1.5
    assert lat["claim_to_result_s"]["max"] == 2.0 and lat["claim_to_result_s"]["min"] == 1.25
    thr = res["throughput"]
    assert thr["span_s"] == 12.0 and thr["overall_trials_per_s"] == pytest.approx(4 / 12, abs=1e-4)
    acc = res["accounting"]
    assert acc["trials_with_multiple_accepted_events"] == 1 and not res["correct"]


def test_fault_applied_snapshot_catches_racing_claim(pg):
    async def go():
        pool = await db.make_pool(pg, min_size=1, max_size=2)
        try:
            await db.create_experiment(pool, "Y", "Y", {}, [
                {"trial_id": "Y/t/r0", "task_id": "t", "replicate": 0, "spec": {}}])
            rundb = events.RunDb(pg, "run2", ["Y"])
            ev = await rundb.record_injection(fault_id="f1", fault="pod_kill", backend="test",
                                              target={}, workers=["A"], params={})
            assert ev["running"] == []
            await db.claim_trial(pool, "A", lease_seconds=30)    # raced the first snapshot
            await rundb.record("fault_applied", "f1", {"action_s": 0.1}, snapshot_workers=["A"])
            conn = await events.connect(pg)
            try:
                return await analysis.load_faults(conn, "run2")
            finally:
                await conn.close()
        finally:
            await pool.close()
    (f,) = asyncio.run(go())
    assert f.affected == [{"trial_id": "Y/t/r0", "worker_id": "A", "epoch": 1}]
    assert f.applied_at is not None and f.applied_at >= f.at


def test_cancel_pending_on_abort(pg):
    async def go():
        pool = await db.make_pool(pg, min_size=1, max_size=2)
        try:
            await db.create_experiment(pool, "Z", "Z", {}, [
                {"trial_id": f"Z/t/r{i}", "task_id": "t", "replicate": i, "spec": {}}
                for i in range(3)])
            await db.claim_trial(pool, "A", lease_seconds=30)
            n = await events.RunDb(pg, "run3", ["Z"]).cancel_pending("k8sbench: test abort")
            async with pool.acquire() as conn:
                states = {r["state"]: r["n"] for r in await conn.fetch(
                    "SELECT state, count(*) AS n FROM trials GROUP BY state")}
                ev = await conn.fetchval("SELECT payload FROM events "
                                         "WHERE kind = 'k8sbench_cancelled'")
            return n, states, ev
        finally:
            await pool.close()
    n, states, ev = asyncio.run(go())
    assert n == 3 and states == {"failed": 3} and ev["trials"] == 3


# ============================================================== local smoke runs


def test_local_smoke_campaign(pg, tmp_path):
    """2 'nodes' x 2 worker processes, 100 CPU trials, SIGKILL + SIGSTOP/SIGCONT +
    node loss while they run; the report must show 0 lost, 0 duplicate results."""
    from breakwater.k8sbench.backends import LocalBackend
    from breakwater.k8sbench.campaign import CampaignConfig, run_campaign
    backend = LocalBackend(pg, workers=4, nodes=2, concurrency=1, log_dir=str(tmp_path / "logs"),
                           executor="subprocess", tag="k8sbtest")
    cfg = CampaignConfig(
        run_id="smoke-test", out_dir=str(tmp_path / "report"), trials=100, workload="cpu",
        units=8, seed=1, max_attempts=10,
        schedule=[{"at_s": 4, "fault": "pod_kill"}, {"at_s": 11, "fault": "worker_stall"},
                  {"at_s": 18, "fault": "node_loss"}],
        params={"worker_stall": {"stall_seconds": 9.0},
                "node_loss": {"down_seconds": 6.0, "mode": "kill"}},
        settle_s=8.0, timeout_s=150.0, tag_env=True)
    rep = asyncio.run(run_campaign(cfg, backend))
    a = rep["analysis"]
    acc = a["accounting"]
    assert acc["trials_submitted"] == 100 and acc["results"] == 100
    assert acc["lost"] == 0 and acc["failed"] == 0
    assert acc["duplicate_results_recorded"] == 0
    assert acc["trials_with_multiple_accepted_events"] == 0
    assert acc["trials_with_exactly_one_result"] == 100
    assert a["checks"] == {"zero_lost": True, "one_result_per_finished_trial": True,
                           "all_trials_finished": True, "safety_invariants_hold": True}
    assert a["correct"] is True
    assert a["faults"]["injected_by_type"] == {"pod_kill": 1, "worker_stall": 1, "node_loss": 1}
    assert a["faults"]["failed_injections"] == 0
    # every injected fault hit at least one running trial, and something was re-executed
    assert all(f["affected_trials"] + f["already_finished_at_injection"] >= 1
               for f in a["faults"]["per_fault"])
    assert a["faults"]["interrupted_trials"] >= 1 and acc["re_executions"] >= 1
    rec = a["faults"]["recovery_s"]["worker_node_faults"]
    assert rec["n"] >= 1 and rec["min"] > 0
    assert a["faults"]["recovery_s"]["all_faults_including_db_and_network"] == rec
    assert (tmp_path / "report" / "report.json").exists()
    md = (tmp_path / "report" / "report.md").read_text()
    assert "Recovery time" in md and "lost (no result, not failed) | 0" in md
    assert "**worker/node faults**" in md


def test_local_scaling_smoke(pg, tmp_path):
    from breakwater.k8sbench.backends import LocalBackend
    from breakwater.k8sbench.scaling import ScaleConfig, run_scaling
    backend = LocalBackend(pg, workers=1, nodes=1, concurrency=1, log_dir=str(tmp_path / "logs"),
                           executor="subprocess", tag="k8sbscale")
    cfg = ScaleConfig(run_id="scale-test", out_dir=str(tmp_path / "scale"), workers=[1, 2],
                      units=4, trials_per_worker=8, min_trials=8, settle_s=0.5, timeout_s=120)
    rep = asyncio.run(run_scaling(cfg, backend))
    assert [p["workers"] for p in rep["points"]] == [1, 2]
    assert rep["correct"]
    p1, p2 = rep["points"]
    assert p1["efficiency"] == 1.0 and p2["efficiency"] is not None
    for p in rep["points"]:
        st = p["throughput"]["steady"]
        assert st["ok"] and st["workers_engaged"] == p["workers"] and st["throughput_per_s"] > 0
        assert p["accounting"]["lost"] == 0 and p["accounting"]["results"] == p["trials"]
    assert "steady trials/s" in (tmp_path / "scale" / "report.md").read_text()
