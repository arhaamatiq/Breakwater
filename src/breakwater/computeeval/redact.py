"""Public copies of a run's raw result files.

`results.jsonl.gz`, `superseded_results*.jsonl.gz` and `survivors.json` quote
the NVIDIA dataset: nvcc warnings print solution lines, test output prints test
inputs and expected values, assertion messages print test source, mutant notes
quote the changed expression. Those files stay local (.gitignore). This writes
`*.public.*` copies next to them that keep every field the report's numbers are
computed from (trial ids, outcomes, phases, exit codes, timings, sanitizer
status and counts, oracle tiers and verdicts) and drop the text that comes from
the dataset or from running its tests.
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

# survivors.json: keys whose values are ours (ids, enums, numbers); anything else is dropped
SURVIVOR_KEYS = {
    "task", "group", "op", "mutant", "line", "trial", "confirmed", "class", "flaky", "evidence",
    "precision_only", "differential", "nosan", "san", "san_status", "passed", "failed", "invalid",
    "tier", "control", "variant", "verdict", "why", "deterministic_ref", "record", "bytes",
    "sampled_stride", "words_differing_in_sample", "max_rel_err", "ref_noise", "tolerance",
    "records_differing", "worst_rel_err", "phase", "ref_passed", "mut_passed", "reason",
}
SAFE_REASON = re.compile(r"^(memcheck|racecheck|synccheck|initcheck)?:? ?(sanitizer reported \d+ error\(s\) or warning\(s\)"
                         r"|sanitizer run timed out|sanitized workload exited with code -?\d+"
                         r"|sanitizer log has no recognized completion summary|clean.*)$")
CASE_DETAIL = {"passed", "test", "build", "sanitizer", "sanitizer_invalid_passed", "source_refs", "validation"}


def _survivor(o, key=None):
    if isinstance(o, dict):
        return {k: _survivor(v, k) for k, v in o.items() if k in SURVIVOR_KEYS or key in ("san_status",)}
    if isinstance(o, list):
        return [_survivor(v, key) for v in o]
    if isinstance(o, str) and key == "reason" and not SAFE_REASON.match(o):
        return "redacted"
    return o


def _row(r: dict) -> dict:
    d = r.get("detail") or {}
    out = {k: r[k] for k in ("trial_id", "experiment_id", "task_id", "state", "attempts", "attempt",
                             "lease_epoch", "stale_submission", "outcome", "exec_ms", "t_worker",
                             "worker_id", "submitted_at", "superseded_reason") if k in r}
    if r.get("last_error"):
        out["last_error"] = r["last_error"].split(": b'")[0].split("\n")[0][:200]
    if not d:
        out["detail"] = d
        return out
    san = d.get("sanitizer")
    if san:
        san = {"status": san.get("status"), "reason": san.get("reason"),
               "tools": [{k: t.get(k) for k in ("tool", "status", "reason", "return_code", "timed_out",
                                                 "wall_seconds")} for t in san.get("tools") or []]}
    out["detail"] = {
        **{k: d.get(k) for k in ("phase", "passed", "skipped", "wall_s", "label", "env")},
        "d2h": d["d2h"] and {k: d["d2h"].get(k) for k in ("bytes", "records", "blob")},
        "cases": [{"case": c.get("case"), "ok": c.get("ok"),
                   "detail": c.get("detail") if c.get("detail") in CASE_DETAIL else "redacted"}
                  for c in d.get("cases") or []],
        "commands": [{k: c.get(k) for k in ("tag", "exit", "seconds", "timed_out", "timeout_s")}
                     for c in d.get("commands") or []],
        "sanitizer": san,
    }
    return out


def _rows(path: Path):
    with gzip.open(path, "rt") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                yield json.loads(line, strict=False)
            except ValueError:
                # superseded rows written with double-escaped quotes inside the output tails
                yield json.loads(line.replace('\\\\"', '\\"'), strict=False)


def public_name(p: Path) -> Path:
    name = p.name
    for ext in (".jsonl.gz", ".json"):
        if name.endswith(ext):
            return p.with_name(name[: -len(ext)] + ".public" + ext)
    raise ValueError(p)


def write(out: Path) -> list[Path]:
    """Write the public copies for the run directory `out`; returns the files written."""
    out = Path(out)
    written = []
    for p in sorted(out.glob("results.jsonl.gz")) + sorted(out.glob("superseded_results*.jsonl.gz")):
        if ".public." in p.name:
            continue
        dst = public_name(p)
        with gzip.GzipFile(dst, "wb", mtime=0) as g:
            for r in _rows(p):
                g.write((json.dumps(_row(r), sort_keys=True) + "\n").encode())
        written.append(dst)
    s = out / "survivors.json"
    if s.exists():
        dst = public_name(s)
        dst.write_text(json.dumps(_survivor(json.loads(s.read_text())), indent=1) + "\n")
        written.append(dst)
    return written


if __name__ == "__main__":
    import sys
    for p in write(Path(sys.argv[1])):
        print(p)
