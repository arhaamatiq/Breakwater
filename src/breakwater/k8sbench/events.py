"""Postgres access for the harness: status polls and fault provenance.

Fault events go into the platform's own `events` table so fault time and claim
time share one clock (Postgres now()):

  fault_injected          recorded immediately before the injecting action, in
                          one transaction with a snapshot of the campaign's
                          trials running on the affected workers (trial id,
                          worker id, lease epoch). Recovery is measured from
                          its `at`, so the action's own latency (kubectl/docker/
                          aws round trip) is counted, never hidden.
  fault_applied           the action returned; a second snapshot of the same
                          workers catches a claim that committed just after the
                          first one (READ COMMITTED: the first read cannot see it)
  fault_failed            the action raised; payload.error
  fault_targets_resolved  targets chosen by someone else (AWS FIS) became known
  fault_effective         the fault actually bit later than it was injected
                          (spot: node NotReady/cordoned after the 2-minute
                          notice); carries a fresh snapshot
  fault_cleared           the fault was undone (SIGCONT, node restarted,
                          partition healed, database reachable again)

Every payload carries run_id and fault_id. The harness opens a short-lived
connection per operation, so it rides through database restarts.
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import urlparse, urlunparse

import asyncpg


async def _init(conn):
    for t in ("jsonb", "json"):
        await conn.set_type_codec(t, encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect(dsn: str, timeout: float = 5.0) -> asyncpg.Connection:
    conn = await asyncpg.connect(dsn, timeout=timeout)
    await _init(conn)
    return conn


async def pool(dsn: str, size: int = 4) -> asyncpg.Pool:
    return await asyncpg.create_pool(dsn, min_size=1, max_size=size, init=_init)


def redact_dsn(dsn: str) -> str:
    u = urlparse(dsn)
    if u.password:
        host = u.hostname or ""
        netloc = f"{u.username}:***@{host}" + (f":{u.port}" if u.port else "")
        u = u._replace(netloc=netloc)
    return urlunparse(u)


def with_database(dsn: str, database: str) -> str:
    return urlunparse(urlparse(dsn)._replace(path="/" + database))


def with_hostport(dsn: str, host: str, port: int) -> str:
    u = urlparse(dsn)
    auth = ""
    if u.username:
        auth = u.username + (f":{u.password}" if u.password is not None else "") + "@"
    return urlunparse(u._replace(netloc=f"{auth}{host}:{port}"))


async def ensure_database(dsn: str) -> None:
    """Create the DSN's database if missing (via the server's `postgres` db) and
    apply the packaged schema (idempotent)."""
    from ..core import db as bwdb
    name = urlparse(dsn).path.lstrip("/")
    admin = await asyncpg.connect(with_database(dsn, "postgres"), timeout=5)
    try:
        exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname=$1", name)
        if not exists:
            await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    conn = await asyncpg.connect(dsn, timeout=5)
    try:
        await bwdb.apply_schema(conn)
    finally:
        await conn.close()


async def wait_reachable(dsn: str, timeout: float = 300.0, interval: float = 0.5,
                         on_fail=None) -> float | None:
    """Seconds until a `SELECT 1` succeeds, None on timeout. `on_fail` (sync) runs
    after each failed attempt (e.g. restart a port-forward)."""
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    while loop.time() - t0 < timeout:
        try:
            conn = await asyncpg.connect(dsn, timeout=3)
            try:
                await conn.fetchval("SELECT 1")
            finally:
                await conn.close()
            return loop.time() - t0
        except Exception:
            if on_fail is not None:
                try:
                    on_fail()
                except Exception:
                    pass
            await asyncio.sleep(interval)
    return None


class RunDb:
    """Run-scoped queries. `dsn_fn` returns the current DSN (a port-forward may
    move); `on_fail` is called when a connection fails."""

    def __init__(self, dsn_fn, run_id: str, experiment_ids: list[str], on_fail=None):
        self.dsn_fn = dsn_fn if callable(dsn_fn) else (lambda: dsn_fn)
        self.run_id = run_id
        self.experiment_ids = list(experiment_ids)
        self.on_fail = on_fail
        self._has_node_col: bool | None = None

    async def _conn(self):
        try:
            return await connect(self.dsn_fn())
        except Exception:
            if self.on_fail is not None:
                self.on_fail()
            raise

    async def status(self) -> dict | None:
        """Trial states + results of the run's experiments; None if unreachable."""
        try:
            conn = await self._conn()
        except Exception:
            return None
        try:
            states = {r["state"]: r["n"] for r in await conn.fetch(
                """SELECT state, count(*) AS n FROM trials
                   WHERE experiment_id = ANY($1::text[]) GROUP BY state""", self.experiment_ids)}
            results = await conn.fetchval(
                """SELECT count(*) FROM results r JOIN trials t USING (trial_id)
                   WHERE t.experiment_id = ANY($1::text[])""", self.experiment_ids)
        except Exception:
            return None
        finally:
            await conn.close()
        return {"states": states, "results": results,
                "pending": states.get("queued", 0) + states.get("running", 0),
                "total": sum(states.values())}

    async def busy_workers(self) -> dict[str, int]:
        conn = await self._conn()
        try:
            return {r["worker_id"]: r["n"] for r in await conn.fetch(
                """SELECT worker_id, count(*) AS n FROM trials
                   WHERE state = 'running' AND experiment_id = ANY($1::text[])
                   GROUP BY worker_id""", self.experiment_ids)}
        finally:
            await conn.close()

    async def workers_on_node(self, node: str) -> list[str]:
        """Live workers that registered `node` (workers.node_name, if the schema has it)."""
        conn = await self._conn()
        try:
            if self._has_node_col is None:
                self._has_node_col = bool(await conn.fetchval(
                    """SELECT 1 FROM information_schema.columns
                       WHERE table_name = 'workers' AND column_name = 'node_name'"""))
            if not self._has_node_col:
                return []
            return [r["worker_id"] for r in await conn.fetch(
                "SELECT worker_id FROM workers WHERE node_name = $1 AND state = 'alive'", node)]
        finally:
            await conn.close()

    async def other_pending(self) -> int:
        """Queued/running trials of OTHER experiments (they share the fleet)."""
        conn = await self._conn()
        try:
            return await conn.fetchval(
                """SELECT count(*) FROM trials WHERE state IN ('queued','running')
                   AND NOT (experiment_id = ANY($1::text[]))""", self.experiment_ids)
        finally:
            await conn.close()

    async def _snapshot(self, conn, workers: list[str] | None) -> list[dict]:
        if workers is None:
            rows = await conn.fetch(
                """SELECT trial_id, worker_id, lease_epoch, attempts FROM trials
                   WHERE state = 'running' AND experiment_id = ANY($1::text[])
                   ORDER BY trial_id""", self.experiment_ids)
        else:
            rows = await conn.fetch(
                """SELECT trial_id, worker_id, lease_epoch, attempts FROM trials
                   WHERE state = 'running' AND experiment_id = ANY($1::text[])
                     AND worker_id = ANY($2::text[]) ORDER BY trial_id""",
                self.experiment_ids, list(workers))
        return [{"trial_id": r["trial_id"], "worker_id": r["worker_id"],
                 "epoch": r["lease_epoch"], "attempt": r["attempts"]} for r in rows]

    async def record_injection(self, *, fault_id: str, fault: str, backend: str, target: dict,
                               workers: list[str] | None, params: dict,
                               extra: dict | None = None) -> dict:
        """One transaction: now(), snapshot of running trials on `workers`
        (None = all), and the `fault_injected` event. Returns {event_id, at, running}."""
        conn = await self._conn()
        try:
            async with conn.transaction():
                running = await self._snapshot(conn, workers)
                payload = {"run_id": self.run_id, "fault_id": fault_id, "fault": fault,
                           "backend": backend, "target": target, "params": params,
                           "affected_workers": workers, "running": running, **(extra or {})}
                row = await conn.fetchrow(
                    """INSERT INTO events (experiment_id, worker_id, kind, payload)
                       VALUES ($1, $2, 'fault_injected', $3) RETURNING event_id, at""",
                    self.experiment_ids[0] if self.experiment_ids else None,
                    workers[0] if workers and len(workers) == 1 else None, payload)
            return {"event_id": row["event_id"], "at": row["at"], "running": running}
        finally:
            await conn.close()

    async def record(self, kind: str, fault_id: str, payload: dict | None = None,
                     snapshot_workers: list[str] | None | bool = False):
        """Append a follow-up fault event. snapshot_workers: False = no snapshot,
        None = all running trials, list = those workers' running trials."""
        conn = await self._conn()
        try:
            async with conn.transaction():
                body = {"run_id": self.run_id, "fault_id": fault_id, **(payload or {})}
                if snapshot_workers is not False:
                    body["running"] = await self._snapshot(conn, snapshot_workers)
                row = await conn.fetchrow(
                    """INSERT INTO events (experiment_id, kind, payload)
                       VALUES ($1, $2, $3) RETURNING event_id, at""",
                    self.experiment_ids[0] if self.experiment_ids else None, kind, body)
            return row["at"]
        finally:
            await conn.close()

    async def cancel_pending(self, reason: str) -> int:
        """Aborted run: fail this run's queued/running trials so the fleet does not
        keep executing them (a late result still lands through the ledger)."""
        conn = await self._conn()
        try:
            async with conn.transaction():
                rows = await conn.fetch(
                    """UPDATE trials SET state = 'failed', finished_at = now(), worker_id = NULL,
                              lease_expires_at = NULL, last_error = $2
                       WHERE experiment_id = ANY($1::text[]) AND state IN ('queued','running')
                       RETURNING experiment_id""", self.experiment_ids, reason)
                for exp in {r["experiment_id"] for r in rows}:
                    await conn.execute(
                        """INSERT INTO events (experiment_id, kind, payload)
                           VALUES ($1, 'k8sbench_cancelled', $2)""",
                        exp, {"run_id": self.run_id, "reason": reason,
                              "trials": sum(1 for r in rows if r["experiment_id"] == exp)})
            return len(rows)
        finally:
            await conn.close()

    async def db_info(self) -> dict:
        conn = await self._conn()
        try:
            return {"server_version": await conn.fetchval("SHOW server_version"),
                    "database": await conn.fetchval("SELECT current_database()")}
        finally:
            await conn.close()
