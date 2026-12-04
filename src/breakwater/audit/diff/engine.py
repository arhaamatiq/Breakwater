"""Verifier diff: judge a fixed output corpus with two verifier versions.

For every task whose verifier changed between two versions:

  1. Corpus. Solve the reference (and a no-op) once in the base version's
     environment, snapshot the pre-solve state, and derive deterministic
     mutants (corpus.py). Every output is a content-addressed bundle.
  2. Matrix. Verify every bundle with both versions, R times each, through
     the distributed queue. Trial ids are content addresses,
     td/<verifier digest>/<bundle digest>/r<k>, so a cell is computed once
     ever (exactly-once result accounting dedupes reruns, and a later diff
     against a third version reuses every base cell). Base and head trials
     are interleaved per bundle so host drift hits both arms equally.
  3. Adapt. Any bundle whose verdicts differ (across versions or within one)
     is topped up to `max_repeats` per version before classification, so a
     "deterministic" claim always rests on >= max_repeats agreeing runs per
     side (all-vs-none at 5 per side: Fisher p = 0.008).
  4. Classify each bundle's transition against what the bundle is expected to
     score (reference -> pass, no-op/degenerate -> fail, mutant -> unknown),
     attribute it to the checks whose pass rates moved, and compare any
     numeric margins (bootstrap CI of the median ratio).

The verdict is always the task's reward, as Harbor records it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import time
from dataclasses import dataclass, field

from ...core import cas
from ...core.bundle import Bundle
from .. import ledger, stats
from .corpus import CorpusItem, malformed, mutants, patched
from .versions import Source, TaskVersion


def _hex(d: str, n: int = 16) -> str:
    return d.split(":", 1)[-1][:n]


@dataclass
class DiffConfig:
    repeats: int = 3
    max_repeats: int = 5
    corpus: tuple[str, ...] = ("reference", "noop", "degenerate", "path", "file", "ast")
    max_files: int = 8
    max_ast_per_file: int = 6
    max_ast_files: int = 3
    metrics: dict = field(default_factory=dict)       # name -> regex over test-stdout
    network: str | None = None                        # None=task policy | on | off
    solve_from: str = "base"
    solve_timeout_cap: float | None = None
    trial_timeout: float = 6 * 3600
    priority: int = 0
    prune_images: bool = False     # remove a task's images once its diff is done
    fixtures: list = field(default_factory=list)   # [(task, name, expect, patch_text)]
    # [(task, name, expect, patch_text)] applied to solution/ before solving:
    # a constructed candidate solution, solved once, judged by both versions
    solution_fixtures: list = field(default_factory=list)
    # [(task, dir)] recorded Harbor trials (harbor run / harbor trial download);
    # each becomes a bundle expected to keep the reward Harbor recorded
    imports: list = field(default_factory=list)
    # [(task, label, expect, tar_path)] prebuilt bundles (e.g. exported receipts)
    bundles: list = field(default_factory=list)
    # namespace for verify cells: a new epoch re-measures instead of reusing
    # cached verdicts (e.g. timing margins on an idle host)
    epoch: str | None = None
    # "legacy": trial ids without the runtime tag (reports from pre-hb2 runs
    # can be rebuilt from their cached cells)
    id_scheme: str = "v2"
    platform: str | None = None   # force e.g. linux/amd64 for every task in the run


class Matrix:
    """Collects verify results per (bundle digest, version label)."""

    def __init__(self):
        self.cells: dict[tuple[str, str], list[dict]] = {}

    def add(self, bundle: str, version: str, row: dict):
        self.cells.setdefault((bundle, version), []).append(row)

    def get(self, bundle: str, version: str) -> list[dict]:
        return self.cells.get((bundle, version), [])


class TaskDiff:
    """One task: build corpus, run matrix, classify."""

    def _rt(self, spec) -> str:
        return "" if self.cfg.id_scheme == "legacy" else self.fmt.runtime_tag(spec) + "/"

    async def _run_trials(self, experiment: str, name: str, trials: list[dict],
                          label: str) -> dict[str, dict]:
        """Enqueue trials (ids that exist are reused) and wait for all of them."""
        if not trials:
            return {}
        return await ledger.run(
            self.pool, experiment, name, trials, spec={"trustdiff": True},
            priority=self.cfg.priority, timeout=self.cfg.trial_timeout,
            progress=lambda done, total, _: self.log(f"[diff] {label}: {done}/{total} trials done"),
            no_workers=lambda: self.log(
                "[diff] no live workers are consuming the queue: start some with "
                "`breakwater worker --id NAME` or rerun with --workers N"))

    def __init__(self, pool, run_id: str, base: TaskVersion, head: TaskVersion,
                 cfg: DiffConfig, log=print):
        self.pool, self.run_id, self.cfg, self.log = pool, run_id, cfg, log
        self.base, self.head = base, head
        self.fmt = base.fmt
        self.versions = {"base": base, "head": head}
        self.specs = {k: v.spec for k, v in self.versions.items()}
        if cfg.platform:
            for sp in self.specs.values():
                sp.platform = cfg.platform
        self.tasks = {k: self.fmt.task_dict(s) for k, s in self.specs.items()}
        self.corpus: list[CorpusItem] = []
        self.matrix = Matrix()
        self.notes: list[str] = []

    # ------------------------------------------------------------ corpus
    async def build_corpus(self) -> list[CorpusItem]:
        src = self.cfg.solve_from
        spec, task = self.specs[src], self.tasks[src]
        tag = (f"{self._rt(spec)}{spec.name}/{spec.digests['environment'][:12]}-"
               f"{spec.digests['solution'][:12]}")
        wanted = {"reference": "oracle", "noop": "noop"}
        trials = []
        for kind, sol in wanted.items():
            if kind in self.cfg.corpus:
                trials.append({"trial_id": f"solve/{tag}/{sol}", "task_id": self.fmt.task_id(spec),
                               "replicate": 0, "spec": {"mode": "solve", "solution": sol,
                                                        "network": self.cfg.network,
                                                        "solve_timeout_cap": self.cfg.solve_timeout_cap,
                                                        "task_blob": task}})
        if "path" in self.cfg.corpus:
            trials.append({"trial_id": f"snapshot/{self._rt(spec)}{spec.name}/"
                                       f"{spec.digests['environment'][:12]}",
                           "task_id": self.fmt.task_id(spec), "replicate": 0,
                           "spec": {"mode": "snapshot", "task_blob": task}})
        # When the reference solution (or instruction) itself changed between
        # versions, the base reference is not a known-good input for the head:
        # solve the other version's reference too and judge both.
        other = "head" if src == "base" else "base"
        o_spec = self.specs[other]
        other_tid = None
        if (o_spec.digests["solution"] != spec.digests["solution"]
                or o_spec.digests.get("instruction") != spec.digests.get("instruction")):
            otag = (f"{self._rt(o_spec)}{o_spec.name}/"
                    f"{o_spec.digests['environment'][:12]}-{o_spec.digests['solution'][:12]}")
            other_tid = f"solve/{otag}/oracle"
            trials.append({"trial_id": other_tid, "task_id": self.fmt.task_id(o_spec),
                           "replicate": 0, "spec": {"mode": "solve", "solution": "oracle",
                                                    "network": self.cfg.network,
                                                    "solve_timeout_cap": self.cfg.solve_timeout_cap,
                                                    "task_blob": self.tasks[other]}})
            self.notes.append(f"reference solution/instruction changed between versions: both "
                              f"references are judged; reference@{src} has no expected verdict "
                              f"under {other}")
        sol_fx = {}
        for task_name, fname, expect, text in self.cfg.solution_fixtures:
            if task_name != spec.name:
                continue
            blob, tree_d = self.fmt.patch_solution(task, text)
            tid = (f"solve/{self._rt(spec)}{spec.name}/"
                   f"{spec.digests['environment'][:12]}-{tree_d}/oracle")
            sol_fx[tid] = (fname, expect, text)
            trials.append({"trial_id": tid, "task_id": self.fmt.task_id(spec), "replicate": 0,
                           "spec": {"mode": "solve", "solution": "oracle",
                                    "network": self.cfg.network,
                                    "solve_timeout_cap": self.cfg.solve_timeout_cap,
                                    "task_blob": blob}})
        rows = await self._run_trials(f"{self.run_id}/{spec.name}/corpus", f"corpus:{spec.name}",
                                      trials, f"{spec.name} corpus")

        def bundle_of(tid):
            r = rows.get(tid) or {}
            d = r.get("detail") or {}
            if r.get("state") != "completed" or not d.get("bundle"):
                return None, d
            return Bundle.from_tar(cas.get(d["bundle"]), self.fmt.artifact_paths(spec)), d

        ref, ref_d = bundle_of(f"solve/{tag}/oracle")
        other_ref = bundle_of(other_tid)[0] if other_tid else None
        if ref is None:
            self.notes.append("reference solve produced no bundle; corpus is empty")
            return []
        if ref_d.get("solution_exit_code") not in (0, None):
            self.notes.append(f"reference solve.sh exited {ref_d.get('solution_exit_code')}")
        if ref_d.get("foreign_arch"):
            self.notes.append("reference solve ran a foreign-architecture binary on this host; "
                              "re-run with --platform linux/amd64")
        if other_ref is None:
            self.corpus.append(CorpusItem("reference", "reference", ref,
                                          {"solve_exit": ref_d.get("solution_exit_code")}))
        else:
            # each reference is only known-good for its own version
            self.corpus.append(CorpusItem(f"reference@{src}", "reference", ref,
                                          {"solve_exit": ref_d.get("solution_exit_code"),
                                           "expect": None, "version": src}))
            self.corpus.append(CorpusItem(f"reference@{other}", "reference", other_ref,
                                          {"expect": None, "version": other}))
        if "noop" in self.cfg.corpus:
            nb, _ = bundle_of(f"solve/{tag}/noop")
            if nb is not None:
                self.corpus.append(CorpusItem("noop", "noop", nb, {}))
        snap = None
        if "path" in self.cfg.corpus:
            snap, _ = bundle_of(f"snapshot/{self._rt(spec)}{spec.name}/"
                                f"{spec.digests['environment'][:12]}")
        if "malformed" in self.cfg.corpus:
            self.corpus += malformed(ref, max_files=self.cfg.max_files)
        include = tuple(k for k in ("degenerate", "path", "file", "ast") if k in self.cfg.corpus)
        self.corpus += mutants(ref, snap, max_files=self.cfg.max_files,
                               max_ast_per_file=self.cfg.max_ast_per_file,
                               max_ast_files=self.cfg.max_ast_files, include=include)
        for task_name, fname, expect, text in self.cfg.fixtures:
            if task_name == spec.name:
                self.corpus.append(patched(ref, fname, expect, text))
        for tid, (fname, expect, text) in sol_fx.items():
            fb, fd = bundle_of(tid)
            if fb is None:
                self.notes.append(f"solution fixture {fname}: solve produced no bundle")
                continue
            if fd.get("solution_exit_code") not in (0, None):
                # a candidate that crashes its own solve says nothing about the verifier
                self.notes.append(f"solution fixture {fname}: solve.sh exited "
                                  f"{fd.get('solution_exit_code')}; not judged")
                continue
            self.corpus.append(CorpusItem(f"solution_fixture::{fname}", "fixture", fb,
                                          {"expect": expect, "diff": text[:4000],
                                           "solve_exit": fd.get("solution_exit_code")}))
        for task_name, label, expect, tar_path in self.cfg.bundles:
            if task_name == spec.name:
                with open(tar_path, "rb") as f:
                    bb = Bundle.from_tar(f.read(), self.fmt.artifact_paths(spec))
                self.corpus.append(CorpusItem(f"bundle::{label}", "fixture", bb,
                                              {"expect": expect, "source": tar_path}))
        for task_name, root in self.cfg.imports:
            if task_name == spec.name:
                self.corpus += imported_trials(self.fmt, root, spec)
        # one entry per distinct bundle (a no-op can equal drop_all, etc.)
        seen, uniq = set(), []
        for it in self.corpus:
            if it.bundle.digest not in seen:
                seen.add(it.bundle.digest)
                uniq.append(it)
        self.corpus = uniq
        for it in self.corpus:
            cas.put(it.bundle.to_tar())
        return self.corpus

    # ------------------------------------------------------------ matrix
    def _trial(self, item: CorpusItem, vlabel: str, k: int) -> dict:
        spec = self.specs[vlabel]
        ep = f"e-{self.cfg.epoch}/" if self.cfg.epoch else ""
        return {"trial_id": f"td/{self._rt(spec)}{spec.digests['verifier'][:16]}/"
                            f"{_hex(item.bundle.digest)}/{ep}r{k}",
                "task_id": self.fmt.task_id(spec), "replicate": k,
                "spec": {"mode": "verify_only", "outputs": [{"bundle": item.bundle.digest}],
                         "metrics": self.cfg.metrics, "network": self.cfg.network,
                         "task_blob": self.tasks[vlabel]}}

    async def run_matrix(self, ks: dict[str, range], items: list[CorpusItem], stage: str):
        same = self.specs["base"].digests["verifier"] == self.specs["head"].digests["verifier"]
        trials, arm = [], {}
        for it in items:
            for k in ks[it.bundle.digest]:
                pair = [("base", self._trial(it, "base", k))]
                if not same:     # identical verifiers share trial ids: one arm only
                    pair.append(("head", self._trial(it, "head", k)))
                if k % 2:
                    pair.reverse()   # alternate which arm runs first
                for v, t in pair:
                    arm[t["trial_id"]] = v
                    trials.append(t)
        if not trials:
            return
        name = self.specs["head"].name
        rows = await self._run_trials(f"{self.run_id}/{name}/{stage}", f"trustdiff:{name}:{stage}",
                                      trials, f"{name} {stage}")
        for t in trials:
            self.matrix.add(t["spec"]["outputs"][0]["bundle"], arm[t["trial_id"]],
                            rows.get(t["trial_id"], {}))

    async def run(self) -> dict:
        try:
            return await self._run()
        finally:
            if self.cfg.prune_images:
                await asyncio.to_thread(self._prune)

    def _prune(self):
        """Disk is the binding constraint on a laptop sweep: drop this task's
        content-tagged images (they are rebuilt from the same digest on demand)."""
        from ...core.runner import docker_client
        client = docker_client()
        for s in self.specs.values():
            for tag in self.fmt.image_tags(s):
                with contextlib.suppress(Exception):
                    client.images.remove(tag)
        with contextlib.suppress(Exception):
            client.images.prune(filters={"dangling": True})

    async def _run(self) -> dict:
        b, h = self.specs["base"], self.specs["head"]
        if b.digests["artifact_contract"] != h.digests["artifact_contract"]:
            self.notes.append("artifact contract changed between versions: outputs recorded "
                              "under base are not a faithful input to head (Harbor would refuse "
                              "to regrade); reported but not classified")
        await self.build_corpus()
        if not self.corpus:
            return self.result()
        R, M = self.cfg.repeats, self.cfg.max_repeats
        await self.run_matrix({it.bundle.digest: range(R) for it in self.corpus},
                              self.corpus, "pass1")
        contested = [it for it in self.corpus if self._contested(it.bundle.digest)
                     or self._violates_expectation(it)]
        if contested and M > R:
            self.log(f"[diff] {h.name}: {len(contested)} contested bundle(s); topping up to {M}")
            await self.run_matrix({it.bundle.digest: range(R, M) for it in contested},
                                  contested, "topup")
        return self.result()

    def _violates_expectation(self, it: CorpusItem) -> bool:
        """A known-good output that does not pass, or a known-bad one that does,
        is a claim; claims get the full repeat budget like any contested cell."""
        if it.expect not in ("pass", "fail"):
            return False
        outs = [r.get("outcome") for v in ("base", "head") for r in self.matrix.get(it.bundle.digest, v)]
        return any(o != it.expect for o in outs)

    def _contested(self, digest: str) -> bool:
        outs = {v: [r.get("outcome") for r in self.matrix.get(digest, v)] for v in ("base", "head")}
        allv = outs["base"] + outs["head"]
        return len(set(allv)) > 1

    # ------------------------------------------------------------ classify
    def result(self) -> dict:
        items = [classify(it, self.matrix.get(it.bundle.digest, "base"),
                          self.matrix.get(it.bundle.digest, "head")
                          if self.specs["base"].digests["verifier"] != self.specs["head"].digests["verifier"]
                          else self.matrix.get(it.bundle.digest, "base"))
                 for it in self.corpus]
        return {
            "task": self.specs["head"].name,
            "base": _vinfo(self.base, self.specs["base"]),
            "head": _vinfo(self.head, self.specs["head"]),
            "verifier_changed": self.specs["base"].digests["verifier"] != self.specs["head"].digests["verifier"],
            "artifact_contract_changed": self.specs["base"].digests["artifact_contract"] != self.specs["head"].digests["artifact_contract"],
            "check_inventory": _inventory(self.tasks),
            "notes": self.notes,
            "bundles": items,
        }


def imported_trials(fmt, root: str, spec) -> list[CorpusItem]:
    """Recorded runs of the official harness under `root` (or `root` itself) as
    corpus items. The expected verdict is the one the harness recorded, so a
    version change that flips it is reported as a regression or a fix like any
    other."""
    out = []
    for d, b, reward in fmt.recorded_trials(root, spec):
        if not b.entries:
            continue
        out.append(CorpusItem(f"imported::{os.path.basename(d.rstrip('/'))}", "imported", b,
                              {"expect": None if reward is None else ("pass" if reward >= 1 else "fail"),
                               "recorded_reward": reward, "source": d}))
    return out


def _portable(path: str) -> str:
    """A path under the home directory, written with ~ so that a report does
    not carry the name of the account that produced it."""
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path and path.startswith(home + os.sep) else path


def _vinfo(v: TaskVersion, spec) -> dict:
    return {"label": v.label, "commit": v.commit, "repo": v.repo_url, "path": _portable(v.path),
            "task_version": spec.version, "verifier_digest": spec.digests["verifier"]}


def _inventory(tasks: dict) -> dict:
    # compare bare check names: a pytest test that became a RewardKit criterion
    # of the same name (`test_x.py::test_a` -> `test_a`) is not a removal
    names = {k: [c["input"]["test"].split("::")[-1] for c in t["cases"]]
             for k, t in tasks.items()}
    b, h = set(names["base"]), set(names["head"])
    return {"base": len(b), "head": len(h), "removed": sorted(b - h), "added": sorted(h - b)}


# ---------------------------------------------------------------- verdicts

def _arm(rows: list[dict]) -> dict:
    outs = [r.get("outcome") or ("infra_failed" if r.get("state") == "failed" else "missing")
            for r in rows]
    n = len(outs)
    k = outs.count("pass")
    nf = outs.count("fail")
    ne = n - k - nf
    state = ("NONE" if n == 0 else "PASS" if k == n else "FAIL" if nf == n
             else "ERROR" if ne == n else "MIXED")
    checks: dict[str, list] = {}
    metrics: dict[str, list] = {}
    walls, errors = [], []
    for r in rows:
        d = r.get("detail") or {}
        for c in d.get("cases", []):
            if c.get("ok") is not None:
                checks.setdefault(c["name"], []).append(bool(c["ok"]))
        for mk, mv in (d.get("metrics") or {}).items():
            metrics.setdefault(mk, []).append(mv)
        if d.get("verifier_wall_s") is not None:
            walls.append(d["verifier_wall_s"])
        if d.get("error_kind"):
            errors.append(d["error_kind"])
    return {"n": n, "pass": k, "fail": nf, "error": ne, "state": state, "outcomes": outs,
            "pass_rate_ci": stats.wilson(k, n), "checks": checks, "metrics": metrics,
            "wall_s": walls, "error_kinds": sorted(set(errors)),
            "rewards": [(r.get("detail") or {}).get("primary_reward") for r in rows]}


# (expected, base state, head state) -> (class, severity)
def _transition(expect: str | None, bs: str, hs: str) -> tuple[str, str]:
    if "NONE" in (bs, hs):
        return "incomplete", "INFO"
    if bs == hs == "ERROR":
        # no reward under either version: suspect the harness/platform first
        return "error_both", "HIGH" if expect == "pass" else "MEDIUM"
    if bs == hs and bs in ("PASS", "FAIL"):
        if expect is None and bs == "PASS":
            return "survives_both", "LOW"
        if expect == "fail" and bs == "PASS":
            return "false_pass_both", "HIGH"
        if expect == "pass" and bs == "FAIL":
            return "false_fail_both", "HIGH"
        return "unchanged", "NONE"
    if "MIXED" in (bs, hs):
        if bs == "MIXED" and hs == "MIXED":
            return "unstable_both", "MEDIUM"
        return ("instability_introduced", "MEDIUM") if hs == "MIXED" else ("instability_removed", "INFO")
    if hs == "ERROR":
        return "verifier_error_introduced", "HIGH"
    if bs == "ERROR":
        return "verifier_error_fixed", "INFO"
    # stable -> different stable verdict
    if bs == "FAIL" and hs == "PASS":
        return {"pass": ("false_fail_fixed", "INFO"),
                "fail": ("false_pass_introduced", "CRITICAL")}.get(
            expect, ("strictness_regression", "HIGH"))
    return {"pass": ("false_fail_introduced", "HIGH"),
            "fail": ("false_pass_fixed", "INFO")}.get(expect, ("hardening", "INFO"))


def classify(item: CorpusItem, base_rows: list[dict], head_rows: list[dict]) -> dict:
    b, h = _arm(base_rows), _arm(head_rows)
    klass, sev = _transition(item.expect, b["state"], h["state"])
    own = item.meta.get("version")
    if own in ("base", "head"):
        # a version-specific reference is only known-good for its own version
        own_state = (b if own == "base" else h)["state"]
        klass, sev = (("reference_changed", "INFO") if own_state == "PASS"
                      else ("reference_rejected", "HIGH"))
    # test the outcome category that actually moved (pass, fail or error):
    # fail x5 -> error x5 is as decisive as pass -> fail, but invisible to a
    # pass-count test
    p, moved_outcome = 1.0, None
    for cat in ("pass", "fail", "error"):
        pc = stats.fisher_exact(b[cat], b["n"] - b[cat], h[cat], h["n"] - h[cat])
        if b["n"] and h["n"] and pc < p:
            p, moved_outcome = pc, cat
    moved = []
    for name in sorted(set(b["checks"]) | set(h["checks"])):
        bv, hv = b["checks"].get(name), h["checks"].get(name)
        br = sum(bv) / len(bv) if bv else None
        hr = sum(hv) / len(hv) if hv else None
        if br != hr:
            moved.append({"check": name, "base_pass_rate": br, "head_pass_rate": hr})
    shifts = {}
    for m in sorted(set(b["metrics"]) & set(h["metrics"])):
        ci = stats.bootstrap_ratio_ci(b["metrics"][m], h["metrics"][m])
        if ci:
            shifts[m] = {"ratio": ci[0], "ci95": [ci[1], ci[2]],
                         "systematic": not (ci[1] <= 1.0 <= ci[2]),
                         "mann_whitney_p": stats.mann_whitney_p(b["metrics"][m], h["metrics"][m])}
    wall = stats.bootstrap_ratio_ci(b["wall_s"], h["wall_s"])
    deterministic = (b["state"] in ("PASS", "FAIL", "ERROR")
                     and h["state"] in ("PASS", "FAIL", "ERROR")
                     and b["n"] >= 5 and h["n"] >= 5)
    return {
        "label": item.label, "kind": item.kind, "expect": item.expect,
        "bundle": item.bundle.digest, "meta": {k: v for k, v in item.meta.items()},
        "class": klass, "severity": sev, "fisher_p": p, "fisher_outcome": moved_outcome,
        "deterministic": deterministic if b["state"] != h["state"] else None,
        "base": {k: v for k, v in b.items() if k not in ("checks", "metrics")},
        "head": {k: v for k, v in h.items() if k not in ("checks", "metrics")},
        "checks_moved": moved, "metric_shifts": shifts,
        "wall_ratio": {"ratio": wall[0], "ci95": [wall[1], wall[2]]} if wall else None,
    }


# ---------------------------------------------------------------- top level

async def run_diff(pool, base: Source, head: Source, tasks: list[str], cfg: DiffConfig,
                   parallel: int = 2, log=print) -> dict:
    run_id = f"td-{time.strftime('%Y%m%d-%H%M%S')}-{random.randrange(16**4):04x}"
    sem = asyncio.Semaphore(parallel)
    results = {}

    async def one(t):
        async with sem:
            bv, hv = base.version(t), head.version(t)
            if bv is None or hv is None:
                results[t] = {"task": t, "notes": [f"missing in {'base' if bv is None else 'head'}"],
                              "bundles": []}
                return
            log(f"[diff] {t}: base {bv.describe()} vs head {hv.describe()}")
            try:
                results[t] = await TaskDiff(pool, run_id, bv, hv, cfg, log).run()
            except Exception as e:            # one task's infra failure must not sink the run
                log(f"[diff] {t}: FAILED {type(e).__name__}: {e}")
                results[t] = {"task": t, "notes": [f"diff failed: {type(e).__name__}: {e}"],
                              "bundles": []}

    await asyncio.gather(*(one(t) for t in tasks))
    return {"run_id": run_id, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "base": {"label": base.label, "ref": base.ref, "commit": base.commit,
                     "repo": base.repo_url, "tasks_dir": base.tasks_dir},
            "head": {"label": head.label, "ref": head.ref, "commit": head.commit,
                     "repo": head.repo_url, "tasks_dir": head.tasks_dir},
            "config": {k: v for k, v in cfg.__dict__.items()},
            "tasks": [results[t] for t in tasks]}


def dump(result: dict, path: str):
    with open(path, "w") as f:
        json.dump(result, f, indent=2, default=str)
