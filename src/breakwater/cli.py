"""breakwater: verifier testing for agent benchmarks.

  breakwater benchmarks              list the benchmarks that can be audited here
  breakwater up                      start Postgres (and the schema) for the queue
  breakwater doctor                  check Docker, Postgres, REAPI engine, disk
  breakwater worker                  run a worker against the queue
  breakwater exec ...                run the Rust/Tokio REAPI v2 execution engine

  breakwater tasks  SOURCE           what this runtime can run, and why not
  breakwater check  TASK_DIR         reference must pass, no-op must fail
  breakwater audit  -b NAME ...      audit one version of a benchmark's verifiers
  breakwater diff   --repo R --base A --head B
                                     did any verdict change between two verifier versions?
  breakwater nightly                 scheduled diff: did upstream change, did a verifier regress?

  breakwater runs                    list recorded runs
  breakwater report [--run latest]   re-render a run's report
  breakwater replay ID|RECEIPT       re-run the evidence behind a finding

  breakwater chaos                   fault-injection demo of the queue
  breakwater NAME ...                a benchmark's own commands (see `breakwater NAME -h`)

-b / --benchmark selects the adapter. `audit` defaults to the built-in suite,
`tasks`, `check` and `diff` to harbor.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import sys

from . import adapters
from .audit import runs, session
from .core import cas


def say(*a):
    print(*a, flush=True)


def _json_safe(ns) -> dict:
    return {k: v for k, v in vars(ns).items()
            if isinstance(v, (str, int, float, bool, list, type(None)))}


def _interrupt_on_term():
    """SIGTERM (and SIGINT, even when a background launch left it ignored)
    unwinds like Ctrl-C, so a stopped audit still stops the workers and
    tunnels it started."""
    def interrupt(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)


# ------------------------------------------------------------------ services

def cmd_up(args):
    from .core import setup
    if args.schema_only:          # Postgres provided elsewhere (CI service, managed database)
        setup.main()
        return
    setup.start_services(["postgres"] + (["minio"] if args.s3 else []))
    setup.main()


def cmd_doctor(args):
    ok = True
    try:
        from .core.runner import docker_client
        info = docker_client().info()
        say(f"docker      ok  server {info.get('ServerVersion')}, {info.get('NCPU')} cpus, "
            f"{info.get('MemTotal', 0) / 2**30:.1f} GiB")
    except Exception as e:
        ok = False
        say(f"docker      FAIL {e}")
    try:
        import asyncpg
        from .core.config import CFG

        async def ping():
            c = await asyncpg.connect(CFG.dsn, timeout=5)
            v = await c.fetchval("select version()")
            await c.close()
            return v
        say(f"postgres    ok  {asyncio.run(ping())[:40]}")
    except Exception as e:
        ok = False
        say(f"postgres    FAIL {type(e).__name__}: {e}  (run `breakwater up`)")
    free = shutil.disk_usage(os.path.expanduser("~")).free / 2**30
    say(f"disk        {'ok ' if free > 20 else 'LOW'} {free:.0f} GiB free (benchmark images are large)")
    from .core import reapi
    from .core.config import CFG
    re_bin = reapi.find_binary()
    try:
        caps = reapi.get_client().get_capabilities(timeout=1.5)
        say(f"reapi       ok  {CFG.reapi_endpoint} (api {caps['low_api']}-{caps['high_api']}, "
            f"exec={'on' if caps['exec_enabled'] else 'off'})")
    except Exception:
        if re_bin:
            say(f"reapi       ready  binary {re_bin} (not running on {CFG.reapi_endpoint})")
        else:
            say("reapi       off  (build rust/ for `breakwater exec` and --executor reapi)")
    say(f"state dir   {cas.BW_HOME}")
    say(f"runs        {runs.root().resolve()}")
    sys.exit(0 if ok else 1)


def cmd_benchmarks(args):
    if args.check:
        from .adapters.check import check
        ids = [t for t in (args.tasks or "").split(",") if t] or None
        problems = check(adapters.get(args.check), args.source, ids)
        for p in problems:
            say(f"  {p}")
        say(f"{args.check}: " + (f"{len(problems)} problem(s)" if problems else "conforms"))
        sys.exit(1 if problems else 0)
    rows = []
    for name in adapters.names():
        try:
            b = adapters.get(name)
            rows.append({"name": name, "title": b.title, "diff": b.versions is not None,
                         "commands": sorted(b.commands())})
        except Exception as e:
            rows.append({"name": name, "title": f"failed to load: {e}", "diff": False,
                         "commands": []})
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    for r in rows:
        say(f"{r['name']:13} {r['title']}")
        extra = (["diff"] if r["diff"] else []) + r["commands"]
        if extra:
            say(f"{'':13} also: {', '.join(extra)}")


# ------------------------------------------------------------------ tasks

def _source(spec: str, label: str, fmt):
    from .audit.diff.versions import Source
    if "@" in spec and not os.path.isdir(spec):
        repo, ref = spec.rsplit("@", 1)
        return Source(label, fmt=fmt, repo=repo, ref=ref)
    return Source(label, fmt=fmt, tasks_dir=spec)


def _diff_format(bench):
    if bench.versions is None:
        sys.exit(f"{bench.name} has no versioned task format, so it cannot be diffed "
                 f"(it would need Benchmark.versions; see audit/diff/format.py)")
    return bench.versions


def cmd_tasks(args):
    bench = adapters.get(args.benchmark)
    rows, tally = [], {}
    if bench.versions is not None:
        fmt = bench.versions
        src = _source(args.source, "tasks", fmt)
        for t in src.list_tasks():
            s = src.version(t).spec
            why = fmt.unsupported(s)
            cat = why[0] if why else "supported"
            tally[cat] = tally.get(cat, 0) + 1
            rows.append({"task": t, "status": cat, "detail": why[1] if why else "",
                         "verifier": s.digests["verifier"][:12], "version": s.version,
                         "network": [s.agent_env.network,
                                     s.verifier_env.network if s.verifier_env else None]})
    else:
        tasks = bench.load(args.source)
        skipped = bench.skipped()
        rows = ([{"task": t, "status": "supported", "detail": ""} for t in sorted(tasks)]
                + [{"task": t, "status": "skipped", "detail": why}
                   for t, why in sorted(skipped.items())])
        tally = {"supported": len(tasks), "skipped": len(skipped)}
    if args.json:
        print(json.dumps({"benchmark": bench.name, "tasks": rows, "tally": tally}, indent=2))
        return
    for r in rows:
        say(f"{r['task']:34} {r['status']:16} {r['detail'][:70]}")
    say("\n" + "  ".join(f"{k}: {v}" for k, v in sorted(tally.items())))


def cmd_check(args):
    """Reference and no-op of one task through the real verifier, no queue."""
    from .core.runner import run_trial
    bench = adapters.get(args.benchmark)
    d = os.path.abspath(args.task_dir)
    tasks = bench.load(os.path.dirname(d), [os.path.basename(d)])
    if not tasks:
        sys.exit(f"cannot run {d}: {bench.skipped() or 'no task found'}")
    tid, task = next(iter(tasks.items()))
    bad = 0
    for sol, want in (("oracle", "pass"), ("noop", "fail")):
        for k in range(args.repeats):
            r = run_trial({"trial_id": f"check/{sol}/{k}", "experiment_id": "check",
                           "task_id": tid, "attempts": 1,
                           "spec": {"mode": "full", "solution": sol, "task_blob": task}},
                          executor=args.executor)
            dd = r["detail"]
            ok = r["outcome"] == want
            bad += not ok
            extra = "".join(f" {label}={dd[key]}" for key, label in
                            (("primary_reward", "reward"), ("reward_source", "from"),
                             ("verifier_wall_s", "verify_s")) if dd.get(key) is not None)
            say(f"{sol:6} #{k}: {r['outcome']:5}{extra}{'' if ok else '  <-- expected ' + want}")
    sys.exit(1 if bad else 0)


# ------------------------------------------------------------------ audit

def cmd_audit(args):
    _interrupt_on_term()
    bench = adapters.get(args.benchmark)
    run = runs.Run.create(bench.name, args.run_id or bench.default_run_id, args.out,
                          method="audit", args=_json_safe(args), log=say)
    workers = bench.default_workers if args.workers is None else args.workers
    concurrency = args.concurrency or bench.worker_concurrency

    async def go():
        try:
            await bench.prepare(run)
            async with session.start(workers=workers, concurrency=concurrency,
                                     prefix=f"audit-{bench.name}",
                                     executor=args.executor) as pool:
                run.pool = pool
                await bench.audit(run)
        finally:
            run.pool = None
            await bench.finish(run)

    asyncio.run(go())
    run.save(finished=True)
    path = bench.report(run)
    say(f"\nreport   -> {path}\nfindings -> {run.dir / runs.FINDINGS_FILE} ({len(run.findings)})")
    worst = [f for f in run.findings if f["severity"] in ("CRITICAL", "HIGH")]
    sys.exit(2 if (worst and args.fail_on_high) else 0)


# ------------------------------------------------------------------ diff

def _fixtures(specs: list[str]) -> list:
    """TASK:NAME:EXPECT:PATCH_FILE -> (task, name, expect or None, patch text)."""
    out = []
    for s in specs:
        task, name, expect, path = s.split(":", 3)
        with open(path) as f:
            out.append((task, name, None if expect in ("", "unknown") else expect, f.read()))
    return out


def cmd_diff(args):
    _interrupt_on_term()
    from .audit.diff import engine, report
    from .audit.diff.versions import changed_verifiers

    bench = adapters.get(args.benchmark)
    fmt = _diff_format(bench)
    if args.repo:
        base = _source(f"{args.repo}@{args.base}", "base", fmt)
        head = _source(f"{args.repo}@{args.head}", "head", fmt)
    else:
        base, head = _source(args.base, "base", fmt), _source(args.head, "head", fmt)
    tasks = [t for t in (args.tasks or "").split(",") if t]
    if not tasks:
        tasks = changed_verifiers(base, head)
        say(f"[diff] {len(tasks)} task(s) with a changed verifier")
    if args.exclude:
        tasks = [t for t in tasks if t not in set(args.exclude.split(","))]
    if not args.keep_unsupported:
        keep = []
        for t in tasks:
            bv, hv = base.version(t), head.version(t)
            why = (bv and fmt.unsupported(bv.spec)) or (hv and fmt.unsupported(hv.spec))
            if why:
                say(f"[diff] skip {t}: {why[0]}: {why[1]}")
            else:
                keep.append(t)
        tasks = keep
    cfg = engine.DiffConfig(
        repeats=args.repeats, max_repeats=args.max_repeats,
        corpus=tuple(args.corpus.split(",")), metrics=dict(m.split("=", 1) for m in args.metric),
        network=args.network, solve_from=args.solve_from,
        max_ast_files=args.max_ast_files, max_ast_per_file=args.max_ast_per_file,
        max_files=args.max_files, solve_timeout_cap=args.solve_timeout_cap,
        prune_images=args.prune_images, fixtures=_fixtures(args.fixture), epoch=args.epoch,
        id_scheme=args.id_scheme, platform=args.platform,
        solution_fixtures=_fixtures(args.solution_fixture),
        imports=[tuple(x.split(":", 1)) for x in args.import_trials],
        bundles=[(t, n, None if e in ("", "unknown") else e, p) for t, n, e, p in
                 (x.split(":", 3) for x in args.bundle)])
    run = runs.Run.create(bench.name, args.run_id, args.out, method="diff",
                          args=_json_safe(args), log=say)

    async def go():
        # --workers 0: submit to the queue and let a fleet that is already
        # running (another diff's workers, `breakwater worker` on any host) do the work
        async with session.start(workers=args.workers, concurrency=args.concurrency,
                                 prefix="diff") as pool:
            return await engine.run_diff(pool, base, head, tasks, cfg, parallel=args.parallel,
                                         log=say)

    result = asyncio.run(go())
    run.pin(base=base.commit or base.tasks_dir, head=head.commit or head.tasks_dir)
    meta = report.export(result, str(run.dir), run=run)
    run.save(finished=True)
    say(f"\nreport  -> {run.dir}/{runs.REPORT_FILE}\nresults -> {run.dir}/{report.RESULT_FILE}\n"
        f"receipts: {len(meta['receipts'])} in {run.dir}/{runs.RECEIPTS_DIR}/")
    worst = [b for t in result["tasks"] for b in t.get("bundles", [])
             if b["severity"] in ("CRITICAL", "HIGH")]
    sys.exit(2 if (worst and args.fail_on_high) else 0)


# ------------------------------------------------------------------ runs, report, replay

def cmd_runs(args):
    known = runs.list_runs(args.benchmark)
    if args.json:
        print(json.dumps(known, indent=2, default=str))
        return
    if not known:
        say(f"no runs under {runs.root()}")
    for m in known:
        say(f"{m['benchmark']:12} {m['run_id']:22} {m.get('method', 'audit'):6} "
            f"{m.get('findings', 0):4} finding(s)  {m.get('finished') or 'unfinished':26} {m['dir']}")


def cmd_report(args):
    from .audit.diff import report as diff_report
    ref = args.run_dir or args.run
    if os.path.isdir(ref) and not os.path.exists(os.path.join(ref, runs.RUN_FILE)):
        if diff_report.has_result(ref):      # a diff directory from before run.json existed
            n = diff_report.rerender(ref)
            say(f"re-rendered {ref}/{runs.REPORT_FILE} ({n} receipts)")
            return
        sys.exit(f"{ref} is not a run directory")
    run = runs.Run.load(runs.resolve(ref, args.benchmark))
    run.log = say
    if run.method == "diff":
        n = diff_report.rerender(str(run.dir), run=run)
        run.save()
        say(f"re-rendered {run.dir}/{runs.REPORT_FILE} ({n} receipts)")
        return
    say(f"report -> {adapters.get(run.benchmark).report(run)}")


def cmd_replay(args):
    path = runs.find_receipt(args.receipt)
    with open(path) as f:
        rec = json.load(f)
    name = rec.get("benchmark") or ("harbor" if rec.get("kind") == "trustdiff" else None)
    if name is None:
        from .audit.receipts import replay
        ok = replay(str(path), say)
    else:
        ok = adapters.get(name).replay(rec, str(path), n=args.n, repo=args.repo, log=say)
    sys.exit(0 if ok else 1)


# ------------------------------------------------------------------ parser

def _peek(argv: list[str], default: str) -> str:
    """The value of -b/--benchmark, read before the real parse so the chosen
    benchmark can add its own flags."""
    for i, a in enumerate(argv):
        if a in ("-b", "--benchmark") and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--benchmark="):
            return a.split("=", 1)[1]
    return default


def _bench_arg(p, default: str):
    p.add_argument("-b", "--benchmark", default=default,
                   help=f"benchmark adapter (default: {default})")


def build_parser(argv: list[str]) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="breakwater", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("benchmarks", help="list benchmark adapters")
    b.add_argument("--json", action="store_true")
    b.add_argument("--check", metavar="NAME", help="check an adapter against the contract")
    b.add_argument("--source", help="with --check: tasks to load")
    b.add_argument("--tasks", help="with --check: comma-separated task ids")
    b.set_defaults(func=cmd_benchmarks)

    u = sub.add_parser("up", help="start Postgres and apply the schema")
    u.add_argument("--s3", action="store_true", help="also start MinIO")
    u.add_argument("--schema-only", action="store_true",
                   help="only apply the schema to BW_DSN (no containers)")
    u.set_defaults(func=cmd_up)
    sub.add_parser("doctor", help="check the local environment").set_defaults(func=cmd_doctor)
    sub.add_parser("worker", help="run a worker (see `worker -h`)", add_help=False)
    sub.add_parser("exec", help="run the Rust/Tokio REAPI v2 engine (see `exec -h`)", add_help=False)

    t = sub.add_parser("tasks", help="list tasks and whether this runtime can run them")
    t.add_argument("source", help="tasks directory, or REPO@REF")
    _bench_arg(t, "harbor")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_tasks)

    c = sub.add_parser("check", help="reference and no-op of one task through its verifier")
    c.add_argument("task_dir")
    _bench_arg(c, "harbor")
    c.add_argument("--repeats", type=int, default=1)
    c.add_argument("--executor", choices=("docker", "subprocess", "reapi"), default=None,
                   help="execution backend (default: BW_EXECUTOR)")
    c.set_defaults(func=cmd_check)

    a = sub.add_parser("audit", help="audit one version of a benchmark's verifiers")
    _bench_arg(a, "builtin")
    bench = adapters.get(_peek(argv, "builtin")) if argv[:1] == ["audit"] else None
    a.add_argument("--source", help=bench.source_help if bench else "where the tasks are")
    a.add_argument("--tasks", help="comma-separated task ids (default: all)")
    a.add_argument("--limit", type=int, help="audit at most N tasks")
    a.add_argument("--plant", action="append", default=[], metavar="TASK:KIND",
                   help="also audit a copy of TASK with a planted flaw (weak or flaky), to "
                        "check the audit catches it")
    a.add_argument("--run-id", help="name of the run (default: a timestamp)")
    a.add_argument("--out", help="run directory (default: $BW_RUNS/BENCHMARK/RUN_ID)")
    a.add_argument("--workers", type=int, default=None,
                   help="local worker processes to start (0: use a fleet that is already running)")
    a.add_argument("--concurrency", type=int, default=None, help="trials per worker")
    a.add_argument("--executor", choices=("docker", "subprocess", "reapi"), default=None,
                   help="execution backend: docker, subprocess, or reapi (default: BW_EXECUTOR)")
    a.add_argument("--parallel", type=int, default=3, help="tasks audited at once")
    a.add_argument("--fail-on-high", action="store_true", help="exit 2 on CRITICAL/HIGH (CI)")
    if bench:
        bench.configure(a)
    a.set_defaults(func=cmd_audit)

    d = sub.add_parser("diff", help="compare two verifier versions on the same outputs")
    _bench_arg(d, "harbor")
    d.add_argument("--repo", help="git repo containing the tasks (then --base/--head are refs)")
    d.add_argument("--base", required=True)
    d.add_argument("--head", required=True)
    d.add_argument("--tasks",
                   help="comma-separated task names (default: every task whose verifier changed)")
    d.add_argument("--exclude")
    d.add_argument("--repeats", type=int, default=2)
    d.add_argument("--max-repeats", type=int, default=5)
    d.add_argument("--corpus", default="reference,noop,degenerate,path,file,ast")
    d.add_argument("--max-files", type=int, default=6)
    d.add_argument("--max-ast-files", type=int, default=2)
    d.add_argument("--max-ast-per-file", type=int, default=6)
    d.add_argument("--metric", action="append", default=[], metavar="NAME=REGEX",
                   help="numeric margin to extract from test stdout, e.g. "
                        "'speedup=Geomean speedup:\\s+([0-9.]+)x'")
    d.add_argument("--fixture", action="append", default=[], metavar="TASK:NAME:EXPECT:PATCH",
                   help="add a hand-written output: the reference bundle with PATCH (a unified "
                        "diff, paths from /) applied; EXPECT is pass, fail or unknown")
    d.add_argument("--solution-fixture", action="append", default=[],
                   metavar="TASK:NAME:EXPECT:PATCH",
                   help="add a constructed candidate solution: PATCH (unified diff, paths from the "
                        "task dir, e.g. a/solution/solve.py) is applied to solution/, solved once, "
                        "and the output judged by both versions")
    d.add_argument("--bundle", action="append", default=[], metavar="TASK:LABEL:EXPECT:TAR",
                   help="a saved bundle tar (e.g. from a report's bundles/) to judge")
    d.add_argument("--import", dest="import_trials", action="append", default=[],
                   metavar="TASK:DIR", help="recorded trial dir(s) of the official harness to "
                   "judge with both versions; expected = the recorded reward")
    d.add_argument("--network", choices=["on", "off"], default=None,
                   help="override the task's network policy for every container")
    d.add_argument("--solve-from", choices=["base", "head"], default="base")
    d.add_argument("--solve-timeout-cap", type=float, default=None)
    d.add_argument("--platform", help="run every task under this platform, e.g. linux/amd64 "
                                      "(tasks with x86-64-only binaries on an arm64 host)")
    d.add_argument("--id-scheme", choices=["v2", "legacy"], default="v2",
                   help="legacy: rebuild a report from cells of a pre-hb2 run")
    d.add_argument("--epoch", help="namespace for verify cells: measure again instead of reusing "
                                   "stored verdicts (timing studies)")
    d.add_argument("--workers", type=int, default=3,
                   help="worker processes to start (0: use a fleet that is already running)")
    d.add_argument("--concurrency", type=int, default=1)
    d.add_argument("--parallel", type=int, default=3, help="tasks diffed at once")
    d.add_argument("--keep-unsupported", action="store_true")
    d.add_argument("--prune-images", action="store_true",
                   help="remove each task's images when its diff finishes (saves disk)")
    d.add_argument("--fail-on-high", action="store_true", help="exit 2 on CRITICAL/HIGH (CI)")
    d.add_argument("--run-id", help="name of the run (default: a timestamp)")
    d.add_argument("--out", help="run directory (default: $BW_RUNS/BENCHMARK/RUN_ID)")
    d.set_defaults(func=cmd_diff)

    ls = sub.add_parser("runs", help="list recorded runs")
    ls.add_argument("-b", "--benchmark")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_runs)

    rp = sub.add_parser("report", help="re-render a run's report from what is stored")
    rp.add_argument("run_dir", nargs="?", help="a run directory (same as --run DIR)")
    rp.add_argument("--run", default="latest", help="latest (default), a run id, or a directory")
    rp.add_argument("-b", "--benchmark")
    rp.set_defaults(func=cmd_report)

    r = sub.add_parser("replay", help="re-run the evidence behind a finding")
    r.add_argument("receipt", help="finding id (a unique prefix is enough) or receipt file")
    r.add_argument("--repo", help="local clone of the benchmark repo")
    r.add_argument("-n", type=int, default=None)
    r.set_defaults(func=cmd_replay)

    sub.add_parser("chaos", help="fault-injection demo of the queue", add_help=False)
    from .audit import nightly
    n = nightly.add_parser(sub)
    _bench_arg(n, "harbor")
    n.set_defaults(func=lambda a: nightly.cmd_nightly(
        a, fmt=_diff_format(adapters.get(a.benchmark))))

    # a benchmark's own commands: `breakwater NAME COMMAND ...`
    if argv[:1] and argv[0] in adapters.names():
        own_bench = adapters.get(argv[0])
        own = sub.add_parser(own_bench.name, help=own_bench.title).add_subparsers(
            dest="subcmd", required=True)
        for cmd, (help_, add_arguments, handler) in own_bench.commands().items():
            p = own.add_parser(cmd, help=help_)
            add_arguments(p)
            p.set_defaults(func=handler)
    return ap


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["worker"]:        # these parse their own arguments
        from .core import worker
        return worker.cli(argv[1:], prog="breakwater worker")
    if argv[:1] == ["exec"]:
        import subprocess
        from .core import reapi
        binary = reapi.find_binary()
        if binary is None:
            sys.exit("breakwater-exec binary not found; build it with:\n"
                     "  cargo build --release --manifest-path rust/Cargo.toml")
        sys.exit(subprocess.call([binary, *argv[1:]]))
    if argv[:1] == ["chaos"]:
        from . import chaos
        sys.argv = ["breakwater chaos", *argv[1:]]
        return chaos.main()
    args = build_parser(argv).parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
