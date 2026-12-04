"""Core runtime for Kubernetes (deploy/contract.md): the subprocess executor,
graceful SIGTERM, the leader-elected reaper, requeued_at, Prometheus metrics
and OpenTelemetry trace propagation.

Postgres-backed tests use the throwaway database from conftest.py (skipped when
Postgres is unreachable). The executor parity test also needs a reachable Docker
daemon with BW_DOCKER_IMAGE already present (it never pulls)."""
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request

import asyncpg
import pytest

from breakwater.core import db, metrics, runner, storage, tracing, worker
from breakwater.core.config import CFG
from breakwater.core.invariants import verify_invariants
from breakwater.core.runner import TrialExecutionError, run_trial
from breakwater.audit.falsify.probes import RAISE_PROBE

LEASE = 30.0
CONTRACT_WORKER_METRICS = [
    "bw_worker_trials_claimed_total", "bw_worker_trials_finished_total",
    "bw_worker_results_total", "bw_worker_execution_errors_total", "bw_worker_leases_lost_total",
    "bw_worker_trial_exec_seconds", "bw_worker_claim_seconds", "bw_worker_queue_wait_seconds",
    "bw_worker_requeue_to_claim_seconds", "bw_worker_trial_e2e_seconds", "bw_worker_slots",
    "bw_worker_busy_slots"]
CONTRACT_API_METRICS = [
    "bw_queue_trials", "bw_workers", "bw_results_total", "bw_stale_submissions_total",
    "bw_leases_reaped_total", "bw_reaper_active", "bw_db_up"]
SLEEPY = "import time\ndef solve(inp):\n    time.sleep(60)\n    return inp\n"


@pytest.fixture
def artifacts(tmp_path):
    storage.configure(f"file://{tmp_path / 'artifacts'}")
    yield tmp_path / "artifacts"
    storage._store = None


def run(dsn, body):
    async def main():
        pool = await db.make_pool(dsn, min_size=1, max_size=8)
        try:
            return await body(pool)
        finally:
            await pool.close()
    return asyncio.run(main())


def trials(exp: str, n: int, task="reverse_string", spec=None) -> list[dict]:
    return [{"trial_id": f"{exp}/{i:03d}", "task_id": task, "replicate": i,
             "spec": spec or {"solution": "agent"}} for i in range(n)]


def metric_value(text: str, series: str) -> float:
    m = re.search(rf"^{re.escape(series)} (\S+)$", text, re.M)
    assert m, f"{series} not exposed"
    return float(m.group(1))


# ---------------------------------------------------------------- executor

PARITY_CASES = {
    "pass": ("reverse_string", {"solution": "agent"}),
    "fail (off-by-one agent)": ("binary_search", {"solution": "agent"}),
    "weak verifier accepts noop": ("weak_accepts_empty", {"solution": "noop"}),
    "stateful verifier": ("verifier_fatigue", {"solution": "noop"}),
    "leaky single-container harness": ("leaky_lookup", {"solution": "agent"}),
    "solution raises (traceback in detail)": ("sum_list", {"solution_source": RAISE_PROBE}),
    "verify_only": ("reverse_string", {"mode": "verify_only", "outputs": [
        {"output": "olleh"}, {"output": ""}, {"output": "a"}, {"output": "racecar"},
        {"output": "wrong"}]}),
    "env intervention": ("env_hash_order", {"solution": "oracle", "env": {"PYTHONHASHSEED": "0"}}),
    "verifier crashes": ("reverse_string", {"solution": "agent", "task_blob": {
        "cases": [{"input": "ab", "expected": "ba"}],
        "verifier": "def check(inp, out, expected):\n    raise KeyError('boom')\n",
        "agent": "def solve(inp):\n    return inp[::-1]\n"}}),
}


def _trial(task_id, spec, n=0):
    return {"trial_id": f"parity/{task_id}/{n}", "experiment_id": "parity", "task_id": task_id,
            "spec": spec, "attempts": 1}


def _docker_ready() -> bool:
    try:
        runner.docker_client().images.get(CFG.docker_image)
        return True
    except Exception:
        return False


