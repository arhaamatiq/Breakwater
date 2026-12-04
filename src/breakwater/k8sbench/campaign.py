"""Failure campaign: submit N trials, inject a fault schedule while they run,
wait for drain, then account for every trial from Postgres.

Schedule: either explicit ([{"at_s": 30, "fault": "pod_kill", "params": {...}}],
seconds after submission) or built from a mix ({"pod_kill": 3, ...}): the
faults are shuffled with the seed and spaced `interval_s` apart from
`start_s`. A fault whose time comes after the workload drained is skipped
(and listed as skipped). Faults with an undo (stall, node restart, partition
heal, database back up) are cleared `clear_after_s` after injection.
"""
from __future__ import annotations

import asyncio
import random
import time
import uuid
from dataclasses import dataclass, field

from ..core import db as bwdb
from ..core.invariants import verify_invariants
from . import analysis, events, workload
from .backends import Backend
from .faults import FAULT_TYPES, FaultRecord, make_injector
from .reporting import git_info, harness_info, iso, utcnow, write_report


def log(msg: str) -> None:
    print(f"[k8sbench {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def parse_mix(text: str | None) -> dict[str, int]:
    """'pod_kill=3,worker_stall=2' -> {...}; '' -> {}."""
    out: dict[str, int] = {}
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        k, _, v = part.partition("=")
        k = k.strip()
        if k not in FAULT_TYPES:
            raise ValueError(f"unknown fault {k!r}; choose from {', '.join(FAULT_TYPES)}")
        out[k] = out.get(k, 0) + int(v or 1)
    return out


def build_schedule(mix: dict[str, int], start_s: float, interval_s: float,
                   seed: int = 0) -> list[dict]:
    seq = [k for k in sorted(mix) for _ in range(mix[k])]
    random.Random(f"k8sbench:schedule:{seed}").shuffle(seq)
    return [{"at_s": round(start_s + i * interval_s, 3), "fault": f} for i, f in enumerate(seq)]


def new_run_id(kind: str, backend: str) -> str:
    return f"{kind}-{backend}-{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:4]}"


@dataclass
class CampaignConfig:
    run_id: str
    out_dir: str
    trials: int = 1000
    workload: str = "mix"
    units: int = 2
    suite_fraction: float = 0.5
    mix_units: tuple[int, ...] = (1, 2, 4, 8)
    seed: int = 0
    max_attempts: int = 10
    schedule: list[dict] = field(default_factory=list)
    params: dict[str, dict] = field(default_factory=dict)
    settle_s: float = 15.0
    timeout_s: float = 3600.0
    poll_s: float = 1.0
    pin_workers: int | None = None
    submit: str = "db"
    api_url: str | None = None
    tag_env: bool = False
    argv: list[str] | None = None


async def submit_trials(cfg: CampaignConfig, backend: Backend, exp_id: str,
                        trials: list[dict]) -> int:
    if cfg.submit == "api":
        import httpx
        if cfg.workload != "suite":
            raise ValueError("--submit api supports --workload suite only (POST /experiments "
                             "takes built-in task names; CPU blobs go in via the database)")
        tasks = workload.suite_task_ids()
        reps = -(-cfg.trials // len(tasks))
        async with httpx.AsyncClient(base_url=cfg.api_url, timeout=60) as c:
            r = await c.post("/experiments", json={
                "name": f"k8sbench-{cfg.run_id}", "experiment_id": exp_id, "tasks": tasks,
                "replicates": reps, "solution": "agent", "max_attempts": cfg.max_attempts})
            r.raise_for_status()
            return r.json()["n_trials"]
    pool = await events.pool(backend.dsn(), size=2)
    try:
        return await bwdb.create_experiment(
            pool, exp_id, f"k8sbench-{cfg.run_id}",
            {"k8sbench": {"run_id": cfg.run_id, "workload": cfg.workload, "seed": cfg.seed}},
            trials, max_attempts=cfg.max_attempts)
    finally:
        await pool.close()


async def analyze_run(dsn: str, experiment_ids: list[str], run_id: str | None,
                      n_workers: int | None = None, warmup_s: float | None = None) -> dict:
    conn = await events.connect(dsn)
    try:
        run = await analysis.load_run(conn, experiment_ids, run_id)
    finally:
        await conn.close()
    pool = await events.pool(dsn, size=2)
    try:
        inv = {e: await verify_invariants(pool, e) for e in experiment_ids}
    finally:
        await pool.close()
    return analysis.analyze(run, invariants=inv, n_workers=n_workers, warmup_s=warmup_s)


async def environment(backend: Backend, rundb: events.RunDb) -> dict:
    try:
        dbi = await rundb.db_info()
    except Exception as e:
        dbi = {"error": repr(e)[:200]}
    dbi["dsn"] = events.redact_dsn(backend.dsn())
    return {"collected_at": utcnow(), "cluster": await backend.environment(), "database": dbi,
            "git": git_info()}


async def run_campaign(cfg: CampaignConfig, backend: Backend) -> dict:
    exp_id = f"k8sb-{cfg.run_id}"
    rundb = events.RunDb(backend.dsn, cfg.run_id, [exp_id], on_fail=backend.on_db_fail)
    rng = random.Random(f"k8sbench:targets:{cfg.seed}")
    report: dict = {"kind": "campaign", "run_id": cfg.run_id, "experiment_ids": [exp_id],
                    "harness": harness_info(cfg.argv)}
    records: list[tuple[FaultRecord, object]] = []
    clear_tasks: list[asyncio.Task] = []
    skipped: list[dict] = []
    submitted = finished = False
    try:
        await backend.setup()
        if cfg.pin_workers:
            log(f"pinning {cfg.pin_workers} workers")
            await backend.set_workers(cfg.pin_workers)
        report["environment"] = {"before": await environment(backend, rundb)}
        other = await rundb.other_pending()
        if other:
            log(f"warning: {other} queued/running trials of other experiments share this fleet")
        report["other_pending_trials_at_start"] = other

        trials = workload.build_trials(
            exp_id, n=cfg.trials, workload=cfg.workload, units=cfg.units,
            suite_fraction=cfg.suite_fraction, mix_units=cfg.mix_units, seed=cfg.seed,
            env=getattr(backend, "marker", None) if cfg.tag_env else None)
        report["workload"] = workload.describe(trials)
        t_submit = time.monotonic()
        n = await submit_trials(cfg, backend, exp_id, trials)
        submitted = True
        submitted_at = utcnow()
        log(f"submitted {n} trials as {exp_id}; {len(cfg.schedule)} faults scheduled")

        pending = sorted(cfg.schedule, key=lambda s: s["at_s"])
        injectors = {}
        status = None
        drained_at = None
        last_log = 0.0
        fault_no = 0
        while True:
            now = time.monotonic() - t_submit
            status = await rundb.status() or status
            draining = status is not None and status["pending"] == 0
            while pending and now >= pending[0]["at_s"]:
                item = pending.pop(0)
                if draining:
                    skipped.append({**item, "reason": "workload already drained"})
                    continue
                fault_no += 1
                fid = f"{item['fault']}-{fault_no:02d}"
                params = {**cfg.params.get(item["fault"], {}), **(item.get("params") or {})}
                inj = make_injector(item["fault"], backend, rundb, rng, params)
                try:
                    rec = await inj.inject(fid)
                except Exception as e:
                    skipped.append({**item, "reason": f"{type(e).__name__}: {e}"[:300]})
                    log(f"fault {fid} not injected: {e}")
                    continue
                records.append((rec, inj))
                log(f"injected {fid} target={rec.target} running={len(rec.running)}"
                    + (f" ERROR {rec.error}" if rec.error else ""))
            for rec, inj in records:
                if (rec.clear_after_s is not None and not rec.cleared and
                        time.monotonic() - rec.injected_mono >= rec.clear_after_s and
                        not any(t.get_name() == rec.fault_id for t in clear_tasks)):
                    clear_tasks.append(asyncio.create_task(inj.finish(rec), name=rec.fault_id))
                    log(f"clearing {rec.fault_id}")
            open_faults = [r for r, _ in records if r.clear_after_s is not None and not r.cleared]
            busy_clear = [t for t in clear_tasks if not t.done()]
            if status and time.monotonic() - last_log > 10:
                last_log = time.monotonic()
                log(f"t=+{now:.0f}s results={status['results']}/{status['total']} "
                    f"states={status['states']}")
            if draining and not pending and not open_faults and not busy_clear:
                drained_at = time.monotonic()
                break
            if now > cfg.timeout_s:
                log("TIMEOUT waiting for drain")
                break
            await asyncio.sleep(cfg.poll_s)

        # stalled/partitioned executions resumed late may still submit: let them land
        if drained_at is not None and cfg.settle_s > 0:
            log(f"drained at +{drained_at - t_submit:.1f}s; settling {cfg.settle_s:.0f}s")
            await asyncio.sleep(cfg.settle_s)
        for rec, _ in records:
            if rec.watch is not None:
                rec.watch.cancel()
        await asyncio.gather(*clear_tasks, *[r.watch for r, _ in records if r.watch],
                             return_exceptions=True)

        log("analyzing")
        result = await analyze_run(backend.dsn(), [exp_id], cfg.run_id)
        by_id = {rec.fault_id: rec for rec, _ in records}
        for f in result["faults"]["per_fault"]:
            f["injected_at"] = iso(f["injected_at"])
            if f["fault_id"] in by_id:
                f["offset_s"] = round(by_id[f["fault_id"]].injected_mono - t_submit, 3)
        t0 = min((r.injected_mono for r in by_id.values()), default=None)
        report.update({
            "generated_at": utcnow(),
            "config": {k: v for k, v in cfg.__dict__.items() if k not in ("argv",)},
            "timeline": {"submitted_at": submitted_at,
                         "drained_after_s": round(drained_at - t_submit, 3) if drained_at else None,
                         "timed_out": drained_at is None,
                         "first_fault_after_s": round(t0 - t_submit, 3) if t0 else None},
            "schedule": {"planned": cfg.schedule, "injected": [r.summary() for r, _ in records],
                         "skipped": skipped},
            "analysis": result,
        })
        report["environment"]["after"] = await environment(backend, rundb)
        shell = getattr(backend, "shell", None)
        report["commands"] = [c.summary() for c in getattr(shell, "history", [])]
        if drained_at is None:              # analyzed as unfinished; now stop the work
            report["cancelled_after_timeout"] = await rundb.cancel_pending(
                "k8sbench: campaign timed out")
        finished = True
    finally:
        if submitted and not finished:      # aborted: don't leave work for the fleet
            try:
                n = await rundb.cancel_pending("k8sbench: campaign aborted")
                log(f"aborted: cancelled {n} pending trial(s) of {exp_id}")
            except Exception as e:
                log(f"aborted: could not cancel pending trials: {e!r}")
        for rec, inj in records:      # never leave a stopped worker / open partition behind
            if rec.clear_after_s is not None and not rec.cleared:
                try:
                    await inj.finish(rec)
                except Exception:
                    pass
        if cfg.pin_workers and hasattr(backend, "unpin"):
            try:                       # hand the worker count back to KEDA
                await asyncio.to_thread(backend.unpin)
            except Exception as e:
                log(f"could not restore the KEDA annotation: {e!r}")
        await backend.teardown()
    jp, mp = write_report(cfg.out_dir, report)
    a = report["analysis"]["accounting"]
    log(f"report: {jp} / {mp}")
    log(f"submitted={a['trials_submitted']} results={a['results']} lost={a['lost']} "
        f"failed={a['failed']} duplicate_results={a['duplicate_results_recorded']} "
        f"re_executions={a['re_executions']} suppressed={a['duplicate_executions_completed']} "
        f"correct={report['analysis']['correct']}")
    return report
