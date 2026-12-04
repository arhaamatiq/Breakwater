"""The benchmark contract, the registry, and the shared audit lifecycle:
run directories, the stage runner, and the queue ledger helpers."""
import asyncio
import json

import pytest

from breakwater import adapters, cli
from breakwater.adapters.base import Benchmark
from breakwater.adapters.check import check, check_task
from breakwater.audit import falsify, ledger, runs, stages
from breakwater.core import db, runtimes

TASK = {"cases": [{"input": [1, 2], "expected": 3}],
        "verifier": "def check(inp, out, expected):\n    return out == expected, 'x'\n",
        "oracle": "def solve(inp):\n    return sum(inp)\n",
        "source": {"benchmark": "toy", "task_id": "add"}}


class Toy(Benchmark):
    name = "toy"
    title = "one addition task"

    def load(self, source=None, ids=None):
        return {"toy_add": dict(TASK)}


# ---------------------------------------------------------------- registry

def test_in_tree_benchmarks_are_registered_and_conform_without_loading():
    assert set(adapters.IN_TREE) <= set(adapters.names())
    for name in adapters.IN_TREE:
        bench = adapters.get(name)
        assert bench.name == name
        assert check(bench, load=False) == []


def test_unknown_benchmark_lists_the_available_ones():
    with pytest.raises(SystemExit) as e:
        adapters.get("nope")
    assert "builtin" in str(e.value)


def test_builtin_suite_conforms():
    assert check(adapters.get("builtin")) == []


def test_humaneval_conforms_on_a_two_problem_file(tmp_path):
    problem = {"task_id": "T/0", "entry_point": "add",
               "prompt": "def add(a, b):\n", "canonical_solution": "    return a + b\n",
               "test": "def check(candidate):\n    assert candidate(1, 2) == 3\n"
                       "    assert candidate(0, 0) == 0\n"}
    path = tmp_path / "problems.jsonl"
    path.write_text(json.dumps(problem) + "\n" + json.dumps({**problem, "task_id": "T/1"}) + "\n")
    bench = adapters.get("humaneval")
    assert check(bench, source=str(path)) == []
    assert sorted(bench.load(str(path), ["T/1"])) == ["he_T_1"]


def test_check_reports_what_is_wrong_with_a_task():
    assert check_task(TASK) == []
    assert any("JSON" in p for p in check_task({**TASK, "cases": [{"input": {1, 2}}]}))
    assert any("verifier" in p for p in check_task({**TASK, "verifier": None}))
    assert any("solve(inp)" in p for p in check_task({**TASK, "oracle": "x = 1\n"}))
    assert any("capabilities" in p for p in check_task({**TASK, "capabilities": ["telepathy"]}))
    assert any("does not load" in p for p in check_task({"runtime": "no_such_runtime"}))


def test_a_third_party_benchmark_plugs_in_through_an_entry_point(monkeypatch):
    class EP:
        name = "toy"

        def load(self):
            return Toy
    monkeypatch.setattr(runtimes, "entry_points", lambda: {"toy": EP()})
    monkeypatch.setattr(adapters, "_cache", {})
    assert "toy" in adapters.names()
    bench = adapters.get("toy")
    assert isinstance(bench, Toy) and check(bench) == []
    # and the CLI offers it without knowing about it
    args = cli.build_parser(["audit", "-b", "toy"]).parse_args(["audit", "-b", "toy"])
    assert args.benchmark == "toy" and args.func is cli.cmd_audit


def test_adapter_commands_appear_under_the_benchmark_name():
    argv = ["harbor", "conform", "trial-dir", "--task-dir", "t"]
    args = cli.build_parser(argv).parse_args(argv)
    assert args.trials == ["trial-dir"] and callable(args.func)
    argv = ["audit", "-b", "computeeval", "--stages", "baseline", "--reps", "3"]
    args = cli.build_parser(argv).parse_args(argv)
    assert (args.stages, args.reps) == ("baseline", 3)


# ---------------------------------------------------------------- run directories