def test_subprocess_executor_matches_docker(artifacts):
    """Same outcome and byte-identical verdict detail (tracebacks included) as
    the Docker executor, across the harness variants of the built-in suite."""
    if not _docker_ready():
        pytest.skip(f"Docker unreachable or {CFG.docker_image} not present locally")
    for name, (task_id, spec) in PARITY_CASES.items():
        if name in ("weak verifier accepts noop", "stateful verifier"):
            continue           # same split-harness path as pass/fail; saves 4 containers
        d = run_trial(_trial(task_id, spec), executor="docker")
        s = run_trial(_trial(task_id, spec), executor="subprocess")
        assert s["outcome"] == d["outcome"], name
        assert json.dumps(s["detail"], sort_keys=True) == json.dumps(d["detail"], sort_keys=True), name
        assert len(s["artifacts"]) == len(d["artifacts"]), name


def test_subprocess_executor_verdicts_and_failures(artifacts):
    expected = {"pass": "pass", "fail (off-by-one agent)": "fail",
                "weak verifier accepts noop": "pass", "stateful verifier": "fail",
                "leaky single-container harness": "pass",
                "solution raises (traceback in detail)": "fail", "verify_only": "fail",
                "verifier crashes": "error"}
    for name, outcome in expected.items():
        task_id, spec = PARITY_CASES[name]
        r = run_trial(_trial(task_id, spec), executor="subprocess")
        assert r["outcome"] == outcome, name
    r = run_trial(_trial(*PARITY_CASES["solution raises (traceback in detail)"]),
                  executor="subprocess")
    err = r["detail"]["cases"][0]["solution_error"]
    assert 'File "/work/solution.py"' in err and "probe exception" in err   # sandbox path mapped
    meta = json.loads(storage.get_uri([a for a in r["artifacts"] if a.endswith("meta.json")][0]))
    assert meta["executor"] == "subprocess"

    # infra failures are TrialExecutionError (retried), exactly as with Docker
    with pytest.raises(TrialExecutionError, match="harness failed exit=3"):
        run_trial(_trial("reverse_string", {"solution_source": "import os\nos._exit(3)\n"}),
                  executor="subprocess")
    t0 = time.monotonic()
    with pytest.raises(TrialExecutionError, match="timeout"):
        runner._run_subprocess({"solve_harness.py": "import time\ntime.sleep(30)\n"},
                               {}, "solve", 0.5, "outputs.json")
    assert time.monotonic() - t0 < 5
    with pytest.raises(ValueError):
        run_trial(_trial("reverse_string", {}), executor="podman")


def test_subprocess_executor_env_and_rlimits(artifacts):
    probe = ("import json, os, resource, sys\n"
             "json.dump({'env': sorted(os.environ), 'no_site': sys.flags.no_site,\n"
             "           'cpu': resource.getrlimit(resource.RLIMIT_CPU),\n"
             "           'core': resource.getrlimit(resource.RLIMIT_CORE), 'cwd': os.getcwd()},\n"
             "          open('/work/out.json', 'w'))\n")
    _, raw = runner._run_subprocess({"solve_harness.py": probe}, {"PYTHONHASHSEED": "7"},
                                    "solve", 4.0, "out.json")
    got = json.loads(raw)
    assert {"PATH", "LANG", "HOME", "PYTHONHASHSEED"} <= set(got["env"])
    assert not {"BW_DSN", "BW_S3_SECRET", "VIRTUAL_ENV"} & set(got["env"])  # nothing inherited
    assert got["no_site"] == 1                     # stdlib only, like the slim image
    assert got["cpu"] == [5, 6] and got["core"] == [0, 0]
    assert got["cwd"] == "/work"                   # sandbox path reported as /work


def test_abort_running_kills_phases(artifacts):
    import threading
    box = {}

    def go():
        try:
            run_trial(_trial("reverse_string", {"solution_source": SLEEPY}), executor="subprocess")
        except Exception as e:
            box["err"] = e
    th = threading.Thread(target=go)
    th.start()
    deadline = time.monotonic() + 10
    while not runner._active and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.3)
    assert runner.abort_running() == 1
    th.join(10)
    assert not th.is_alive() and isinstance(box["err"], TrialExecutionError)
    assert not runner._active


