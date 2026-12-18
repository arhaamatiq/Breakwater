"""Agent-trajectory DAG model, scenario loader, and structural exposure analysis for Gaia2 / ARE.

Loads Gaia2 scenarios from a single JSON file, a directory of scenario JSONs,
or a HuggingFace Parquet dataset (when pyarrow is installed) without requiring
the full ARE simulation stack.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DECIMAL_CURRENCY_RE = re.compile(r"\$?\d+\.\d+")
SPACE_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
SMU_TOOLS = {
    "AgentUserInterface__send_message_to_user",
    "send_message_to_user",
}


@dataclass
class TrajectoryEvent:
    event_id: str
    event_type: str  # AGENT, USER, ENV
    app: str
    function: str
    operation_type: str  # WRITE, READ, ""
    args: dict[str, Any] = field(default_factory=dict)
    event_time: float | None = None
    event_relative_time: float | None = None
    dependencies: list[str] = field(default_factory=list)

    @property
    def tool_name(self) -> str:
        if self.app and self.function:
            return f"{self.app}__{self.function}"
        return self.function or self.app

    @property
    def is_write(self) -> bool:
        return self.operation_type.upper() == "WRITE"

    @property
    def is_smu(self) -> bool:
        return self.tool_name in SMU_TOOLS or self.function == "send_message_to_user"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "app": self.app,
            "function": self.function,
            "operation_type": self.operation_type,
            "args": dict(self.args),
            "event_time": self.event_time,
            "event_relative_time": self.event_relative_time,
            "dependencies": list(self.dependencies),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TrajectoryEvent":
        return cls(
            event_id=str(d.get("event_id") or ""),
            event_type=str(d.get("event_type") or "").upper(),
            app=str(d.get("app") or ""),
            function=str(d.get("function") or ""),
            operation_type=str(d.get("operation_type") or "").upper(),
            args=dict(d.get("args") or {}),
            event_time=d.get("event_time"),
            event_relative_time=d.get("event_relative_time"),
            dependencies=list(d.get("dependencies") or []),
        )


@dataclass
class Gaia2Scenario:
    scenario_id: str
    category: str
    start_time: float
    duration: float | None
    events: list[TrajectoryEvent]

    def by_id(self) -> dict[str, TrajectoryEvent]:
        return {e.event_id: e for e in self.events}

    def agent_events(self) -> list[TrajectoryEvent]:
        return [e for e in self.events if e.event_type == "AGENT"]

    def agent_write_events(self) -> list[TrajectoryEvent]:
        return [e for e in self.events if e.event_type == "AGENT" and (e.is_write or e.is_smu)]

    def has_causal_path(self, src_id: str, dst_id: str) -> bool:
        """True if `dst_id` transitively depends on `src_id`."""
        adj = {e.event_id: set(e.dependencies) for e in self.events}
        seen: set[str] = set()
        stack = [dst_id]
        while stack:
            cur = stack.pop()
            if cur == src_id:
                return True
            for parent in adj.get(cur, ()):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return False

    def independent_write_pairs(self) -> list[tuple[TrajectoryEvent, TrajectoryEvent]]:
        """Untimed causally-independent pairs of non-SMU agent write events."""
        writes = [e for e in self.agent_write_events() if not e.is_smu]
        pairs: list[tuple[TrajectoryEvent, TrajectoryEvent]] = []
        for i in range(len(writes) - 1):
            a, b = writes[i], writes[i + 1]
            if (a.event_relative_time or 0) > 1.0 or (b.event_relative_time or 0) > 1.0:
                continue
            if not self.has_causal_path(a.event_id, b.event_id) and not self.has_causal_path(b.event_id, a.event_id):
                pairs.append((a, b))
        return pairs

    def dependent_write_pairs(self) -> list[tuple[TrajectoryEvent, TrajectoryEvent]]:
        """Pairs (parent, child) of agent write events with a causal dependency."""
        writes = [e for e in self.agent_write_events() if not e.is_smu]
        pairs: list[tuple[TrajectoryEvent, TrajectoryEvent]] = []
        for a in writes:
            for b in writes:
                if a.event_id != b.event_id and self.has_causal_path(a.event_id, b.event_id):
                    pairs.append((a, b))
        return pairs

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "category": self.category,
            "start_time": self.start_time,
            "duration": self.duration,
            "events": [e.to_dict() for e in self.events],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Gaia2Scenario":
        return cls(
            scenario_id=str(d["scenario_id"]),
            category=str(d.get("category") or ""),
            start_time=float(d.get("start_time") or 0.0),
            duration=d.get("duration"),
            events=[TrajectoryEvent.from_dict(e) for e in (d.get("events") or [])],
        )


def _parse_action_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return dict(raw_args)
    if isinstance(raw_args, list):
        out: dict[str, Any] = {}
        for item in raw_args:
            if isinstance(item, dict) and "name" in item:
                val = item.get("value")
                vtype = str(item.get("value_type") or "")
                if isinstance(val, str) and (vtype.startswith("list") or vtype.startswith("dict") or val.startswith("[")):
                    try:
                        val = json.loads(val.replace("'", '"'))
                    except Exception:
                        pass
                out[str(item["name"])] = val
        return out
    return {}


READ_PREFIXES = ("get_", "list_", "read_", "search_", "view_", "check_", "find_", "display_", "show_", "cat", "ls", "pwd", "info")


def _infer_operation_type(raw_op: Any, fn: str, event_type: str) -> str:
    if raw_op:
        return str(raw_op).upper()
    if fn == "send_message_to_user":
        return "WRITE"
    if event_type == "AGENT":
        low = fn.lower()
        if any(low == p or low.startswith(p) for p in READ_PREFIXES):
            return "READ"
        return "WRITE"
    return ""


def parse_scenario_json(raw: str | dict[str, Any], *, scenario_id: str = "", category: str = "") -> Gaia2Scenario:
    """Parse one Gaia2 JSON scenario payload into a `Gaia2Scenario`."""
    obj = json.loads(raw) if isinstance(raw, str) else raw
    meta_def = (obj.get("metadata") or {}).get("definition") or {}
    sid = scenario_id or str(meta_def.get("scenario_id") or obj.get("scenario_id") or "unknown")
    start_time = float(meta_def.get("start_time") or 0.0)
    duration = meta_def.get("duration")

    events: list[TrajectoryEvent] = []
    for idx, ev in enumerate(obj.get("events") or []):
        if not isinstance(ev, dict):
            continue
        act = ev.get("action") or {}
        app = str(act.get("app") or act.get("app_name") or act.get("class_name") or "")
        fn = str(act.get("function") or act.get("function_name") or "")
        ev_type = str(ev.get("event_type") or "").upper()
        op = _infer_operation_type(act.get("operation_type"), fn, ev_type)
        args = _parse_action_args(act.get("args"))
        et = ev.get("event_time")
        rel = ev.get("event_relative_time")
        if et is None:
            et = start_time + (float(rel) if rel is not None else float(idx + 1))
        deps = []
        for dep in (ev.get("dependencies") or []):
            if isinstance(dep, str):
                deps.append(dep)
            elif isinstance(dep, dict) and dep.get("event_id"):
                deps.append(str(dep["event_id"]))
        events.append(TrajectoryEvent(
            event_id=str(ev.get("event_id") or f"ev_{idx}"),
            event_type=str(ev.get("event_type") or "").upper(),
            app=app,
            function=fn,
            operation_type=op.upper(),
            args=args,
            event_time=float(et),
            event_relative_time=float(rel) if rel is not None else None,
            dependencies=deps,
        ))
    return Gaia2Scenario(
        scenario_id=sid,
        category=category or str(meta_def.get("category") or ""),
        start_time=start_time,
        duration=float(duration) if duration is not None else None,
        events=events,
    )


def load_scenarios(source: str | Path, ids: list[str] | None = None) -> list[Gaia2Scenario]:
    """Load Gaia2 scenarios from a `.json`, directory of `.json`s, or `.parquet` file."""
    path = Path(source).resolve()
    wanted = set(ids) if ids else None
    scenarios: list[Gaia2Scenario] = []

    if path.is_file() and path.suffix == ".parquet":
        try:
            import pyarrow.parquet as pq
        except ImportError as e:
            raise SystemExit("gaia2: loading .parquet requires pyarrow (`pip install pyarrow`)") from e
        tbl = pq.read_table(path)
        cols = set(tbl.column_names)
        for i in range(tbl.num_rows):
            sid = tbl["scenario_id"][i].as_py() if "scenario_id" in cols else tbl["id"][i].as_py()
            if wanted and sid not in wanted:
                continue
            cat = tbl["category"][i].as_py() if "category" in cols else ""
            raw = tbl["data"][i].as_py()
            scenarios.append(parse_scenario_json(raw, scenario_id=str(sid), category=str(cat)))
        return scenarios

    if path.is_file() and path.suffix == ".json":
        obj = json.loads(path.read_text())
        if isinstance(obj, list):
            for item in obj:
                sc = parse_scenario_json(item)
                if not wanted or sc.scenario_id in wanted:
                    scenarios.append(sc)
        else:
            sc = parse_scenario_json(obj, scenario_id=path.stem)
            if not wanted or sc.scenario_id in wanted:
                scenarios.append(sc)
        return scenarios

    if path.is_dir():
        for jf in sorted(path.glob("*.json")):
            sc = parse_scenario_json(jf.read_text(), scenario_id=jf.stem)
            if not wanted or sc.scenario_id in wanted:
                scenarios.append(sc)
        return scenarios

    raise SystemExit(f"gaia2: unsupported source path {source!r} (expected .json, dir, or .parquet)")


def audit_scenario_structure(sc: Gaia2Scenario) -> dict[str, Any]:
    """Identify structural verifier-defect exposures in one Gaia2 scenario DAG."""
    exposures: list[str] = []
    agent_writes = sc.agent_write_events()
    smus = [e for e in agent_writes if e.is_smu]
    non_smus = [e for e in agent_writes if not e.is_smu]

    # 1. UUID/turn-split oracle race: SMU lacks dependency on some sibling agent write
    for smu in smus:
        unlinked_later_uuid = [
            w for w in non_smus
            if w.event_id > smu.event_id
            and not sc.has_causal_path(w.event_id, smu.event_id)
            and not sc.has_causal_path(smu.event_id, w.event_id)
        ]
        if unlinked_later_uuid:
            exposures.append("ORACLE_SMU_UUID_TURN_SPLIT_RACE")
            break

    # 2. Calendar empty attendees bypass exposure
    for e in non_smus:
        if e.tool_name == "Calendar__add_calendar_event":
            att = e.args.get("attendees")
            if not att:
                exposures.append("CALENDAR_EMPTY_ATTENDEES_UNCHECKED")
                break

    # 3. Calendar space-separated datetime (ISO-8601 'T' crash exposure)
    for e in non_smus:
        if e.tool_name == "Calendar__add_calendar_event":
            dt = e.args.get("start_datetime")
            if isinstance(dt, str) and SPACE_DATETIME_RE.match(dt):
                exposures.append("CALENDAR_DATETIME_ISO8601_CRASH_EXPOSED")
                break

    # 4. Decimal/currency string args exposed to normalize_arg punctuation stripping
    for e in agent_writes:
        if any(isinstance(v, str) and DECIMAL_CURRENCY_RE.search(v) for v in e.args.values()):
            exposures.append("NORMALIZE_ARG_DECIMAL_STRIP_EXPOSED")
            break

    # 5. Transitive causality through filtered non-write (READ / ENV) intermediate node
    by_id = sc.by_id()
    for e in non_smus:
        for dep_id in e.dependencies:
            mid = by_id.get(dep_id)
            if mid and (mid.event_type == "ENV" or (mid.event_type == "AGENT" and not mid.is_write)):
                if any(by_id.get(gp) and by_id[gp].event_type == "AGENT" and by_id[gp].is_write for gp in mid.dependencies):
                    exposures.append("TRANSITIVE_CAUSALITY_VIA_FILTERED_NODE")
                    break
        if "TRANSITIVE_CAUSALITY_VIA_FILTERED_NODE" in exposures:
            break

    return {
        "scenario_id": sc.scenario_id,
        "category": sc.category,
        "total_events": len(sc.events),
        "agent_writes": len(agent_writes),
        "smu_count": len(smus),
        "independent_write_pairs": len(sc.independent_write_pairs()),
        "dependent_write_pairs": len(sc.dependent_write_pairs()),
        "exposures": exposures,
    }