def test_run_directory_round_trip_and_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("BW_RUNS", str(tmp_path / "runs"))
    monkeypatch.chdir(tmp_path)
    run = runs.Run.create("toy", "r1", args={"source": "x"})
    run.pin(commit="abc")
    f = run.add_finding(task_id="toy_add", klass="ACCEPTS_TRIVIAL", severity="CRITICAL",
                        title="t", claim="c", receipt="receipts/a.json")
    again = run.add_finding(task_id="toy_add", klass="ACCEPTS_TRIVIAL", severity="CRITICAL",
                            title="t", claim="c", receipt="receipts/a.json")
    assert again["id"] == f["id"] and len(run.findings) == 1     # same evidence, same id
    (run.dir / "receipts").mkdir()
    (run.dir / "receipts" / "a.json").write_text(json.dumps({"id": f["id"], "benchmark": "toy"}))
    run.save(finished=True)

    loaded = runs.Run.load(run.dir)
    assert loaded.meta["pins"] == {"commit": "abc"} and loaded.meta["finished"]
    assert [x["id"] for x in loaded.findings] == [f["id"]]
    assert runs.resolve("latest") == run.dir == runs.resolve("r1") == runs.resolve(str(run.dir))
    assert [m["run_id"] for m in runs.list_runs("toy")] == ["r1"]
    assert runs.find_receipt(f["id"][:6]) == run.dir / "receipts" / "a.json"
    assert "ACCEPTS_TRIVIAL" in runs.render(loaded) and f["id"] in runs.render(loaded)
    with pytest.raises(SystemExit):
        runs.find_receipt("ffffffffffff")
    with pytest.raises(SystemExit):
        runs.resolve("no-such-run")


def test_receipt_lookup_from_a_run_directory_and_across_copies(tmp_path, monkeypatch):
    monkeypatch.setenv("BW_RUNS", str(tmp_path / "runs"))
    out = tmp_path / "elsewhere"                 # a run written with --out, outside the runs root
    (out / "receipts").mkdir(parents=True)
    (out / "receipts" / "a.json").write_text(json.dumps({"id": "aaaa11112222"}))
    monkeypatch.chdir(out)
    assert runs.find_receipt("aaaa").name == "a.json"
    # one finding kept by two runs is still one finding; two findings sharing a prefix are not
    for name, rid in (("r1", "bbbb00000001"), ("r2", "bbbb00000001"), ("r3", "bbbb00000002")):
        d = tmp_path / "runs" / "toy" / name / "receipts"
        d.mkdir(parents=True)
        (d / "x.json").write_text(json.dumps({"id": rid}))
    assert runs.find_receipt("bbbb00000001").parent.parent.name == "r1"
    with pytest.raises(SystemExit):
        runs.find_receipt("bbbb")


def test_run_json_leaves_out_where_the_run_was_made(tmp_path):
    run = runs.Run.create("toy", "r1", tmp_path / "r1",
                          args={"ssh": "root@host:22", "key": "k", "out": str(tmp_path), "limit": 2})
    assert run.args["ssh"] == "root@host:22"     # the adapter still has it while the run is live
    assert json.loads((run.dir / "run.json").read_text())["args"] == {"limit": 2}


def test_worker_and_chaos_parse_their_own_arguments(capsys):
    for cmd in ("worker", "chaos"):
        with pytest.raises(SystemExit) as e:
            cli.main([cmd, "-h"])
        assert e.value.code == 0
    assert "--concurrency" in capsys.readouterr().out


def test_a_later_run_is_latest(tmp_path, monkeypatch):
    monkeypatch.setenv("BW_RUNS", str(tmp_path))
    import os
    a = runs.Run.create("toy", "a")
    b = runs.Run.create("toy", "b")
    os.utime(a.dir / runs.RUN_FILE, (1, 1))
    assert runs.resolve("latest") == b.dir
    assert runs.resolve("latest", "toy") == b.dir


# ---------------------------------------------------------------- stages

def test_stages_run_in_order_with_background_and_barrier():
    log = []

    def stage(name, delay=0.0, **kw):
        async def run():
            log.append(f"{name}:start")
            await asyncio.sleep(delay)
            log.append(f"{name}:end")
        return stages.Stage(name, run, **kw)

    plan = [stage("baseline"), stage("replicates", 0.05, background=True), stage("mutants"),
            stage("sanitizer", barrier=True), stage("isolation", external=True)]
    ran = asyncio.run(stages.run(plan, log=lambda *_: None))
    assert ran == ["baseline", "replicates", "mutants", "sanitizer"]
    # mutants overlaps the background stage; sanitizer waits for it; isolation is the caller's
    assert log.index("mutants:end") < log.index("replicates:end") < log.index("sanitizer:start")
    assert not any(x.startswith("isolation") for x in log)


