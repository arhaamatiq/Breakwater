"""The benchmark contract.

A benchmark plugs into Breakwater as one subclass of `Benchmark`. The smallest
useful one overrides `load` and nothing else:

    class MyBench(Benchmark):
        name = "mybench"
        title = "My benchmark"

        def load(self, source, ids=None):
            return {task_id: task_dict, ...}

    BENCHMARK = MyBench()

That is enough for `breakwater audit --benchmark mybench --source PATH`: the
shared falsification audit runs over the loaded tasks, and reports, receipts
and replay work without further code.

Task dicts
----------
`load` returns tasks in the internal representation: a plain, JSON-safe dict.

  cases        [{"input": ..., "expected": ...}, ...]
  verifier     source of `check(inp, out, expected) -> (ok, detail)`
  oracle       reference solution source
  noop         no-op solution source (optional; a Python no-op by default)
  capabilities which audit instruments apply. "local_eval": the oracle is a
               Python `solve(inp)` the sandbox can run, which enables
               reference outputs and mutant cross-examination. "value_outputs":
               outputs are values, which enables equivalence perturbations.
               Leave the field out for both. Tasks whose output is a
               container state declare neither.
  runtime      name of the runtime that executes the task, for tasks the
               built-in Python harness cannot run. See core/runtimes.py.
  probe_solutions  degenerate solutions in the task's own language, for tasks
               that cannot run the Python probes
  source       provenance: {"benchmark": ..., "task_id": ..., ...}. A task with
               a source travels inside every trial that uses it, so any worker
               and any receipt replay can run it without loading the adapter.

Beyond `load`
-------------
Override `audit` when the benchmark needs its own stages (ComputeEval does).
Build them from breakwater.audit: `session`, `ledger`, `stages`, `runs`,
`receipts`. Set `versions` to support `breakwater diff`. Add subcommands with
`commands`. `breakwater.adapters.check` verifies an adapter against this
contract.
"""
from __future__ import annotations


class Benchmark:
    name: str = ""                 # registry key, value of --benchmark, runtime name
    title: str = ""                # one line for `breakwater benchmarks`
    source_help: str = "where the benchmark's tasks are"
    default_source: str | None = None
    default_run_id: str | None = None   # None: a timestamp
    default_workers: int = 4       # local worker processes `audit` starts (0: use a running fleet)
    worker_concurrency: int = 3    # trials each of those workers runs at once
    versions = None                # a diff format (audit/diff/format.py) if tasks are versioned

    # ---- tasks

    def load(self, source: str | None, ids: list[str] | None = None) -> dict[str, dict]:
        """Convert the benchmark's tasks. Return task_id -> task dict."""
        raise NotImplementedError(f"{self.name}: load() is not implemented")

    def skipped(self) -> dict[str, str]:
        """task -> reason, for tasks the last load() could not convert."""
        return {}

    # ---- audit lifecycle

    def configure(self, parser) -> None:
        """Add benchmark-specific flags to `breakwater audit --benchmark NAME`."""

    async def prepare(self, run) -> None:
        """Runs before workers start. Pin inputs, check services, start a fleet."""

    async def finish(self, run) -> None:
        """Always runs after `audit`, even when it failed. Stop what `prepare` started."""

    async def audit(self, run) -> None:
        """Run the audit and record findings on `run`. `run.pool` is connected
        and a lease reaper is running. Default: the shared falsification audit
        over `load(...)`."""
        from ..audit import falsify
        args = run.args
        ids = [t for t in (args.get("tasks") or "").split(",") if t] or None
        tasks = self.load(args.get("source") or self.default_source, ids)
        if args.get("limit"):
            tasks = dict(list(tasks.items())[:args["limit"]])
        for spec in args.get("plant") or []:
            tid, _, kind = spec.partition(":")
            if tid not in tasks:
                raise SystemExit(f"--plant: task {tid!r} is not loaded")
            tasks[f"{tid}__planted_{kind}"] = falsify.plant(tasks[tid], kind)
        for task, why in sorted(self.skipped().items()):
            run.log(f"[{self.name}] skip {task}: {why}")
        run.log(f"[{self.name}] {len(tasks)} task(s) loaded")
        results = await falsify.audit(run, tasks, parallel=args.get("parallel") or 3)
        lines, score = falsify.scorecard(results, tasks)
        run.meta["scorecard"] = score
        run.meta["skipped"] = self.skipped()
        run.meta["sections"] = ["## Tasks\n\n```\n" + "\n".join(lines) + "\n```"]
        for line in lines:
            run.log(line)

    def report(self, run) -> str:
        """Write the run's report from what is on disk. Returns its path."""
        from ..audit import runs
        return str(runs.write_report(run, run.meta.get("sections")))

    def replay(self, receipt: dict, path: str, *, n: int | None = None, repo: str | None = None,
               log=print) -> bool:
        """Re-run the evidence behind one finding. True if it reproduces."""
        from ..audit import receipts
        return receipts.replay(path, log)

    # ---- extra CLI surface

    def commands(self) -> dict:
        """Subcommands under `breakwater NAME ...`:
        {command: (help, add_arguments(parser), handler(args))}."""
        return {}
