"""NVIDIA ComputeEval: CUDA problems, graded by the pinned upstream harness.

The audit asks whether the hidden tests pass broken solutions and whether a
verdict is stable. It needs a GPU, so the workers run on a GPU host and this
process only schedules and reads the ledger.

  problems.py   pinned inputs, problem loading, content-addressed trial ids
  runtime.py    one grading = one trial (worker side)
  grade.py      runs the upstream grader; executed under the grader's own venv
  mutate.py     CUDA mutant operators
  oracle.py     independent evidence that a surviving mutant is wrong
  pipeline.py   the audit's stages
  report.py     tables, ledger, findings, all rendered from stored trials
  redact.py     copies of the results that carry no dataset content
  fleet.py      the GPU host: sync, setup, tunnel, workers
  commands.py   `breakwater computeeval ...`
"""
import asyncio
import json
import os
import time
from pathlib import Path

from ...audit import session
from ...core import setup, storage
from ..base import Benchmark
from . import problems as pr
from . import runtime  # noqa: F401  (registers the "computeeval" runtime)

SHARED_STORE = "s3://breakwater-artifacts"   # the GPU workers and this process must share one store


def scope(run, args: dict) -> None:
    """Narrow this invocation to some problems. The narrowing is not read back
    from run.json: a later report or draft covers everything in the ledger
    unless it is narrowed again."""
    run.scratch["scope"] = {k: args.get(k) for k in ("tasks", "groups", "limit")}


def options(run):
    from . import fleet, pipeline
    a, only = run.args, run.scratch.get("scope") or {}

    def split(v):
        return [x for x in (v or "").split(",") if x] or None
    return pipeline.Opts(run_id=run.run_id, out_dir=Path(run.dir), tasks=split(only.get("tasks")),
                         groups=split(only.get("groups")), limit=only.get("limit"),
                         reps=a.get("reps") or 20, san_sample=a.get("san_sample") or 25,
                         san_reps=a.get("san_reps") or 1,
                         problems_path=Path(a["source"]) if a.get("source") else None,
                         log=fleet.log)