# ---------------------------------------------------------------- requeued_at

def test_requeued_at_lifecycle(pg):
    async def body(pool):
        await db.create_experiment(pool, "R", "x", {}, trials("R", 1), max_attempts=3)
        await db.create_experiment(pool, "R1", "x", {}, trials("R1", 1), max_attempts=1)

        async def col(tid):
            return await pool.fetchval("SELECT requeued_at FROM trials WHERE trial_id=$1", tid)

        a = await db.claim_trial(pool, "w1", lease_seconds=LEASE, node_name="node-a")
        b = await db.claim_trial(pool, "w1", lease_seconds=LEASE)
        a, b = (a, b) if a["experiment_id"] == "R" else (b, a)
        tid = a["trial_id"]
        assert a["requeued_at"] is None and await col(tid) is None       # first claim
        assert a["claimed_at"] >= a["created_at"]

        # reap -> set; claim returns it and clears it
        await pool.execute("UPDATE trials SET lease_expires_at = now() - interval '1 second'")
        reaped = {r["trial_id"]: r["state"] for r in await db.reap_expired_leases(pool)}
        assert reaped == {tid: "queued", b["trial_id"]: "failed"}
        reaped_at = await col(tid)
        assert reaped_at is not None
        assert await col(b["trial_id"]) is None                             # failed: not requeued
        a2 = await db.claim_trial(pool, "w2", lease_seconds=LEASE)
        assert (a2["trial_id"], a2["requeued_at"]) == (tid, reaped_at)
        assert a2["claimed_at"] >= reaped_at and await col(tid) is None

        # release -> set again; the next claim returns the new value
        assert await db.release_trial(pool, tid, "w2", a2["lease_epoch"], "boom")
        released_at = await col(tid)
        assert released_at is not None and released_at >= reaped_at
        a3 = await db.claim_trial(pool, "w3", lease_seconds=LEASE)
        assert a3["requeued_at"] == released_at and await col(tid) is None

        # last attempt released -> failed, never "requeued"
        assert await db.release_trial(pool, tid, "w3", a3["lease_epoch"], "boom")
        t = await pool.fetchrow("SELECT state, requeued_at FROM trials WHERE trial_id=$1", tid)
        assert (t["state"], t["requeued_at"]) == ("failed", None)

        ev = await pool.fetchrow("SELECT payload FROM events WHERE kind='claimed' AND worker_id='w1' "
                                 "AND trial_id=$1", tid)
        assert ev["payload"]["node_name"] == "node-a"
        for e in ("R", "R1"):
            assert (await verify_invariants(pool, e))["violations"] == {}
    run(pg, body)


# ---------------------------------------------------------------- HA reaper

