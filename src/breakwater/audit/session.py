"""What an audit needs running around it: Postgres, the lease reaper, workers.

    async with session.start(workers=4) as pool:
        ...enqueue trials, wait for them...

`start` yields a connection pool with a reaper task running against it, and
(optionally) a pool of local worker processes. With workers=0 the audit uses
whatever fleet is already consuming the queue: another audit's workers,
`breakwater worker` on other hosts, or a Kubernetes deployment.
"""
import asyncio
import contextlib
import os
import socket
import subprocess
import sys
import time

from ..core import cas, db, reapi, storage
from ..core.config import CFG


def _tcp_ready(target: str, timeout: float = 0.5) -> bool:
    host, _, port_s = target.rpartition(":")
    if not host or not port_s:
        return False
    try:
        with socket.create_connection((host.strip("[]"), int(port_s)), timeout=timeout):
            return True
    except OSError:
        return False


def start_worker(worker_id: str, *, concurrency: int = 1, env: dict | None = None,
                 log_dir: str | None = None) -> subprocess.Popen:
    log_dir = log_dir or os.path.join(cas.BW_HOME, "logs")
    os.makedirs(log_dir, exist_ok=True)
    return subprocess.Popen(
        [sys.executable, "-m", "breakwater.core.worker", "--id", worker_id,
         "--concurrency", str(concurrency)],
        stdout=open(os.path.join(log_dir, f"{worker_id}.log"), "w"),
        stderr=subprocess.STDOUT, env=env)


@contextlib.contextmanager
def _reapi_server(workers: int, concurrency: int):
    """If the configured REAPI endpoint is not yet reachable and `breakwater-exec`
    is installed locally, start a managed instance for the audit duration."""
    target = reapi._normalize_target(CFG.reapi_endpoint)
    # Use a plain TCP probe rather than importing grpc in the parent process
    # before spawning worker subprocesses (avoids gRPC fork-poller warnings).
    if _tcp_ready(target, timeout=0.5):
        yield None
        return
    binary = reapi.find_binary()
    if binary is None:
        raise SystemExit(
            f"REAPI server not reachable at {CFG.reapi_endpoint} and `breakwater-exec` "
            f"binary was not found (build with: cargo build --release --manifest-path rust/Cargo.toml)"
        )
    log_dir = os.path.join(cas.BW_HOME, "logs")
    os.makedirs(log_dir, exist_ok=True)
    logf = open(os.path.join(log_dir, "reapi-server.log"), "w")
    re_workers = max(4, workers * concurrency)
    proc = subprocess.Popen(
        [binary, "serve", "--listen", target, "--metrics-listen", "none",
         "--workers", str(re_workers)],
        stdout=logf, stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if proc.poll() is not None:
                raise SystemExit(f"breakwater-exec exited early (rc={proc.returncode}); see {logf.name}")
            if _tcp_ready(target, timeout=0.5):
                break
            time.sleep(0.05)
        else:
            raise SystemExit(f"breakwater-exec did not become ready on {target}; see {logf.name}")
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            with contextlib.suppress(Exception):
                proc.wait(timeout=10)
        logf.close()


@contextlib.contextmanager
def worker_pool(n: int, concurrency: int = 1, prefix: str = "bw", *,
                executor: str | None = None):
    """Spawn n local worker processes, each claiming `concurrency` trials at a
    time, and stop them on exit. They are ordinary queue clients: one that is
    killed has its leased trials reaped and run by another."""
    # Benchmark trials hold a worker for minutes (image builds, verifiers), and
    # a thread streaming a large build log can starve the worker's event loop
    # past a 6 s lease. The ledger keeps that safe, but every missed heartbeat
    # re-runs a trial, so audits use long leases. The chaos demo keeps the 6 s
    # default to show fast recovery.
    env = {"BW_LEASE_SECONDS": "60", "BW_HEARTBEAT_SECONDS": "5", **os.environ,
           "BW_WORKER_CONCURRENCY": str(concurrency)}
    if executor:
        env["BW_EXECUTOR"] = executor
    eff_exec = executor or env.get("BW_EXECUTOR", CFG.executor)
    stamp = time.strftime("%H%M%S")
    with (_reapi_server(n, concurrency) if eff_exec == "reapi" else contextlib.nullcontext()):
        procs = [start_worker(f"{prefix}-{stamp}-w{i}", concurrency=concurrency, env=env)
                 for i in range(1, n + 1)]
        try:
            yield procs
        finally:
            for p in procs:
                if p.poll() is None:
                    p.terminate()
            for p in procs:
                with contextlib.suppress(Exception):
                    p.wait(timeout=20)


async def reap_leases(pool, every: float = 1.0):
    """Requeue trials whose worker stopped heartbeating. Runs until cancelled."""
    while True:
        with contextlib.suppress(Exception):
            await db.reap_expired_leases(pool)
        await asyncio.sleep(every)


async def ensure_services(wait_s: int = 60, bucket: bool = True) -> None:
    """Wait for Postgres, apply the schema to a fresh database, and make sure
    the artifact bucket exists."""
    for _ in range(wait_s):
        try:
            pool = await db.make_pool(max_size=2)
            break
        except Exception:
            await asyncio.sleep(1)
    else:
        raise SystemExit("Postgres is not reachable at BW_DSN (start it with `breakwater up`)")
    async with pool.acquire() as c:
        # DDL on a live queue can deadlock with workers' claims, so the schema
        # is only applied when the tables are missing
        if await c.fetchval("SELECT to_regclass('public.trials')") is None:
            await db.apply_schema(c)
    await pool.close()
    if bucket:
        storage.ensure_bucket()


@contextlib.asynccontextmanager
async def start(*, workers: int = 0, concurrency: int = 1, prefix: str = "audit",
               pool_size: int = 10, reap_every: float = 1.0, executor: str | None = None):
    """Connection pool + lease reaper (+ local workers) for the duration of an audit."""
    with (worker_pool(workers, concurrency, prefix, executor=executor) if workers
          else contextlib.nullcontext()):
        pool = await db.make_pool(max_size=pool_size)
        reaper = asyncio.create_task(reap_leases(pool, reap_every))
        try:
            yield pool
        finally:
            reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reaper
            await pool.close()
