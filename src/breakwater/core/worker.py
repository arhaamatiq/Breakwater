"""Worker process: claims trials from Postgres, executes them (BW_EXECUTOR:
docker containers, or subprocesses inside a k8s pod), submits results through
the exactly-once ledger.

Run: python -m breakwater.core.worker [--id ID] [--concurrency 3]
     ID defaults to $POD_NAME (Kubernetes downward API), else <hostname>-<pid>.
     $NODE_NAME, when set, is recorded in workers.node_name and in the payloads
     of this worker's `claimed` / result events.

Crash-safety model:
  - Every claim carries a lease and a fencing epoch; a heartbeat task extends
    the lease while executing, presenting that epoch.
  - If this process dies (SIGKILL), heartbeats stop, the lease expires, the
    reaper requeues the trial, another worker re-executes it.
  - If this process stalls (SIGSTOP / GC pause / partition) and later resumes,
    it may finish an execution that was already re-run elsewhere. Submission
    goes through INSERT ... ON CONFLICT DO NOTHING: the ledger arbitrates, the
    duplicate is suppressed and counted, never double-counted.
  - If it restarts under the same --id and re-claims a trial its old incarnation
    held, the new claim has a newer epoch, so nothing the old incarnation still
    does (heartbeat, release) can touch the new lease.
  - SIGTERM (pod deletion, scale-down, rollout) is graceful: stop claiming,
    cancel in-flight executions, release their trials at once (fenced
    db.release_trial, last_error 'worker shutdown'; requeued without waiting
    for lease expiry), kill their phase containers/processes, mark the worker
    'stopped', exit. A claim already in flight when the signal lands is let
    finish so its trial is released too, not left to expire.

Observability: Prometheus metrics + /healthz on BW_METRICS_PORT (metrics.py);
OpenTelemetry spans per attempt when BW_TRACING=1 (tracing.py).
"""
import argparse
import asyncio
import os
import signal
import socket
import sys
import time

from . import db, metrics, runner, tracing
from .config import CFG
from .runner import run_trial, TrialExecutionError

SHUTDOWN_REASON = "worker shutdown"
# claim-row fields that are bookkeeping for the worker, not trial input
_ROW_ONLY = ("created_at", "claimed_at", "requeued_at", "trace_context")


def log(worker_id: str, msg: str):
    print(f"[{time.strftime('%H:%M:%S')}] {worker_id}: {msg}", flush=True)


def default_worker_id() -> str:
    return os.environ.get("POD_NAME") or f"{socket.gethostname()}-{os.getpid()}"


