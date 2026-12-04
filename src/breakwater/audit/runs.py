"""Run directories: where an audit writes, and how to find it again.

Every audit, whatever the benchmark, writes one directory:

    <root>/<benchmark>/<run-id>/
        run.json        benchmark, method, arguments, pins, start/end times
        findings.json   one summary record per finding
        report.md       the readable report
        receipts/       one replayable evidence file per finding
        ...             anything else the benchmark's adapter adds

<root> is $BW_RUNS, or ./runs. Run output is not meant to be committed. A run
worth publishing is copied (or written with --out) into studies/.

`breakwater report --run latest` and `breakwater replay <finding-id>` resolve
through the functions here, so they work the same for every benchmark.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

RUN_FILE = "run.json"
FINDINGS_FILE = "findings.json"
REPORT_FILE = "report.md"
RECEIPTS_DIR = "receipts"
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO", "NONE"]
# arguments that say where a run was made, not what it measured: a published
# run.json should not carry a host address or a local path
LOCAL_ARGS = ("out", "ssh", "key")


def root() -> Path:
    return Path(os.environ.get("BW_RUNS") or "runs")


def search_roots() -> list[Path]:
    """Where receipts are looked up by id: run output, then published studies."""
    return [root(), Path("studies")]


def _version() -> str:
    try:
        return metadata.version("breakwater")
    except metadata.PackageNotFoundError:
        return "unknown"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def finding_id(benchmark: str, task_id: str, klass: str, evidence) -> str:
    """Short stable id: the same finding on the same evidence gets the same id."""
    blob = json.dumps([benchmark, task_id, klass, evidence], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


@dataclass
class Run:
    benchmark: str
    run_id: str
    dir: Path
    method: str = "audit"
    args: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    pool: object = None           # asyncpg pool while the audit is running
    log: object = print
    scratch: dict = field(default_factory=dict)   # adapter state for this run; not saved

    @classmethod
    def create(cls, benchmark: str, run_id: str | None = None, out: str | os.PathLike | None = None,
               method: str = "audit", args: dict | None = None, log=print) -> "Run":
        run_id = run_id or new_run_id()
        d = Path(out) if out else root() / benchmark / run_id
        d.mkdir(parents=True, exist_ok=True)
        run = cls(benchmark, run_id, d, method, dict(args or {}), log=log)
        prior = _read(d / RUN_FILE) or {}
        run.meta = {"benchmark": benchmark, "run_id": run_id, "method": method,
                    "breakwater": _version(),
                    "args": {k: v for k, v in run.args.items() if k not in LOCAL_ARGS},
                    "started": prior.get("started") or _now(), "finished": None,
                    "pins": prior.get("pins") or {}}
        run.save()
        return run

    @classmethod
    def load(cls, run_dir: str | os.PathLike) -> "Run":
        d = Path(run_dir)
        meta = _read(d / RUN_FILE)
        if meta is None:
            raise SystemExit(f"{d} is not a run directory (no {RUN_FILE})")
        run = cls(meta["benchmark"], meta["run_id"], d, meta.get("method", "audit"),
                  meta.get("args") or {}, meta)
        run.findings = _read(d / FINDINGS_FILE) or []
        return run

    def pin(self, **pins) -> None:
        """Record what the run was pinned to (commits, dataset revisions, images)."""
        self.meta.setdefault("pins", {}).update(pins)

    def add_finding(self, *, task_id: str, klass: str, severity: str, title: str, claim: str,
                    receipt: str | None = None, id: str | None = None, **extra) -> dict:
        rec = {"id": id or finding_id(self.benchmark, task_id, klass, extra),
               "benchmark": self.benchmark, "task_id": task_id, "class": klass,
               "severity": severity, "title": title, "claim": claim, "receipt": receipt, **extra}
        self.findings = [f for f in self.findings if f["id"] != rec["id"]] + [rec]
        return rec

    def save(self, finished: bool = False) -> None:
        if finished:
            self.meta["finished"] = _now()
        self.meta["findings"] = len(self.findings)
        _write(self.dir / RUN_FILE, self.meta)
        if self.findings or (self.dir / FINDINGS_FILE).exists():
            order = {s: i for i, s in enumerate(SEVERITIES)}
            self.findings.sort(key=lambda f: (order.get(f["severity"], 99), f["task_id"], f["class"]))
            _write(self.dir / FINDINGS_FILE, self.findings)


def _read(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, default=str) + "\n")


def list_runs(benchmark: str | None = None, base: Path | None = None) -> list[dict]:
    """Known runs, newest first."""
    out = []
    for run_file in sorted((base or root()).glob(f"*/*/{RUN_FILE}")):
        meta = _read(run_file)
        if meta and (benchmark is None or meta.get("benchmark") == benchmark):
            out.append({**meta, "dir": str(run_file.parent), "mtime": run_file.stat().st_mtime})
    return sorted(out, key=lambda m: m["mtime"], reverse=True)


def resolve(ref: str, benchmark: str | None = None) -> Path:
    """A run directory from 'latest', a run id, or a path."""
    if ref != "latest" and (Path(ref) / RUN_FILE).exists():
        return Path(ref)
    known = list_runs(benchmark)
    if ref == "latest":
        if not known:
            raise SystemExit(f"no runs under {root()}" + (f" for {benchmark}" if benchmark else ""))
        return Path(known[0]["dir"])
    hits = [m for m in known if m["run_id"] == ref]
    if not hits:
        raise SystemExit(f"no run '{ref}' under {root()} (see `breakwater runs`)")
    if len(hits) > 1 and benchmark is None:
        names = sorted(m["benchmark"] for m in hits)
        raise SystemExit(f"run id '{ref}' exists for {names}; pass --benchmark")
    return Path(hits[0]["dir"])


def receipt_ids(rec: dict) -> list[str]:
    return [str(rec[k]) for k in ("id", "receipt_id") if rec.get(k)]


def find_receipt(ref: str) -> Path:
    """A receipt file from a path or a finding id (a unique prefix is enough).
    Ids are looked up under the runs root, under studies/, and in ./receipts,
    so the command a report prints also works from inside its own directory."""
    if os.path.isfile(ref):
        return Path(ref)
    found = {}                                    # path -> the full id it matched
    globs = [(base, f"**/{RECEIPTS_DIR}/**/*.json") for base in search_roots()]
    for base, pattern in globs + [(Path(RECEIPTS_DIR), "**/*.json")]:
        for path in sorted(base.glob(pattern)):
            rec = _read(path)
            for i in receipt_ids(rec) if isinstance(rec, dict) else []:
                if i.startswith(ref):
                    found.setdefault(path.resolve(), (i, path))
    if not found:
        where = ", ".join(str(b) for b in search_roots())
        raise SystemExit(f"no receipt file or finding id '{ref}' (searched {where}, ./{RECEIPTS_DIR})")
    hits = list(found.values())
    if len({i for i, _ in hits}) > 1:
        raise SystemExit(f"finding id '{ref}' matches {len(hits)} receipts:\n  "
                         + "\n  ".join(str(path) for _, path in hits[:10]))
    return hits[0][1]     # an id names its evidence: the same finding kept by two runs replays the same


def render(run: Run, sections: list[str] | None = None) -> str:
    """The standard report: header, pins, findings table, then adapter sections."""
    m = run.meta
    lines = [f"# {run.benchmark} audit, run {run.run_id}", "",
             f"Method: {m.get('method', 'audit')}. Started {m.get('started')}, "
             f"finished {m.get('finished') or 'not finished'}. Breakwater {m.get('breakwater')}.", ""]
    if m.get("pins"):
        lines += ["## Pinned inputs", "", "| what | value |", "|---|---|"]
        lines += [f"| {k} | `{v}` |" for k, v in m["pins"].items()]
        lines.append("")
    lines += ["## Findings", ""]
    if run.findings:
        lines += ["| id | task | class | severity | claim |", "|---|---|---|---|---|"]
        for f in run.findings:
            lines.append(f"| `{f['id']}` | {f['task_id']} | {f['class']} | {f['severity']} | "
                         f"{str(f['claim']).replace('|', '/')} |")
        lines += ["", "Replay any of them with `breakwater replay <id>`.", ""]
    else:
        lines += ["None.", ""]
    for s in sections or []:
        lines += [s.rstrip(), ""]
    return "\n".join(lines)


def write_report(run: Run, sections: list[str] | None = None) -> Path:
    path = run.dir / REPORT_FILE
    path.write_text(render(run, sections))
    return path
