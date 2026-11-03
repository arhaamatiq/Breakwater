"""Every number in a k8sbench report, computed from Postgres rows.

Two halves:
  * ``load_run`` reads one run's trials, result ledger, provenance events and
    fault events into plain dataclasses (all timestamps are Postgres clock,
    as float epoch seconds);
  * the ``analyze_*`` functions are pure, so the math is unit-testable on
    synthetic data and identical whether the data came from a real run or not.

Definitions (docs/failure-testing.md has the long form)
  percentile      linear interpolation between closest ranks, i.e. Postgres
                  percentile_cont(q) and numpy's default
  lost            trial with no result row and not `failed` (after drain)
  failed          trial that exhausted max_attempts without a result
  duplicate execution
                  an execution of a trial beyond its first claim (re-execution);
                  "completed duplicates" are submissions the ledger suppressed
  duplicate result recorded
                  a result row beyond the first for a trial, or a second
                  `result_accepted` event: must be 0
  affected trial  running on an affected worker/node at the fault instant: the
                  `fault_injected` snapshot (trial, worker, lease epoch) plus the
                  `fault_applied` snapshot taken when the action returned (a
                  claim racing the first snapshot), minus trials whose result
                  from that same epoch was submitted before the fault instant
  interrupted     affected trial that was claimed again with a newer epoch
  recovery time   next `claimed` event (epoch > snapshot epoch) - fault time
  time to result  accepted result's submitted_at - fault time
  steady state    from the instant every pinned worker has claimed (+ warm-up)
                  to the last first-claim of a trial (queue empty: drain starts);
                  throughput = sum of per-worker completion-to-completion rates
                  inside that window
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# ---------------------------------------------------------------- pure math


def percentile(values, q: float) -> float | None:
    """q in [0, 100]. Linear interpolation between closest ranks
    (= Postgres percentile_cont(q/100), numpy.percentile default)."""
    xs = sorted(float(v) for v in values if v is not None)
    if not xs:
        return None
    if not 0 <= q <= 100:
        raise ValueError("q must be within [0, 100]")
    pos = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def summarize(values, digits: int = 4) -> dict:
    xs = [float(v) for v in values if v is not None]
    if not xs:
        return {"n": 0, "min": None, "p50": None, "p95": None, "p99": None,
                "max": None, "mean": None}
    r = lambda v: round(v, digits)  # noqa: E731
    return {"n": len(xs), "min": r(min(xs)), "p50": r(percentile(xs, 50)),
            "p95": r(percentile(xs, 95)), "p99": r(percentile(xs, 99)),
            "max": r(max(xs)), "mean": r(sum(xs) / len(xs))}


def scaling_efficiency(points: list[tuple[int, float | None]]) -> dict[int, float | None]:
    """E(N) = T(N) / ((N / N0) * T(N0)), N0 = smallest N with a measurement."""
    valid = sorted((n, t) for n, t in points if t)
    if not valid:
        return {n: None for n, _ in points}
    n0, t0 = valid[0]
    return {n: (round(t / ((n / n0) * t0), 4) if t else None) for n, t in points}


def steady_state(claims: list["Claim"], first_claims: list[float],
                 results: list[tuple[float, str]], n_workers: int | None,
                 warmup_s: float) -> dict:
    """Steady-state throughput.

    t_full : the instant the n_workers-th distinct worker made its first claim
             (every pinned worker busy); with fewer distinct workers, the last
             one's first claim, flagged by workers_engaged < workers_expected
    t_empty: the last first-claim of any trial (the queue ran dry; from here
             workers go idle one by one, i.e. drain)
    window : (t_full + warmup_s, t_empty]

    throughput_per_s (primary) = sum over workers of (n_w - 1) / (last_w - first_w)
    for each worker's results inside the window: completion-to-completion rates,
    which do not depend on where the window edges fall between completions.
    window_count_per_s = results in window / window length, kept as a cross-check;
    it carries up to +-1 completion per worker of edge quantization.
    `results` are (submitted_at, worker_id) pairs.
    """
    first_by_worker: dict[str, float] = {}
    for c in sorted(claims, key=lambda c: c.at):
        first_by_worker.setdefault(c.worker_id, c.at)
    starts = sorted(first_by_worker.values())
    out = {"workers_expected": n_workers, "workers_engaged": len(starts),
           "warmup_s": round(warmup_s, 4), "window_s": None, "results_in_window": None,
           "throughput_per_s": None, "window_count_per_s": None, "ok": False}
    if not starts or not first_claims:
        out["reason"] = "no claims"
        return out
    k = min(n_workers, len(starts)) if n_workers else len(starts)
    t_full = starts[k - 1]
    t_empty = max(first_claims)
    lo, hi = t_full + warmup_s, t_empty
    origin = min(starts)
    out.update({"t_full_offset_s": round(t_full - origin, 4),
                "t_empty_offset_s": round(t_empty - origin, 4)})
    if hi <= lo:
        out["reason"] = ("window empty: the queue ran dry before every worker was busy "
                         "plus warm-up; submit more trials per worker")
        return out
    inside = [(t, w) for t, w in results if lo < t <= hi]
    per_worker: dict[str, list[float]] = defaultdict(list)
    for t, w in inside:
        per_worker[w].append(t)
    rate, used = 0.0, 0
    for ts in per_worker.values():
        if len(ts) >= 2 and max(ts) > min(ts):
            rate += (len(ts) - 1) / (max(ts) - min(ts))
            used += 1
    out.update({"window_s": round(hi - lo, 4), "results_in_window": len(inside),
                "window_count_per_s": round(len(inside) / (hi - lo), 4),
                "workers_with_rate": used,
                "throughput_per_s": round(rate, 4) if used else None,
                "ok": bool(used) and (n_workers is None or len(starts) >= n_workers)})
    if not used:
        out["reason"] = "fewer than 2 results per worker inside the window"
    elif not out["ok"]:
        out["reason"] = f"only {len(starts)} of {n_workers} workers claimed anything"
    return out


# ---------------------------------------------------------------- data model


@dataclass
class Claim:
    at: float
    epoch: int | None
    worker_id: str


@dataclass
class Result:
    at: float
    epoch: int | None
    worker_id: str
    exec_s: float | None
    stale: bool
    outcome: str


@dataclass
class TrialRow:
    trial_id: str
    state: str
    created_at: float
    attempts: int


@dataclass
class Fault:
    fault_id: str
    fault: str
    at: float
    event_id: int
    backend: str = ""
    target: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    affected: list[dict] = field(default_factory=list)   # [{trial_id, worker_id, epoch}]
    applied_at: float | None = None                      # action returned (2nd snapshot)
    affected_workers: list[str] | None = None            # None = every worker
    resolved_workers: list[str] | None = None            # FIS etc.: targets known later
    effective_at: float | None = None                    # e.g. spot: node actually lost
    effective_affected: list[dict] = field(default_factory=list)
    cleared_at: float | None = None
    error: str | None = None


@dataclass
class RunData:
    experiment_ids: list[str]
    trials: dict[str, TrialRow] = field(default_factory=dict)
    result_rows: Counter = field(default_factory=Counter)      # ledger rows per trial
    results: dict[str, Result] = field(default_factory=dict)
    claims: dict[str, list[Claim]] = field(default_factory=lambda: defaultdict(list))
    accepted_events: Counter = field(default_factory=Counter)
    suppressed_events: Counter = field(default_factory=Counter)
    stale_events: Counter = field(default_factory=Counter)
    # (trial_id, epoch) -> [at] for requeue causes
    released: dict[tuple, list[float]] = field(default_factory=lambda: defaultdict(list))
    reaped: dict[tuple, list[float]] = field(default_factory=lambda: defaultdict(list))
    faults: list[Fault] = field(default_factory=list)


# ---------------------------------------------------------------- analyses


def analyze_accounting(run: RunData) -> dict:
    n = len(run.trials)
    with_result = [t for t in run.trials if run.result_rows.get(t, 0) >= 1]
    lost = sorted(t for t, row in run.trials.items()
                  if run.result_rows.get(t, 0) == 0 and row.state != "failed")
    failed = sorted(t for t, row in run.trials.items()
                    if run.result_rows.get(t, 0) == 0 and row.state == "failed")
    unfinished = sum(1 for row in run.trials.values() if row.state in ("queued", "running"))
    claims_per = {t: len(run.claims.get(t, ())) for t in run.trials}
    hist = Counter(claims_per.values())
    dup_rows = sum(max(0, c - 1) for c in run.result_rows.values())
    multi_accept = sum(1 for t in run.trials if run.accepted_events.get(t, 0) > 1)
    exactly_one = sum(1 for t in run.trials if run.result_rows.get(t, 0) == 1)
    return {
        "trials_submitted": n,
        "results": len(with_result),
        "trials_with_exactly_one_result": exactly_one,
        "lost": len(lost),
        "lost_trial_ids": lost[:50],
        "failed": len(failed),
        "failed_trial_ids": failed[:50],
        "unfinished": unfinished,
        "duplicate_results_recorded": dup_rows,
        "trials_with_multiple_accepted_events": multi_accept,
        "executions_started": sum(claims_per.values()),
        "trials_executed_more_than_once": sum(1 for c in claims_per.values() if c > 1),
        "re_executions": sum(max(0, c - 1) for c in claims_per.values()),
        "submissions": sum(run.accepted_events.values()) + sum(run.suppressed_events.values()),
        "duplicate_executions_completed": sum(run.suppressed_events.values()),
        "stale_submissions": sum(run.stale_events.values()),
        "stale_results_accepted": sum(1 for r in run.results.values() if r.stale),
        "executions_per_trial": {str(k): hist[k] for k in sorted(hist)},
    }


def _winning_claim(run: RunData, trial_id: str, res: Result) -> Claim | None:
    for c in run.claims.get(trial_id, ()):
        if c.epoch == res.epoch and c.worker_id == res.worker_id:
            return c
    return None


def analyze_latency(run: RunData) -> dict:
    e2e, queue_wait, exec_s, claim_to_result = [], [], [], []
    for tid, row in run.trials.items():
        cl = run.claims.get(tid)
        if cl:
            queue_wait.append(min(c.at for c in cl) - row.created_at)
        res = run.results.get(tid)
        if res is None:
            continue
        e2e.append(res.at - row.created_at)
        if res.exec_s is not None:
            exec_s.append(res.exec_s)
        wc = _winning_claim(run, tid, res)
        if wc is not None:
            claim_to_result.append(res.at - wc.at)
    return {"e2e_s": summarize(e2e), "queue_wait_s": summarize(queue_wait),
            "exec_s": summarize(exec_s), "claim_to_result_s": summarize(claim_to_result)}


def analyze_throughput(run: RunData, n_workers: int | None = None,
                       warmup_s: float | None = None) -> dict:
    all_claims = [c for cl in run.claims.values() for c in cl]
    result_times = sorted(r.at for r in run.results.values())
    result_pairs = [(r.at, r.worker_id) for r in run.results.values()]
    first_claims = [min(c.at for c in cl) for cl in run.claims.values() if cl]
    out: dict = {"results": len(result_times)}
    if not all_claims or not result_times:
        out.update({"overall_trials_per_s": None, "span_s": None})
        return out
    t0, t1 = min(c.at for c in all_claims), max(result_times)
    span = t1 - t0
    out.update({"span_s": round(span, 4),
                "overall_trials_per_s": round(len(result_times) / span, 4) if span > 0 else None})
    if n_workers is not None:
        if warmup_s is None:
            lat = analyze_latency(run)["claim_to_result_s"]["p50"]
            warmup_s = lat or 0.0
        out["steady"] = steady_state(all_claims, first_claims, result_pairs, n_workers, warmup_s)
    return out


def _fault_affected(f: Fault) -> list[dict]:
    rows = f.affected
    if f.resolved_workers is not None:
        keep = set(f.resolved_workers)
        rows = [a for a in rows if a["worker_id"] in keep]
    seen = {(a["trial_id"], a["epoch"]) for a in rows}
    extra = [a for a in f.effective_affected if (a["trial_id"], a["epoch"]) not in seen]
    return list(rows) + extra


def analyze_faults(run: RunData) -> dict:
    per_fault = []
    rec_all, ttr_all, rec_eff_all = [], [], []
    rec_by, ttr_by = defaultdict(list), defaultdict(list)
    injected_by = Counter()
    for f in sorted(run.faults, key=lambda f: f.at):
        injected_by[f.fault] += 1
        rows = []
        done_before = 0
        for a in _fault_affected(f):
            tid, ep = a["trial_id"], a.get("epoch")
            res = run.results.get(tid)
            if res is not None and res.epoch == ep and res.at <= f.at:
                # its submit transaction began before the fault and committed
                # after the snapshot read it as running: it was already done
                done_before += 1
                continue
            later = [c for c in run.claims.get(tid, ()) if ep is None or
                     (c.epoch is not None and c.epoch > ep)]
            nxt = min(later, key=lambda c: c.at) if later else None
            row = {"trial_id": tid, "worker_id": a.get("worker_id"), "epoch": ep,
                   "reclaimed_by": nxt.worker_id if nxt else None,
                   "recovery_s": round(nxt.at - f.at, 4) if nxt else None,
                   "recovery_from_effective_s": (round(nxt.at - f.effective_at, 4)
                                                 if nxt and f.effective_at else None),
                   "time_to_result_s": round(res.at - f.at, 4) if res else None,
                   "result_epoch": res.epoch if res else None,
                   "requeue_cause": None}
            if nxt:
                if run.released.get((tid, ep)):
                    row["requeue_cause"] = "released"
                elif run.reaped.get((tid, ep)):
                    row["requeue_cause"] = "lease_expired"
                else:
                    row["requeue_cause"] = "unknown"
            rows.append(row)
        interrupted = [r for r in rows if r["recovery_s"] is not None]
        rec = [r["recovery_s"] for r in interrupted]
        ttr = [r["time_to_result_s"] for r in interrupted if r["time_to_result_s"] is not None]
        rec_all += rec
        ttr_all += ttr
        rec_eff_all += [r["recovery_from_effective_s"] for r in interrupted
                        if r["recovery_from_effective_s"] is not None]
        rec_by[f.fault] += rec
        ttr_by[f.fault] += ttr
        per_fault.append({
            "fault_id": f.fault_id, "fault": f.fault, "backend": f.backend,
            "target": f.target, "params": f.params, "event_id": f.event_id,
            "injected_at": f.at,
            "applied_after_s": round(f.applied_at - f.at, 4) if f.applied_at else None,
            "effective_after_s": round(f.effective_at - f.at, 4) if f.effective_at else None,
            "cleared_after_s": round(f.cleared_at - f.at, 4) if f.cleared_at else None,
            "error": f.error,
            "affected_workers": f.resolved_workers if f.resolved_workers is not None
            else f.affected_workers,
            "affected_trials": len(rows),
            "already_finished_at_injection": done_before,
            "interrupted_trials": len(interrupted),
            "finished_by_original_execution": sum(
                1 for r in rows if r["recovery_s"] is None and r["result_epoch"] is not None
                and r["result_epoch"] == r["epoch"]),
            "stale_original_won_after_reclaim": sum(
                1 for r in interrupted if r["result_epoch"] is not None
                and r["result_epoch"] == r["epoch"]),
            "affected_without_result": sum(1 for r in rows if r["time_to_result_s"] is None),
            "requeue_causes": dict(Counter(r["requeue_cause"] for r in interrupted)),
            "recovery_s": summarize(rec),
            "time_to_result_s": summarize(ttr),
            "trials": rows,
        })
    return {
        "injected": len(run.faults),
        "injected_by_type": dict(injected_by),
        "failed_injections": sum(1 for f in run.faults if f.error),
        "interrupted_trials": len(rec_all),
        "recovery_s": {"overall": summarize(rec_all),
                       "by_type": {k: summarize(v) for k, v in sorted(rec_by.items())}},
        "recovery_from_effective_s": summarize(rec_eff_all),
        "time_to_result_s": {"overall": summarize(ttr_all),
                             "by_type": {k: summarize(v) for k, v in sorted(ttr_by.items())}},
        "per_fault": per_fault,
    }


def analyze(run: RunData, invariants: dict | None = None, n_workers: int | None = None,
            warmup_s: float | None = None) -> dict:
    acc = analyze_accounting(run)
    out = {
        "accounting": acc,
        "latency": analyze_latency(run),
        "throughput": analyze_throughput(run, n_workers, warmup_s),
        "faults": analyze_faults(run),
    }
    checks = {
        "zero_lost": acc["lost"] == 0,
        "one_result_per_finished_trial": acc["duplicate_results_recorded"] == 0
        and acc["trials_with_multiple_accepted_events"] == 0,
        "all_trials_finished": acc["unfinished"] == 0,
    }
    if invariants is not None:
        out["invariants"] = invariants
        checks["safety_invariants_hold"] = all(not v.get("violations")
                                               for v in invariants.values())
    out["checks"] = checks
    out["correct"] = all(checks.values())
    return out


# ---------------------------------------------------------------- loader

_FAULT_KINDS = ("fault_injected", "fault_applied", "fault_cleared", "fault_failed",
                "fault_targets_resolved", "fault_effective")


def _ts(dt) -> float:
    return dt.timestamp()


def _payload(p):
    return json.loads(p) if isinstance(p, str) else (p or {})


async def load_run(conn, experiment_ids: list[str], run_id: str | None = None) -> RunData:
    """Read one run from Postgres. `conn` is an asyncpg connection."""
    run = RunData(experiment_ids=list(experiment_ids))
    for r in await conn.fetch(
            """SELECT trial_id, state, attempts, created_at FROM trials
               WHERE experiment_id = ANY($1::text[])""", experiment_ids):
        run.trials[r["trial_id"]] = TrialRow(r["trial_id"], r["state"], _ts(r["created_at"]),
                                             r["attempts"])
    for r in await conn.fetch(
            """SELECT r.trial_id, r.submitted_at, r.lease_epoch, r.worker_id, r.exec_ms,
                      r.stale_submission, r.outcome
               FROM results r JOIN trials t USING (trial_id)
               WHERE t.experiment_id = ANY($1::text[])
               ORDER BY r.submitted_at""", experiment_ids):
        run.result_rows[r["trial_id"]] += 1
        run.results.setdefault(r["trial_id"], Result(
            _ts(r["submitted_at"]), r["lease_epoch"], r["worker_id"],
            r["exec_ms"] / 1000.0 if r["exec_ms"] is not None else None,
            bool(r["stale_submission"]), r["outcome"]))
    for r in await conn.fetch(
            """SELECT trial_id, worker_id, kind, payload, at FROM events
               WHERE experiment_id = ANY($1::text[]) AND kind IN
                 ('claimed','result_accepted','duplicate_suppressed','stale_submission',
                  'released','requeued','exhausted')
               ORDER BY event_id""", experiment_ids):
        p = _payload(r["payload"])
        tid, kind = r["trial_id"], r["kind"]
        ep = p.get("epoch")
        ep = int(ep) if ep is not None else None
        if kind == "claimed":
            run.claims[tid].append(Claim(_ts(r["at"]), ep, r["worker_id"]))
        elif kind == "result_accepted":
            run.accepted_events[tid] += 1
        elif kind == "duplicate_suppressed":
            run.suppressed_events[tid] += 1
        elif kind == "stale_submission":
            run.stale_events[tid] += 1
        elif kind == "released":
            run.released[(tid, ep)].append(_ts(r["at"]))
        else:  # requeued / exhausted: the reaper took the lease back
            run.reaped[(tid, ep)].append(_ts(r["at"]))
    if run_id is not None:
        run.faults = await load_faults(conn, run_id)
    return run


async def load_faults(conn, run_id: str) -> list[Fault]:
    faults: dict[str, Fault] = {}
    rows = await conn.fetch(
        """SELECT event_id, kind, payload, at FROM events
           WHERE kind = ANY($1::text[]) AND payload->>'run_id' = $2 ORDER BY event_id""",
        list(_FAULT_KINDS), run_id)
    for r in rows:
        p = _payload(r["payload"])
        fid = p.get("fault_id")
        if r["kind"] == "fault_injected":
            faults[fid] = Fault(
                fault_id=fid, fault=p.get("fault", "?"), at=_ts(r["at"]),
                event_id=r["event_id"], backend=p.get("backend", ""),
                target=p.get("target") or {}, params=p.get("params") or {},
                affected=[{"trial_id": a["trial_id"], "worker_id": a.get("worker_id"),
                           "epoch": a.get("epoch")} for a in p.get("running", [])],
                affected_workers=p.get("affected_workers"))
            continue
        f = faults.get(fid)
        if f is None:
            continue
        if r["kind"] == "fault_applied":
            f.applied_at = _ts(r["at"])
            seen = {(a["trial_id"], a["epoch"]) for a in f.affected}
            f.affected += [{"trial_id": a["trial_id"], "worker_id": a.get("worker_id"),
                            "epoch": a.get("epoch")} for a in p.get("running", [])
                           if (a["trial_id"], a.get("epoch")) not in seen]
        elif r["kind"] == "fault_cleared":
            f.cleared_at = _ts(r["at"])
        elif r["kind"] == "fault_failed":
            f.error = p.get("error") or "failed"
        elif r["kind"] == "fault_targets_resolved":
            f.resolved_workers = list(p.get("affected_workers") or [])
            f.target = {**f.target, **(p.get("target") or {})}
        elif r["kind"] == "fault_effective":
            f.effective_at = _ts(r["at"])
            f.effective_affected = [{"trial_id": a["trial_id"], "worker_id": a.get("worker_id"),
                                     "epoch": a.get("epoch")} for a in p.get("running", [])]
    return list(faults.values())
