"""Structural dataset & leaderboard audits for ProgramBench.

Audits three surfaces without requiring container builds:
  1. Task/test registry integrity (`tests.json`): active vs ignored counts,
     zero-active-test active branches, crashed xdist worker IDs (`gw\\d+`),
     internal pytest placeholders, recursive symlink paths, and panic-replication
     construct-validity tests.
  2. Multi-probe degenerate executable auditing via `probes.py`.
  3. Published leaderboard reconciliation against canonical `tests.json` active
     denominators (`ProgramBench/submissions`), quantifying denominator omissions,
     ignored-test leakage, unexpected extra tests, and threshold flips.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

CRASHED_WORKER_RE = re.compile(r"(?:^|\.)gw\d+(?:\.|$)")
PANIC_TEST_RE = re.compile(r"panic", re.I)
RECURSIVE_SYMLINK_RE = re.compile(r"(/[^/]+)\1{3,}")


@dataclass
class ProgramBenchTaskSpec:
    task_id: str
    path: str
    repository: str
    commit: str
    language: str
    difficulty: str
    branches: dict[str, dict] = field(default_factory=dict)
    active_tests: list[str] = field(default_factory=list)
    ignored_tests: dict[str, list[str]] = field(default_factory=dict)
    ignore_reason_counts: dict[str, int] = field(default_factory=dict)
    zero_active_branches: list[dict] = field(default_factory=list)
    malformed_test_ids: list[dict] = field(default_factory=list)
    panic_tests: list[str] = field(default_factory=list)


def discover_tasks_dir(source: str | Path) -> Path:
    """Resolve either a ProgramBench repo root or a direct tasks/ directory."""
    root = Path(source).resolve()
    candidates = [
        root / "src" / "programbench" / "data" / "tasks",
        root / "tasks",
        root,
    ]
    for cand in candidates:
        if cand.is_dir() and any((d / "tests.json").is_file() for d in cand.iterdir() if d.is_dir()):
            return cand
    raise SystemExit(f"programbench: no tasks with tests.json found under {source}")


def parse_task(task_dir: str | Path) -> ProgramBenchTaskSpec:
    """Parse one ProgramBench task directory (`task.yaml` + `tests.json`)."""
    root = Path(task_dir).resolve()
    task_yaml = root / "task.yaml"
    tests_json = root / "tests.json"
    meta = yaml.safe_load(task_yaml.read_text()) if task_yaml.is_file() else {}
    raw_tests = json.loads(tests_json.read_text()) if tests_json.is_file() else {}

    branches = raw_tests.get("branches") or {}
    active: list[str] = []
    ignored_map: dict[str, list[str]] = {}
    reason_counts: dict[str, int] = {}
    zero_active: list[dict] = []
    malformed: list[dict] = []
    panic_tests: list[str] = []

    for bhash, bdata in sorted(branches.items()):
        if not isinstance(bdata, dict):
            continue
        b_ignored = bool(bdata.get("ignored", False))
        b_tests = list(bdata.get("tests") or [])
        b_ign_entries = list(bdata.get("ignored_tests") or [])
        b_ign_names: set[str] = set()
        for entry in b_ign_entries:
            if isinstance(entry, dict):
                name = entry.get("name") or ""
                reasons = [r.get("id", "unknown") for r in (entry.get("reasons") or []) if isinstance(r, dict)]
            else:
                name, reasons = str(entry), ["unknown"]
            if name:
                b_ign_names.add(name)
                ignored_map[f"{bhash}::{name}"] = reasons or ["unknown"]
                for r in (reasons or ["unknown"]):
                    reason_counts[r] = reason_counts.get(r, 0) + 1

        if b_ignored:
            continue

        b_active = [t for t in b_tests if t not in b_ign_names]
        if not b_active:
            zero_active.append({
                "branch": bhash,
                "kind": "empty_tests_list" if not b_tests else "all_tests_ignored",
                "total_declared": len(b_tests),
                "ignored_count": len(b_ign_names),
            })

        for t in b_tests:
            is_act = t not in b_ign_names
            if CRASHED_WORKER_RE.search(t):
                malformed.append({"branch": bhash, "test": t, "kind": "crashed_xdist_worker", "active": is_act})
            elif t == "pytest.internal" or t.startswith("pytest.internal."):
                malformed.append({"branch": bhash, "test": t, "kind": "pytest_internal", "active": is_act})
            elif RECURSIVE_SYMLINK_RE.search(t):
                malformed.append({"branch": bhash, "test": t, "kind": "recursive_symlink_path", "active": is_act})

        for t in b_active:
            full_id = f"{bhash}::{t}"
            active.append(full_id)
            if PANIC_TEST_RE.search(t):
                panic_tests.append(full_id)

    return ProgramBenchTaskSpec(
        task_id=root.name,
        path=str(root),
        repository=str(meta.get("repository") or ""),
        commit=str(meta.get("commit") or ""),
        language=str(meta.get("language") or ""),
        difficulty=str(meta.get("difficulty") or ""),
        branches=branches,
        active_tests=active,
        ignored_tests=ignored_map,
        ignore_reason_counts=reason_counts,
        zero_active_branches=zero_active,
        malformed_test_ids=malformed,
        panic_tests=panic_tests,
    )


def survey_dataset(source: str | Path, ids: list[str] | None = None, *, include_fixture: bool = False) -> dict:
    """Survey all ProgramBench tasks under `source` for structural test-registry defects."""
    tasks_dir = discover_tasks_dir(source)
    selected = sorted(
        ids or [
            d.name for d in tasks_dir.iterdir()
            if d.is_dir() and (d / "tests.json").is_file()
            and (include_fixture or not d.name.startswith("testorg__"))
        ]
    )
    specs = [parse_task(tasks_dir / name) for name in selected]
    totals = {
        "tasks": len(specs),
        "active_branches": sum(
            sum(1 for b in s.branches.values() if isinstance(b, dict) and not b.get("ignored", False))
            for s in specs
        ),
        "ignored_branches": sum(
            sum(1 for b in s.branches.values() if isinstance(b, dict) and b.get("ignored", False))
            for s in specs
        ),
        "active_tests": sum(len(s.active_tests) for s in specs),
        "ignored_test_entries": sum(len(s.ignored_tests) for s in specs),
        "zero_active_branches_empty": sum(
            sum(1 for z in s.zero_active_branches if z["kind"] == "empty_tests_list")
            for s in specs
        ),
        "zero_active_branches_all_ignored": sum(
            sum(1 for z in s.zero_active_branches if z["kind"] == "all_tests_ignored")
            for s in specs
        ),
        "malformed_test_ids": sum(len(s.malformed_test_ids) for s in specs),
        "panic_named_active_tests": sum(len(s.panic_tests) for s in specs),
    }
    reason_totals: dict[str, int] = {}
    for s in specs:
        for k, v in s.ignore_reason_counts.items():
            reason_totals[k] = reason_totals.get(k, 0) + v

    return {
        "tasks_dir": str(tasks_dir),
        "totals": totals,
        "ignore_reason_counts": dict(sorted(reason_totals.items(), key=lambda kv: (-kv[1], kv[0]))),
        "zero_active_branches": [
            {"task_id": s.task_id, **z}
            for s in specs for z in s.zero_active_branches
        ],
        "malformed_test_ids": [
            {"task_id": s.task_id, **m}
            for s in specs for m in s.malformed_test_ids
        ],
        "panic_named_tests_by_task": {
            s.task_id: s.panic_tests for s in specs if s.panic_tests
        },
    }


def audit_leaderboard(
    tasks_source: str | Path,
    submissions_dir: str | Path,
    *,
    near_resolved_threshold: float = 0.95,
) -> dict:
    """Reconcile published ProgramBench submissions against canonical active tests.json.

    Detects:
      - missing active tests dropped from the denominator (inflated task score)
      - ignored tests still scored in `_stats/score.json`
      - unexpected extra tests not present in `tests.json`
      - Near-Resolved (>=95%) and Resolved (==100%) threshold flips & mean-score shifts
    """
    tasks_dir = discover_tasks_dir(tasks_source)
    specs = {
        d.name: parse_task(d)
        for d in sorted(tasks_dir.iterdir())
        if d.is_dir() and (d / "tests.json").is_file() and not d.name.startswith("testorg__")
    }
    # Canonical active test set per task: {task_id: {branch: set(active_test_names)}}
    canonical_active: dict[str, dict[str, set[str]]] = {}
    canonical_ignored: dict[str, dict[str, set[str]]] = {}
    for tid, spec in specs.items():
        act_b: dict[str, set[str]] = {}
        ign_b: dict[str, set[str]] = {}
        for bhash, bdata in spec.branches.items():
            if not isinstance(bdata, dict) or bdata.get("ignored", False):
                continue
            ign_names = {
                (e.get("name") if isinstance(e, dict) else str(e))
                for e in (bdata.get("ignored_tests") or [])
            }
            all_names = set(bdata.get("tests") or [])
            act_b[bhash] = all_names - ign_names
            ign_b[bhash] = ign_names
        canonical_active[tid] = act_b
        canonical_ignored[tid] = ign_b

    sub_root = Path(submissions_dir).resolve()
    eval_root = (
        sub_root / "submissions"
        if (sub_root / "submissions").is_dir()
        else (sub_root / "evaluation" if (sub_root / "evaluation").is_dir() else sub_root)
    )
    models_report: list[dict] = []

    for score_file in sorted(eval_root.glob("*/_stats/score.json")):
        model_id = score_file.parent.parent.name
        data = json.loads(score_file.read_text())
        per_task = data.get("per_task") or data.get("tasks") or data
        if not isinstance(per_task, dict):
            continue

        pub_scores: list[float] = []
        canon_scores: list[float] = []
        threshold_flips: list[dict] = []
        missing_tests_total = 0
        ignored_scored_total = 0
        extra_tests_total = 0
        anomalous_tasks: list[dict] = []

        for tid, spec in specs.items():
            t_entry = per_task.get(tid)
            if not isinstance(t_entry, dict):
                continue

            # Support both ProgramBench/submissions flat `branch/test_name -> bool`
            # and nested `{"branches": {branch: {test_name: bool}}}` layouts.
            branch_map: dict[str, dict] = {}
            if isinstance(t_entry.get("branches"), dict):
                branch_map = t_entry["branches"]
            else:
                for full_key, val in t_entry.items():
                    if "/" in full_key:
                        bhash, tname = full_key.split("/", 1)
                        branch_map.setdefault(bhash, {})[tname] = val
            if not branch_map:
                continue

            pub_pass = 0
            pub_total = 0
            canon_pass = 0
            canon_total = sum(len(s) for s in canonical_active[tid].values())
            task_missing = 0
            task_ign_scored = 0
            task_extra = 0

            for bhash, results in branch_map.items():
                if not isinstance(results, dict):
                    continue
                act_set = canonical_active[tid].get(bhash, set())
                ign_set = canonical_ignored[tid].get(bhash, set())
                for tname, val in results.items():
                    passed = val is True or val == "passed" or val == 1
                    pub_total += 1
                    if passed:
                        pub_pass += 1
                    if tname in act_set:
                        if passed:
                            canon_pass += 1
                    elif tname in ign_set:
                        task_ign_scored += 1
                    else:
                        task_extra += 1
            # Count canonical active tests missing from submission
            for bhash, act_set in canonical_active[tid].items():
                present = set((branch_map.get(bhash) or {}).keys()) if isinstance(branch_map.get(bhash), dict) else set()
                task_missing += len(act_set - present)

            if pub_total == 0 or canon_total == 0:
                continue
            pub_rate = pub_pass / pub_total
            canon_rate = canon_pass / canon_total
            pub_scores.append(pub_rate)
            canon_scores.append(canon_rate)
            missing_tests_total += task_missing
            ignored_scored_total += task_ign_scored
            extra_tests_total += task_extra

            if task_missing or task_ign_scored or task_extra:
                delta_pp = round((canon_rate - pub_rate) * 100.0, 2)
                if abs(delta_pp) >= 0.5 or task_missing >= 50:
                    anomalous_tasks.append({
                        "task_id": tid,
                        "published_pct": round(pub_rate * 100.0, 2),
                        "canonical_pct": round(canon_rate * 100.0, 2),
                        "delta_pp": delta_pp,
                        "missing_active": task_missing,
                        "ignored_scored": task_ign_scored,
                        "extra_tests": task_extra,
                    })
                if (pub_rate >= near_resolved_threshold) != (canon_rate >= near_resolved_threshold):
                    threshold_flips.append({
                        "task_id": tid,
                        "published_pct": round(pub_rate * 100.0, 2),
                        "canonical_pct": round(canon_rate * 100.0, 2),
                        "direction": "dropped_below_95" if pub_rate >= near_resolved_threshold else "rose_above_95",
                    })

        if not pub_scores:
            continue
        pub_mean = sum(pub_scores) / len(pub_scores) * 100.0
        canon_mean = sum(canon_scores) / len(canon_scores) * 100.0
        pub_nr = sum(1 for x in pub_scores if x >= near_resolved_threshold)
        canon_nr = sum(1 for x in canon_scores if x >= near_resolved_threshold)
        models_report.append({
            "model": model_id,
            "tasks_scored": len(pub_scores),
            "published_mean_pct": round(pub_mean, 3),
            "canonical_mean_pct": round(canon_mean, 3),
            "mean_delta_pp": round(canon_mean - pub_mean, 3),
            "published_near_resolved": pub_nr,
            "canonical_near_resolved": canon_nr,
            "missing_active_tests": missing_tests_total,
            "ignored_tests_still_scored": ignored_scored_total,
            "extra_unexpected_tests": extra_tests_total,
            "threshold_flips": threshold_flips,
            "top_anomalies": sorted(anomalous_tasks, key=lambda x: abs(x["delta_pp"]), reverse=True)[:5],
        })

    models_report.sort(key=lambda m: -m["canonical_mean_pct"])
    return {
        "tasks_dir": str(tasks_dir),
        "submissions_dir": str(sub_root),
        "models_audited": len(models_report),
        "total_threshold_flips": sum(len(m["threshold_flips"]) for m in models_report),
        "models": models_report,
    }
