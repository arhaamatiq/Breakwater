"""All Postgres operations: queue claims, leases, the result ledger, provenance.

Design: at-least-once execution with exactly-once result effect.
  - claim:  fair pick across experiments, row taken with FOR UPDATE SKIP LOCKED
  - lease:  lease_expires_at + heartbeat extension, fenced by (worker_id, lease_epoch)
  - reap:   expired running trials -> requeued (or failed after max_attempts);
            api.Reaper runs it on whichever API replica holds the reaper advisory lock
  - submit: INSERT ... ON CONFLICT (trial_id) DO NOTHING (one result ever counts)

Fencing. `trials.lease_epoch` is a fencing token: every claim increments it and
hands the new value to the claimer. Heartbeat and release only act when the
caller presents the trial's *current* epoch. worker_id alone is not a fence: a
worker that stalls, loses its lease, restarts under the same id and re-claims
the same trial would otherwise let its old incarnation extend or release the
new lease. Result submission is deliberately not fenced (a finished execution's
result is valid whoever holds the lease now); the ledger arbitrates, and a
submission from a superseded or revoked lease is recorded as `stale_submission`.

Every state change and its provenance event commit in the same transaction, so
the event log can be reconciled against the tables (report.verify_invariants).
"""
import json
from importlib import resources

import asyncpg

from . import tracing
from .config import CFG


async def _init_conn(conn: asyncpg.Connection) -> None:
    for t in ("jsonb", "json"):
        await conn.set_type_codec(t, encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def make_pool(dsn: str | None = None, min_size: int = 1, max_size: int = 8,
                    **kwargs) -> asyncpg.Pool:
    return await asyncpg.create_pool(dsn or CFG.dsn, min_size=min_size, max_size=max_size,
                                     init=_init_conn, **kwargs)


async def record_event(conn, kind: str, *, experiment_id=None, trial_id=None, worker_id=None, payload=None):
    await conn.execute(
        "INSERT INTO events (experiment_id, trial_id, worker_id, kind, payload) VALUES ($1,$2,$3,$4,$5)",
        experiment_id, trial_id, worker_id, kind, payload or {})


# ---------------------------------------------------------------- schema

def schema_sql() -> str:
    """The schema ships inside the package, so an installed wheel can migrate."""
    return resources.files("breakwater.core").joinpath("schema.sql").read_text()


async def apply_schema(conn: asyncpg.Connection) -> None:
    """Idempotent; serialized by an advisory lock because concurrent
    CREATE ... IF NOT EXISTS can still race on the catalog."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('breakwater.schema'))")
        await conn.execute(schema_sql())


# ---------------------------------------------------------------- experiments

async def create_experiment(pool, experiment_id: str, name: str, spec: dict, trials: list[dict],
                            priority: int = 0, max_attempts: int | None = None,
                            worker_pool: str | None = None) -> int:
    """Insert experiment + its trials atomically. trial dicts: {trial_id, task_id, replicate, spec}
    (+ optional trace_context). priority: higher is served first (strict). max_attempts:
    claims before a trial is marked failed; defaults to BW_MAX_ATTEMPTS. worker_pool: only
    workers of this pool claim the trials; defaults to BW_POOL. With tracing on
    (BW_TRACING=1) each trial gets a `trial.enqueue` span, the root of its trace; its
    traceparent is stored in trials.trace_context for workers to continue."""
    max_attempts = max_attempts or CFG.max_attempts
    worker_pool = worker_pool or CFG.pool
    with tracing.enqueue_spans(experiment_id, trials) as tps:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO experiments (experiment_id, name, spec, priority, max_attempts, pool)
                       VALUES ($1,$2,$3,$4,$5,$6)""",
                    experiment_id, name, spec, priority, max_attempts, worker_pool)
                await conn.executemany(
                    """INSERT INTO trials (trial_id, experiment_id, task_id, replicate, spec,
                                           max_attempts, priority, trace_context)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (trial_id) DO NOTHING""",
                    [(t["trial_id"], experiment_id, t["task_id"], t["replicate"], t["spec"],
                      max_attempts, priority, tp or t.get("trace_context"))
                     for t, tp in zip(trials, tps)])
                await record_event(conn, "experiment_created", experiment_id=experiment_id,
                                   payload={"n_trials": len(trials), "priority": priority,
                                            "max_attempts": max_attempts, "pool": worker_pool})
    return len(trials)


# ---------------------------------------------------------------- worker side

