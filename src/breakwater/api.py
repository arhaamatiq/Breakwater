"""FastAPI control plane: experiment creation, status, reports, provenance,
/healthz (process up), /readyz (DB reachable), /metrics (Prometheus).

Also hosts the reaper. Any number of API replicas can run; exactly one reaps at
a time: the one holding a session-level Postgres advisory lock on a dedicated
connection (Reaper below). If that replica dies or its connection drops, the
lock goes with the session and another replica takes it within about one
reaper interval. Leadership is an efficiency measure, not a safety one: the
reap is a FOR UPDATE SKIP LOCKED transaction, so two reapers in a brief
overlap still requeue each expired lease once.

Run: python -m breakwater.api   (binds BW_API_HOST:BW_API_PORT)"""
import asyncio
import contextlib
import time
import uuid

import asyncpg
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel

from . import db, metrics, tracing
from .config import CFG
from .report import compute_report
from .benchmarks.suite import TASKS


class ExperimentCreate(BaseModel):
    name: str
    replicates: int = 1
    solution: str = "agent"          # agent | oracle | noop
    tasks: list[str] | None = None   # default: all benchmark tasks
    experiment_id: str | None = None
    priority: int = 0                # higher is claimed first (strict)
    max_attempts: int | None = None  # default: BW_MAX_ATTEMPTS


# ---------------------------------------------------------------- reaper

# One key for the whole database: the reaper is a singleton per Breakwater DB.
REAPER_LOCK_SQL = "SELECT pg_try_advisory_lock(hashtext('breakwater.reaper'))"
# Server-side TCP keepalive on the lock session, so a leader that vanished
# without closing its socket (node loss, partition) frees the lock in ~10 s
# rather than after the kernel default (hours).
_KEEPALIVE_SQL = ("SET tcp_keepalives_idle = 5; SET tcp_keepalives_interval = 2; "
                  "SET tcp_keepalives_count = 3")


class Reaper:
    """Leader-elected reaper. Every replica runs one; each tick, a follower tries
    pg_try_advisory_lock on its own dedicated connection, and the leader checks
    that connection is still alive (a session-level lock lives exactly as long
    as its session) before reaping through the shared pool. A leader whose
    session was killed finds out on its next tick, before it reaps again; until
    then `active` is stale (as is bw_reaper_active), for under one interval."""

    def __init__(self, pool, dsn: str | None = None, interval: float | None = None,
                 dead_after: float | None = None, name: str = "reaper"):
        self.pool, self.dsn, self.name = pool, dsn or CFG.dsn, name
        self.interval = CFG.reaper_interval if interval is None else interval
        self.dead_after = CFG.worker_dead_after if dead_after is None else dead_after
        self.conn: asyncpg.Connection | None = None
        self.active = False
        self.reaped = 0                      # leases this instance reaped
        self.m = metrics.api_metrics()

    def _log(self, msg: str):
        print(f"[{self.name}] {msg}", flush=True)

    def _set_active(self, active: bool):
        if active != self.active:
            self._log("acquired reaper lock: reaping" if active else "reaper lock lost: standing by")
        self.active = active
        self.m.reaper_active.set(1 if active else 0)

    async def _drop_conn(self):
        conn, self.conn = self.conn, None
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.terminate()

    async def lead(self) -> bool:
        """Refresh leadership; True if this replica holds the reaper lock."""
        timeout = max(1.0, 2 * self.interval)
        try:
            if self.conn is None or self.conn.is_closed():
                self._set_active(False)
                self.conn = await asyncpg.connect(self.dsn, timeout=timeout)
                with contextlib.suppress(Exception):
                    await self.conn.execute(_KEEPALIVE_SQL)
            if self.active:
                await asyncio.wait_for(self.conn.fetchval("SELECT 1"), timeout)
            else:
                self._set_active(bool(await asyncio.wait_for(
                    self.conn.fetchval(REAPER_LOCK_SQL), timeout)))
        except Exception as e:
            if self.active:
                self._log(f"lock connection failed: {e!r}")
            self._set_active(False)
            await self._drop_conn()
        return self.active

    async def step(self) -> list:
        """One tick: reap (and mark dead workers) iff leader. Returns reaped rows."""
        if not await self.lead():
            return []
        reaped = await db.reap_expired_leases(self.pool)
        if reaped:
            self.reaped += len(reaped)
            self.m.leases_reaped.inc(len(reaped))
        for r in reaped:
            self._log(f"{r['trial_id']}: lease expired -> {r['state']} (attempt {r['attempts']})")
        for w in await db.mark_dead_workers(self.pool, self.dead_after):
            self._log(f"worker {w['worker_id']} marked DEAD")
        return reaped

    async def run(self):
        try:
            while True:
                try:
                    await self.step()
                except Exception as e:
                    self._log(f"error: {e}")
                await asyncio.sleep(self.interval)
        finally:
            await self.close()

    async def close(self):
        """Give the lock up now (closing the session releases it) so a peer
        takes over on its next tick instead of after a connection timeout."""
        conn, self.conn = self.conn, None
        self._set_active(False)
        if conn is not None:
            try:
                await asyncio.wait_for(conn.close(), 2.0)
            except Exception:
                conn.terminate()


