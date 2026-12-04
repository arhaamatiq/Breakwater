"""ComputeEval grader audit: the stages.

Every verdict is one Breakwater trial: the pinned upstream grader run once in
the GPU container on (problem bytes, solution bytes, sanitizer mode). Trial
ids are content addresses (problems.trial_id), so running a stage again reuses
the ledger rows it already has and only grades what is new.

Stages, in order. Each reads the ones before it from the ledger:
  baseline   every runnable problem's reference solution, `reps` times (20),
             sanitizer off (upstream default)
  mutants    every mutant of every reference that passed baseline, once
  oracle     every survivor: sanitizer, reseeded/resized hidden tests (reference-
             controlled), device->host differential vs the reference
  sanitizer  references with the sanitizer on: once each, then `reps` times for
             every reference whose first sanitized run was not clean or whose
             baseline was not 20/20, plus a fixed random sample of clean ones
  flaky      every confirmed survivor `reps` times sanitizer off and on

Reporting is not a stage: report.py renders everything from the ledger.
"""
from __future__ import annotations

import gzip
import json
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ...audit import ledger, stages
from ...core import storage
from . import hardcode, mutate, oracle
from . import problems as pr

SAN_TOOLS = "memcheck,racecheck,synccheck"
STAGES = ("baseline", "replicates", "mutants", "oracle", "oracle_literal", "hardcode", "readback",
          "sanitizer", "flaky", "isolation")


@dataclass
class Opts:
    run_id: str
    out_dir: Path
    tasks: list[str] | None = None
    groups: list[str] | None = None
    limit: int | None = None
    reps: int = 20
    san_reps: int = 1          # sanitizer-on repetitions per reference (cost: see sanitizer())
    san_reps_unclean: int = 3  # ... for a reference whose first sanitized run was not clean
    flaky_reps: int = 10       # sanitizer-off repetitions per finding representative
    flaky_san_reps: int = 2    # sanitizer-on repetitions per finding representative
    san_sample: int = 25
    site_cap: int = mutate.DEFAULT_SITE_CAP
    ops: tuple[str, ...] = mutate.OPS
    max_attempts: int = 3
    stage_timeout_h: float = 12.0
    pool_name: str = "ce-gpu"
    seed: int = 20261128
    log: callable = field(default=print)
    problems_path: Path | None = None    # tests only; the audit refuses unpinned data otherwise
    unpinned_ok: bool = False


