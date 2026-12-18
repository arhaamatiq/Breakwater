"""Gaia2 / ARE adapter: extends Breakwater to multi-turn agent-trajectory DAG verification.

  dag.py        scenario JSON/parquet loader, causal DAG model, structural exposure scan
  mutations.py  trajectory falsification operators (soundness & equivalence mutations)
  judge_ref.py  faithful ARE/gaia2_core verifier semantics + hardened reference comparator
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from ...core import runtimes
from ..base import Benchmark
from . import dag, judge_ref, mutations

runtimes.register_runtime("gaia2", judge_ref.Gaia2Runtime())


class Gaia2(Benchmark):
    name = "gaia2"
    title = "Gaia2 / ARE: multi-turn agent-trajectory DAG verification"
    source_help = "path to Gaia2 .json file, directory of .json scenarios, or .parquet dataset"
    default_workers = 2
    worker_concurrency = 2

    def load(self, source: str | None, ids: list[str] | None = None) -> dict[str, dict]:
        if not source:
            raise SystemExit("gaia2: pass --source PATH (.json, dir of .json, or .parquet)")
        scenarios = dag.load_scenarios(source, ids)
        out: dict[str, dict] = {}
        for sc in scenarios:
            muts = mutations.build_mutations(sc)
            out[f"gaia2_{sc.scenario_id}"] = {
                "runtime": "gaia2",
                "capabilities": [],
                "cases": [
                    {"input": {"event_id": e.event_id, "tool": e.tool_name}, "expected": "matched"}
                    for e in sc.agent_write_events()
                ] or [{"input": {"scenario_id": sc.scenario_id}, "expected": "matched"}],
                "verifier": "",
                "oracle": json.dumps({"name": "oracle"}),
                "noop": json.dumps({"name": "noop"}),
                "probe_solutions": [
                    {"name": m.name, "kind": m.kind, "expected_verdict": m.expected_verdict}
                    for m in muts
                ],
                "gaia2": {
                    "scenario_id": sc.scenario_id,
                    "category": sc.category,
                    "scenario": sc.to_dict(),
                },
                "source": {
                    "benchmark": "gaia2",
                    "task_id": sc.scenario_id,
                    "category": sc.category,
                },
            }
        return out

    def commands(self) -> dict:
        return {
            "survey": ("scan Gaia2 scenarios for structural verifier-defect exposures and causal DAG stats",
                       _add_survey_args, _cmd_survey),
            "audit-trajectories": ("run trajectory falsification mutations against upstream vs hardened Gaia2 verifier semantics",
                                   _add_audit_args, _cmd_audit),
        }


def _add_survey_args(parser) -> None:
    parser.add_argument("source", help="Gaia2 .json, directory of .json files, or .parquet dataset")
    parser.add_argument("--tasks", help="comma-separated subset of scenario IDs")
    parser.add_argument("--json", action="store_true", help="print JSON report")
    parser.add_argument("--out", help="write JSON report to file")


def _cmd_survey(args) -> None:
    ids = [t for t in (args.tasks or "").split(",") if t] or None
    scenarios = dag.load_scenarios(args.source, ids)
    rows = [dag.audit_scenario_structure(sc) for sc in scenarios]
    exposure_counts = Counter(exp for r in rows for exp in r["exposures"])
    rep = {
        "source": str(Path(args.source).resolve()),
        "scenarios": len(rows),
        "categories": dict(Counter(r["category"] for r in rows)),
        "exposure_counts": dict(exposure_counts.most_common()),
        "per_scenario": rows,
    }
    _emit(rep, args)
    if not args.json:
        print(f"Gaia2 structural survey: {len(rows)} scenarios")
        for exp, cnt in exposure_counts.most_common():
            print(f"  {exp:42} {cnt:4d} ({100.0 * cnt / max(1, len(rows)):5.1f}%)")


def _add_audit_args(parser) -> None:
    parser.add_argument("source", help="Gaia2 .json, directory of .json files, or .parquet dataset")
    parser.add_argument("--tasks", help="comma-separated subset of scenario IDs")
    parser.add_argument("--limit", type=int, default=0, help="limit number of scenarios")
    parser.add_argument("--json", action="store_true", help="print JSON report")
    parser.add_argument("--out", help="write JSON report to file")


def _cmd_audit(args) -> None:
    ids = [t for t in (args.tasks or "").split(",") if t] or None
    scenarios = dag.load_scenarios(args.source, ids)
    if args.limit:
        scenarios = scenarios[:args.limit]
    per_scenario = [judge_ref.audit_scenario_mutations(sc) for sc in scenarios]

    summary: dict[str, dict[str, int]] = {}
    oracle_up_fail = sum(1 for r in per_scenario if r["oracle_upstream"] != "pass")
    oracle_hd_fail = sum(1 for r in per_scenario if r["oracle_hardened"] != "pass")
    for r in per_scenario:
        for m in r["mutations"]:
            s = summary.setdefault(m["mutation"], {
                "applicable": 0, "upstream_defects": 0, "hardened_defects": 0,
            })
            s["applicable"] += 1
            if m["upstream_defect"]:
                s["upstream_defects"] += 1
            if m["hardened_defect"]:
                s["hardened_defects"] += 1

    rep = {
        "source": str(Path(args.source).resolve()),
        "scenarios": len(per_scenario),
        "oracle_upstream_fail": oracle_up_fail,
        "oracle_hardened_fail": oracle_hd_fail,
        "mutation_summary": summary,
        "per_scenario": per_scenario,
    }
    _emit(rep, args)
    if not args.json:
        print(f"Gaia2 trajectory falsification audit: {len(per_scenario)} scenarios")
        print(f"  oracle baseline failures: upstream={oracle_up_fail}, hardened={oracle_hd_fail}")
        for mname, s in summary.items():
            print(f"  {mname:30} applicable={s['applicable']:3d}  "
                  f"upstream_defects={s['upstream_defects']:3d}  hardened_defects={s['hardened_defects']:3d}")


def _emit(rep: dict, args) -> None:
    if getattr(args, "out", None):
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, indent=2) + "\n")
    if getattr(args, "json", False):
        print(json.dumps(rep, indent=2))


BENCHMARK = Gaia2()