# Fair claim, step 1: which experiments to try, best first.
#   1. strict priority (higher first)
#   2. fewest trials currently running: fair share of the *fleet*, not of claims.
#      Round-robin on claim count alone still lets an experiment of slow trials
#      end up holding every worker (each claim pins a worker for its duration);
#      ordering by running count hands each freed worker to whoever has least.
#   3. least recently claimed (round-robin tiebreak; never-claimed first)
# Only experiments of the claiming worker's pool ($1) are candidates.
# The recursive CTE is a loose index scan over idx_trials_fair: one index probe
# per distinct (priority, experiment) with queued work, never a scan of the
# queue. Everything else is a per-candidate probe: Postgres estimates a
# recursive CTE blindly (~100 rows), and a plain join then hash-joins against a
# full scan of `experiments` (tests/test_queue.py::test_claim_path_is_index_driven
# caught exactly that); LIMIT 1 keeps the lateral from being flattened into one.
CANDIDATES_SQL = """
WITH RECURSIVE active(priority, experiment_id) AS (
    (SELECT priority, experiment_id FROM trials
     WHERE state = 'queued' ORDER BY priority, experiment_id LIMIT 1)
    UNION ALL
    SELECT nxt.priority, nxt.experiment_id FROM active a CROSS JOIN LATERAL (
        SELECT priority, experiment_id FROM trials
        WHERE state = 'queued' AND (priority, experiment_id) > (a.priority, a.experiment_id)
        ORDER BY priority, experiment_id LIMIT 1) nxt
)
SELECT a.priority, a.experiment_id, e.last_claimed_at,
       (SELECT count(*) FROM trials r
        WHERE r.state = 'running' AND r.experiment_id = a.experiment_id) AS running
FROM active a CROSS JOIN LATERAL (
    SELECT last_claimed_at, created_at FROM experiments x
    WHERE x.experiment_id = a.experiment_id AND x.pool = $1 LIMIT 1) e
ORDER BY a.priority DESC, running, e.last_claimed_at NULLS FIRST, e.created_at, a.experiment_id
"""

# Fair claim, step 2: take the oldest queued trial of one experiment.
# Lock order is always experiment row -> trial row, and the trial row is only
# ever taken with SKIP LOCKED, so a claim never waits while holding a lock:
# claims cannot deadlock with each other or with heartbeat/submit/reap.
# {exp_lock} is one of the two variants below. `next` filters on $3 directly and
# gates on `exp` with an uncorrelated EXISTS (a one-time InitPlan, evaluated
# first, so the experiment lock is still taken before any trial lock): joining
# to `exp` instead would cost the index ordering and sort the experiment's
# whole queue on every claim.
_CLAIM_TEMPLATE = """
WITH exp AS (
    SELECT experiment_id FROM experiments
    {exp_lock}
), next AS (
    SELECT t.trial_id, t.requeued_at FROM trials t
    WHERE t.state = 'queued' AND t.priority = $4 AND t.experiment_id = $3
      AND EXISTS (SELECT 1 FROM exp)
    ORDER BY t.created_at, t.trial_id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
), stamp AS (
    UPDATE experiments e SET last_claimed_at = clock_timestamp()
    FROM next WHERE e.experiment_id = $3
)
UPDATE trials t
SET state = 'running',
    worker_id = $1,
    lease_expires_at = now() + make_interval(secs => $2),
    attempts = t.attempts + 1,
    lease_epoch = t.lease_epoch + 1,
    first_started_at = COALESCE(t.first_started_at, now()),
    requeued_at = NULL
FROM next
WHERE t.trial_id = next.trial_id
RETURNING t.trial_id, t.experiment_id, t.task_id, t.replicate, t.spec, t.attempts,
          t.max_attempts, t.lease_epoch, t.priority,
          t.created_at, next.requeued_at, now() AS claimed_at, t.trace_context
"""
# Pass 1 (optimistic): only if nobody claimed from this experiment since we
# ranked it, and skip it if a claim is in flight there right now. Concurrent
# claimers therefore fan out across experiments instead of all hitting the
# top-ranked one.
CLAIM_SQL_FANOUT = _CLAIM_TEMPLATE.format(exp_lock="""WHERE experiment_id = $3
      AND last_claimed_at IS NOT DISTINCT FROM $5
    FOR NO KEY UPDATE SKIP LOCKED""")