class Worker:
    """`concurrency` claim slots over one pool. run() returns after stop is set
    (SIGTERM/SIGINT in main) and the graceful shutdown has finished."""

    def __init__(self, pool, worker_id: str, concurrency: int = 1, *,
                 node_name: str | None = None, executor: str | None = None):
        self.pool, self.worker_id, self.concurrency = pool, worker_id, concurrency
        self.node_name = node_name or None
        self.executor = executor
        self.stop = asyncio.Event()
        self.inflight: dict[str, int] = {}          # trial_id -> lease epoch we hold
        self.exec_tasks: set[asyncio.Task] = set()
        self.m = metrics.worker_metrics()
        self.last_tick = time.monotonic()
        self.released_on_shutdown: list[str] = []

    def log(self, msg: str):
        log(self.worker_id, msg)

    def healthy(self) -> bool:
        """Liveness: the event loop is still turning."""
        return time.monotonic() - self.last_tick < max(15.0, 5 * CFG.heartbeat_seconds)

    def _attrs(self, trial: dict) -> dict:
        return {"bw.trial_id": trial["trial_id"], "bw.experiment_id": trial["experiment_id"],
                "bw.attempt": trial["attempts"], "bw.lease_epoch": trial["lease_epoch"],
                "bw.worker_id": self.worker_id, "k8s.node.name": self.node_name}

    async def _pause(self, seconds: float):
        """Sleep, but wake at once on shutdown."""
        try:
            await asyncio.wait_for(self.stop.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    def _busy(self):
        self.m.busy_slots.set(len(self.inflight))

    # ------------------------------------------------------------ one attempt

    async def claim(self):
        """Claim one trial. Returns (trial dict, trace context of its trial.claim
        span) or (None, None)."""
        start_ns, t0 = time.time_ns(), time.perf_counter()
        row = await db.claim_trial(self.pool, self.worker_id, node_name=self.node_name)
        self.m.claim_seconds.observe(time.perf_counter() - t0)
        if row is None:
            return None, None
        trial = dict(row)
        trial["_claimed_mono"] = time.monotonic()
        self.inflight[trial["trial_id"]] = trial["lease_epoch"]
        self._busy()
        self.m.trials_claimed.inc()
        claimed_at = trial["claimed_at"]
        self.m.queue_wait_seconds.observe(
            max(0.0, (claimed_at - trial["created_at"]).total_seconds()))
        if trial["requeued_at"] is not None:
            self.m.requeue_to_claim_seconds.observe(
                max(0.0, (claimed_at - trial["requeued_at"]).total_seconds()))
        ctx = None
        if tracing.enabled():
            ctx = tracing.record_span("trial.claim", tracing.context_from(trial["trace_context"]),
                                      start_ns, time.time_ns(), self._attrs(trial))
        return trial, ctx

    async def _trial_heartbeat(self, trial_id: str, epoch: int):
        while True:
            await asyncio.sleep(CFG.heartbeat_seconds)
            try:
                ok = await db.heartbeat_trial(self.pool, trial_id, self.worker_id, epoch)
            except Exception as e:
                self.log(f"heartbeat error on {trial_id}: {e}")
                continue
            if not ok:
                # Lease was reaped (we stalled or lost connectivity). We finish the
                # in-flight execution anyway; the result ledger arbitrates and any
                # duplicate is suppressed. Aborting here would just be an optimization.
                self.m.leases_lost.inc()
                self.log(f"lease lost on {trial_id} epoch {epoch} "
                         f"(will rely on ledger arbitration)")
                return

    async def execute_one(self, trial: dict, ctx=None) -> None:
        trial_id, epoch = trial["trial_id"], trial["lease_epoch"]
        attrs = self._attrs(trial) if ctx is not None else None
        hb = asyncio.create_task(self._trial_heartbeat(trial_id, epoch))
        settled = False   # True once submitted or released; else shutdown releases it
        try:
            self.log(f"claimed {trial_id} (attempt {trial['attempts']}, epoch {epoch})")
            run_input = {k: v for k, v in trial.items()
                         if k not in _ROW_ONLY and not k.startswith("_")}
            t0 = time.monotonic()
            with tracing.span("trial.execute", attrs, context=ctx) as sp:
                result = await asyncio.to_thread(run_trial, run_input, self.executor)
                tracing.set_attributes(sp, {"bw.outcome": result["outcome"]})
            self.m.trial_exec_seconds.observe(time.monotonic() - t0)
            self.m.trials_finished.labels(outcome=result["outcome"]).inc()
            with tracing.span("ledger.submit", attrs and {**attrs, "bw.outcome": result["outcome"]},
                              context=ctx) as sp:
                won = await db.submit_result(
                    self.pool, trial_id=trial_id, experiment_id=trial["experiment_id"],
                    task_id=trial["task_id"], outcome=result["outcome"], detail=result["detail"],
                    exec_ms=result["exec_ms"], worker_id=self.worker_id,
                    attempt=trial["attempts"], lease_epoch=epoch, artifacts=result["artifacts"],
                    node_name=self.node_name)
                tracing.set_attributes(sp, {"bw.accepted": won})
            settled = True
            self.m.results.labels(accepted="true" if won else "false").inc()
            if won:
                self.m.trial_e2e_seconds.observe(max(0.0, (
                    trial["claimed_at"] - trial["created_at"]).total_seconds()
                    + time.monotonic() - trial["_claimed_mono"]))
            self.log(f"{'result accepted' if won else 'DUPLICATE suppressed'} "
                     f"for {trial_id}: {result['outcome']}")
        except Exception as e:
            # Anything, not just TrialExecutionError: an unexpected exception (bad
            # task spec, artifact store down) used to escape and silently kill this
            # claim loop. Hand the trial back; max_attempts bounds the retries and
            # last_error keeps the reason.
            kind = "execution" if isinstance(e, TrialExecutionError) else "unexpected"
            self.m.execution_errors.labels(kind=kind).inc()
            self.log(f"{kind} error on {trial_id}: {e!r}")
            try:
                await db.release_trial(self.pool, trial_id, self.worker_id, epoch,
                                       reason=f"{kind} error: {e}"[:300])
            except Exception as e2:  # lease expiry + reaper is the backstop
                self.log(f"release failed on {trial_id}: {e2!r}")
            settled = True
        finally:
            hb.cancel()
            if settled:
                self.inflight.pop(trial_id, None)
                self._busy()

    # ------------------------------------------------------------ loops

    async def slot(self):
        while not self.stop.is_set():
            try:
                trial, ctx = await self.claim()
            except Exception as e:
                self.log(f"claim error: {e}")
                await self._pause(1.0)
                continue
            if trial is None:
                await self._pause(0.4)
                continue
            if self.stop.is_set():
                break              # claimed while stopping: stays in inflight, released below
            task = asyncio.create_task(self.execute_one(trial, ctx))
            self.exec_tasks.add(task)
            try:
                await asyncio.wait({task})     # shutdown cancels `task`, not this loop
            finally:
                self.exec_tasks.discard(task)

    async def heartbeat_loop(self):
        while not self.stop.is_set():
            self.last_tick = time.monotonic()
            try:
                await db.heartbeat_worker(self.pool, self.worker_id)
            except Exception:
                pass
            await self._pause(CFG.heartbeat_seconds)

    async def run(self) -> list[str]:
        self.m.slots.set(self.concurrency)
        self._busy()
        await db.register_worker(self.pool, self.worker_id, self.node_name)
        self.log(f"started (concurrency={self.concurrency}, executor={self.executor or CFG.executor}, "
                 f"lease={CFG.lease_seconds}s, heartbeat={CFG.heartbeat_seconds}s"
                 + (f", node={self.node_name}" if self.node_name else "") + ")")
        hb = asyncio.create_task(self.heartbeat_loop())
        slots = [asyncio.create_task(self.slot()) for _ in range(self.concurrency)]
        await self.stop.wait()
        return await self.shutdown(slots, hb)

    async def shutdown(self, slots, hb) -> list[str]:
        self.log(f"stopping: no new claims; releasing {len(self.inflight)} in-flight trial(s)")
        for t in list(self.exec_tasks):
            t.cancel()
        # Idle slots wake on `stop`; a claim mid-round-trip finishes (its trial
        # lands in `inflight` and is released below rather than left to expire).
        _, pending = await asyncio.wait(slots, timeout=5.0)
        for t in pending:
            t.cancel()
        for trial_id, epoch in list(self.inflight.items()):
            try:
                if await db.release_trial(self.pool, trial_id, self.worker_id, epoch,
                                          reason=SHUTDOWN_REASON):
                    self.released_on_shutdown.append(trial_id)
                    self.log(f"released {trial_id} (epoch {epoch}): {SHUTDOWN_REASON}")
            except Exception as e:      # lease expiry is the backstop
                self.log(f"release failed on {trial_id}: {e!r}")
            self.inflight.pop(trial_id, None)
        self._busy()
        killed = runner.abort_running()
        if killed:
            self.log(f"killed {killed} running phase(s)")
        hb.cancel()
        await asyncio.gather(hb, *slots, *self.exec_tasks, return_exceptions=True)
        try:
            await db.stop_worker(self.pool, self.worker_id, len(self.released_on_shutdown))
        except Exception as e:
            self.log(f"could not mark stopped: {e!r}")
        return self.released_on_shutdown


def start_metrics_server(worker: Worker, port: int | None = None):
    port = CFG.metrics_port if port is None else port
    if port < 0:
        return None
    try:
        server = metrics.serve(worker.m.registry, port, healthy=worker.healthy)
    except OSError as e:     # e.g. several local workers on one host: run without
        worker.log(f"metrics server not started on :{port}: {e}")
        return None
    worker.log(f"metrics on :{server.server_address[1]}/metrics")
    return server


async def main(worker_id: str, concurrency: int, executor: str | None = None):
    eff_executor = executor or CFG.executor
    if eff_executor not in runner.EXECUTORS:
        raise SystemExit(f"executor={eff_executor!r}: use one of {runner.EXECUTORS}")
    tracing.set_service_name("breakwater-worker")
    pool = await db.make_pool(max_size=concurrency + 2)
    worker = Worker(pool, worker_id, concurrency, node_name=os.environ.get("NODE_NAME"),
                    executor=eff_executor)
    server = start_metrics_server(worker)

    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, worker.stop.set)
    loop.add_signal_handler(signal.SIGINT, worker.stop.set)
    try:
        await worker.run()
        worker.log("stopped")
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        try:
            await asyncio.wait_for(pool.close(), 5.0)
        except Exception:
            pool.terminate()
        tracing.shutdown()


def cli(argv=None, prog=None):
    ap = argparse.ArgumentParser(prog=prog)
    ap.add_argument("--id", default=None, help="worker id (default: $POD_NAME, else host-pid)")
    ap.add_argument("--concurrency", type=int, default=CFG.worker_concurrency)
    ap.add_argument("--executor", choices=runner.EXECUTORS, default=None,
                    help=f"execution backend (default: BW_EXECUTOR={CFG.executor})")
    args = ap.parse_args(argv)
    try:
        asyncio.run(main(args.id or default_worker_id(), args.concurrency, args.executor))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    cli()