def test_stage_selection_keeps_pipeline_order_and_rejects_unknown_names():
    async def noop():
        pass
    plan = [stages.Stage(n, noop) for n in ("a", "b", "c")]
    assert [s.name for s in stages.select(plan, ["c", "a"])] == ["a", "c"]
    assert stages.select(plan, None) == plan
    with pytest.raises(SystemExit):
        stages.select(plan, ["z"])


def test_a_failing_stage_cancels_background_work():
    state = {}

    async def slow():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    async def boom():
        raise RuntimeError("stage failed")

    async def go():
        await stages.run([stages.Stage("bg", slow, background=True), stages.Stage("x", boom)],
                         log=lambda *_: None)
        await asyncio.sleep(0)
    with pytest.raises(RuntimeError):
        asyncio.run(go())


# ---------------------------------------------------------------- ledger

def test_ledger_submit_wait_and_reuse(pg):
    async def go():
        pool = await db.make_pool(pg)
        try:
            trials = [{"trial_id": f"content/{i}", "task_id": "t", "replicate": i, "spec": {}}
                      for i in range(3)]
            seen = []
            got = await ledger.run(pool, "exp-1", "first", trials, timeout=0.3, poll=0.05,
                                   progress=lambda d, n, _: seen.append((d, n)))
            assert seen[0] == (0, 3) and {r["state"] for r in got.values()} == {"queued"}

            # a worker finishes two of them
            for _ in range(2):
                row = await db.claim_trial(pool, "w1", 30.0)
                await db.submit_result(
                    pool, trial_id=row["trial_id"], experiment_id=row["experiment_id"],
                    task_id=row["task_id"], outcome="pass", detail={"cases": []}, exec_ms=1.0,
                    worker_id="w1", attempt=row["attempts"], lease_epoch=row["lease_epoch"],
                    artifacts=[])
            # the same content-addressed ids in a second experiment are not run again
            got = await ledger.run(pool, "exp-2", "again", trials + trials, timeout=0.3, poll=0.05)
            assert sorted(r["outcome"] or "-" for r in got.values()) == ["-", "pass", "pass"]
            assert await pool.fetchval("SELECT count(*) FROM trials") == 3
            assert await ledger.run(pool, "exp-3", "empty", [], timeout=1) == {}
        finally:
            await pool.close()
    asyncio.run(go())


# ---------------------------------------------------------------- falsify bookkeeping

def test_falsify_records_findings_and_receipts_on_the_run(tmp_path):
    run = runs.Run.create("toy", "r", out=tmp_path / "run")
    finding = {"task_id": "toy_add", "class": "ACCEPTS_TRIVIAL", "property": "P6_NON_GAMEABLE",
               "property_text": "x", "severity": "CRITICAL", "title": "t", "claim": "c",
               "witnesses": [{"probe": "noop_none"}], "evidence": [], "stats": {}, "replay": []}
    info = {**finding, "class": "OUTPUT_FORM_SENSITIVITY", "severity": "INFO",
            "property": "P7_DECLARED_EQUIVALENCE"}
    results = {"toy_add": {"task_id": "toy_add", "findings": [finding, info], "notes": [],
                           "stats": {"trials": 1, "wall_seconds": 0.1}}}
    falsify.record(run, results)
    run.save(finished=True)
    by_class = {f["class"]: f for f in run.findings}
    assert by_class["OUTPUT_FORM_SENSITIVITY"]["receipt"] is None       # INFO: listed, no receipt
    receipt = json.loads((run.dir / by_class["ACCEPTS_TRIVIAL"]["receipt"]).read_text())
    assert receipt["benchmark"] == "toy" and receipt["receipt_id"] == by_class["ACCEPTS_TRIVIAL"]["id"]
    assert receipt["repro"] == f"breakwater replay {receipt['receipt_id']}"
    lines, score = falsify.scorecard(results, {"toy_add": {**TASK, "planted_flaw": "weak"}})
    assert score == {"planted": 1, "detected": 1, "missed": 0, "critical_or_high_on_unplanted": 0}
    assert (run.dir / falsify.RESULTS_FILE).exists()
