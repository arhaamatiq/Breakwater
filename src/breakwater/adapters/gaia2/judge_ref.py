"""Self-contained faithful mirror of ARE / Gaia2 GraphPerEventJudge semantics + runtime.

Implements the exact algorithmic primitives audited in `are/simulation/validation/`
and `gaia2-cli/core/gaia2_core/judge/` so Breakwater can falsify agent-trajectory
verifiers locally without requiring the full ARE environment dependencies:

  - `normalize_arg`: strips punctuation (including `.` and `$`) before short-circuit equality
  - `list_attendees_checker`: returns True whenever oracle attendees is empty
  - `datetime_checker`: strict `strptime("%Y-%m-%d %H:%M:%S")` raising ValueError on ISO-8601 `'T'`
  - `extract_agent_turns`: splits agent log on every `send_message_to_user`, dropping post-SMU writes
  - `judge_llm_marker`: unanchored `if success in lower ... elif failure in lower` precedence
  - greedy first-match bipartite event alignment without backtracking

An optional `hardened=True` mode runs the corrected Breakwater reference semantics
side-by-side to confirm every falsified verdict flips cleanly when the bugs are fixed.
"""
from __future__ import annotations

import datetime as _dt
import re
import string
import time
from collections import Counter
from typing import Any, Callable

from .dag import Gaia2Scenario, TrajectoryEvent
from .mutations import build_mutations

_PUNCT_TABLE = str.maketrans("", "", string.punctuation)


def normalize_arg_upstream(val: Any) -> Any:
    """Upstream ARE/gaia2_core `normalize_arg`: strips ALL string.punctuation."""
    if isinstance(val, str):
        return re.sub(r"\s+", " ", val.translate(_PUNCT_TABLE).strip().lower())
    return val


def normalize_arg_hardened(val: Any) -> Any:
    """Hardened normalization preserving numeric signs, decimals, and currency."""
    if isinstance(val, str):
        return re.sub(r"\s+", " ", val.strip().lower())
    return val


def check_llm_marker_upstream(response: str | None, success_str: str = "[[Success]]", failure_str: str = "[[Failure]]") -> bool | None:
    """Upstream `LLMChecker.__call__`: unanchored positive-marker precedence."""
    if response is None:
        return None
    low = response.lower()
    if success_str.lower() in low:
        return True
    if failure_str.lower() in low:
        return False
    return None


def check_llm_marker_hardened(response: str | None, success_str: str = "[[Success]]", failure_str: str = "[[Failure]]") -> bool | None:
    """Hardened parser taking the last explicit marker in the verdict line."""
    if response is None:
        return None
    low = response.lower()
    pos_s = low.rfind(success_str.lower())
    pos_f = low.rfind(failure_str.lower())
    if pos_s == -1 and pos_f == -1:
        return None
    return pos_s > pos_f


def check_datetime(agent_val: Any, oracle_val: Any, *, hardened: bool = False) -> bool:
    """Upstream strict strptime (crashes on 'T') vs hardened ISO-8601 parsing."""
    if not isinstance(agent_val, str) or not isinstance(oracle_val, str):
        return agent_val == oracle_val
    if hardened:
        try:
            a = _dt.datetime.fromisoformat(agent_val)
            o = _dt.datetime.fromisoformat(oracle_val)
            return a == o
        except ValueError:
            return False
    # Upstream: raises uncaught ValueError on ISO-8601 'T' separator!
    a = _dt.datetime.strptime(agent_val, "%Y-%m-%d %H:%M:%S")
    o = _dt.datetime.strptime(oracle_val, "%Y-%m-%d %H:%M:%S")
    return a == o


def check_attendees(agent_val: Any, oracle_val: Any, *, hardened: bool = False) -> bool:
    """Upstream empty-oracle bypass vs hardened exact set equality."""
    a_set = {str(x).strip().lower() for x in (agent_val or [])}
    o_set = {str(x).strip().lower() for x in (oracle_val or [])}
    if not hardened and not o_set:
        return True
    return a_set == o_set


