"""`breakwater computeeval ...`: the steps outside the audit itself.

  survey           count mutants and mutation sites per problem; no GPU
  pod ACTION       set up the GPU host, start/stop its workers, open the tunnel
  drafts           write per-finding draft files from the ledger
  verify           grade drafted fixes (a worker must be consuming pool ce-gpu)
  upstream-repro   grade every finding's broken solution with upstream's own CLI
  barriers         missing-barrier LLVM pass against compute-sanitizer (Modal)

The audit and its report are the shared commands:

  breakwater audit  --benchmark computeeval [--ssh root@HOST:PORT] [--stages ...]
  breakwater report --benchmark computeeval --run RUN_ID
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections import Counter
from pathlib import Path

from ...audit import runs, session
from ...core import storage
from . import problems as pr

DEFAULT_RUN = f"ce-{pr.RELEASE}"


def _run(args) -> runs.Run:
    """The run these commands read and write: --out, else the run id under
    $BW_RUNS, else its published copy under studies/."""
    if getattr(args, "out", None):
        d = Path(args.out)
        d.mkdir(parents=True, exist_ok=True)
    else:
        found = [r / "computeeval" / args.run_id for r in runs.search_roots()]
        d = next((x for x in found if x.is_dir()), None)
        if d is None:
            raise SystemExit(f"no computeeval run {args.run_id!r} in {found[0].parent} or "
                             f"{found[1].parent}; name its directory with --out")
    if (d / runs.RUN_FILE).exists():
        return runs.Run.load(d)
    return runs.Run("computeeval", args.run_id, d)     # a directory from before run.json existed


def _common(p):
    p.add_argument("--run-id", default=DEFAULT_RUN)
    p.add_argument("--out", help="run directory (default: the run id under $BW_RUNS, then studies/)")


def _scoped(p):
    _common(p)
    p.add_argument("--tasks", help="comma-separated task ids (default: every problem in the ledger)")
    p.add_argument("--groups", help="comma-separated groups")
    p.add_argument("--limit", type=int)


@contextlib.asynccontextmanager
async def _audit(args):
    from . import SHARED_STORE, options, pipeline, scope
    if "BW_ARTIFACTS" not in os.environ:
        storage.configure(SHARED_STORE)
    await session.ensure_services()
    run = _run(args)
    scope(run, vars(args))
    async with session.start(pool_size=4) as pool:
        a = pipeline.Audit(pool, options(run))
        await a.load_all()
        yield a, run


def survey(args):
    from . import mutate, oracle
    problems = pr.load_problems()
    runnable = [p for p in problems if pr.why_not_runnable(p) is None]
    ops, probs, fixed = Counter(), Counter(), 0
    for p in runnable:
        ms = mutate.mutate_solution(pr.solution_files(p))
        for mu, _ in ms:
            ops[mu.op] += 1
        probs["with_mutants" if ms else "no_sites"] += 1
        fixed += oracle.classify_test(p["test_files"])["inputs_fixed"]
    not_runnable = Counter(why for p in problems if (why := pr.why_not_runnable(p)))
    print(json.dumps({"problems_total": len(problems), "runnable": len(runnable),
                      "not_runnable": dict(not_runnable), "mutants": sum(ops.values()),
                      "by_op": dict(ops), **probs, "tests_with_fixed_inputs": fixed}, indent=1))


def pod(args):
    from . import fleet
    h = fleet.Host(args.ssh, args.key)
    if args.action == "setup":
        fleet.sync_and_setup(h)
    elif args.action == "tunnel":
        t = h.tunnel()
        fleet.log("tunnel up (Ctrl-C to close)")
        with contextlib.suppress(KeyboardInterrupt):
            t.wait()
    else:
        h.worker_action(args.action, args.concurrency)


def _pod_args(p):
    p.add_argument("action", choices=["setup", "start", "stop", "status", "tunnel"])
    p.add_argument("--ssh", required=True, help="root@HOST:PORT of the GPU container")
    p.add_argument("--key")
    p.add_argument("--concurrency", type=int, default=6)


def drafts(args):
    async def go():
        from . import drafts as d
        from . import report
        async with _audit(args) as (a, run):
            n = d.write_all(a, report.analyze(a), Path(run.dir) / "drafts" / "mutants")
            a.log(f"drafts: {n['findings']} findings, {n['with_test_patch']} with a test patch")
    asyncio.run(go())


def verify(args):
    async def go():
        from . import verify as v
        async with _audit(args) as (a, run):
            res = await v.verify(a, Path(run.dir) / "drafts", reps=args.verify_reps)
            for task, r in res.items():
                a.log(task, "verified" if r["verified"] else "not verified",
                      "; ".join(f"{c['check']}: {c['passed']}/{c['graded']}" for c in r["checks"]))
    asyncio.run(go())


def _verify_args(p):
    _scoped(p)
    p.add_argument("--verify-reps", type=int, default=5)


def upstream_repro(args):
    async def go():
        from . import fleet
        from . import upstream_repro as u
        h = fleet.Host(args.ssh, args.key)
        async with _audit(args) as (a, run):
            out = Path(run.dir) / "upstream_cli_repro"
            u.write_inputs(a.representatives(), out)
        res = u.run_on_host(h, out)
        fleet.log(f"upstream CLI: {res['passed']}/{res['graded']} broken solutions passed")
    asyncio.run(go())


def _repro_args(p):
    _scoped(p)
    p.add_argument("--ssh", required=True, help="root@HOST:PORT of the GPU container")
    p.add_argument("--key")


def barriers(args):
    from . import barriers as b
    run = _run(args)
    if args.rescore:
        b.rescore(Path(run.dir))
    else:
        b.run(Path(run.dir), args.gpu_budget_s, args.no_gpu, args.chunk, args.l4_containers)


def _barrier_args(p):
    _common(p)
    p.add_argument("--gpu-budget-s", type=float, default=900.0,
                   help="seconds per L4 container for the same-machine sanitizer sample "
                        "(a container stops starting programs after it)")
    p.add_argument("--l4-containers", type=int, default=4,
                   help="L4 containers the sample is spread over")
    p.add_argument("--no-gpu", action="store_true",
                   help="pass only; sanitizer numbers from the audit run")
    p.add_argument("--chunk", type=int, default=12, help="programs per CPU container")
    p.add_argument("--rescore", action="store_true",
                   help="re-render from the stored raw rows (no Modal)")


COMMANDS = {
    "survey": ("count mutants and mutation sites per problem (no GPU)", lambda p: None, survey),
    "pod": ("manage the GPU host", _pod_args, pod),
    "drafts": ("write per-finding draft files from the ledger", _scoped, drafts),
    "verify": ("grade drafted fixes (needs a worker on pool ce-gpu)", _verify_args, verify),
    "upstream-repro": ("grade every finding's broken solution with upstream's CLI",
                       _repro_args, upstream_repro),
    "barriers": ("missing-barrier LLVM pass against compute-sanitizer (Modal)",
                 _barrier_args, barriers),
}