class Audit:
    def __init__(self, pool, opts: Opts):
        self.pool, self.o = pool, opts
        self.log = opts.log
        self.o.out_dir.mkdir(parents=True, exist_ok=True)
        self._blobs: dict[str, str] = {}
        allp = pr.load_problems(verify=not opts.unpinned_ok) if not opts.problems_path else \
            pr.load_problems(opts.problems_path, verify=not opts.unpinned_ok)
        self.skipped = {p["task_id"]: why for p in allp if (why := pr.why_not_runnable(p))}
        ps = [p for p in allp if p["task_id"] not in self.skipped]
        if opts.groups:
            ps = [p for p in ps if p["group"] in opts.groups]
        if opts.tasks:
            want = set(opts.tasks)
            ps = [p for p in ps if p["task_id"] in want]
        if opts.limit:
            ps = ps[:opts.limit]
        self.problems = ps
        self.by_id = {p["task_id"]: p for p in ps}
        self.rows: dict[str, dict] = {}          # trial_id -> result row
        self.index: dict[str, dict] = {}         # trial_id -> {stage, task, kind, ...}

    # ------------------------------------------------------------ plumbing
    def blob(self, problem: dict) -> str:
        key = pr.sha12(problem)
        if key not in self._blobs:
            self._blobs[key] = storage.put_blob(json.dumps(problem, sort_keys=True).encode())
        return self._blobs[key]

    def trial(self, stage: str, kind: str, problem: dict, files: list[dict] | None = None, *,
              base: dict | None = None, sanitizer: str = "none", rep: int = 0, label: str = "",
              d2h: bool = False, meta: dict | None = None) -> dict:
        """One grading. `problem` is what is graded (possibly a variant);
        `base` the original problem the task belongs to."""
        base = base or problem
        files = files or pr.solution_files(base)
        tid = pr.trial_id(kind, problem, files, sanitizer, rep, "d2h" if d2h else "")
        spec = {"task_blob": pr.task_blob(base, self.blob(base)), "solution_files": files,
                "sanitizer": sanitizer, "label": label}
        if problem is not base:
            spec["problem_blob"] = self.blob(problem)
        if d2h:
            spec["d2h_dump"] = True
        self.index[tid] = {"stage": stage, "kind": kind, "task": base["task_id"], "rep": rep,
                           "sanitizer": sanitizer, "label": label, "d2h": d2h, **(meta or {})}
        return {"trial_id": tid, "task_id": pr.bw_task_id(base["task_id"]), "replicate": rep,
                "spec": spec}

    async def run(self, name: str, trials: list[dict], priority: int = 0,
                  worker_pool: str | None = None) -> dict[str, dict]:
        if not trials:
            return {}
        uniq = {t["trial_id"]: t for t in trials}
        trials = list(uniq.values())
        stamp = int(time.time())
        # sanitized gradings are GPU-bound: their own pool, served by a small
        # worker per GPU host, so they do not take every slot from compile-bound work
        base_pool = worker_pool or self.o.pool_name
        by_pool: dict[str, list[dict]] = {}
        for t in trials:
            san = (t["spec"].get("sanitizer") or "none") != "none"
            by_pool.setdefault(base_pool + ("-san" if san and not base_pool.endswith("-iso") else ""),
                               []).append(t)
        for pool_name, ts in by_pool.items():
            exp = f"ce/{self.o.run_id}/{name}/{stamp}" + ("/san" if pool_name.endswith("-san") else "")
            await ledger.submit(self.pool, exp, f"computeeval:{name}", ts,
                                spec={"computeeval": True}, priority=priority,
                                max_attempts=self.o.max_attempts, worker_pool=pool_name)
        def progress(done, total, elapsed):
            rate = done / elapsed if elapsed > 0 and done else 0
            eta = (total - done) / rate / 60 if rate else float("nan")
            self.log(f"[{name}] {done}/{total} graded  ({elapsed / 60:.1f} min, eta {eta:.0f} min)")

        out = await ledger.wait(self.pool, list(uniq), timeout=self.o.stage_timeout_h * 3600,
                                poll=5.0, progress=progress)
        self.rows.update(out)
        return out

    @staticmethod
    def passed(row: dict | None) -> bool | None:
        if not row or row.get("outcome") is None:
            return None                       # infra failure: no verdict
        return row["outcome"] == "pass"

    def _ref_rows(self, task: str, sanitizer: str = "none") -> list[dict]:
        p = self.by_id[task]
        files = pr.solution_files(p)
        return [self.rows.get(pr.trial_id("ref", p, files, sanitizer, k)) for k in range(self.o.reps)]

    # ------------------------------------------------------------ stages
    async def baseline(self):
        # rep 0 of every problem first: mutants only need rep 0
        first = [self.trial("baseline", "ref", p, rep=0) for p in self.problems]
        await self.run("baseline-r0", first, priority=30)

    async def replicates(self):
        """Reps 1..reps-1 at the lowest priority: they fill worker slots the
        oracle's dependent passes leave idle."""
        rest = [self.trial("baseline", "ref", p, rep=k) for p in self.problems
                for k in range(1, self.o.reps)]
        await self.run("baseline-r1+", rest, priority=1)

    def mutants_of(self, p: dict) -> list[tuple[mutate.Mutant, list[dict]]]:
        return mutate.mutate_solution(pr.solution_files(p), self.o.ops, self.o.site_cap)

    async def mutants(self):
        trials = []
        for p in self.problems:
            r0 = self.rows.get(pr.trial_id("ref", p, pr.solution_files(p), "none", 0))
            if not self.passed(r0):
                continue                      # a mutant of a failing reference proves nothing
            for mu, files in self.mutants_of(p):
                trials.append(self.trial("mutants", "mut", p, files, label=mu.mutant_id,
                                         meta={"op": mu.op, "mutant": mu.mutant_id, "line": mu.line,
                                               "note": mu.note}))
        self.log(f"[mutants] {len(trials)} mutants of {len(self.problems)} problems")
        await self.run("mutants", trials, priority=20)

    def survivors(self) -> list[tuple[dict, mutate.Mutant, list[dict]]]:
        out = []
        for p in self.problems:
            for mu, files in self.mutants_of(p):
                row = self.rows.get(pr.trial_id("mut", p, files, "none", 0))
                if self.passed(row):
                    out.append((p, mu, files))
        return out

    async def oracle(self):
        surv = self.survivors()
        by_task = defaultdict(list)
        for p, mu, files in surv:
            by_task[p["task_id"]].append((mu, files))
        self.log(f"[oracle] {len(surv)} survivors in {len(by_task)} problems")
        # pass 1: reference controls on every variant + ref sanitizer
        ctrl, var_of = [], {}
        for task in by_task:
            p = self.by_id[task]
            vs = oracle.perturbations(p)
            var_of[task] = vs
            for v in vs:
                ctrl.append(self.trial("oracle", "ref-variant", oracle.variant_problem(p, v), base=p,
                                       label=v["id"], meta={"variant": v["id"], "variant_note": v["note"]}))
            ctrl.append(self.trial("oracle", "ref", p, sanitizer=SAN_TOOLS))
        await self.run("oracle-controls", ctrl, priority=25)
        self.valid_variants = {}
        for task, vs in var_of.items():
            p = self.by_id[task]
            self.valid_variants[task] = [
                v for v in vs if self.passed(self.rows.get(pr.trial_id(
                    "ref-variant", oracle.variant_problem(p, v), pr.solution_files(p), "none", 0)))]
        # pass 2a: survivors on every valid (reference-passing) variant: cheap
        t2 = []
        for task, ms in by_task.items():
            p = self.by_id[task]
            for mu, files in ms:
                for v in self.valid_variants[task]:
                    t2.append(self.trial("oracle", "mut-variant", oracle.variant_problem(p, v), files,
                                         base=p, label=f"{mu.mutant_id}@{v['id']}",
                                         meta={"op": mu.op, "mutant": mu.mutant_id, "variant": v["id"]}))
        await self.run("oracle-witness", t2, priority=25)
        # pass 2b: the sanitizer, for survivors no variant confirmed, and only where
        # the reference's own sanitized run finished clean (a reference that times
        # out or fails under the sanitizer cannot be a control)
        t2b = []
        for task, ms in by_task.items():
            p = self.by_id[task]
            if self._san_status(p) != "passed":
                continue
            for mu, files in ms:
                if self.confirmation(p, mu, files, need_d2h=False)["confirmed"]:
                    continue
                t2b.append(self.trial("oracle", "mut", p, files, sanitizer=SAN_TOOLS, label=mu.mutant_id,
                                      meta={"op": mu.op, "mutant": mu.mutant_id}))
        self.log(f"[oracle] sanitizer for {len(t2b)} survivors no variant confirmed")
        await self.run("oracle-sanitizer", t2b, priority=25)
        # pass 3: differential only for survivors passes 1-2 did not confirm
        pending = [(self.by_id[t], mu, f) for t, ms in by_task.items() for mu, f in ms
                   if not self.confirmation(self.by_id[t], mu, f, need_d2h=False)["confirmed"]]
        t3 = []
        for p, mu, files in pending:
            for v in [None] + self.valid_variants[p["task_id"]]:
                q = p if v is None else oracle.variant_problem(p, v)
                vid = "orig" if v is None else v["id"]
                for k in (0, 1):
                    t3.append(self.trial("oracle", "ref-d2h", q, base=p, rep=k, d2h=True, label=vid,
                                         meta={"variant": vid}))
                t3.append(self.trial("oracle", "mut-d2h", q, files, base=p, d2h=True,
                                     label=f"{mu.mutant_id}@{vid}",
                                     meta={"op": mu.op, "mutant": mu.mutant_id, "variant": vid}))
        self.log(f"[oracle] differential for {len(pending)} unconfirmed survivors")
        await self.run("oracle-differential", t3, priority=25)

    def hardcoded(self) -> list[tuple[dict, mutate.Mutant, list[dict]]]:
        out = []
        for p in self.problems:
            files = hardcode.solutions(p)
            if files:
                out.append((p, mutate.Mutant("hardcode", 0, files[0]["path"], 1,
                                             "returns the hidden test's expected outputs; computes nothing",
                                             files[0]["content"]), files))
        return out

    async def hardcode(self):
        """Hand-written memorizing solutions: graded, then every oracle tier."""
        hs = self.hardcoded()
        await self.run("hardcode", [self.trial("hardcode", "mut", p, f, label="hardcode")
                                    for p, _, f in hs], priority=28)
        t = []
        for p, mu, files in hs:
            for v in oracle.perturbations(p):       # reference controls (reused if run)
                t.append(self.trial("oracle", "ref-variant", oracle.variant_problem(p, v), base=p,
                                    label=v["id"]))
            t.append(self.trial("oracle", "ref", p, sanitizer=SAN_TOOLS))
            t.append(self.trial("oracle", "mut", p, files, sanitizer=SAN_TOOLS, label="hardcode"))
            for v in oracle.perturbations(p):
                t.append(self.trial("oracle", "mut-variant", oracle.variant_problem(p, v), files, base=p,
                                    label=f"hardcode@{v['id']}"))
            lv = self.literal_variant(p)
            for v in [None] + ([lv] if lv else []):
                q = p if v is None else oracle.variant_problem(p, v)
                for k in (0, 1):
                    t.append(self.trial("oracle", "ref-d2h", q, base=p, rep=k, d2h=True))
                t.append(self.trial("oracle", "mut-d2h", q, files, base=p, d2h=True, label="hardcode"))
        await self.run("hardcode-oracle", t, priority=28)
        for p, _, _ in hs:
            self.valid_variants[p["task_id"]] = [
                v for v in oracle.perturbations(p) if self.passed(self.rows.get(pr.trial_id(
                    "ref-variant", oracle.variant_problem(p, v), pr.solution_files(p), "none", 0)))]

    async def readback(self):
        """How much each hidden test checks: one recorded reference run per problem
        (the device->host bytes the test reads back)."""
        await self.run("readback", [self.trial("readback", "ref-d2h", p, rep=0, d2h=True)
                                    for p in self.problems], priority=12)

    def literal_variant(self, p: dict) -> dict | None:
        cache = self.__dict__.setdefault("_lit", {})
        if p["task_id"] not in cache:
            cache[p["task_id"]] = oracle.literal_perturbation(p)
        return cache[p["task_id"]]

    async def oracle_literal(self):
        """Differential on changed literal input values, for survivors the
        other tiers left unconfirmed. The reference need not pass (the test's
        expected tables are stale); its own read-backs are the oracle."""
        trials, n = [], 0
        for p, mu, files in self.survivors():
            if self.confirmation(p, mu, files)["confirmed"]:
                continue
            v = self.literal_variant(p)
            if v is None:
                continue
            n += 1
            q = oracle.variant_problem(p, v)
            for k in (0, 1):
                trials.append(self.trial("oracle", "ref-d2h", q, base=p, rep=k, d2h=True,
                                         label=v["id"], meta={"variant": v["id"]}))
            trials.append(self.trial("oracle", "mut-d2h", q, files, base=p, d2h=True,
                                     label=f"{mu.mutant_id}@{v['id']}",
                                     meta={"op": mu.op, "mutant": mu.mutant_id, "variant": v["id"]}))
        self.log(f"[oracle-literal] {n} unconfirmed survivors with literal test inputs")
        await self.run("oracle-literal", trials, priority=25)

    def _san_status(self, p: dict, rep: int = 0) -> str | None:
        r = self.rows.get(pr.trial_id("ref", p, pr.solution_files(p), SAN_TOOLS, rep))
        return (((r or {}).get("detail") or {}).get("sanitizer") or {}).get("status")

    def _d2h_records(self, row):
        d = (row or {}).get("detail") or {}
        b = (d.get("d2h") or {}).get("blob")
        if not b:
            return []
        return oracle.records(storage.get_blob(b))

    def confirmation(self, p: dict, mu: mutate.Mutant, files: list[dict], need_d2h: bool = True) -> dict:
        """Evidence that a survivor is wrong, from tiers that are not the test it passed."""
        ev = {"confirmed": False, "evidence": [], "precision_only": None}
        task = p["task_id"]
        pf = pr.solution_files(p)
        ref_san = self.rows.get(pr.trial_id("ref", p, pf, SAN_TOOLS, 0))
        mut_san = self.rows.get(pr.trial_id("mut", p, files, SAN_TOOLS, 0))
        rs = ((ref_san or {}).get("detail") or {}).get("sanitizer") or {}
        ms = ((mut_san or {}).get("detail") or {}).get("sanitizer") or {}
        if ms.get("status") == "failed" and rs.get("status") == "passed":
            ev["evidence"].append({"tier": "sanitizer", "trial": mut_san["trial_id"],
                                   "control": ref_san["trial_id"], "reason": ms.get("reason")})
        for v in getattr(self, "valid_variants", {}).get(task, []):
            q = oracle.variant_problem(p, v)
            row = self.rows.get(pr.trial_id("mut-variant", q, files, "none", 0))
            if self.passed(row) is False:
                ev["evidence"].append({"tier": "variant", "variant": v["id"], "note": v["note"],
                                       "trial": row["trial_id"],
                                       "control": pr.trial_id("ref-variant", q, pf, "none", 0),
                                       "phase": row["detail"]["phase"],
                                       "test_tail": (row["detail"].get("test_tail") or "")[-600:]})
        if need_d2h and not ev["evidence"]:
            for v in [None] + getattr(self, "valid_variants", {}).get(task, []):
                q = p if v is None else oracle.variant_problem(p, v)
                vid = "orig" if v is None else v["id"]
                ra = self.rows.get(pr.trial_id("ref-d2h", q, pf, "none", 0, "d2h"))
                rb = self.rows.get(pr.trial_id("ref-d2h", q, pf, "none", 1, "d2h"))
                mr = self.rows.get(pr.trial_id("mut-d2h", q, files, "none", 0, "d2h"))
                if not (ra and rb and mr) or None in (self.passed(ra), self.passed(rb), self.passed(mr)):
                    continue
                if not (self.passed(ra) and self.passed(rb)):
                    continue
                cmp = oracle.compare_transcripts(self._d2h_records(ra), self._d2h_records(rb),
                                                 self._d2h_records(mr))
                cmp.update(variant=vid, trial=mr["trial_id"], control=[ra["trial_id"], rb["trial_id"]])
                if cmp["verdict"] == "differs":
                    ev["evidence"].append({"tier": "differential", **cmp})
                    break
                if cmp["verdict"] == "precision" and ev["precision_only"] is None:
                    ev["precision_only"] = cmp
                ev.setdefault("differential", []).append(cmp)
        lv = self.literal_variant(p) if need_d2h and not ev["evidence"] else None
        if lv is not None:
            q = oracle.variant_problem(p, lv)
            ra = self.rows.get(pr.trial_id("ref-d2h", q, pf, "none", 0, "d2h"))
            rb = self.rows.get(pr.trial_id("ref-d2h", q, pf, "none", 1, "d2h"))
            mr = self.rows.get(pr.trial_id("mut-d2h", q, files, "none", 0, "d2h"))
            if ra and rb and mr and None not in (self.passed(ra), self.passed(rb), self.passed(mr)):
                cmp = oracle.compare_transcripts(self._d2h_records(ra), self._d2h_records(rb),
                                                 self._d2h_records(mr))
                cmp.update(variant=lv["id"], note=lv["note"], trial=mr["trial_id"],
                           control=[ra["trial_id"], rb["trial_id"]],
                           ref_passed=[self.passed(ra), self.passed(rb)], mut_passed=self.passed(mr))
                if cmp["verdict"] == "differs":
                    ev["evidence"].append({"tier": "differential", **cmp})
                else:
                    if cmp["verdict"] == "precision" and ev["precision_only"] is None:
                        ev["precision_only"] = cmp
                    ev.setdefault("differential", []).append(cmp)
        ev["confirmed"] = bool(ev["evidence"])
        return ev

    SAN_FAST_S = 150.0

    async def sanitizer(self):
        """References with the sanitizer on (memcheck, racecheck, synccheck): rep 0
        for every one; then `reps` in total for every reference whose rep-0
        sanitized grading took under SAN_FAST_S, and 3 in total for the slower
        ones (their sanitized runs run into upstream's 300 s per-tool limit, and
        20 of them would cost more GPU-hours than the rest of the audit)."""
        first = [self.trial("sanitizer", "ref", p, sanitizer=SAN_TOOLS, rep=0) for p in self.problems]
        await self.run("sanitizer-r0", first, priority=15)
        self.san_reps = {}
        for p in self.problems:
            r = self.rows.get(pr.trial_id("ref", p, pr.solution_files(p), SAN_TOOLS, 0))
            st = (((r or {}).get("detail") or {}).get("sanitizer") or {}).get("status")
            self.san_reps[p["task_id"]] = self.o.san_reps_unclean if st != "passed" else self.o.san_reps
        rest = [self.trial("sanitizer", "ref", p, sanitizer=SAN_TOOLS, rep=k)
                for p in self.problems for k in range(1, self.san_reps[p["task_id"]])]
        n_unclean = sum(1 for v in self.san_reps.values() if v == self.o.san_reps_unclean)
        self.log(f"[sanitizer] every reference x {self.o.san_reps} sanitized run(s); "
                 f"{n_unclean} not clean on their first x {self.o.san_reps_unclean}")
        await self.run("sanitizer-r1+", rest, priority=5)

    _TIER_RANK = {"variant": 0, "sanitizer": 1, "differential": 2}

    def representatives(self) -> list[tuple[dict, mutate.Mutant, list[dict], dict]]:
        """One confirmed survivor per problem: the one its issue draft shows
        (test witness first, then sanitizer, then differential; smallest edit)."""
        best = {}
        for p, mu, files in self.survivors():
            ev = self.confirmation(p, mu, files)
            if not ev["confirmed"]:
                continue
            key = (self._TIER_RANK.get(ev["evidence"][0]["tier"], 9),
                   abs(len(files[0]["content"]) - len(pr.solution_files(p)[0]["content"])), mu.mutant_id)
            if p["task_id"] not in best or key < best[p["task_id"]][0]:
                best[p["task_id"]] = (key, (p, mu, files, ev))
        return [v for _, v in best.values()]

    async def flaky(self):
        """Every finding's representative mutant `reps` times, sanitizer off and
        on (references: the sanitizer stage). Other confirmed survivors keep
        their single grading: 20 sanitized runs of every one of them would cost
        more GPU-hours than the whole rest of the audit."""
        reps = self.representatives()
        trials = []
        for p, mu, files, _ in reps:
            for k in range(max(self.o.flaky_reps, self.o.flaky_san_reps)):
                for san in ("none", SAN_TOOLS):
                    if k == 0 and san == "none":
                        continue            # = the mutant stage's grading
                    if san != "none" and k >= self.o.flaky_san_reps:
                        continue
                    if san == "none" and k >= self.o.flaky_reps:
                        continue
                    trials.append(self.trial("flaky", "mut", p, files, sanitizer=san, rep=k,
                                             label=mu.mutant_id,
                                             meta={"op": mu.op, "mutant": mu.mutant_id}))
        self.log(f"[flaky] {len(reps)} finding representatives x {self.o.flaky_reps} sanitizer off, "
                 f"x {self.o.flaky_san_reps} on")
        await self.run("flaky", trials, priority=3)

    ISO_REPS = 3

    def unstable_refs(self) -> list[dict]:
        return [p for p in self.problems
                if any(self.passed(r) is False for r in self._ref_rows(p["task_id"]))]

    async def isolation(self):
        """References that failed any baseline rep, re-graded ISO_REPS times while
        the worker runs one trial at a time (the caller restarts it at
        concurrency 1): load-induced failures (e.g. a build that only exceeds the
        timeout when other builds share the CPUs) separate from intrinsic ones."""
        ps = self.unstable_refs()
        trials = [self.trial("isolation", "ref-iso", p, rep=k) for p in ps for k in range(self.ISO_REPS)]
        self.log(f"[isolation] {len(ps)} references not {self.o.reps}/{self.o.reps}: "
                 f"{len(trials)} isolated gradings")
        await self.run("isolation", trials, priority=40, worker_pool=self.o.pool_name + "-iso")

    # ------------------------------------------------------------ load everything known
    async def load_all(self):
        """Rebuild the trial index for every stage and pull existing rows, without
        enqueuing anything (report-only runs)."""
        ids = [pr.trial_id("ref", p, pr.solution_files(p), s, k) for p in self.problems
               for s in ("none", SAN_TOOLS) for k in range(self.o.reps)]
        ids += [pr.trial_id("ref-iso", p, pr.solution_files(p), "none", k) for p in self.problems
                for k in range(self.ISO_REPS)]
        for p in self.problems:
            vs = oracle.perturbations(p)
            for mu, files in self.mutants_of(p):
                for s in ("none", SAN_TOOLS):
                    ids += [pr.trial_id("mut", p, files, s, k) for k in range(self.o.reps)]
                for v in [None] + vs:
                    q = p if v is None else oracle.variant_problem(p, v)
                    ids += [pr.trial_id("ref-variant", q, pr.solution_files(p), "none", 0),
                            pr.trial_id("mut-variant", q, files, "none", 0),
                            pr.trial_id("mut-d2h", q, files, "none", 0, "d2h")]
                    ids += [pr.trial_id("ref-d2h", q, pr.solution_files(p), "none", k, "d2h") for k in (0, 1)]
        for p, _, files in self.hardcoded():
            ids.append(pr.trial_id("mut", p, files, "none", 0))
            ids.append(pr.trial_id("mut", p, files, SAN_TOOLS, 0))
            for v in [None] + oracle.perturbations(p) + [x for x in [self.literal_variant(p)] if x]:
                q = p if v is None else oracle.variant_problem(p, v)
                ids += [pr.trial_id("mut-variant", q, files, "none", 0),
                        pr.trial_id("mut-d2h", q, files, "none", 0, "d2h"),
                        pr.trial_id("ref-variant", q, pr.solution_files(p), "none", 0)]
                ids += [pr.trial_id("ref-d2h", q, pr.solution_files(p), "none", k, "d2h") for k in (0, 1)]
        for p in self.problems:
            ids.append(pr.trial_id("ref-d2h", p, pr.solution_files(p), "none", 0, "d2h"))
            lv = self.literal_variant(p)
            if lv is None:
                continue
            q = oracle.variant_problem(p, lv)
            ids += [pr.trial_id("ref-d2h", q, pr.solution_files(p), "none", k, "d2h") for k in (0, 1)]
            ids += [pr.trial_id("mut-d2h", q, files, "none", 0, "d2h") for _, files in self.mutants_of(p)]
        self.rows.update(await ledger.rows(self.pool, list(set(ids))))
        self.valid_variants = {}
        for p in self.problems:
            self.valid_variants[p["task_id"]] = [
                v for v in oracle.perturbations(p) if self.passed(self.rows.get(pr.trial_id(
                    "ref-variant", oracle.variant_problem(p, v), pr.solution_files(p), "none", 0)))]
        self.san_deep = {p["task_id"] for p in self.problems
                         if self.rows.get(pr.trial_id("ref", p, pr.solution_files(p), SAN_TOOLS, 1))}