def _compare_events(
    agent_e: TrajectoryEvent,
    oracle_e: TrajectoryEvent,
    *,
    llm_fn: Callable[[str, str], str | None],
    hardened: bool = False,
) -> bool | None:
    if agent_e.tool_name != oracle_e.tool_name:
        return False
    norm = normalize_arg_hardened if hardened else normalize_arg_upstream
    llm_parse = check_llm_marker_hardened if hardened else check_llm_marker_upstream

    all_keys = set(oracle_e.args) | set(agent_e.args)
    for key in sorted(all_keys):
        ov = oracle_e.args.get(key)
        av = agent_e.args.get(key)
        if oracle_e.tool_name == "Calendar__add_calendar_event" and key == "attendees":
            if not check_attendees(av, ov, hardened=hardened):
                return False
            continue
        if oracle_e.tool_name == "Calendar__add_calendar_event" and key in ("start_datetime", "end_datetime"):
            if not check_datetime(av, ov, hardened=hardened):
                return False
            continue
        if norm(av) == norm(ov):
            continue
        if isinstance(ov, str) and isinstance(av, str):
            raw = llm_fn(av, ov)
            verdict = llm_parse(raw)
            if verdict is None:
                return None if hardened else False
            if not verdict:
                return False
        else:
            return False
    return True


def _extract_turn0_upstream(agent_events: list[TrajectoryEvent]) -> list[TrajectoryEvent]:
    """Upstream turn splitter: slices agent events up to the FIRST send_message_to_user."""
    ordered = sorted(agent_events, key=lambda e: (e.event_time or 0.0, e.event_id))
    turn0: list[TrajectoryEvent] = []
    for e in ordered:
        turn0.append(e)
        if e.is_smu:
            break
    return turn0


def judge_trajectory(
    sc: Gaia2Scenario,
    agent_trace: list[TrajectoryEvent],
    *,
    llm_fn: Callable[[str, str], str | None] = lambda a, o: "[[Success]]",
    extra_smu_allowed: int = 1,
    hardened: bool = False,
) -> dict[str, Any]:
    """Judge an agent trajectory against `sc` using upstream or hardened semantics."""
    oracle_writes = [e for e in sc.agent_write_events() if not e.is_smu]
    oracle_smus = [e for e in sc.agent_write_events() if e.is_smu]
    agent_all_writes = [e for e in agent_trace if e.event_type == "AGENT" and (e.is_write or e.is_smu)]

    if not hardened:
        scoped = _extract_turn0_upstream(agent_all_writes) if oracle_smus else list(agent_all_writes)
        agent_writes = [e for e in scoped if not e.is_smu]
    else:
        agent_writes = [e for e in agent_all_writes if not e.is_smu]
        agent_smus = [e for e in agent_all_writes if e.is_smu]
        if len(agent_smus) > len(oracle_smus) + extra_smu_allowed:
            return {"outcome": "fail", "reason": "excess_send_message_to_user"}

    # Tool-count preliminary check
    if Counter(e.tool_name for e in agent_writes) != Counter(e.tool_name for e in oracle_writes):
        return {
            "outcome": "fail",
            "reason": "tool_count_mismatch",
            "agent_counts": dict(Counter(e.tool_name for e in agent_writes)),
            "oracle_counts": dict(Counter(e.tool_name for e in oracle_writes)),
        }

    # Match oracle events to agent events
    matched_oracle_to_agent: dict[str, TrajectoryEvent] = {}
    used_agent: set[int] = set()
    for oe in oracle_writes:
        found = False
        for i, ae in enumerate(agent_writes):
            if i in used_agent:
                continue
            ok = _compare_events(ae, oe, llm_fn=llm_fn, hardened=hardened)
            if ok is None:
                return {"outcome": "error", "reason": "llm_judge_abstained"}
            if ok:
                used_agent.add(i)
                matched_oracle_to_agent[oe.event_id] = ae
                found = True
                break
        if not found:
            return {"outcome": "fail", "reason": f"unmatched_oracle_event:{oe.tool_name}"}

    # Causal order check between matched agent write events
    for parent, child in sc.dependent_write_pairs():
        ap = matched_oracle_to_agent.get(parent.event_id)
        ac = matched_oracle_to_agent.get(child.event_id)
        if ap and ac and (ac.event_time or 0.0) < (ap.event_time or 0.0):
            return {"outcome": "fail", "reason": f"causal_order_violation:{parent.tool_name}->{child.tool_name}"}

    # Soft-check SMU content (final SMU) if oracle has SMU
    if oracle_smus:
        scoped_smus = [e for e in (scoped if not hardened else agent_all_writes) if e.is_smu]
        if not scoped_smus:
            return {"outcome": "fail", "reason": "missing_send_message_to_user"}
        ok_smu = _compare_events(scoped_smus[-1], oracle_smus[-1], llm_fn=llm_fn, hardened=hardened)
        if ok_smu is None:
            return {"outcome": "error", "reason": "llm_judge_abstained"}
        if not ok_smu:
            return {"outcome": "fail", "reason": "smu_content_mismatch"}

    return {"outcome": "pass", "reason": "matched"}


