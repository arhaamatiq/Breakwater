# Adding a benchmark

A benchmark is one subclass of `breakwater.adapters.base.Benchmark`. Nothing
in `core`, `audit` or the CLI changes when one is added.

## The smallest adapter

If the benchmark's tasks can be expressed as "run this Python function on
these inputs and check the outputs", the adapter is a `load` method:

```python
# mybench_breakwater.py
import json

from breakwater.adapters.base import Benchmark

VERIFIER = """
def check(inp, out, expected):
    return out == expected, f"expected {expected!r}, got {out!r}"
"""


class MyBench(Benchmark):
    name = "mybench"
    title = "My benchmark (JSONL problems)"
    source_help = "path to problems.jsonl"

    def load(self, source, ids=None):
        tasks = {}
        for line in open(source):
            p = json.loads(line)
            if ids and p["id"] not in ids:
                continue
            tasks[f"mb_{p['id']}"] = {
                "cases": [{"input": c["args"], "expected": c["want"]} for c in p["cases"]],
                "verifier": VERIFIER,
                "oracle": p["reference"] + "\n\ndef solve(inp):\n    return main(*inp)\n",
                "source": {"benchmark": "mybench", "task_id": p["id"]},
            }
        return tasks


BENCHMARK = MyBench()
```

Register it from the package that ships it:

```toml
[project.entry-points."breakwater.benchmarks"]
mybench = "mybench_breakwater:BENCHMARK"
```

After `pip install`, with no other code:

```bash
breakwater benchmarks                          # lists mybench
breakwater benchmarks --check mybench --source problems.jsonl
breakwater audit -b mybench --source problems.jsonl
breakwater report --run latest
breakwater replay <finding-id>
```

The audit that runs is the shared falsification audit
([architecture.md](architecture.md#the-falsification-audit)). Reports,
receipts, the run directory and replay come with it.

To develop an adapter inside this repository instead, put it in
`src/breakwater/adapters/<name>.py` and add the name to `IN_TREE` in
`adapters/__init__.py`.

## Task dicts

`load` returns `task_id -> task`. A task is a JSON-safe dict:

| field | meaning |
|---|---|
| `cases` | `[{"input": ..., "expected": ...}]` |
| `verifier` | Python source defining `check(inp, out, expected) -> (ok, detail)` |
| `oracle` | Python source of the reference solution, defining `solve(inp)` |
| `noop` | source of a solution that does nothing (optional) |
| `capabilities` | which audit stages apply; leave it out for all of them |
| `runtime` | name of a runtime, for tasks the Python harness cannot run |
| `probe_solutions` | degenerate solutions in the task's own language |
| `equivalence`, `invariants` | tolerances and input constraints the benchmark declares |
| `source` | provenance. A task with a `source` travels inside its trials |

Convert faithfully or not at all. `adapters/humaneval.py` drops any problem
whose converted reference does not pass its converted verifier, and reports
how many it dropped, so the audit never blames a benchmark for a translation
error.

`breakwater benchmarks --check NAME` runs `adapters/check.py`, which loads the
tasks and reports anything that breaks this contract. Call the same function
from the adapter's own tests:

```python
from breakwater.adapters.check import check

def test_adapter_conforms():
    assert check(BENCHMARK, source="tests/data/tiny.jsonl") == []
```

## Tasks that are not Python functions

When a task is a container, a shell script, or a GPU program, the adapter
brings a runtime: any object with `run_trial(trial, task)` that returns

```python
{"outcome": "pass" | "fail" | "error",
 "detail": {"cases": [{"case": 0, "ok": True, "detail": "..."}], ...},
 "exec_ms": 1234.5,
 "artifacts": [...]}
```

and raises `core.runner.TrialExecutionError` for an infrastructure failure,
which the worker retries. Register it when the adapter module is imported:

```python
from breakwater.core import runtimes

runtimes.register_runtime("mybench", MyRuntime())
```

and set `"runtime": "mybench"` on the tasks. Workers load the plug-in the
first time they see the name. Tasks whose output is a container state declare
`"capabilities": []`, and the audit skips the stages that need a Python
oracle. `adapters/tbench.py` is a complete example: solve in a container,
commit the image, verify in a fresh container from that image.

Put a version tag in every trial id the runtime's verdicts depend on, and bump
it whenever a fix could change a verdict. Stored results from the old runtime
are then never mistaken for new ones.

## An audit with its own stages

Override `audit` when the default pipeline does not fit. ComputeEval does:
its audit is "mutate the reference, grade the mutants with the upstream
grader, then confirm each survivor with an independent oracle", on a GPU
fleet. Build the stages from the shared modules:

```python
from breakwater.audit import ledger, stages


class MyBench(Benchmark):
    default_workers = 0          # the fleet is somewhere else

    def configure(self, parser):
        parser.add_argument("--stages")

    async def prepare(self, run):        # before the session opens
        run.pin(dataset="sha256:...", harness="v1.2.3")

    async def audit(self, run):
        async def baseline():
            rows = await ledger.run(run.pool, f"mb/{run.run_id}/baseline", "baseline",
                                    self.baseline_trials(), timeout=3600)
            ...

        plan = [stages.Stage("baseline", baseline),
                stages.Stage("repeats", self.repeats, background=True),
                stages.Stage("mutants", self.mutants),
                stages.Stage("stability", self.stability, barrier=True)]
        only = (run.args.get("stages") or "").split(",") if run.args.get("stages") else None
        await stages.run(stages.select(plan, only), log=run.log)
        run.add_finding(task_id=..., klass="SHALLOW_TEST_SET", severity="MEDIUM",
                        title=..., claim=..., receipt="receipts/x.json")

    async def finish(self, run):         # always runs: stop what prepare started
        ...
```

Give trials content-addressed ids (a hash of the task bytes, the solution
bytes and the repetition number). `ledger.run` then reuses any trial that was
already graded, and an audit that stopped halfway resumes from where it was.

Use the finding classes in `audit/findings.py` where they fit, so findings
from different benchmarks can be compared.

## Verifier diffs

`breakwater diff` works for any benchmark whose tasks are versioned
directories and whose verifier judges a bundle of artifact files. Implement
the interface in `audit/diff/format.py` and expose it as
`Benchmark.versions`. `adapters/harbor/format.py` is the implementation for
Terminal-Bench.

## Commands of its own

`commands()` returns subcommands that appear under the benchmark's name:

```python
def commands(self):
    return {"survey": ("count mutation sites per problem", add_arguments, handler)}
```

```bash
breakwater mybench survey
```

## What not to do

- Do not import another benchmark's adapter. Shared code belongs in `audit`.
- Do not change `core` or `audit` to special-case a benchmark. If the shared
  code is missing something, add it there for every benchmark.
- Do not write run output into `studies/`. Runs go to `runs/`. Publishing a
  study is a deliberate copy, after checking that it contains nothing the
  benchmark's licence forbids redistributing.
