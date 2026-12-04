"""Scheduled benchmark audit: did upstream Terminal-Bench change since the last
audit, and did any verifier get weaker, stricter or flakier?

    breakwater nightly [--phase all|detect|audit|report] [--dry-run] [--max-tasks N] ...

One night is three steps. `--phase all` (default) runs them in one process; the
Argo workflow (deploy/argo) runs them as separate pods and hands over through the
artifact store (BW_ARTIFACTS) under `nightly/<date>-<head12>/`:

  detect  resolve the upstream branch tip with `git ls-remote`, read the last
          audited SHA from `nightly/state.json`, and, if they differ, make a
          partial clone (filter=blob:none, trees only) and list the tasks changed
          under tasks/ between the two SHAs, capped at --max-tasks in a
          deterministic order. Nothing changed -> a "no change" report, exit 0.
  audit   run the verifier diff (the same engine `breakwater diff` uses) for those
          tasks between the last audited SHA and the new one, and upload the
          verifier diff directory (report.md, trustdiff.json, receipts, bundles).
  report  compare against the previous nightly (new false-pass / false-fail /
          verifier-error classes, verdict changes), render Markdown + JSON,
          upload them plus `nightly/latest.md`, and only then update state.json.

State is the last write of the last step. Anything that fails earlier leaves
state.json untouched, so the next night retries the same range.

Store layout (all under the BW_ARTIFACTS bucket or directory):

  nightly/state.json                 last audited SHA and pointers
  nightly/latest.md, latest.json     newest report of any kind
  nightly/latest-audit.md            newest night that actually audited something
  nightly/<date>-<head12>/detect.json      the detection record (phase hand-off)
  nightly/<date>-<head12>/trustdiff/       verifier diff output of the audit
  nightly/<date>-<head12>/report.md|json   the nightly report
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

DEFAULT_REPO = "https://github.com/harbor-framework/terminal-bench"
DEFAULT_BRANCH = "main"
TASKS_DIR = "tasks"

STATE_KEY = "nightly/state.json"
LATEST_MD = "nightly/latest.md"
LATEST_JSON = "nightly/latest.json"
LATEST_AUDIT_MD = "nightly/latest-audit.md"
STATE_VERSION = 1
REPORT_VERSION = 1

SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")

# verifier diff classes a nightly reader needs to look at (see trustdiff/engine.py
# _transition). `new` means: not already an alert for the same task and bundle
# in the previous audit.
ALERT_CLASSES = frozenset({
    "false_pass_introduced", "false_pass_both",
    "false_fail_introduced", "false_fail_both",
    "verifier_error_introduced", "error_both",
    "strictness_regression", "reference_rejected", "instability_introduced",
})
SEV_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4, "NONE": 5}
PAGE_SEVERITIES = ("CRITICAL", "HIGH")


class NightlyError(Exception):
    """A step failed. The run exits non-zero and state.json stays as it was."""


class AuditFailed(NightlyError):
    """One or more tasks could not be audited (infrastructure, not a finding)."""


class StateConflict(NightlyError):
    """state.json changed between detect and report: another run finished first."""


def _log(msg: str = "") -> None:
    """Progress goes to stderr so `--dry-run --json` keeps stdout machine-readable."""
    print(f"[nightly] {msg}" if msg else "", file=sys.stderr, flush=True)


# ------------------------------------------------------------------ config

def _boolish(v) -> bool:
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on", ""):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"expected true or false, got {v!r}")


@dataclass
class Config:
    phase: str = "all"
    repo: str = DEFAULT_REPO
    branch: str = DEFAULT_BRANCH
    base_sha: str | None = None        # audit from here instead of state.json (first run, backfill)
    max_tasks: int = 5                 # 0 = no cap
    all_changed: bool = False          # also audit tasks whose verifier files are untouched
    repeats: int = 2
    max_repeats: int = 5
    corpus: tuple[str, ...] = ("reference", "noop", "degenerate")
    workers: int = 2
    concurrency: int = 1
    parallel: int = 2
    network: str | None = None
    platform: str | None = None
    keep_unsupported: bool = False
    prune_images: bool = True
    allow_task_failures: bool = False  # advance state even if some task could not be diffed
    fail_on_high: bool = False         # exit 2 on a new CRITICAL/HIGH alert (state is still updated)
    wait_docker: float = 60.0
    workdir: str | None = None
    outputs_dir: str | None = None     # detect: one file per Argo output parameter
    run_key: str | None = None         # audit/report: which detect.json to continue from
    expect_head: str | None = None     # audit/report: guards against a mismatched hand-off
    expect_base: str | None = None
    expect_tasks: str | None = None
    dry_run: bool = False
    as_json: bool = False
    now: dt.datetime | None = None     # injectable clock (tests)
    fmt: object = None                 # the benchmark's diff format (audit/diff/format.py)

    def utcnow(self) -> dt.datetime:
        return self.now or dt.datetime.now(dt.timezone.utc)

    @classmethod
    def from_args(cls, a) -> "Config":
        return cls(
            phase=a.phase, repo=a.repo, branch=a.branch, base_sha=a.base_sha or None,
            max_tasks=a.max_tasks, all_changed=a.all_changed, repeats=a.repeats,
            max_repeats=max(a.repeats, a.max_repeats),
            corpus=tuple(c for c in a.corpus.split(",") if c),
            workers=a.workers, concurrency=a.concurrency, parallel=a.parallel,
            network=a.network, platform=a.platform or None,
            keep_unsupported=a.keep_unsupported, prune_images=not a.no_prune_images,
            allow_task_failures=a.allow_task_failures, fail_on_high=a.fail_on_high,
            wait_docker=a.wait_docker, workdir=a.workdir, outputs_dir=a.outputs_dir,
            run_key=a.run_key or None, expect_head=a.expect_head,
            expect_base=a.expect_base, expect_tasks=a.expect_tasks,
            dry_run=a.dry_run, as_json=a.json)


# ------------------------------------------------------------------ git

def _redact(s: str) -> str:
    return re.sub(r"(://)[^/@\s]+@", r"\1***@", s)


def _git(*args: str, cwd: str | None = None, timeout: float = 600,
         check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["git", *(["-C", cwd] if cwd else []), *args]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise NightlyError(f"git {args[0]} timed out after {timeout:.0f}s") from None
    except FileNotFoundError:
        raise NightlyError("git is not installed") from None
    if check and r.returncode:
        raise NightlyError(f"git {args[0]} failed (exit {r.returncode}): "
                           f"{_redact(r.stderr.strip())[-600:]}")
    return r


def _git_out(*args: str, **kw) -> str:
    return _git(*args, **kw).stdout


def resolve_head(repo: str, branch: str) -> str:
    """Current tip of `branch` upstream (no clone needed)."""
    out = _git_out("ls-remote", "--exit-code", repo, f"refs/heads/{branch}", timeout=120)
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == f"refs/heads/{branch}" and SHA_RE.match(sha):
            return sha
    raise NightlyError(f"cannot resolve refs/heads/{branch} on {_redact(repo)}")


def ensure_clone(repo: str, branch: str, workdir: str, log=_log) -> str:
    """Partial clone (all commits and trees, no blobs) of the upstream branch.
    A bare repository is enough: tasks are read with `git archive`, which
    fetches the blobs it needs from the remote on demand."""
    dest = os.path.join(workdir, "upstream.git")
    if os.path.isfile(os.path.join(dest, "HEAD")):
        return dest
    os.makedirs(workdir, exist_ok=True)
    log(f"partial clone of {_redact(repo)} ({branch}), filter=blob:none")
    t0 = time.time()
    shutil.rmtree(dest, ignore_errors=True)            # a half-written earlier attempt
    _git("clone", "--bare", "--filter=blob:none", "--single-branch", "--no-tags",
         "--branch", branch, repo, dest, timeout=1800)
    log(f"clone done in {time.time() - t0:.1f}s")
    return dest


def resolve_commit(clone: str, rev: str) -> str:
    r = _git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}", cwd=clone, check=False)
    sha = r.stdout.strip()
    if r.returncode or not SHA_RE.match(sha):
        raise NightlyError(
            f"commit {rev} is not in the upstream history we cloned (force-push or a wrong "
            f"--base-sha?). Pass --base-sha <commit> to restart from a known commit.")
    return sha


def is_ancestor(clone: str, a: str, b: str) -> bool:
    return _git("merge-base", "--is-ancestor", a, b, cwd=clone, check=False).returncode == 0


@dataclass
class TaskChange:
    task: str
    status: str                 # modified | added | removed
    files: int                  # changed paths under tasks/<task>/
    verifier_touched: bool      # tests/** or task.toml changed (the verifier diff's inputs)
    selection: str = ""         # "audit", or why not


def list_changes(clone: str, base: str, head: str, subdir: str = TASKS_DIR) -> list[TaskChange]:
    """Every task directory touched between two commits, from the trees alone."""
    out = _git_out("diff", "--name-status", "--no-renames", "-z", base, head, "--",
                   f"{subdir}/", cwd=clone)
    toks = out.split("\0")
    per: dict[str, dict] = {}
    for i in range(0, len(toks) - 1, 2):
        status, path = toks[i], toks[i + 1]
        parts = path.split("/")
        if len(parts) < 3 or parts[0] != subdir:       # tasks/README.md is not a task
            continue
        t = per.setdefault(parts[1], {"status": set(), "files": 0, "verifier": False})
        t["status"].add(status[:1])
        t["files"] += 1
        rel = "/".join(parts[2:])
        if rel == "task.toml" or rel.startswith("tests/"):
            t["verifier"] = True
    changes = []
    for name in sorted(per):
        s = per[name]["status"]
        status = "added" if s == {"A"} else "removed" if s == {"D"} else "modified"
        changes.append(TaskChange(name, status, per[name]["files"], per[name]["verifier"]))
    return changes


def select_tasks(changes: list[TaskChange], max_tasks: int, all_changed: bool = False) -> list[str]:
    """Choose what to audit, deterministically, and record why the rest is not.

    Only tasks present at both commits can be diffed. Unless `all_changed`, only
    tasks whose verifier inputs (tests/, task.toml) changed qualify: that is
    what a verifier diff measures, and a docs-only edit would cost a full image
    build for an all-"unchanged" report. Tasks with verifier edits come first,
    then by name, so the same two commits always select the same tasks."""
    cand = []
    for c in changes:
        if c.status == "added":
            c.selection = "new in head: no base version to diff"
        elif c.status == "removed":
            c.selection = "removed in head"
        elif not (c.verifier_touched or all_changed):
            c.selection = "verifier files untouched"
        else:
            cand.append(c)
    cand.sort(key=lambda c: (not c.verifier_touched, c.task))
    for i, c in enumerate(cand):
        c.selection = "audit" if (max_tasks <= 0 or i < max_tasks) else \
            f"over the --max-tasks cap ({max_tasks})"
    return [c.task for c in cand if c.selection == "audit"]


def prefetch_blobs(clone: str, shas: list[str], tasks: list[str], log=_log,
                   batch: int = 200) -> None:
    """Best effort: fetch every blob of the audited tasks at both commits in a
    few batched requests instead of one lazy fetch per file during `git archive`.
    Any failure just leaves the lazy path to do the work."""
    try:
        oids: set[str] = set()
        for sha in shas:
            out = _git_out("ls-tree", "-r", sha, "--", *[f"{TASKS_DIR}/{t}" for t in tasks],
                           cwd=clone, timeout=300)
            for line in out.splitlines():
                meta = line.split("\t", 1)[0].split()
                if len(meta) == 3 and meta[1] == "blob":
                    oids.add(meta[2])
        ordered = sorted(oids)
        for i in range(0, len(ordered), batch):
            r = _git("fetch", "--no-tags", "--quiet", "origin", *ordered[i:i + batch],
                     cwd=clone, check=False, timeout=900)
            if r.returncode:
                log("blob prefetch declined by the remote; falling back to on-demand fetch")
                return
        log(f"prefetched {len(ordered)} blobs for {len(tasks)} task(s)")
    except NightlyError as e:
        log(f"blob prefetch skipped: {e}")


# ------------------------------------------------------------------ store

def _read_json(store, key: str) -> dict | None:
    if not store.exists(key):
        return None
    raw = store.get(key)
    try:
        return json.loads(raw)
    except ValueError as e:
        raise NightlyError(f"{key} is not valid JSON ({e}); fix or delete it") from None


def read_state(store) -> dict | None:
    st = _read_json(store, STATE_KEY)
    if st is not None:
        sha = st.get("last_audited_sha")
        if not isinstance(sha, str) or not SHA_RE.match(sha):
            raise NightlyError(f"{STATE_KEY} has no valid last_audited_sha ({sha!r}); "
                               f"fix it or delete it to start over from a new baseline")
    return st


def _put_json(store, key: str, obj) -> None:
    store.put(key, (json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n").encode(),
              "application/json")


def _put_text(store, key: str, text: str) -> None:
    store.put(key, text.encode(), "text/markdown; charset=utf-8")


def _ctype(name: str) -> str:
    if name.endswith(".md"):
        return "text/markdown; charset=utf-8"
    if name.endswith(".json"):
        return "application/json"
    if name.endswith(".tar"):
        return "application/x-tar"
    return "application/octet-stream"


def upload_dir(store, local_dir: str, prefix: str) -> int:
    n = 0
    for root, _dirs, files in os.walk(local_dir):
        for name in sorted(files):
            path = os.path.join(root, name)
            rel = os.path.relpath(path, local_dir).replace(os.sep, "/")
            with open(path, "rb") as f:
                store.put(prefix + rel, f.read(), _ctype(rel))
            n += 1
    return n


# ------------------------------------------------------------------ detect

@dataclass
class Detection:
    run_key: str
    date: str
    repo: str
    branch: str
    head_sha: str
    base_sha: str | None
    state_sha: str | None         # last_audited_sha in state.json when we looked
    mode: str                     # no_change | baseline | no_audit | audit
    tasks: list[str] = field(default_factory=list)       # selected, in audit order
    changes: list[TaskChange] = field(default_factory=list)
    max_tasks: int = 5
    all_changed: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """True when there is something to audit (the Argo `when` condition)."""
        return self.mode == "audit"

    def to_dict(self) -> dict:
        return {"version": 1, **dataclasses.asdict(self), "changed": self.changed}

    @classmethod
    def from_dict(cls, d: dict) -> "Detection":
        d = {k: v for k, v in d.items() if k not in ("version", "changed")}
        d["changes"] = [TaskChange(**c) for c in d.get("changes", [])]
        return cls(**d)


def detect(cfg: Config, store, workdir: str, log=_log) -> Detection:
    now = cfg.utcnow()
    date = now.strftime("%Y-%m-%d")
    head = resolve_head(cfg.repo, cfg.branch)
    state = read_state(store)
    state_sha = (state or {}).get("last_audited_sha")
    base = cfg.base_sha or state_sha
    det = Detection(run_key=f"{date}-{head[:12]}", date=date, repo=cfg.repo, branch=cfg.branch,
                    head_sha=head, base_sha=base, state_sha=state_sha, mode="no_change",
                    max_tasks=cfg.max_tasks, all_changed=cfg.all_changed)
    log(f"upstream {cfg.branch} is {head[:12]}; last audited "
        f"{base[:12] if base else 'never'}"
        + (" (from --base-sha)" if cfg.base_sha else ""))
    if base is None:
        det.mode = "baseline"
        det.notes.append("no state.json yet: this night only records the baseline; "
                         "pass --base-sha to audit from an earlier commit")
        return det
    if base == head:
        return det                                      # short-circuit: no clone, no diff
    clone = ensure_clone(cfg.repo, cfg.branch, workdir, log)
    det.base_sha, det.head_sha = resolve_commit(clone, base), resolve_commit(clone, head)
    if det.base_sha == det.head_sha:
        return det
    if not is_ancestor(clone, det.base_sha, det.head_sha):
        det.notes.append("the last audited commit is not an ancestor of the new head "
                         "(upstream history was rewritten); diffing the two trees anyway")
    det.changes = list_changes(clone, det.base_sha, det.head_sha)
    det.tasks = select_tasks(det.changes, cfg.max_tasks, cfg.all_changed)
    det.mode = "audit" if det.tasks else "no_audit"
    return det


def plan_lines(det: Detection, cfg: Config) -> list[str]:
    lines = [f"repo      {_redact(det.repo)} ({det.branch})",
             f"range     {(det.base_sha or 'none')[:12]} -> {det.head_sha[:12]}",
             f"mode      {det.mode}"]
    if det.mode == "audit":
        lines.append(f"audit     {len(det.tasks)} task(s), corpus {','.join(cfg.corpus)}, "
                     f"repeats {cfg.repeats} (up to {cfg.max_repeats}), "
                     f"cap {cfg.max_tasks or 'none'}")
    for c in det.changes:
        mark = "AUDIT" if c.selection == "audit" else "skip "
        why = "verifier files changed" if c.verifier_touched else "verifier files untouched"
        lines.append(f"  {mark} {c.task:36} {c.status:8} {c.files:3} file(s)  "
                     f"{why}" + ("" if c.selection == "audit" else f"  [{c.selection}]"))
    lines += [f"note      {n}" for n in det.notes]
    return lines


def write_outputs(det: Detection, outdir: str) -> None:
    """One file per Argo output parameter, no trailing newline."""
    os.makedirs(outdir, exist_ok=True)
    values = {"changed": "true" if det.changed else "false", "tasks": ",".join(det.tasks),
              "base-sha": det.base_sha or "", "head-sha": det.head_sha,
              "run-key": det.run_key, "mode": det.mode}
    for name, value in values.items():
        with open(os.path.join(outdir, name), "w") as f:
            f.write(value)


def load_detection(cfg: Config, store) -> Detection:
    if not cfg.run_key:
        raise NightlyError(f"--phase {cfg.phase} needs --run-key (an output of the detect step)")
    d = _read_json(store, f"nightly/{cfg.run_key}/detect.json")
    if d is None:
        raise NightlyError(f"nightly/{cfg.run_key}/detect.json not found: did the detect step "
                           f"run against this artifact store?")
    det = Detection.from_dict(d)
    for flag, given, actual in (("--expect-head", cfg.expect_head, det.head_sha),
                                ("--expect-base", cfg.expect_base, det.base_sha or ""),
                                ("--expect-tasks", cfg.expect_tasks, ",".join(det.tasks))):
        if given is not None and given != actual:
            raise NightlyError(f"{flag} {given!r} does not match detect.json for "
                               f"{cfg.run_key} ({actual!r})")
    return det


# ------------------------------------------------------------------ audit

def wait_for_docker(timeout: float, log=_log) -> None:
    """The Docker daemon is a sidecar in Kubernetes and may come up after us."""
    if timeout <= 0:
        return
    import docker
    deadline = time.monotonic() + timeout
    while True:
        try:
            docker.from_env(timeout=10).ping()
            return
        except Exception as e:
            if time.monotonic() >= deadline:
                raise NightlyError(f"Docker is not reachable at "
                                   f"{os.environ.get('DOCKER_HOST') or 'the default socket'} "
                                   f"after {timeout:.0f}s: {e}") from None
            time.sleep(2)


def _tail_worker_logs(log, lines: int = 30) -> None:
    from ..core import cas
    for path in sorted(glob.glob(os.path.join(cas.BW_HOME, "logs", "nightly-*.log"))):
        with contextlib.suppress(OSError):
            with open(path, errors="replace") as f:
                tail = f.read().splitlines()[-lines:]
            log(f"--- tail of {os.path.basename(path)} ---")
            for ln in tail:
                print(ln, file=sys.stderr, flush=True)


def run_trust_diff(cfg: Config, det: Detection, clone: str, log=_log) -> dict:
    """The same engine calls as `breakwater diff`, for the selected tasks."""
    import asyncio

    from . import session
    from .diff import engine
    from .diff.versions import Source, changed_verifiers

    fmt = cfg.fmt
    if fmt is None:
        raise NightlyError("no task format configured: the nightly audit needs a benchmark "
                           "that supports `breakwater diff`")
    base = Source("base", fmt=fmt, repo=clone, ref=det.base_sha)
    head = Source("head", fmt=fmt, repo=clone, ref=det.head_sha)
    prefetch_blobs(clone, [det.base_sha, det.head_sha], det.tasks, log)

    tasks, skipped = list(det.tasks), []
    if not cfg.all_changed:        # a task.toml edit outside [verifier] leaves the digest alone
        keep = set(changed_verifiers(base, head, tasks))
        skipped += [{"task": t, "reason": "verifier digest unchanged"} for t in tasks
                    if t not in keep]
        tasks = [t for t in tasks if t in keep]
    if not cfg.keep_unsupported:
        keep = []
        for t in tasks:
            bv, hv = base.version(t), head.version(t)
            why = (bv and fmt.unsupported(bv.spec)) or (hv and fmt.unsupported(hv.spec))
            if why:
                skipped.append({"task": t, "reason": f"unsupported by this runtime: "
                                                     f"{why[0]} ({why[1]})"})
            else:
                keep.append(t)
        tasks = keep
    for s in skipped:
        log(f"skip {s['task']}: {s['reason']}")

    dcfg = engine.DiffConfig(repeats=cfg.repeats, max_repeats=cfg.max_repeats, corpus=cfg.corpus,
                             network=cfg.network, platform=cfg.platform,
                             prune_images=cfg.prune_images)

    async def go():
        if not tasks:                      # nothing to run: no queue, no workers
            return await engine.run_diff(None, base, head, [], dcfg, log=log)
        async with session.start(pool_size=10) as pool:
            return await engine.run_diff(pool, base, head, tasks, dcfg,
                                         parallel=cfg.parallel, log=log)

    log(f"trust diff: {len(tasks)} task(s) {tasks} between {det.base_sha[:12]} and "
        f"{det.head_sha[:12]}")
    try:
        with (session.worker_pool(cfg.workers, cfg.concurrency, "nightly") if tasks and cfg.workers
              else contextlib.nullcontext()):
            result = asyncio.run(go())
    except BaseException:
        _tail_worker_logs(log)
        raise
    result["nightly"] = {"requested": list(det.tasks), "skipped": skipped}
    return result


# Engine notes that mean a task produced no verdicts at all: an exception, or a
# reference solve that yielded no bundle (e.g. no Docker daemon reached the trial).
_NOT_AUDITED_NOTES = ("diff failed", "reference solve produced no bundle")


def failed_tasks(result: dict) -> list[dict]:
    """Tasks the engine could not diff (it records the problem and moves on)."""
    return [{"task": t["task"], "error": n} for t in result.get("tasks", [])
            for n in t.get("notes", []) if str(n).startswith(_NOT_AUDITED_NOTES)]


def audit(cfg: Config, det: Detection, store, workdir: str, log=_log) -> dict:
    """Run the verifier diff and upload its directory. Raises AuditFailed if a task
    could not be diffed, after uploading what there is for debugging."""
    from .diff import report as tdreport

    wait_for_docker(cfg.wait_docker, log)
    clone = ensure_clone(det.repo, det.branch, workdir, log)
    resolve_commit(clone, det.base_sha)
    resolve_commit(clone, det.head_sha)
    result = run_trust_diff(cfg, det, clone, log)
    out = os.path.join(workdir, "trustdiff")
    shutil.rmtree(out, ignore_errors=True)
    meta = tdreport.export(result, out)
    prefix = f"nightly/{det.run_key}/trustdiff/"
    n = upload_dir(store, out, prefix)
    log(f"uploaded verifier diff ({n} files, {len(meta['receipts'])} receipts) to {prefix}")
    _require_complete(cfg, result)
    return result


def _require_complete(cfg: Config, result: dict) -> None:
    bad = failed_tasks(result)
    if bad and not cfg.allow_task_failures:
        raise AuditFailed(
            f"{len(bad)} task(s) could not be diffed, so state.json is not advanced: "
            + "; ".join(f"{b['task']}: {b['error'][:160]}" for b in bad)
            + " (rerun with --allow-task-failures to accept the gap)")


# ------------------------------------------------------------------ compare

def summarize_result(result: dict | None) -> dict:
    """The part of a verifier diff the next night compares against."""
    tasks = {}
    for t in (result or {}).get("tasks", []):
        bundles = {}
        for b in t.get("bundles", []):
            bundles[f"{b['kind']}/{b['label']}"] = {
                "class": b["class"], "severity": b["severity"], "expect": b.get("expect"),
                "base": b["base"]["state"], "head": b["head"]["state"],
                "base_pass": f"{b['base']['pass']}/{b['base']['n']}",
                "head_pass": f"{b['head']['pass']}/{b['head']['n']}"}
        tasks[t["task"]] = {"bundles": bundles, "notes": list(t.get("notes", []))}
    return {"tasks": tasks}


def compare(prev: dict | None, cur: dict) -> dict:
    """Current verifier diff summary vs the previous audited night's.

    new_alerts      alert classes (false pass / false fail / verifier error / ...) on a
                    task+bundle that was not already in that class before
    verdict_changes same task+bundle whose head verdict or class differs from last time
    resolved_alerts alerts of the previous night that are gone for tasks audited again"""
    out = {"has_previous": prev is not None, "previous_head": (prev or {}).get("head_sha"),
           "new_alerts": [], "verdict_changes": [], "resolved_alerts": []}
    ptasks = (prev or {}).get("tasks", {})
    ctasks = cur.get("tasks", {})
    for task in sorted(ctasks):
        pb = ptasks.get(task, {}).get("bundles", {})
        for key, b in sorted(ctasks[task]["bundles"].items()):
            p = pb.get(key)
            if b["class"] in ALERT_CLASSES and (p is None or p["class"] != b["class"]):
                out["new_alerts"].append({"task": task, "bundle": key, **b,
                                          "task_seen_before": task in ptasks,
                                          "previous_class": p["class"] if p else None})
            if p is not None and (p["head"] != b["head"] or p["class"] != b["class"]):
                out["verdict_changes"].append({
                    "task": task, "bundle": key,
                    "previous": {k: p[k] for k in ("class", "severity", "base", "head")},
                    "current": {k: b[k] for k in ("class", "severity", "base", "head")}})
    for task in sorted(ptasks):
        if task not in ctasks:
            continue
        for key, p in sorted(ptasks[task]["bundles"].items()):
            c = ctasks[task]["bundles"].get(key)
            if p["class"] in ALERT_CLASSES and (c is None or c["class"] not in ALERT_CLASSES):
                out["resolved_alerts"].append({"task": task, "bundle": key,
                                               "was": p["class"], "now": c["class"] if c else None})
    out["new_alerts"].sort(key=lambda a: (SEV_RANK.get(a["severity"], 9), a["task"], a["bundle"]))
    return out


# ------------------------------------------------------------------ report

def _cell(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def _compare_url(det: Detection) -> str | None:
    m = re.match(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", det.repo)
    if m and det.base_sha:
        return f"https://github.com/{m.group(1)}/compare/{det.base_sha}...{det.head_sha}"
    return None


def build_report(cfg: Config, det: Detection, result: dict | None, prev_results: dict | None,
                 prefix: str, now: dt.datetime) -> dict:
    """The report as data; Markdown is rendered from it, never the other way round."""
    from .diff import report as tdreport

    results = summarize_result(result)
    results.update({"head_sha": det.head_sha, "base_sha": det.base_sha, "date": det.date})
    cmp = compare(prev_results, results) if det.mode == "audit" else None
    not_audited = [{"task": c.task, "reason": c.selection} for c in det.changes
                   if c.selection != "audit"]
    not_audited += (result or {}).get("nightly", {}).get("skipped", [])
    new = (cmp or {}).get("new_alerts", [])
    failed = failed_tasks(result) if result else []
    status = {"no_change": "no_change", "baseline": "baseline", "no_audit": "no_audit"}.get(
        det.mode, "alerts" if new else "incomplete" if failed else "clean")
    return {
        "version": REPORT_VERSION, "status": status, "mode": det.mode, "date": det.date,
        "run_key": det.run_key, "prefix": prefix, "generated_at": now.isoformat(timespec="seconds"),
        "repo": det.repo, "branch": det.branch, "base_sha": det.base_sha, "head_sha": det.head_sha,
        "compare_url": _compare_url(det), "notes": det.notes,
        "changes": [dataclasses.asdict(c) for c in det.changes],
        "tasks_audited": [t["task"] for t in (result or {}).get("tasks", [])],
        "not_audited": not_audited,
        "failed_tasks": failed,
        "comparison": cmp,
        "task_summary": tdreport.summarize(result) if result else [],
        "config": {"repeats": cfg.repeats, "max_repeats": cfg.max_repeats,
                   "corpus": list(cfg.corpus), "max_tasks": cfg.max_tasks,
                   "all_changed": cfg.all_changed},
        "trustdiff_report": f"{prefix}trustdiff/report.md" if result is not None else None,
        "results": results,
    }


def render_markdown(doc: dict) -> str:
    st, mode = doc["status"], doc["mode"]
    cmp = doc.get("comparison") or {}
    new = cmp.get("new_alerts", [])
    page = [a for a in new if a["severity"] in PAGE_SEVERITIES]
    headline = {
        "no_change": f"No change: upstream is still at `{doc['head_sha'][:12]}`, "
                     f"the last audited commit. Nothing was run.",
        "baseline": f"Baseline recorded at `{doc['head_sha'][:12]}`. Nothing was audited; the "
                    f"next change upstream is diffed against this commit.",
        "no_audit": "Upstream moved but no task's verifier changed; nothing needed auditing.",
        "clean": "Clean: no new false-pass, false-fail or verifier-error class since the "
                 "previous audit.",
        "incomplete": f"Incomplete: {len(doc['failed_tasks'])} task(s) could not be audited "
                      "(listed below). No new alert among the rest, but this night is not clean.",
        "alerts": f"Attention: {len(new)} new alert(s)"
                  + (f", {len(page)} CRITICAL/HIGH" if page else "") + ".",
    }[st]
    L = [f"# Nightly benchmark audit {doc['date']}", "", f"**{headline}**", "",
         "| | |", "|---|---|",
         f"| repo | `{_redact(doc['repo'])}` ({doc['branch']}) |"]
    rng = f"`{(doc['base_sha'] or 'none')[:12]}` -> `{doc['head_sha'][:12]}`"
    if doc.get("compare_url"):
        rng += f" ([compare]({doc['compare_url']}))"
    L.append(f"| range | {rng} |")
    if mode in ("audit", "no_audit"):
        touched = len(doc["changes"])
        L.append(f"| tasks | {len(doc['tasks_audited'])} audited, {touched} changed under "
                 f"`tasks/` (cap {doc['config']['max_tasks'] or 'none'}) |")
    L += [f"| run | `{doc['run_key']}` generated {doc['generated_at']} |",
          f"| location | `{doc['prefix']}` |", ""]
    for n in doc["notes"]:
        L.append(f"> {n}")
    if doc["notes"]:
        L.append("")

    if doc["failed_tasks"]:
        L += ["## Tasks that could not be audited", "",
              "Infrastructure failures, not findings. The state was advanced only because "
              "`--allow-task-failures` was set.", ""]
        L += [f"- {f['task']}: {_cell(f['error'])[:300]}" for f in doc["failed_tasks"]]
        L.append("")

    if mode == "audit":
        L += [f"## New alerts ({len(new)})", ""]
        if new:
            L += ["| severity | task | bundle | class | base -> head | was |", "|---|---|---|---|---|---|"]
            for a in new:
                was = a["previous_class"] or ("first audit of this task" if not a["task_seen_before"]
                                              else "new bundle")
                L.append(f"| {a['severity']} | {_cell(a['task'])} | `{_cell(a['bundle'])}` | "
                         f"{a['class']} | {a['base']} ({a['base_pass']}) -> {a['head']} "
                         f"({a['head_pass']}) | {_cell(was)} |")
        else:
            L.append("None.")
        L.append("")
        prev = (cmp.get("previous_head") or "")[:12]
        L += ["## Verdict changes since the previous audit"
              + (f" (`{prev}`)" if prev else ""), ""]
        if not cmp.get("has_previous"):
            L.append("No previous nightly results to compare against: every alert above is "
                     "new by definition.")
        elif cmp["verdict_changes"]:
            L += ["| task | bundle | previous | now |", "|---|---|---|---|"]
            for v in cmp["verdict_changes"]:
                p, c = v["previous"], v["current"]
                L.append(f"| {_cell(v['task'])} | `{_cell(v['bundle'])}` | {p['class']} "
                         f"(head {p['head']}) | {c['class']} (head {c['head']}) |")
        else:
            L.append("No verdict changed for any task and bundle audited both times.")
        L.append("")
        if cmp.get("resolved_alerts"):
            L += ["## Resolved since the previous audit", ""]
            L += [f"- {r['task']} `{r['bundle']}`: {r['was']} -> {r['now'] or 'bundle gone'}"
                  for r in cmp["resolved_alerts"]]
            L.append("")
        L += ["## Per task", "", "| task | bundles | reference | changes | notes |",
              "|---|---:|---|---|---|"]
        for r in doc["task_summary"]:
            ch = ", ".join(f"{k} ({v})" for k, v in sorted(r["counts"].items())
                           if k != "unchanged") or "none"
            L.append(f"| {_cell(r['task'])} | {r['bundles']} | {r['reference']} | {_cell(ch)} | "
                     f"{_cell('; '.join(r['notes']))[:140]} |")
        if not doc["task_summary"]:
            L.append("| (no task was run) | | | | |")
        L.append("")

    if doc["not_audited"]:
        L += ["## Changed but not audited", "", "| task | why |", "|---|---|"]
        L += [f"| {_cell(n['task'])} | {_cell(n['reason'])} |" for n in doc["not_audited"]]
        capped = [n["task"] for n in doc["not_audited"] if "cap" in n["reason"]]
        if capped:
            L += ["", f"{len(capped)} task(s) were dropped by the cap and the state still "
                      f"advances past them. Audit them with `breakwater diff --repo <clone of "
                      f"the upstream repo> --base {doc['base_sha']} --head {doc['head_sha']} "
                      f"--tasks {','.join(capped)}`, or raise `--max-tasks` (0 = no cap)."]
        L.append("")

    if doc.get("trustdiff_report"):
        L += ["## Evidence", "",
              f"Full diff: `{doc['trustdiff_report']}`; receipts and bundles sit beside "
              f"it. Replay a finding with `breakwater replay <receipt>` after downloading the "
              f"directory.", ""]
    return "\n".join(L).rstrip() + "\n"


def publish(cfg: Config, store, det: Detection, result: dict | None, log=_log) -> int:
    """Render, upload, then (last) advance state.json. Returns the exit code."""
    now = cfg.utcnow()
    state = read_state(store)
    if (state or {}).get("last_audited_sha") != det.state_sha:
        raise StateConflict(f"state.json moved from {det.state_sha} to "
                            f"{(state or {}).get('last_audited_sha')} since detect; another "
                            f"run finished first. Nothing was written.")
    if det.mode == "audit":
        if result is None:
            raise NightlyError("no verifier diff result to report")
        _require_complete(cfg, result)
    prefix = f"nightly/{det.run_key}/"
    prev = None
    if det.mode == "audit" and (state or {}).get("last_run"):
        prev_doc = _read_json(store, f"{state['last_run']}report.json")
        prev = (prev_doc or {}).get("results")
        if prev is None:
            log(f"previous results {state['last_run']}report.json missing: treating every "
                f"alert as new")
    doc = build_report(cfg, det, result, prev, prefix, now)
    md = render_markdown(doc)
    _put_text(store, prefix + "report.md", md)
    _put_json(store, prefix + "report.json", doc)
    _put_text(store, LATEST_MD, md)
    _put_json(store, LATEST_JSON, doc)
    if det.mode in ("audit", "no_audit"):
        _put_text(store, LATEST_AUDIT_MD, md)
    log(f"report -> {prefix}report.md (status {doc['status']})")

    new_state = dict(state or {})
    new_state.update({"version": STATE_VERSION, "repo": det.repo, "branch": det.branch,
                      "last_audited_sha": det.head_sha, "last_checked_sha": det.head_sha,
                      "last_checked_at": now.isoformat(timespec="seconds"),
                      "last_status": doc["status"], "last_report": prefix})
    if det.mode != "no_change":
        new_state["last_audited_at"] = new_state["last_checked_at"]
    if det.mode == "audit":
        new_state["last_run"] = prefix           # the report the next night compares against
    _put_json(store, STATE_KEY, new_state)       # last write: everything above succeeded
    log(f"state.json -> last_audited_sha {det.head_sha[:12]}")

    high = [a for a in (doc["comparison"] or {}).get("new_alerts", [])
            if a["severity"] in PAGE_SEVERITIES]
    if high and cfg.fail_on_high:
        log(f"{len(high)} new CRITICAL/HIGH alert(s): exit 2 (--fail-on-high)")
        return 2
    return 0


def load_trustdiff(store, det: Detection) -> dict:
    key = f"nightly/{det.run_key}/trustdiff/trustdiff.json"
    result = _read_json(store, key)
    if result is None:
        raise NightlyError(f"{key} not found: the audit step has not produced its output")
    return result


# ------------------------------------------------------------------ driver

def run(cfg: Config, store, workdir: str, log=_log) -> int:
    phase = cfg.phase
    if phase in ("audit", "report"):
        det = load_detection(cfg, store)
    else:
        det = detect(cfg, store, workdir, log)

    if cfg.dry_run:
        if cfg.as_json:
            print(json.dumps(det.to_dict(), indent=2))
        else:
            for ln in plan_lines(det, cfg):
                print(ln)
        log("dry run: no trials run, nothing written")
        return 0

    if phase in ("all", "detect"):
        _put_json(store, f"nightly/{det.run_key}/detect.json", det.to_dict())
        for ln in plan_lines(det, cfg):
            log(ln)
        if cfg.outputs_dir:
            write_outputs(det, cfg.outputs_dir)
    if phase == "detect":
        return 0

    result = None
    if phase in ("all", "audit") and det.changed:
        result = audit(cfg, det, store, workdir, log)
    if phase == "audit":
        if not det.changed:
            log(f"nothing to audit ({det.mode}); skipping")
        return 0

    if det.mode == "audit" and result is None:
        result = load_trustdiff(store, det)
    return publish(cfg, store, det, result, log)


def run_cli(args, store=None, log=_log, fmt=None) -> int:
    cfg = Config.from_args(args)
    cfg.fmt = fmt
    if store is None:
        from ..core import storage
        store = storage.open_store(args.artifacts) if args.artifacts else storage.store()
    own = None
    workdir = cfg.workdir
    if not workdir:
        workdir = own = tempfile.mkdtemp(prefix="bw-nightly-")
    try:
        return run(cfg, store, workdir, log)
    except NightlyError as e:
        log(f"FAILED ({type(e).__name__}): {e}")
        return 1
    finally:
        if own:
            shutil.rmtree(own, ignore_errors=True)


def cmd_nightly(args, fmt=None):
    sys.exit(run_cli(args, fmt=fmt))


def add_parser(sub) -> argparse.ArgumentParser:
    env = os.environ.get
    p = sub.add_parser(
        "nightly", help="scheduled audit: did upstream change, and did any verifier regress?",
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--phase", choices=["all", "detect", "audit", "report"], default="all",
                   help="all (default) runs the three steps in this process; Argo runs them "
                        "as separate pods")
    p.add_argument("--repo", default=env("BW_NIGHTLY_REPO", DEFAULT_REPO),
                   help="upstream repository URL (or local path)")
    p.add_argument("--branch", default=env("BW_NIGHTLY_BRANCH", DEFAULT_BRANCH))
    p.add_argument("--base-sha", help="audit from this commit instead of state.json "
                                      "(first run, backfill, recovery after a force-push)")
    p.add_argument("--max-tasks", type=int, default=5,
                   help="audit at most N changed tasks, verifier edits first then by name "
                        "(0 = no cap)")
    p.add_argument("--all-changed", nargs="?", const=True, default=False, type=_boolish,
                   help="also audit tasks whose tests/ and task.toml are untouched")
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--max-repeats", type=int, default=5)
    p.add_argument("--corpus", default="reference,noop,degenerate")
    p.add_argument("--workers", type=int, default=2, help="local worker processes")
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--parallel", type=int, default=2, help="tasks diffed concurrently")
    p.add_argument("--network", choices=["on", "off"], default=None)
    p.add_argument("--platform", help="e.g. linux/amd64")
    p.add_argument("--keep-unsupported", nargs="?", const=True, default=False, type=_boolish)
    p.add_argument("--no-prune-images", action="store_true",
                   help="keep task images after each diff (default prunes: pod disk is small)")
    p.add_argument("--allow-task-failures", nargs="?", const=True, default=False, type=_boolish,
                   help="advance state even if some task could not be diffed")
    p.add_argument("--fail-on-high", nargs="?", const=True, default=False, type=_boolish,
                   help="exit 2 on a new CRITICAL/HIGH alert (state is still advanced)")
    p.add_argument("--wait-docker", type=float, default=60.0, metavar="SECONDS",
                   help="wait this long for the Docker daemon before auditing (0 = don't check)")
    p.add_argument("--workdir", help="scratch directory for the clone and verifier diff output")
    p.add_argument("--artifacts", help="artifact store URL (default: BW_ARTIFACTS)")
    p.add_argument("--outputs-dir", help="detect: write one file per Argo output parameter here")
    p.add_argument("--run-key", help="audit/report: the detect step's run-key")
    p.add_argument("--expect-head", help="audit/report: fail unless detect found this head SHA")
    p.add_argument("--expect-base", help="audit/report: fail unless detect used this base SHA")
    p.add_argument("--expect-tasks", help="audit/report: fail unless detect chose these tasks")
    p.add_argument("--dry-run", action="store_true",
                   help="list what would be audited; run no trials, write nothing")
    p.add_argument("--json", action="store_true", help="with --dry-run: print the detection as JSON")
    return p