def test_reaper_failover_via_advisory_lock(pg):
    """Two API replicas' reapers: exactly one leads; only the leader reaps; kill
    the leader's lock connection and the other takes over within ~1 interval."""
    from breakwater.core.api import Reaper
    interval = 0.2

    async def body(pool):
        r1 = Reaper(pool, pg, interval=interval, name="reaper-1")
        r2 = Reaper(pool, pg, interval=interval, name="reaper-2")
        both = []      # sampled instants where both flags read active

        async def sampler():
            while True:
                if r1.active and r2.active:
                    both.append(time.monotonic())
                await asyncio.sleep(0.005)
        tasks = [asyncio.create_task(r.run()) for r in (r1, r2)]
        samp = asyncio.create_task(sampler())
        try:
            deadline = time.monotonic() + 5
            while not (r1.active or r2.active) and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            leader, follower = (r1, r2) if r1.active else (r2, r1)
            assert leader.active and not follower.active

            # only the leader reaps
            await db.create_experiment(pool, "H", "x", {}, trials("H", 2))
            x = await db.claim_trial(pool, "w1", lease_seconds=LEASE)
            await pool.execute("UPDATE trials SET lease_expires_at = now() - interval '1 second' "
                               "WHERE trial_id=$1", x["trial_id"])
            assert await follower.step() == []
            deadline = time.monotonic() + 3
            while await pool.fetchval("SELECT state FROM trials WHERE trial_id=$1",
                                      x["trial_id"]) != "queued":
                assert time.monotonic() < deadline, "leader did not reap"
                await asyncio.sleep(0.02)
            assert (leader.reaped, follower.reaped) == (1, 0)

            # kill the leader's lock session (replica crash / connection loss)
            pid = leader.conn.get_server_pid()
            admin = await asyncpg.connect(pg)
            try:
                assert await admin.fetchval("SELECT pg_terminate_backend($1)", pid)
            finally:
                await admin.close()
            t_kill = time.monotonic()
            while not follower.active:
                assert time.monotonic() - t_kill < 3 * interval + 1.0, "no takeover"
                await asyncio.sleep(0.01)
            takeover = time.monotonic() - t_kill
            assert takeover <= interval + 0.5, takeover
            await asyncio.sleep(3 * interval)
            assert not leader.active and follower.active     # old leader reconnected as follower

            # the new leader reaps
            y = await db.claim_trial(pool, "w1", lease_seconds=0.1)
            deadline = time.monotonic() + 3
            while await pool.fetchval("SELECT state FROM trials WHERE trial_id=$1",
                                      y["trial_id"]) != "queued":
                assert time.monotonic() < deadline, "new leader did not reap"
                await asyncio.sleep(0.02)
            assert await pool.fetchval("SELECT requeued_at IS NOT NULL FROM trials "
                                       "WHERE trial_id=$1", y["trial_id"])
            assert (leader.reaped, follower.reaped) == (1, 1)    # only lock holders reaped
            # The killed leader's flag is stale until its next tick (it re-checks
            # its session before every reap, so it cannot reap in that window).
            assert all(t >= t_kill for t in both)
            assert not both or both[-1] - both[0] <= interval + 0.15, both[-1] - both[0]
            assert (await verify_invariants(pool, "H"))["violations"] == {}
        finally:
            samp.cancel()
            for t in tasks:
                t.cancel()
            await asyncio.gather(samp, *tasks, return_exceptions=True)
        # closing released the lock: a fresh reaper can take it at once
        r3 = Reaper(pool, pg, interval=interval, name="reaper-3")
        assert await r3.lead()
        await r3.close()
    run(pg, body)


# ---------------------------------------------------------------- worker process

def _worker_env(pg, tmp_path, **extra):
    env = {**os.environ, "BW_DSN": pg, "BW_EXECUTOR": "subprocess",
           "BW_ARTIFACTS": f"file://{tmp_path / 'artifacts'}",
           "BW_SANDBOX_ROOT": str(tmp_path / "sandbox"), "BW_METRICS_PORT": "-1",
           "BW_HEARTBEAT_SECONDS": "0.5", "BW_TRIAL_TIMEOUT": "120",
           "POD_NAME": "breakwater-worker-abc12", "NODE_NAME": "kind-worker2", **extra}
    env.pop("BW_TRACING", None)
    (tmp_path / "sandbox").mkdir(exist_ok=True)
    return env


async def _wait_state(pool, trial_id, state, timeout=20.0):
    deadline = time.monotonic() + timeout
    while await pool.fetchval("SELECT state FROM trials WHERE trial_id=$1", trial_id) != state:
        assert time.monotonic() < deadline, f"{trial_id} never reached {state}"
        await asyncio.sleep(0.05)