class ComputeEval(Benchmark):
    name = "computeeval"
    title = "NVIDIA ComputeEval: CUDA problems graded by the upstream harness on a GPU host"
    source_help = "problems.jsonl of the pinned release (default: $BW_CE_PROBLEMS)"
    default_run_id = f"ce-{pr.RELEASE}"
    default_workers = 0            # gradings need a GPU: the workers run on the GPU host
    worker_concurrency = 6

    def __init__(self):
        self._skipped = {}

    # ---- tasks

    def load(self, source=None, ids=None):
        problems = pr.load_problems(Path(source)) if source else pr.load_problems()
        self._skipped = {pr.bw_task_id(p["task_id"]): why for p in problems
                         if (why := pr.why_not_runnable(p))}
        tasks = {}
        for p in problems:
            tid = pr.bw_task_id(p["task_id"])
            if tid in self._skipped or (ids and p["task_id"] not in ids and tid not in ids):
                continue
            digest = storage.put_blob(json.dumps(p, sort_keys=True).encode())
            tasks[tid] = pr.task_blob(p, digest)
        return tasks

    def skipped(self):
        return dict(self._skipped)

    # ---- audit

    def configure(self, p):
        from . import pipeline
        p.add_argument("--groups", help="comma-separated problem groups")
        p.add_argument("--reps", type=int, default=20, help="gradings per reference solution")
        p.add_argument("--san-sample", type=int, default=25)
        p.add_argument("--san-reps", type=int, default=1,
                       help="sanitizer-on repetitions per reference")
        p.add_argument("--stages", help="comma-separated subset of: " + ", ".join(pipeline.STAGES))
        p.add_argument("--ssh", metavar="root@HOST:PORT",
                       help="GPU container to set up and run workers on. Without it, a worker "
                            "must already be consuming pool ce-gpu.")
        p.add_argument("--key", help="SSH private key for --ssh")
        p.add_argument("--san-concurrency", type=int, default=8,
                       help="slots of the second worker that runs sanitized gradings")
        p.add_argument("--verify-reps", type=int, default=5)

    async def prepare(self, run):
        from . import fleet
        if "BW_ARTIFACTS" not in os.environ:
            storage.configure(SHARED_STORE)
        run.pin(compute_eval=pr.UPSTREAM_SHA, tag=pr.UPSTREAM_TAG, dataset=pr.DATASET_REPO,
                dataset_rev=pr.DATASET_REV, release=pr.RELEASE, problems_sha256=pr.PROBLEMS_SHA256,
                base_image=pr.BASE_IMAGE, base_image_digest=pr.BASE_IMAGE_DIGEST,
                runtime=pr.RUNTIME_TAG)
        a = run.args
        if not a.get("ssh"):
            await session.ensure_services()
            return
        h = run.scratch["host"] = fleet.Host(a["ssh"], a.get("key"))
        setup.start_services(("postgres", "minio"))
        await session.ensure_services()
        fleet.sync_and_setup(h)
        prov = fleet.fetch_provenance(h, Path(run.dir) / "provenance.json")
        fleet.log("GPU:", prov.get("nvidia_smi"), "|", prov.get("nvcc", "").splitlines()[-1:])
        run.scratch["tunnel"] = tun = h.tunnel()
        time.sleep(3)
        if tun.poll() is not None:
            raise SystemExit("reverse tunnel failed to start")
        run.scratch["t0"] = time.time()
        h.start_workers(a.get("concurrency") or self.worker_concurrency)
        h.start_workers(a.get("san_concurrency") or 8, pool="ce-gpu-san", name="san")

    async def audit(self, run):
        from . import pipeline, report, upstream_repro, verify
        scope(run, run.args)
        a = pipeline.Audit(run.pool, options(run))
        only = [s for s in (run.args.get("stages") or "").split(",") if s and s != "report"] or None
        if run.args.get("stages") == "report":
            return                      # no grading: the report is rendered from the ledger
        await pipeline.run_stages(a, only)
        h = run.scratch.get("host")
        if h is None or (only is not None and "isolation" not in only):
            return
        # what the main stages measured is rendered before the tail starts, so a
        # failure in isolation, verify or the upstream CLI leaves a report behind
        await a.load_all()
        report.write(a, run)
        # isolation: one grading at a time, on a pool no other worker serves.
        # SSH calls go to a thread so the lease reaper keeps running.
        ssh = asyncio.to_thread
        a.log("isolation: restarting the GPU worker at concurrency 1 on pool ce-gpu-iso")
        await ssh(h.stop_workers, "san")
        await ssh(h.stop_workers)
        await ssh(h.start_workers, 1, "ce-gpu-iso")
        await a.isolation()
        await ssh(h.stop_workers)
        await ssh(h.start_workers, run.args.get("concurrency") or self.worker_concurrency)
        # drafted fixes, graded; then every finding through upstream's own CLI
        await a.load_all()
        res = await verify.verify(a, Path(run.dir) / "drafts", reps=run.args.get("verify_reps") or 5)
        for task, r in res.items():
            a.log(task, "verified" if r["verified"] else "not verified",
                  "; ".join(f"{c['check']}: {c['passed']}/{c['graded']}" for c in r["checks"]))
        out = Path(run.dir) / "upstream_cli_repro"
        upstream_repro.write_inputs(a.representatives(), out)
        r = await asyncio.to_thread(upstream_repro.run_on_host, h, out)
        a.log(f"upstream CLI: {r['passed']}/{r['graded']} broken solutions passed")

    async def finish(self, run):
        from . import fleet
        h = run.scratch.get("host")
        if h is None:
            return
        for name in ("san", None):
            try:
                h.stop_workers(name)
            except Exception:
                pass
        fleet.stop_tunnel(run.scratch.get("tunnel"))
        if run.scratch.get("t0"):
            hours = (time.time() - run.scratch["t0"]) / 3600
            (Path(run.dir) / "wallclock.json").write_text(json.dumps(
                {"audit_wall_hours": round(hours, 3), "ended": time.strftime("%Y-%m-%dT%H:%M:%S%z")}))
            fleet.log(f"audit wall time {hours:.2f} h (GPU billing is per pod-hour: "
                      f"see the provider's bill)")

    def report(self, run):
        """Render every table and the findings from the ledger. No grading."""
        from . import pipeline, report

        async def go():
            if "BW_ARTIFACTS" not in os.environ:
                storage.configure(SHARED_STORE)
            async with session.start(pool_size=6) as pool:
                a = pipeline.Audit(pool, options(run))
                await a.load_all()
                return report.write(a, run)
        return str(asyncio.run(go()))

    def replay(self, receipt, path, **kw):
        raise SystemExit("computeeval: a finding is re-checked on a GPU host, with "
                         "`breakwater computeeval upstream-repro --ssh root@HOST:PORT`")

    def commands(self):
        from . import commands
        return commands.COMMANDS


BENCHMARK = ComputeEval()
