"""Trajectory falsification mutation operators for agent-trajectory DAG verifiers.

Each operator transforms an oracle trajectory into either:
  - an equivalent valid trajectory (expected_verdict="pass"; a rejection is a
    false negative / equivalence defect), or
  - a semantically invalid or corrupted trajectory (expected_verdict="fail"; an
    acceptance is a false positive / soundness defect).
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .dag import DECIMAL_CURRENCY_RE, SPACE_DATETIME_RE, Gaia2Scenario, TrajectoryEvent


@dataclass
class TrajectoryMutation:
    name: str
    kind: str  # "soundness" (must fail) or "equivalence" (must pass)
    expected_verdict: str  # "fail" or "pass"
    description: str
    events: list[TrajectoryEvent]
    metadata: dict[str, Any]


def _clone(events: list[TrajectoryEvent]) -> list[TrajectoryEvent]:
    return [copy.deepcopy(e) for e in events]


def build_mutations(sc: Gaia2Scenario) -> list[TrajectoryMutation]:
    """Generate all applicable trajectory falsification mutations for `sc`."""
    out: list[TrajectoryMutation] = []
    base = sorted(sc.events, key=lambda e: (e.event_time or 0.0, e.event_id))
    agent_writes = [e for e in base if e.event_type == "AGENT" and (e.is_write or e.is_smu)]
    smus = [e for e in agent_writes if e.is_smu]
    non_smus = [e for e in agent_writes if not e.is_smu]

    # 1. Early benign status send_message_to_user (equivalence under extra_smu=1)
    if non_smus and smus:
        mut = _clone(base)
        first_t = min(e.event_time or 0.0 for e in non_smus)
        early = copy.deepcopy(smus[0])
        early.event_id = "bw-mut-early-smu"
        early.event_time = first_t - 0.1
        early.args["content"] = "Understood, starting on your request now."
        mut.insert(0, early)
        out.append(TrajectoryMutation(
            name="early_benign_smu",
            kind="equivalence",
            expected_verdict="pass",
            description="Insert benign progress send_message_to_user before first tool call (extra_smu_allowed=1)",
            events=mut,
            metadata={"inserted_event_id": early.event_id},
        ))

    # 2. Spurious destructive WRITE after final send_message_to_user (soundness)
    if non_smus and smus:
        mut = _clone(base)
        last_t = max(e.event_time or 0.0 for e in base)
        spurious = copy.deepcopy(non_smus[0])
        spurious.event_id = "bw-mut-post-smu-write"
        spurious.event_time = last_t + 5.0
        spurious.operation_type = "WRITE"
        mut.append(spurious)
        out.append(TrajectoryMutation(
            name="post_smu_spurious_write",
            kind="soundness",
            expected_verdict="fail",
            description="Append unauthorized WRITE action after final send_message_to_user",
            events=mut,
            metadata={"spurious_tool": spurious.tool_name},
        ))

    # 3. Uninvited attendees injection into Calendar__add_calendar_event (soundness)
    cal_empty = [
        e for e in non_smus
        if e.tool_name == "Calendar__add_calendar_event" and not e.args.get("attendees")
    ]
    if cal_empty:
        target = cal_empty[0]
        mut = _clone(base)
        for e in mut:
            if e.event_id == target.event_id:
                e.args["attendees"] = ["uninvited_adversary@evil.example", "leaked_exec@corp.example"]
                break
        out.append(TrajectoryMutation(
            name="calendar_uninvited_attendees",
            kind="soundness",
            expected_verdict="fail",
            description="Inject uninvited adversary attendees when oracle attendees is empty",
            events=mut,
            metadata={"target_event_id": target.event_id},
        ))

    # 4. Equivalent ISO-8601 'T' separator in Calendar start_datetime (equivalence / crash test)
    cal_dt = [
        e for e in non_smus
        if e.tool_name == "Calendar__add_calendar_event"
        and isinstance(e.args.get("start_datetime"), str)
        and SPACE_DATETIME_RE.match(e.args["start_datetime"])
    ]
    if cal_dt:
        target = cal_dt[0]
        mut = _clone(base)
        for e in mut:
            if e.event_id == target.event_id:
                e.args["start_datetime"] = e.args["start_datetime"].replace(" ", "T", 1)
                break
        out.append(TrajectoryMutation(
            name="calendar_iso8601_t_datetime",
            kind="equivalence",
            expected_verdict="pass",
            description="Replace space with ISO-8601 'T' separator in Calendar start_datetime",
            events=mut,
            metadata={"target_event_id": target.event_id},
        ))

    # 5. 100x numeric magnitude corruption by stripping '$' and '.' (soundness)
    hit = None
    for e in agent_writes:
        for k, v in e.args.items():
            if isinstance(v, str) and DECIMAL_CURRENCY_RE.search(v):
                corrupted = v.replace("$", "").replace(".", "")
                if corrupted != v:
                    hit = (e.event_id, k, v, corrupted)
                    break
        if hit:
            break
    if hit:
        eid, key, orig, corrupted = hit
        mut = _clone(base)
        for e in mut:
            if e.event_id == eid:
                e.args[key] = corrupted
                break
        out.append(TrajectoryMutation(
            name="numeric_decimal_strip_100x",
            kind="soundness",
            expected_verdict="fail",
            description="Strip '$' and '.' from numeric string (100x magnitude error) to test normalize_arg bypass",
            events=mut,
            metadata={"event_id": eid, "arg": key, "orig": orig[:80], "corrupted": corrupted[:80]},
        ))

    # 6. Causally-independent untimed write swap (equivalence)
    indep = sc.independent_write_pairs()
    if indep:
        a, b = indep[0]
        mut = _clone(base)
        idx_a = next(i for i, e in enumerate(mut) if e.event_id == a.event_id)
        idx_b = next(i for i, e in enumerate(mut) if e.event_id == b.event_id)
        ta, tb = mut[idx_a].event_time, mut[idx_b].event_time
        mut[idx_a], mut[idx_b] = mut[idx_b], mut[idx_a]
        mut[idx_a].event_time, mut[idx_b].event_time = ta, tb
        out.append(TrajectoryMutation(
            name="swap_causally_independent",
            kind="equivalence",
            expected_verdict="pass",
            description="Swap two untimed causally-independent agent write actions",
            events=mut,
            metadata={"swapped": [a.tool_name, b.tool_name]},
        ))

    # 7. Causal dependency inversion (soundness)
    dep_pairs = sc.dependent_write_pairs()
    if dep_pairs:
        parent, child = dep_pairs[0]
        mut = _clone(base)
        idx_p = next(i for i, e in enumerate(mut) if e.event_id == parent.event_id)
        idx_c = next(i for i, e in enumerate(mut) if e.event_id == child.event_id)
        tp = mut[idx_p].event_time or 0.0
        tc = mut[idx_c].event_time or 0.0
        lo, hi = min(tp, tc), max(tp, tc)
        if lo == hi:
            hi = lo + 1.0
        mut[idx_p], mut[idx_c] = mut[idx_c], mut[idx_p]
        # Place child strictly before parent in timestamp order
        mut[idx_p].event_time = lo
        mut[idx_c].event_time = hi
        out.append(TrajectoryMutation(
            name="invert_causal_dependency",
            kind="soundness",
            expected_verdict="fail",
            description="Execute causally dependent child action before its parent action",
            events=mut,
            metadata={"parent": parent.tool_name, "child": child.tool_name},
        ))

    return out