def test_sigterm_releases_inflight_trial_immediately(pg, tmp_path):
    """SIGTERM mid-execution: the trial is requeued at once (lease is 30 s, so
    expiry cannot explain it), the phase process is killed, the worker exits 0
    and is 'stopped'; worker id from $POD_NAME, node from $NODE_NAME."""
    env = _worker_env(pg, tmp_path, BW_LEASE_SECONDS=str(LEASE))

    async def body(pool):
        await db.create_experiment(pool, "S", "x", {},
                                   trials("S", 1, spec={"solution_source": SLEEPY}))
        proc = subprocess.Popen([sys.executable, "-m", "breakwater.core.worker"], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            await _wait_state(pool, "S/000", "running")
            deadline = time.monotonic() + 10       # the solve phase has started
            while not any((tmp_path / "sandbox").iterdir()):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)
            t0 = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            await _wait_state(pool, "S/000", "queued", timeout=10)
            requeue_s = time.monotonic() - t0
            rc = await asyncio.to_thread(proc.wait, 15)
            exit_s = time.monotonic() - t0
        finally:
            if proc.poll() is None:
                proc.kill()
        out = proc.stdout.read().decode()
        assert rc == 0, out
        assert requeue_s < 3 and exit_s < 10, (requeue_s, exit_s, out)
        assert list((tmp_path / "sandbox").iterdir()) == []      # phase killed, dir cleaned

        t = await pool.fetchrow("SELECT * FROM trials WHERE trial_id='S/000'")
        assert (t["state"], t["last_error"], t["worker_id"], t["lease_expires_at"]) == \
               ("queued", "worker shutdown", None, None)
        assert t["requeued_at"] is not None
        w = await pool.fetchrow("SELECT * FROM workers")
        assert (w["worker_id"], w["node_name"], w["state"]) == \
               ("breakwater-worker-abc12", "kind-worker2", "stopped")
        ev = {r["kind"]: r["payload"] for r in await pool.fetch(
            "SELECT kind, payload FROM events WHERE worker_id='breakwater-worker-abc12'")}
        assert ev["claimed"]["node_name"] == "kind-worker2"
        assert ev["released"]["reason"] == "worker shutdown"
        assert ev["worker_stopped"]["released"] == 1

        # claimable right away by another worker, under a newer epoch
        again = await db.claim_trial(pool, "w2", lease_seconds=LEASE)
        assert (again["trial_id"], again["lease_epoch"], again["attempts"]) == ("S/000", 2, 2)
        assert again["requeued_at"] == t["requeued_at"]
        assert (await verify_invariants(pool, "S"))["violations"] == {}
    run(pg, body)