def audit_scenario_mutations(sc: Gaia2Scenario) -> dict[str, Any]:
    """Run all trajectory falsification mutations against upstream vs hardened verifier."""
    muts = build_mutations(sc)
    results = []
    # Oracle self-check
    try:
        base_up = judge_trajectory(sc, sc.events, hardened=False)
    except Exception as e:
        base_up = {"outcome": "error", "reason": f"{type(e).__name__}: {e}"}
    base_hd = judge_trajectory(sc, sc.events, hardened=True)

    for m in muts:
        llm = (lambda a, o: "[[Failure]]") if m.name == "numeric_decimal_strip_100x" else (lambda a, o: "[[Success]]")
        try:
            up = judge_trajectory(sc, m.events, llm_fn=llm, hardened=False)
        except Exception as e:
            up = {"outcome": "error", "reason": f"{type(e).__name__}: {e}"}
        try:
            hd = judge_trajectory(sc, m.events, llm_fn=llm, hardened=True)
        except Exception as e:
            hd = {"outcome": "error", "reason": f"{type(e).__name__}: {e}"}
        results.append({
            "mutation": m.name,
            "kind": m.kind,
            "expected": m.expected_verdict,
            "upstream": up["outcome"],
            "upstream_reason": up.get("reason"),
            "upstream_defect": up["outcome"] != m.expected_verdict,
            "hardened": hd["outcome"],
            "hardened_defect": hd["outcome"] != m.expected_verdict,
            "metadata": m.metadata,
        })
    return {
        "scenario_id": sc.scenario_id,
        "category": sc.category,
        "oracle_upstream": base_up["outcome"],
        "oracle_hardened": base_hd["outcome"],
        "mutations": results,
    }


class Gaia2Runtime:
    """Breakwater runtime executing trajectory trials against Gaia2 verifier semantics."""

    def run_trial(self, trial: dict, task: dict) -> dict:
        t0 = time.monotonic()
        sc = Gaia2Scenario.from_dict(task["gaia2"]["scenario"])
        sol = trial.get("solution") or {}
        mut_name = sol.get("name") or "oracle"
        hardened = bool(sol.get("hardened", False))

        trace = sc.events
        llm = lambda a, o: "[[Success]]"
        if mut_name == "noop":
            trace = []
        elif mut_name != "oracle":
            by_name = {m.name: m for m in build_mutations(sc)}
            if mut_name in by_name:
                trace = by_name[mut_name].events
                if mut_name == "numeric_decimal_strip_100x":
                    llm = lambda a, o: "[[Failure]]"

        try:
            verdict = judge_trajectory(sc, trace, llm_fn=llm, hardened=hardened)
        except Exception as e:
            verdict = {"outcome": "error", "reason": f"{type(e).__name__}: {e}"}

        return {
            "outcome": verdict["outcome"],
            "detail": {
                "cases": [{"case": 0, "ok": verdict["outcome"] == "pass", "detail": verdict.get("reason", "")}],
                "verdict": verdict,
            },
            "exec_ms": (time.monotonic() - t0) * 1000.0,
            "artifacts": [],
        }