# Pass 2 (fallback): wait for the in-flight claim (milliseconds). Without this
# pass, N workers draining a single experiment would see spurious "queue empty".
CLAIM_SQL_SHARED = _CLAIM_TEMPLATE.format(exp_lock="""WHERE experiment_id = $3
    FOR NO KEY UPDATE""")


async def claim_trial(pool, worker_id: str, lease_seconds: float | None = None, *,
                      node_name: str | None = None, worker_pool: str | None = None):
    """Claim the next trial of `worker_pool` (default BW_POOL) under the fair policy.
    Returns the trial row (including
    the `lease_epoch` fencing token the caller must present later) or None.
    The row also carries created_at, claimed_at (database clock), trace_context and
    requeued_at: when reap/release last requeued it (NULL on a first claim); the
    claim clears the column, the row returns the value it had."""
    lease = CFG.lease_seconds if lease_seconds is None else lease_seconds
    claimed_payload = {"node_name": node_name} if node_name else {}
    async with pool.acquire() as conn:
        candidates = await conn.fetch(CANDIDATES_SQL, worker_pool or CFG.pool)
        for sql in (CLAIM_SQL_FANOUT, CLAIM_SQL_SHARED):
            for c in candidates:
                args = [worker_id, lease, c["experiment_id"], c["priority"]]
                if sql is CLAIM_SQL_FANOUT:
                    args.append(c["last_claimed_at"])
                async with conn.transaction():
                    row = await conn.fetchrow(sql, *args)
                    if row:
                        await record_event(conn, "claimed", experiment_id=row["experiment_id"],
                                           trial_id=row["trial_id"], worker_id=worker_id,
                                           payload={"attempt": row["attempts"],
                                                    "epoch": row["lease_epoch"],
                                                    **claimed_payload})
                        return row
        return None


async def heartbeat_trial(pool, trial_id: str, worker_id: str, lease_epoch: int,
                          lease_seconds: float | None = None) -> bool:
    """Extend the lease. False means the lease is gone (reaped, re-claimed - possibly
    by this same worker id under a newer epoch - or the trial already completed)."""
    lease = CFG.lease_seconds if lease_seconds is None else lease_seconds
    async with pool.acquire() as conn:
        tag = await conn.execute(
            """UPDATE trials SET lease_expires_at = now() + make_interval(secs => $1)
               WHERE trial_id = $2 AND worker_id = $3 AND lease_epoch = $4
                 AND state = 'running'""",
            lease, trial_id, worker_id, lease_epoch)
        return tag == "UPDATE 1"


async def submit_result(pool, *, trial_id, experiment_id, task_id, outcome, detail,
                        exec_ms, worker_id, attempt, lease_epoch, artifacts,
                        node_name: str | None = None) -> bool:
    """Exactly-once result effect. Returns True if this submission won, False if a
    result already existed (duplicate execution -> suppressed, logged for metrics).

    Not fenced: first writer wins regardless of epoch. The submission is *stale*
    if its lease was superseded by a newer claim (epoch mismatch) or revoked and
    not re-granted (trial back in queued/failed). Stale winners are flagged on the
    result row; every stale submission, won or suppressed, gets an event."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Lock the trial first: serializes against claim/reap/release on this
            # trial, so the staleness verdict and the state change are consistent.
            cur = await conn.fetchrow(
                "SELECT state, lease_epoch FROM trials WHERE trial_id = $1 FOR UPDATE", trial_id)
            if cur is None:
                raise ValueError(f"unknown trial {trial_id!r}")
            stale = lease_epoch != cur["lease_epoch"] or cur["state"] in ("queued", "failed")
            won = await conn.fetchval(
                """INSERT INTO results (trial_id, experiment_id, task_id, outcome, detail,
                                        exec_ms, worker_id, attempt, artifacts,
                                        lease_epoch, stale_submission)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                   ON CONFLICT (trial_id) DO NOTHING
                   RETURNING trial_id""",
                trial_id, experiment_id, task_id, outcome, detail, exec_ms, worker_id, attempt,
                artifacts, lease_epoch, stale)
            ids = dict(experiment_id=experiment_id, trial_id=trial_id, worker_id=worker_id)
            payload = {"outcome": outcome, "attempt": attempt, "epoch": lease_epoch}
            if node_name:
                payload["node_name"] = node_name
            if won:
                await conn.execute(
                    """UPDATE trials SET state='completed', finished_at=now(),
                       worker_id=$2, lease_expires_at=NULL WHERE trial_id=$1""",
                    trial_id, worker_id)
                await record_event(conn, "result_accepted", **ids,
                                   payload={**payload, "stale": stale})
            else:
                await record_event(conn, "duplicate_suppressed", **ids, payload=payload)
            if stale:
                await record_event(conn, "stale_submission", **ids, payload={
                    **payload, "accepted": bool(won), "current_epoch": cur["lease_epoch"],
                    "trial_state": cur["state"]})
            return bool(won)


async def release_trial(pool, trial_id: str, worker_id: str, lease_epoch: int, reason: str) -> bool:
    """Worker hit an execution error, or is shutting down: hand the trial back
    immediately (don't wait for lease expiry). Like a reap, the claim's attempt is
    spent (`failed` once max_attempts is). Fenced like heartbeat; returns False if
    the lease was already gone."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """UPDATE trials
                   SET state = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                       worker_id = NULL, lease_expires_at = NULL, last_error = $4,
                       finished_at = CASE WHEN attempts >= max_attempts THEN now() ELSE finished_at END,
                       requeued_at = CASE WHEN attempts >= max_attempts THEN NULL ELSE now() END
                   WHERE trial_id = $1 AND worker_id = $2 AND lease_epoch = $3 AND state = 'running'
                   RETURNING experiment_id, state, attempts""",
                trial_id, worker_id, lease_epoch, reason)
            if row:
                await record_event(conn, "released", experiment_id=row["experiment_id"],
                                   trial_id=trial_id, worker_id=worker_id,
                                   payload={"reason": reason, "new_state": row["state"],
                                            "epoch": lease_epoch})
            return row is not None


async def register_worker(pool, worker_id: str, node_name: str | None = None):
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO workers (worker_id, node_name) VALUES ($1, $2)
               ON CONFLICT (worker_id) DO UPDATE
               SET last_heartbeat = now(), state = 'alive', node_name = EXCLUDED.node_name""",
            worker_id, node_name)
        await record_event(conn, "worker_started", worker_id=worker_id,
                           payload={"node_name": node_name} if node_name else None)