def test_sigkill_still_relies_on_lease_expiry(pg, tmp_path):
    """SIGKILL semantics are unchanged: nothing is released; the lease expires
    and the reaper requeues."""
    env = _worker_env(pg, tmp_path, BW_LEASE_SECONDS="1.5")
    sleepy = SLEEPY.replace("60", "8")

    async def body(pool):
        await db.create_experiment(pool, "K", "x", {}, trials("K", 1, spec={"solution_source": sleepy}))
        proc = subprocess.Popen([sys.executable, "-m", "breakwater.core.worker"], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            await _wait_state(pool, "K/000", "running")
            proc.kill()
            proc.wait(10)
            await asyncio.sleep(0.5)
            t = await pool.fetchrow("SELECT state, worker_id FROM trials WHERE trial_id='K/000'")
            assert (t["state"], t["worker_id"]) == ("running", "breakwater-worker-abc12")
            await asyncio.sleep(1.5)
            [r] = await db.reap_expired_leases(pool)
            assert r["state"] == "queued"
            assert (await pool.fetchval("SELECT last_error FROM trials")).startswith("lease expired")
        finally:
            if proc.poll() is None:
                proc.kill()
            subprocess.run(["pkill", "-f", str(tmp_path / "sandbox")], check=False)
    run(pg, body)


def test_default_worker_id(monkeypatch):
    monkeypatch.setenv("POD_NAME", "breakwater-worker-7f9c")
    assert worker.default_worker_id() == "breakwater-worker-7f9c"
    monkeypatch.delenv("POD_NAME")
    assert worker.default_worker_id().endswith(f"-{os.getpid()}")


# ---------------------------------------------------------------- metrics

async def _drain_with_worker(pool, experiment_id, *, worker_id="w-metrics", serve=False,
                             timeout=60.0):
    w = worker.Worker(pool, worker_id, 1, node_name="kind-worker", executor="subprocess")
    server = worker.start_metrics_server(w, 0) if serve else None
    task = asyncio.create_task(w.run())
    deadline = time.monotonic() + timeout
    while await pool.fetchval("SELECT count(*) FROM trials WHERE experiment_id=$1 AND state "
                              "IN ('queued','running')", experiment_id):
        assert time.monotonic() < deadline and not task.done(), "worker did not drain"
        await asyncio.sleep(0.05)
    return w, server, task


def _get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_worker_metrics_endpoint(pg, artifacts):
    async def body(pool):
        await db.create_experiment(pool, "M", "x", {}, trials("M", 1) + [
            {"trial_id": "M/bs", "task_id": "binary_search", "replicate": 0,
             "spec": {"solution": "agent"}}])
        before = metrics.worker_metrics()
        claimed0 = before.trials_claimed._value.get()
        w, server, task = await _drain_with_worker(pool, "M", serve=True)
        try:
            port = server.server_address[1]
            code, health = await asyncio.to_thread(_get, f"http://127.0.0.1:{port}/healthz")
            assert code == 200
            code, text = await asyncio.to_thread(_get, f"http://127.0.0.1:{port}/metrics")
            assert code == 200
        finally:
            w.stop.set()
            await task
            server.shutdown()
            server.server_close()
        for name in CONTRACT_WORKER_METRICS:
            assert re.search(rf"^{name}(_bucket|_count|\{{| )", text, re.M), name
        assert metric_value(text, "bw_worker_trials_claimed_total") - claimed0 == 2
        assert metric_value(text, 'bw_worker_trials_finished_total{outcome="pass"}') >= 1
        assert metric_value(text, 'bw_worker_trials_finished_total{outcome="fail"}') >= 1
        assert metric_value(text, 'bw_worker_results_total{accepted="true"}') >= 2
        assert metric_value(text, "bw_worker_slots") == 1
        assert metric_value(text, "bw_worker_queue_wait_seconds_count") >= 2
        assert metric_value(text, "bw_worker_trial_e2e_seconds_count") >= 2
        assert await pool.fetchval("SELECT node_name FROM workers WHERE worker_id='w-metrics'") \
            == "kind-worker"
        assert await pool.fetchval("SELECT state FROM workers WHERE worker_id='w-metrics'") \
            == "stopped"
        res = await pool.fetch("SELECT payload FROM events WHERE kind='result_accepted' "
                               "AND experiment_id='M'")
        assert {r["payload"]["node_name"] for r in res} == {"kind-worker"}
        assert (await verify_invariants(pool, "M"))["ok"]
    run(pg, body)


def test_api_health_ready_and_metrics(pg):
    from fastapi.testclient import TestClient
    from breakwater.core import api

    api.app.state.dsn = pg
    try:
        with TestClient(api.app) as c:
            assert c.get("/healthz").json() == {"ok": True}
            assert c.get("/readyz").status_code == 200
            r = c.post("/experiments", json={"name": "api", "tasks": ["reverse_string", "sum_list"]})
            assert r.status_code == 200
            deadline = time.monotonic() + 5            # this replica wins the reaper lock
            while not api.app.state.reaper.active:
                assert time.monotonic() < deadline
                time.sleep(0.05)
            api.app.state.metrics_refreshed = float("-inf")
            text = c.get("/metrics").text
            for name in CONTRACT_API_METRICS:
                assert re.search(rf"^{name}(\{{| )", text, re.M), name
            assert metric_value(text, 'bw_queue_trials{state="queued"}') == 2
            assert metric_value(text, 'bw_queue_trials{state="completed"}') == 0
            assert metric_value(text, "bw_reaper_active") == 1
            assert metric_value(text, "bw_db_up") == 1
            assert metric_value(text, "bw_results_total") == 0

        # Postgres unreachable: the API still starts, is alive, not ready, db_up 0
        api.app.state.dsn = "postgresql://nobody:x@127.0.0.1:1/none"
        with TestClient(api.app) as c:
            assert c.get("/healthz").status_code == 200
            assert c.get("/readyz").status_code == 503
            api.app.state.metrics_refreshed = float("-inf")
            text = c.get("/metrics").text
            assert metric_value(text, "bw_db_up") == 0
            assert metric_value(text, "bw_reaper_active") == 0
    finally:
        del api.app.state.dsn


# ---------------------------------------------------------------- tracing

TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")


def test_tracing_off_imports_nothing():
    code = ("import sys, breakwater.core.api, breakwater.core.worker, breakwater.core.db, breakwater.core.runner\n"
            "from breakwater.core import tracing\n"
            "assert tracing.enabled() is False\n"
            "with tracing.span('x') as s: assert s is None\n"
            "assert tracing.context_from('00-' + '1'*32 + '-' + '2'*16 + '-01') is None\n"
            "print(sorted(m for m in sys.modules if m.startswith('opentelemetry')))\n")
    env = {k: v for k, v in os.environ.items() if k != "BW_TRACING"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_traceparent_persisted_and_continued_by_worker(pg, artifacts):
    from fastapi.testclient import TestClient
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from breakwater.core import api

    api_spans, worker_spans = InMemorySpanExporter(), InMemorySpanExporter()
    tracing.setup("test-api", exporter=api_spans)
    api.app.state.dsn = pg
    try:
        with TestClient(api.app) as c:
            r = c.post("/experiments", json={"name": "tr", "experiment_id": "TR",
                                              "tasks": ["reverse_string"], "replicates": 2})
            assert r.status_code == 200
        # the API's lifespan exit flushed and dropped its provider, as at process
        # exit; the worker is another process with its own
        assert not tracing.enabled()
        tracing.setup("test-worker", exporter=worker_spans)

        async def body(pool):
            rows = await pool.fetch("SELECT trial_id, trace_context FROM trials ORDER BY trial_id")
            w, _, task = await _drain_with_worker(pool, "TR", worker_id="w-trace")
            w.stop.set()
            await task
            return {r["trial_id"]: r["trace_context"] for r in rows}
        stored = run(pg, body)
    finally:
        del api.app.state.dsn
        tracing.reset()

    spans = api_spans.get_finished_spans() + worker_spans.get_finished_spans()
    by_name = {}
    for s in spans:
        by_name.setdefault(s.name, []).append(s)
    assert len(stored) == 2 and len({tp.split("-")[1] for tp in stored.values()}) == 2
    for trial_id, tp in stored.items():
        m = TRACEPARENT.match(tp)
        assert m, tp
        trace_id, enqueue_id = int(m.group(1), 16), int(m.group(2), 16)

        def one(name):
            [s] = [s for s in by_name.get(name, ()) if s.context.trace_id == trace_id]
            return s
        enq, claim, exe, store, submit = (one(n) for n in (
            "trial.enqueue", "trial.claim", "trial.execute", "artifacts.store", "ledger.submit"))
        assert enq.context.span_id == enqueue_id and enq.parent is None
        assert enq.attributes["bw.trial_id"] == trial_id
        assert enq.attributes["bw.experiment_id"] == "TR"
        assert claim.parent.span_id == enqueue_id                 # worker continued the trace
        assert exe.parent.span_id == claim.context.span_id
        assert store.parent.span_id == exe.context.span_id        # across asyncio.to_thread
        assert submit.parent.span_id == claim.context.span_id
        assert {k: claim.attributes[k] for k in (
            "bw.trial_id", "bw.experiment_id", "bw.attempt", "bw.lease_epoch", "bw.worker_id",
            "k8s.node.name")} == {"bw.trial_id": trial_id, "bw.experiment_id": "TR",
                                  "bw.attempt": 1, "bw.lease_epoch": 1,
                                  "bw.worker_id": "w-trace", "k8s.node.name": "kind-worker"}
        assert exe.attributes["bw.outcome"] == "pass"
        assert submit.attributes["bw.accepted"] is True
        assert claim.end_time <= exe.start_time


def test_tracing_survives_unreachable_collector(pg, monkeypatch):
    """OTLP exporter pointed at a closed port: enqueueing works, trace contexts
    are stored, and shutdown is bounded."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    tracing.setup("test")
    try:
        async def body(pool):
            t0 = time.monotonic()
            await db.create_experiment(pool, "U", "x", {}, trials("U", 3))
            assert time.monotonic() - t0 < 2
            tps = await pool.fetch("SELECT trace_context FROM trials")
            assert all(TRACEPARENT.match(r["trace_context"]) for r in tps)
        run(pg, body)
        t0 = time.monotonic()
        tracing.shutdown(timeout=2.0)
        assert time.monotonic() - t0 < 3.5
    finally:
        tracing.reset()