# ---------------------------------------------------------------- metrics

METRICS_MAX_AGE = 5.0


async def refresh_db_gauges(app) -> None:
    """DB-derived gauges, cached METRICS_MAX_AGE seconds per replica."""
    st = app.state
    if time.monotonic() - st.metrics_refreshed < METRICS_MAX_AGE:
        return
    async with st.metrics_lock:
        if time.monotonic() - st.metrics_refreshed < METRICS_MAX_AGE:
            return
        m = metrics.api_metrics()

        async def query():
            async with st.pool.acquire() as conn:
                trials = await conn.fetch("SELECT state, count(*) AS n FROM trials GROUP BY state")
                workers = await conn.fetch("SELECT state, count(*) AS n FROM workers GROUP BY state")
                ledger = await conn.fetchrow(
                    "SELECT count(*) AS n, count(*) FILTER (WHERE stale_submission) AS stale "
                    "FROM results")
            return trials, workers, ledger
        try:
            trials, workers, ledger = await asyncio.wait_for(query(), 3.0)
        except Exception:
            m.db_up.set(0)
        else:
            for state, n in ({"queued": 0, "running": 0, "completed": 0, "failed": 0}
                             | {r["state"]: r["n"] for r in trials}).items():
                m.queue_trials.labels(state=state).set(n)
            for state, n in ({"alive": 0, "dead": 0, "stopped": 0}
                             | {r["state"]: r["n"] for r in workers}).items():
                m.workers.labels(state=state).set(n)
            m.results_total.set(ledger["n"])
            m.stale_submissions_total.set(ledger["stale"])
            m.db_up.set(1)
        st.metrics_refreshed = time.monotonic()


# ---------------------------------------------------------------- app

@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    tracing.set_service_name("breakwater-api")
    dsn = getattr(app.state, "dsn", None) or CFG.dsn
    # min_size=0: the API comes up (and /readyz says 503) while Postgres is not
    # reachable yet, instead of crash-looping.
    app.state.pool = await db.make_pool(dsn, min_size=0, timeout=5)
    app.state.metrics_lock = asyncio.Lock()
    app.state.metrics_refreshed = float("-inf")
    app.state.reaper = Reaper(app.state.pool, dsn)
    task = asyncio.create_task(app.state.reaper.run())
    yield
    task.cancel()
    with contextlib.suppress(BaseException):
        await task
    await app.state.reaper.close()
    try:
        await asyncio.wait_for(app.state.pool.close(), 5.0)
    except Exception:
        app.state.pool.terminate()
    tracing.shutdown()