async def stop_worker(pool, worker_id: str, released: int = 0):
    """Graceful exit (SIGTERM): state 'stopped', so it is never reported dead."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("UPDATE workers SET state = 'stopped' WHERE worker_id = $1",
                               worker_id)
            await record_event(conn, "worker_stopped", worker_id=worker_id,
                               payload={"released": released})


async def heartbeat_worker(pool, worker_id: str):
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE workers SET last_heartbeat = now(), state = 'alive' WHERE worker_id = $1", worker_id)


# ---------------------------------------------------------------- reaper

REAP_SQL = """
WITH expired AS (
    SELECT trial_id, worker_id FROM trials
    WHERE state = 'running' AND lease_expires_at < now()
    FOR UPDATE SKIP LOCKED
)
UPDATE trials t
SET state = CASE WHEN t.attempts >= t.max_attempts THEN 'failed' ELSE 'queued' END,
    worker_id = NULL, lease_expires_at = NULL,
    last_error = format('lease expired: worker %s, epoch %s, attempt %s/%s',
                        expired.worker_id, t.lease_epoch, t.attempts, t.max_attempts),
    finished_at = CASE WHEN t.attempts >= t.max_attempts THEN now() ELSE t.finished_at END,
    requeued_at = CASE WHEN t.attempts >= t.max_attempts THEN NULL ELSE now() END
FROM expired
WHERE t.trial_id = expired.trial_id
RETURNING t.trial_id, t.experiment_id, t.state, t.attempts, t.lease_epoch,
          expired.worker_id AS lost_worker
"""


async def reap_expired_leases(pool) -> list:
    """Requeue (or fail, once max_attempts is spent) trials whose lease expired.
    The epoch is left alone: the next claim bumps it, which is what fences out
    the worker that lost this lease."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch(REAP_SQL)
            for r in rows:
                kind = "requeued" if r["state"] == "queued" else "exhausted"
                await record_event(conn, kind, experiment_id=r["experiment_id"],
                                   trial_id=r["trial_id"], worker_id=r["lost_worker"],
                                   payload={"attempts": r["attempts"], "epoch": r["lease_epoch"]})
            return rows


async def mark_dead_workers(pool, dead_after_seconds: float) -> list:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """UPDATE workers SET state = 'dead'
               WHERE state = 'alive' AND last_heartbeat < now() - make_interval(secs => $1)
               RETURNING worker_id""",
            dead_after_seconds)
        for r in rows:
            await record_event(conn, "worker_dead", worker_id=r["worker_id"])
        return rows