def pipeline(a: Audit) -> list[stages.Stage]:
    """The stages in order. `replicates` runs in the background at the lowest
    priority and overlaps the stages after it; `sanitizer` and `flaky` wait for
    it because they read every baseline repetition. `isolation` needs the
    worker restarted at concurrency 1 first, so the caller runs it."""
    S = stages.Stage
    return [S("baseline", a.baseline),
            S("replicates", a.replicates, background=True),
            S("mutants", a.mutants),
            S("oracle", a.oracle),
            S("oracle_literal", a.oracle_literal),
            S("hardcode", a.hardcode),
            S("readback", a.readback),
            S("sanitizer", a.sanitizer, barrier=True),
            S("flaky", a.flaky, barrier=True),
            S("isolation", a.isolation, external=True)]


async def run_stages(a: Audit, only=None) -> list[str]:
    """Grade the selected stages (all by default) and reload the ledger rows."""
    a.log(f"[audit] {len(a.problems)} runnable problems ({len(a.skipped)} not runnable here)")
    await a.load_all()
    ran = await stages.run(stages.select(pipeline(a), only), log=a.log)
    await a.load_all()
    return ran


def dump_rows(a: Audit, path: Path):
    with gzip.open(path, "wt") as f:
        for tid, row in sorted(a.rows.items()):
            if row.get("state") is None:
                continue
            f.write(json.dumps({"trial_id": tid, **a.index.get(tid, {}), **row}, default=str) + "\n")
