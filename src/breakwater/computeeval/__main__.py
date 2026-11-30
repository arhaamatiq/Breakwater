"""ComputeEval grader audit — one command, end to end.

  python -m breakwater.computeeval run --ssh root@HOST:PORT [--run-id ID] [--concurrency 6]
      sync code to the GPU host, replay the eval image (pod_setup.sh), open the
      queue/artifact tunnel, start the GPU worker, run every stage, write the
      report, stop the worker. Re-running resumes: graded trials are reused.

  python -m breakwater.computeeval survey            offline: mutants/sites per problem, no GPU
  python -m breakwater.computeeval barriers          missing-barrier LLVM pass vs compute-sanitizer
      (Modal: clang/opt on CPU, a small racecheck/synccheck sample on one L4)
  python -m breakwater.computeeval audit --stages ... (worker already running)
  python -m breakwater.computeeval report --run-id ID (no grading)
  python -m breakwater.computeeval pod {setup,start,stop,status,tunnel} --ssh ...

The GPU host is provisioned separately (a Runpod RTX 4090 pod from
nvidia/cuda:13.1.0-devel-ubuntu24.04 with SSH on 22/tcp; see
deploy/computeeval/README.md).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CE_SRC = REPO / "external/compute-eval-src/repo"

# the orchestrator and the remote worker must share one artifact store
os.environ.setdefault("BW_ARTIFACTS", "s3://breakwater-artifacts")
os.environ.setdefault("BW_POOL", "ce-gpu")


def _p(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


class Host:
    def __init__(self, spec: str, key: str | None = None):
        user_host, _, port = spec.rpartition(":") if spec.count(":") else (spec, "", "22")
        self.target, self.port = user_host, port or "22"
        self.opts = ["-p", self.port, "-o", "StrictHostKeyChecking=accept-new",
                     "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8",
                     "-o", "ExitOnForwardFailure=yes"]
        if key:
            self.opts += ["-i", key]

    def ssh(self, cmd: str, check=True, capture=False, timeout=None):
        r = subprocess.run(["ssh", *self.opts, self.target, cmd], text=True, timeout=timeout,
                           capture_output=capture)
        if check and r.returncode:
            raise SystemExit(f"remote command failed ({r.returncode}): {cmd}\n{r.stderr if capture else ''}")
        return r

    def rsync(self, src: str, dst: str, excludes=()):
        e = " ".join(["ssh", *self.opts])
        cmd = ["rsync", "-az", "--delete", "-e", e, *sum((["--exclude", x] for x in excludes), []),
               src, f"{self.target}:{dst}"]
        subprocess.run(cmd, check=True)

    def tunnel(self) -> subprocess.Popen:
        """Reverse tunnel (queue :55432, artifacts :59000), reconnecting forever:
        a dropped transatlantic TCP connection must not stall the GPU workers."""
        host = self.target.split("@", 1)[-1]
        return subprocess.Popen(["bash", str(REPO / "deploy/computeeval/tunnel_supervisor.sh"),
                                 host, self.port], stdin=subprocess.DEVNULL, start_new_session=True)


def pinned_checkout():
    from . import problems as pr
    head = subprocess.run(["git", "-C", str(CE_SRC), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()
    if head != pr.UPSTREAM_SHA:
        raise SystemExit(f"{CE_SRC} is at {head[:10]}, not the pinned {pr.UPSTREAM_SHA[:10]}")
    dirty = subprocess.run(["git", "-C", str(CE_SRC), "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True,
                           text=True).stdout.strip()
    if dirty:
        raise SystemExit(f"{CE_SRC} has local changes; refusing to grade with a modified harness")
    (CE_SRC / ".bw-pinned-sha").write_text(head + "\n")


def pod_sync_and_setup(h: Host):
    pinned_checkout()
    h.ssh("mkdir -p /opt/bw /opt/compute-eval-src")
    h.rsync(f"{CE_SRC}/", "/opt/compute-eval-src/", excludes=[".git"])
    h.rsync(f"{REPO}/", "/opt/bw/", excludes=[".git", ".venv", "external", "reports", "demo-out",
                                             "logs", "dist", "receipts", "fixtures", "docs",
                                             "__pycache__", ".*/", "tests"])
    _p("setup: replaying Dockerfile.eval on the GPU host (first run ~5-10 min)")
    h.ssh("bash /opt/bw/deploy/computeeval/pod_setup.sh 2>&1 | tail -20")


def fetch_provenance(h: Host, out: Path):
    r = h.ssh("cat /opt/bw-ce-provenance.json", capture=True)
    out.write_text(r.stdout)
    return json.loads(r.stdout)


async def _ensure_services():
    from .. import db, storage
    for _ in range(60):
        try:
            pool = await db.make_pool(max_size=2)
            break
        except Exception:
            await asyncio.sleep(1)
    else:
        raise SystemExit("Postgres on 127.0.0.1:55432 not reachable: `docker compose up -d`")
    async with pool.acquire() as c:
        # DDL on a live queue can deadlock with workers' claims: only on a fresh database
        if await c.fetchval("SELECT to_regclass('public.trials')") is None:
            await db.apply_schema(c)
    await pool.close()
    storage.ensure_bucket()


async def _reaper_loop(stop: asyncio.Event):
    from .. import db
    pool = await db.make_pool(max_size=2)
    try:
        while not stop.is_set():
            with contextlib.suppress(Exception):
                await db.reap_expired_leases(pool)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), 5)
    finally:
        await pool.close()


def _opts(args):
    from . import audit
    stages = tuple(args.stages.split(",")) if getattr(args, "stages", None) else audit.STAGES
    out = REPO / "reports/computeeval" / args.run_id
    return audit.Opts(run_id=args.run_id, out_dir=out,
                      tasks=args.tasks.split(",") if args.tasks else None,
                      groups=args.groups.split(",") if args.groups else None,
                      limit=args.limit, reps=args.reps, stages=stages,
                      san_sample=args.san_sample, san_reps=args.san_reps, log=_p)


async def _isolation(args):
    from . import audit
    from .. import db
    opts = _opts(args)
    pool = await db.make_pool(max_size=4)
    try:
        a = audit.Audit(pool, opts)
        await a.load_all()
        await a.isolation()
    finally:
        await pool.close()


async def _audit(args):
    from . import audit
    await _ensure_services()
    stop = asyncio.Event()
    reaper = asyncio.create_task(_reaper_loop(stop))
    try:
        out = await audit.run_audit(_opts(args))
    finally:
        stop.set()
        await reaper
    _p(f"report: {out}/summary.md")
    return out


def _term_as_interrupt():
    """SIGTERM (and SIGINT, even when inherited as ignored by a background
    launch) unwinds through the cleanup below instead of killing outright."""
    import signal

    def raise_interrupt(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")
    signal.signal(signal.SIGTERM, raise_interrupt)
    signal.signal(signal.SIGINT, raise_interrupt)


def cmd_run(args):
    _term_as_interrupt()
    h = Host(args.ssh, args.key)
    # queue + artifact store (existing containers, else the repo's compose file)
    if subprocess.run(["docker", "start", "breakwater-postgres", "breakwater-minio"],
                      capture_output=True).returncode:
        subprocess.run(["docker", "compose", "-f", str(REPO / "docker-compose.yml"), "up", "-d"],
                       check=True, capture_output=True)
    asyncio.run(_ensure_services())
    pod_sync_and_setup(h)
    out_dir = REPO / "reports/computeeval" / args.run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    prov = fetch_provenance(h, out_dir / "provenance.json")
    _p("GPU:", prov.get("nvidia_smi"), "|", prov.get("nvcc", "").splitlines()[-1:])
    tun = h.tunnel()
    time.sleep(3)
    if tun.poll() is not None:
        raise SystemExit("reverse tunnel failed to start")
    t0 = time.time()
    try:
        h.ssh(f"bash /opt/bw/deploy/computeeval/pod_worker.sh start {args.concurrency}")
        h.ssh(f"BW_POOL=ce-gpu-san BW_WORKER_NAME=san bash /opt/bw/deploy/computeeval/pod_worker.sh "
              f"start {args.san_concurrency}")
        asyncio.run(_audit(args))
        stages = args.stages.split(",") if args.stages else None
        if stages is None or "isolation" in stages:
            # a separate pool: no other worker (another GPU host) can take these
            _p("isolation: restarting the GPU worker at concurrency 1 on pool ce-gpu-iso")
            h.ssh("BW_WORKER_NAME=san bash /opt/bw/deploy/computeeval/pod_worker.sh stop", check=False, timeout=60)
            h.ssh("bash /opt/bw/deploy/computeeval/pod_worker.sh stop", check=False, timeout=60)
            h.ssh("BW_POOL=ce-gpu-iso bash /opt/bw/deploy/computeeval/pod_worker.sh start 1")
            asyncio.run(_isolation(args))
            h.ssh("bash /opt/bw/deploy/computeeval/pod_worker.sh stop", check=False, timeout=60)
            h.ssh(f"bash /opt/bw/deploy/computeeval/pod_worker.sh start {args.concurrency}")
            args.verify_reps = 5
            asyncio.run(_verify(args))           # drafted fixes, graded
            asyncio.run(_upstream_repro(args, h))  # findings, through upstream's own CLI
            args.stages = "report"
            asyncio.run(_audit(args))
    finally:
        with contextlib.suppress(Exception):
            h.ssh("BW_WORKER_NAME=san bash /opt/bw/deploy/computeeval/pod_worker.sh stop", check=False, timeout=60)
        with contextlib.suppress(Exception):
            h.ssh("bash /opt/bw/deploy/computeeval/pod_worker.sh stop", check=False, timeout=60)
        with contextlib.suppress(Exception):
            os.killpg(tun.pid, 15)
        hours = (time.time() - t0) / 3600
        (out_dir / "wallclock.json").write_text(json.dumps(
            {"audit_wall_hours": round(hours, 3), "ended": time.strftime("%Y-%m-%dT%H:%M:%S%z")}))
        _p(f"audit wall time {hours:.2f} h (GPU billing is per pod-hour: see the provider's bill)")


def cmd_pod(args):
    h = Host(args.ssh, args.key)
    if args.action == "setup":
        pod_sync_and_setup(h)
    elif args.action == "tunnel":
        t = h.tunnel()
        _p("tunnel up (Ctrl-C to close)")
        with contextlib.suppress(KeyboardInterrupt):
            t.wait()
    else:
        extra = f" {args.concurrency}" if args.action == "start" else ""
        h.ssh(f"bash /opt/bw/deploy/computeeval/pod_worker.sh {args.action}{extra}")


def cmd_survey(args):
    from . import mutate, oracle
    from . import problems as pr
    P = pr.load_problems()
    run = [p for p in P if pr.why_not_runnable(p) is None]
    ops, probs, fixed = Counter(), Counter(), 0
    for p in run:
        ms = mutate.mutate_solution(pr.solution_files(p))
        for mu, _ in ms:
            ops[mu.op] += 1
        probs["with_mutants" if ms else "no_sites"] += 1
        fixed += oracle.classify_test(p["test_files"])["inputs_fixed"]
    print(json.dumps({"problems_total": len(P), "runnable": len(run),
                      "not_runnable": dict(Counter(pr.why_not_runnable(p) for p in P if pr.why_not_runnable(p))),
                      "mutants": sum(ops.values()), "by_op": dict(ops), **probs,
                      "tests_with_fixed_inputs": fixed}, indent=1))


async def _verify(args):
    from . import audit, verify
    from .. import db
    await _ensure_services()
    pool = await db.make_pool(max_size=4)
    try:
        a = audit.Audit(pool, _opts(args))
        await a.load_all()
        res = await verify.verify(a, REPO / "reports/computeeval" / args.run_id / "drafts", reps=args.verify_reps)
        for task, r in res.items():
            _p(task, "VERIFIED" if r["verified"] else "NOT verified",
               "; ".join(f"{c['check']}: {c['passed']}/{c['graded']}" for c in r["checks"]))
    finally:
        await pool.close()


async def _upstream_repro(args, h):
    from . import audit, upstream_repro
    from .. import db
    pool = await db.make_pool(max_size=4)
    try:
        a = audit.Audit(pool, _opts(args))
        await a.load_all()
        reps = a.representatives()
        out = REPO / "reports/computeeval" / args.run_id / "upstream_cli_repro"
        upstream_repro.write_inputs(reps, out)
    finally:
        await pool.close()
    res = upstream_repro.run_on_host(h, out)
    _p(f"upstream CLI: {res['passed']}/{res['graded']} broken solutions passed")
    return res


def cmd_upstream_repro(args):
    asyncio.run(_upstream_repro(args, Host(args.ssh, args.key)))


def cmd_verify(args):
    asyncio.run(_verify(args))


def cmd_audit(args):
    asyncio.run(_audit(args))


def cmd_report(args):
    args.stages = "report"
    asyncio.run(_audit(args))


def cmd_barriers(args):
    from . import barriers
    if args.rescore:
        barriers.rescore(args.run_id)
    else:
        barriers.run(args.run_id, args.gpu_budget_s, args.no_gpu, args.chunk, args.l4_containers)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m breakwater.computeeval")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--run-id", default="ce-2026-2")
        p.add_argument("--tasks", help="comma-separated task ids (default: all runnable)")
        p.add_argument("--groups", help="comma-separated groups")
        p.add_argument("--limit", type=int)
        p.add_argument("--reps", type=int, default=20)
        p.add_argument("--san-sample", type=int, default=25)
        p.add_argument("--san-reps", type=int, default=1, help="sanitizer-on repetitions per reference")

    r = sub.add_parser("run", help="end to end on a GPU host")
    common(r)
    r.add_argument("--ssh", required=True, help="root@HOST:PORT of the GPU container")
    r.add_argument("--key")
    r.add_argument("--concurrency", type=int, default=6)
    r.add_argument("--san-concurrency", type=int, default=8,
                   help="slots of the second worker that runs sanitized gradings (GPU-bound)")
    r.add_argument("--stages")
    a = sub.add_parser("audit", help="run stages (a GPU worker must be consuming pool ce-gpu)")
    common(a)
    a.add_argument("--stages")
    rp = sub.add_parser("report", help="re-render the report from the ledger")
    common(rp)
    pd = sub.add_parser("pod", help="manage the GPU host")
    pd.add_argument("action", choices=["setup", "start", "stop", "status", "tunnel"])
    pd.add_argument("--ssh", required=True)
    pd.add_argument("--key")
    pd.add_argument("--concurrency", type=int, default=6)
    ur = sub.add_parser("upstream-repro", help="grade every finding's broken solution with upstream's CLI")
    common(ur)
    ur.add_argument("--ssh", required=True)
    ur.add_argument("--key")
    vf = sub.add_parser("verify", help="grade drafted fixes (a GPU worker must be consuming pool ce-gpu)")
    common(vf)
    vf.add_argument("--verify-reps", type=int, default=5)
    sub.add_parser("survey", help="offline mutant/site survey (no GPU)")
    br = sub.add_parser("barriers", help="missing-barrier LLVM pass vs compute-sanitizer (Modal; see "
                                         "deploy/computeeval/README.md)")
    br.add_argument("--run-id", default="ce-2026-2")
    br.add_argument("--gpu-budget-s", type=float, default=900.0,
                    help="seconds per L4 container for the same-machine sanitizer sample "
                         "(a container stops starting programs after it)")
    br.add_argument("--l4-containers", type=int, default=4, help="L4 containers the sample is spread over")
    br.add_argument("--no-gpu", action="store_true", help="pass only; sanitizer numbers from the audit run")
    br.add_argument("--chunk", type=int, default=12, help="programs per CPU container")
    br.add_argument("--rescore", action="store_true", help="re-render from the stored raw rows (no Modal)")
    args = ap.parse_args(argv)
    {"run": cmd_run, "audit": cmd_audit, "report": cmd_report, "pod": cmd_pod,
     "survey": cmd_survey, "verify": cmd_verify, "upstream-repro": cmd_upstream_repro,
     "barriers": cmd_barriers}[args.cmd](args)


if __name__ == "__main__":
    main()