app = FastAPI(title="Breakwater control plane", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    """Liveness: the process serves requests. Does not touch the DB (a DB outage
    must not restart every API replica); that is /readyz."""
    return {"ok": True}


@app.get("/readyz")
async def readyz(response: Response):
    try:
        await asyncio.wait_for(app.state.pool.fetchval("SELECT 1"), 2.0)
    except Exception as e:
        response.status_code = 503
        return {"ok": False, "error": type(e).__name__}
    return {"ok": True}


@app.get("/metrics")
async def prometheus_metrics():
    await refresh_db_gauges(app)
    body, ctype = metrics.exposition(metrics.api_metrics().registry)
    return Response(body, media_type=ctype)


@app.post("/experiments")
async def create_experiment(req: ExperimentCreate):
    task_ids = req.tasks or list(TASKS.keys())
    unknown = [t for t in task_ids if t not in TASKS]
    if unknown:
        raise HTTPException(400, f"unknown tasks: {unknown}")
    if req.solution not in ("agent", "oracle", "noop"):
        raise HTTPException(400, "solution must be agent|oracle|noop")
    if req.max_attempts is not None and req.max_attempts < 1:
        raise HTTPException(400, "max_attempts must be >= 1")

    exp_id = req.experiment_id or f"{req.name}-{uuid.uuid4().hex[:8]}"
    trials = [
        {"trial_id": f"{exp_id}/{task_id}/r{i}",   # deterministic trial identity
         "task_id": task_id, "replicate": i,
         "spec": {"solution": req.solution}}
        for task_id in task_ids
        for i in range(req.replicates)
    ]
    try:
        n = await db.create_experiment(app.state.pool, exp_id, req.name,
                                       {"solution": req.solution, "replicates": req.replicates},
                                       trials, priority=req.priority,
                                       max_attempts=req.max_attempts)
    except Exception as e:
        raise HTTPException(409, f"could not create experiment: {e}")
    return {"experiment_id": exp_id, "n_trials": n}


@app.get("/experiments/{exp_id}")
async def experiment_status(exp_id: str):
    pool = app.state.pool
    exists = await pool.fetchval("SELECT 1 FROM experiments WHERE experiment_id=$1", exp_id)
    if not exists:
        raise HTTPException(404, "no such experiment")
    states = {r["state"]: r["n"] for r in await pool.fetch(
        "SELECT state, count(*) AS n FROM trials WHERE experiment_id=$1 GROUP BY state", exp_id)}
    n_results = await pool.fetchval(
        "SELECT count(*) FROM results WHERE experiment_id=$1", exp_id)
    total = sum(states.values())
    return {"experiment_id": exp_id, "trials": total, "states": states,
            "results": n_results,
            "done": states.get("queued", 0) + states.get("running", 0) == 0}


@app.get("/experiments/{exp_id}/report")
async def experiment_report(exp_id: str):
    exists = await app.state.pool.fetchval(
        "SELECT 1 FROM experiments WHERE experiment_id=$1", exp_id)
    if not exists:
        raise HTTPException(404, "no such experiment")
    return await compute_report(app.state.pool, exp_id)


@app.get("/experiments/{exp_id}/events")
async def experiment_events(exp_id: str, after_id: int = 0, limit: int = 500):
    rows = await app.state.pool.fetch(
        """SELECT event_id, trial_id, worker_id, kind, payload, at FROM events
           WHERE experiment_id=$1 AND event_id > $2 ORDER BY event_id LIMIT $3""",
        exp_id, after_id, limit)
    return [{**dict(r), "at": r["at"].isoformat()} for r in rows]


@app.get("/experiments/{exp_id}/results")
async def experiment_results(exp_id: str):
    rows = await app.state.pool.fetch(
        """SELECT trial_id, task_id, outcome, attempt, worker_id, exec_ms
           FROM results WHERE experiment_id=$1 ORDER BY trial_id""", exp_id)
    return [dict(r) for r in rows]


@app.get("/experiments/{exp_id}/stream")
async def experiment_stream(exp_id: str, after_id: int = 0):
    """SSE stream of provenance events (poll-backed, 0.5s)."""
    from fastapi.responses import StreamingResponse
    import json as _json

    async def gen():
        last = after_id
        while True:
            rows = await app.state.pool.fetch(
                """SELECT event_id, trial_id, worker_id, kind, payload, at FROM events
                   WHERE experiment_id=$1 AND event_id > $2 ORDER BY event_id LIMIT 200""",
                exp_id, last)
            for r in rows:
                last = r["event_id"]
                data = _json.dumps({**dict(r), "at": r["at"].isoformat()})
                yield f"id: {r['event_id']}\nevent: {r['kind']}\ndata: {data}\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/workers")
async def workers():
    rows = await app.state.pool.fetch(
        "SELECT worker_id, state, started_at, last_heartbeat FROM workers ORDER BY worker_id")
    return [{**dict(r), "started_at": r["started_at"].isoformat(),
             "last_heartbeat": r["last_heartbeat"].isoformat()} for r in rows]


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=CFG.api_host, port=CFG.api_port, log_level="warning")
