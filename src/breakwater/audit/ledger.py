"""Submit trials to the queue and read their results back.

Every audit method does the same three things with the queue: enqueue a batch
of trials as an experiment, wait until they are all finished, and read the
result rows. This module is the one implementation of that.

Trial ids are chosen by the caller. When they are content addresses, enqueuing
an id that already exists is a no-op and `wait` returns the stored row, which
is what makes a re-run resume instead of repeating work.
"""
import asyncio
import time

from ..core import db

TERMINAL = ("completed", "failed")

_ROWS = """SELECT t.trial_id, t.state, t.attempts, t.last_error, t.worker_id AS t_worker,
                  r.outcome, r.detail, r.exec_ms, r.artifacts, r.worker_id, r.submitted_at
           FROM trials t LEFT JOIN results r USING (trial_id)
           WHERE t.trial_id = ANY($1::text[])"""

NO_WORKERS_AFTER_S = 90


async def submit(pool, experiment_id: str, name: str, trials: list[dict], *, spec: dict | None = None,
                 priority: int = 0, max_attempts: int | None = None,
                 worker_pool: str | None = None) -> int:
    """Enqueue trials as one experiment. Trial ids that already exist are kept
    as they are, not run again."""
    return await db.create_experiment(pool, experiment_id, name, spec or {}, trials,
                                      priority=priority, max_attempts=max_attempts,
                                      worker_pool=worker_pool)


async def rows(pool, trial_ids: list[str]) -> dict[str, dict]:
    """trial_id -> joined trial/result row, for the ids that exist."""
    out = {}
    for r in await pool.fetch(_ROWS, list(trial_ids)):
        d = dict(r)
        if d.get("submitted_at") is not None:
            d["submitted_at"] = d["submitted_at"].isoformat()
        out[d["trial_id"]] = d
    return out


async def live_workers(pool) -> int:
    return await pool.fetchval(
        "SELECT count(*) FROM workers WHERE state = 'alive' "
        "AND last_heartbeat > now() - interval '30 seconds'")


async def wait(pool, trial_ids: list[str], *, timeout: float, poll: float = 1.0,
               progress=None, no_workers=None) -> dict[str, dict]:
    """Block until every trial is finished or `timeout` seconds pass, then
    return trial_id -> row for whatever exists.

    progress(done, total, elapsed_s) is called whenever the finished count
    changes. no_workers() is called once if nothing has finished for
    NO_WORKERS_AFTER_S seconds and no worker is heartbeating.
    """
    ids = list(dict.fromkeys(trial_ids))
    deadline = time.time() + timeout
    t0 = idle_since = time.time()
    last, warned = None, False
    while True:
        got = await rows(pool, ids)
        done = sum(r["state"] in TERMINAL for r in got.values())
        if done != last:
            if progress:
                progress(done, len(ids), time.time() - t0)
            last, idle_since = done, time.time()
        elif no_workers and not warned and time.time() - idle_since > NO_WORKERS_AFTER_S:
            if not await live_workers(pool):
                no_workers()
                warned = True
        if done >= len(ids) or time.time() > deadline:
            return got
        await asyncio.sleep(poll)


async def run(pool, experiment_id: str, name: str, trials: list[dict], *, timeout: float,
              poll: float = 1.0, progress=None, no_workers=None, **submit_kw) -> dict[str, dict]:
    """submit + wait."""
    if not trials:
        return {}
    await submit(pool, experiment_id, name, trials, **submit_kw)
    return await wait(pool, [t["trial_id"] for t in trials], timeout=timeout, poll=poll,
                      progress=progress, no_workers=no_workers)
