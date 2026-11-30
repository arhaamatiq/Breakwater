"""Missing-barrier check without the sanitizer: an LLVM pass over each solution's device IR.

  python -m breakwater.computeeval barriers [--run-id ce-2026-2] [--l4-containers 4] [--gpu-budget-s 900]
                                            [--no-gpu] [--rescore]

Targets (all read from the audit run's own files, nothing chosen by hand):
  broken      the removed-barrier mutants the audit confirmed wrong with Compute Sanitizer
              as the only evidence (survivors.json: op sync_remove, class confirmed_wrong,
              every evidence tier "sanitizer"); regenerated with mutate.py and checked
              against the audit's mutant ids (content hashes)
  references  every runnable problem's reference solution (per_problem.csv)

Pass side (Modal, CPU only; deploy/computeeval/barrier_modal.py): every solution .cu file
-> clang --cuda-device-only -emit-llvm -> opt -passes=barrier-race. Files clang cannot
compile are logged and skipped.

Sanitizer side: racecheck and synccheck verdicts and wall times for the same programs from
the audit's own sanitized gradings (results.jsonl.gz, RTX 4090), plus a fresh sample on
Modal L4s (each problem's reference and one broken mutant), where the pass runs in the same
container so both are timed on one machine. Each L4 container stops starting new programs
once --gpu-budget-s is spent; the sample starts before the CPU analysis and runs alongside it.

A mutant counts as caught when the pass reports a (kernel, read line, write line) pair on it
that it does not report on the problem's reference; the only difference between the two
files is the removed barrier. A reference counts as flagged when the pass reports any pair;
a flagged reference that racecheck clears in every audit run is a false alarm. Only pairs
with at least one access in the problem's own files count (pairs entirely inside toolkit or
CUTLASS headers are kept in the raw rows and counted apart).

Writes reports/computeeval/<run-id>/barriers/ (raw rows, table, ledger rows) and merges the
ledger rows into the run's ledger.jsonl and the table into FINDINGS.md.
"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

from . import problems as pr
from .mutate import mutate_solution

REPO = Path(__file__).resolve().parents[3]
MODAL_APP = REPO / "deploy/computeeval/barrier_modal.py"
SELFCHECK = REPO / "deploy/computeeval/barrier_pass/selfcheck/kernels.cu"
SECTION_START = "<!-- barrier-pass:start -->"
SECTION_END = "<!-- barrier-pass:end -->"


def _p(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# ------------------------------------------------------------------ targets

def broken_survivors(audit: Path) -> list[dict]:
    surv = json.loads((audit / "survivors.json").read_text())
    return [s for s in surv if s["op"] == "sync_remove" and s["class"] == "confirmed_wrong"
            and s["evidence"] and all(e["tier"] == "sanitizer" for e in s["evidence"])]


def _job(jid: str, kind: str, p: dict, solution: list[dict], mutant: dict | None = None) -> dict:
    return {"id": jid, "kind": kind, "task": p["task_id"], "mutant": mutant,
            "context_files": [{"path": f["path"], "content": f["content"]} for f in p.get("context_files") or []],
            "test_files": [{"path": f["path"], "content": f["content"]} for f in p.get("test_files") or []],
            "solution_files": solution, "build_command": p["build_command"],
            "test_command": p["test_command"], "timeout_seconds": p.get("timeout_seconds")}


def targets(audit: Path) -> tuple[list[dict], list[dict]]:
    probs = {p["task_id"]: p for p in pr.load_problems()}
    tasks = [r["task"] for r in csv.DictReader(open(audit / "per_problem.csv"))]
    refs = [_job(f"ref/{t}", "ref", probs[t], pr.solution_files(probs[t])) for t in tasks]
    broken = []
    for s in broken_survivors(audit):
        p = probs[s["task"]]
        hits = [(m, files) for m, files in mutate_solution(pr.solution_files(p), ops=("sync_remove",))
                if m.mutant_id == s["mutant"]]
        if len(hits) != 1:
            raise SystemExit(f"{s['task']} {s['mutant']}: mutate.py no longer produces this mutant")
        m, files = hits[0]
        broken.append(_job(f"mut/{s['task']}/{s['mutant']}", "mut", p, files,
                           {"id": s["mutant"], "line": s["line"], "note": s["note"], "path": m.path,
                            "san_trial": s["evidence"][0]["trial"],
                            "san_control": s["evidence"][0].get("control")}))
    return broken, refs


def selfcheck_job() -> dict:
    return {"id": "selfcheck", "kind": "selfcheck", "task": None, "mutant": None, "context_files": [],
            "solution_files": [{"path": "kernels.cu", "content": SELFCHECK.read_text()}],
            "build_command": "nvcc -o selfcheck kernels.cu", "test_command": "", "timeout_seconds": None}


def grade_selfcheck(res: dict) -> list[dict]:
    """flag_* kernels must have a finding, ok_* kernels none."""
    import re
    rows = []
    for u in res["units"]:
        if u.get("status") != "ok":
            return [{"kernel": u["path"], "expect": "compile", "got": u.get("status"), "ok": False}]
        for r in u["records"]:
            if r.get("record") != "kernel":
                continue
            m = re.search(r"\b(ok|flag)_\w+", r["kernel"])
            if not m:
                continue
            expect = m.group(1) == "flag"
            rows.append({"kernel": m.group(0), "expect": "flag" if expect else "quiet",
                         "findings": r["findings"], "ok": (r["findings"] > 0) == expect})
    return rows


# References the pass flags in a grid-stride loop with no barrier at the end of the loop body
# (a write in the next iteration can overwrite what another thread still reads). Their hidden
# tests launch ceil(size / blockSize) blocks, so each block runs one iteration and racecheck
# never sees the second one. The check re-runs racecheck with the reference unchanged and the
# hidden test's first (correctness) launch changed to a single block. Chosen after reading the
# pass's flags; reported apart from the table's counts.
LATENT = {
    "CUDA/165": ("dim3(numBlocks), dim3(blockSize), args, sharedBytes, stream)",
                 "dim3(1), dim3(blockSize), args, sharedBytes, stream)", ""),
    "CUDA/140": ("k_measureSimilarity, gridSize, blockSize", "k_measureSimilarity, dim3(1, 1, 1), blockSize",
                 "inconclusive: the largest test input (35 elements + 2 x 8 padding) fits in one 256-thread "
                 "block, so even one block runs the loop once"),
}


def latent_jobs(refs: list[dict]) -> list[dict]:
    out = []
    for j in refs:
        if j["task"] not in LATENT:
            continue
        old, new, _ = LATENT[j["task"]]
        tests = []
        for f in j["test_files"]:
            c = f["content"]
            if old in c:
                c = c.replace(old, new, 1)
            tests.append({"path": f["path"], "content": c})
        if tests == j["test_files"]:
            raise SystemExit(f"{j['task']}: latent-race patch no longer applies to the hidden test")
        out.append({**j, "id": f"latent/{j['task']}", "kind": "latent", "test_files": tests})
    return out


# ------------------------------------------------------------------ audit sanitizer rows

def audit_sanitizer(audit: Path, broken: list[dict], tasks: list[str]) -> dict:
    """racecheck/synccheck status and wall seconds per program, from the audit's own gradings."""
    want_mut = {b["mutant"]["san_trial"]: b["id"] for b in broken}
    task_keys = {pr.bw_task_id(t)[3:]: t for t in tasks}  # CUDA_110 -> CUDA/110
    out: dict[str, dict] = {}
    with gzip.open(audit / "results.jsonl.gz", "rt") as f:
        for line in f:
            r = json.loads(line)
            tid = r["trial_id"]
            parts = tid.split("/")
            if "racecheck" not in parts[5]:
                continue
            if tid in want_mut:
                key = want_mut[tid]
            elif parts[1] == "ref" and parts[2] in task_keys:
                key = f"ref/{task_keys[parts[2]]}"
            else:
                continue
            d = r.get("detail") or {}
            secs = {c["tag"]: c["seconds"] for c in d.get("commands") or []}
            tools = {t["tool"]: t for t in ((d.get("sanitizer") or {}).get("tools") or [])}
            run = {"trial": tid, "phase": d.get("phase"), "build_s": secs.get("build")}
            for tool in ("racecheck", "synccheck"):
                t = tools.get(tool)
                st = None if t is None else t["status"]
                log = (t or {}).get("log_tail") or ""
                # the only "hazard" is the tool's notice that it cannot follow a child-kernel launch
                if st == "failed" and "Dynamic Parallelism is not supported" in log and "Error:" not in log \
                        and "Race reported" not in log:
                    st = "cdp_notice"
                run[tool] = None if t is None else {"status": st, "reason": t.get("reason"),
                                                    "wall_s": secs.get(f"sanitizer-{tool}")}
            out.setdefault(key, {"runs": []})["runs"].append(run)
    for key, v in out.items():
        for tool in ("racecheck", "synccheck"):
            st = [r[tool]["status"] for r in v["runs"] if r[tool]]
            ws = [r[tool]["wall_s"] for r in v["runs"] if r[tool] and r[tool]["wall_s"] is not None]
            v[tool] = {"status": ("failed" if "failed" in st else "passed" if st and all(s == "passed" for s in st)
                                  else "cdp_notice" if "cdp_notice" in st else "invalid" if st else "not_run"),
                       "runs": Counter(st), "wall_s": statistics.median(ws) if ws else None}
    return out


# ------------------------------------------------------------------ scoring

def _library(f: dict) -> bool:
    """Both accesses inside toolkit/CUTLASS headers (absolute paths: CCCL's CUB and thrust
    templates, cooperative groups, ...), none in the problem's own files."""
    return f["read"]["file"].startswith("/") and f["write"]["file"].startswith("/")


def _all_findings(res: dict) -> list[dict]:
    return [rec for u in res["units"] if u.get("status") == "ok" for rec in u.get("records", [])
            if rec.get("record") == "finding"]


def _findings(res: dict) -> list[dict]:
    """Pairs with at least one access in the problem's own code: what a verdict counts."""
    return [f for f in _all_findings(res) if not _library(f)]


def _key(f: dict) -> tuple:
    return (f["kernel"], Path(f["read"]["file"]).name, f["read"]["line"], Path(f["write"]["file"]).name,
            f["write"]["line"])


def _status(res: dict) -> str:
    st = [u["status"] for u in res["units"]]
    if any(s == "compile_error" for s in st):
        return "compile_error"
    if any(s == "opt_error" for s in st):
        return "opt_error"
    if all(s == "no_device_code" for s in st):
        return "no_device_code"
    return "ok"


def _times(res: dict) -> dict:
    w = c = 0.0
    for u in res["units"]:
        for step in ("clang", "opt"):
            if step in u:
                w += u[step]["wall_s"]
                c += u[step]["cpu_s"]
    return {"wall_s": round(w, 4), "cpu_s": round(c, 4)}


def _kernels(res: dict) -> int:
    return sum(1 for u in res["units"] if u.get("status") == "ok" for r in u.get("records", [])
               if r.get("record") == "kernel")


def score(broken, refs, results: dict, audit_san: dict) -> dict:
    ref_by_task = {j["task"]: j for j in refs}
    rows_b, rows_r = [], []
    for j in broken:
        res = results[j["id"]]
        ref_res = results[ref_by_task[j["task"]]["id"]]
        st = _status(res)
        mine, theirs = _findings(res), {_key(f) for f in _findings(ref_res)}
        new = [f for f in mine if _key(f) not in theirs]
        if st != "ok":
            verdict = "not_analysed"
        elif new:
            verdict = "caught"
        elif mine:
            verdict = "missed_flagged_like_reference"
        else:
            verdict = "missed"
        san = audit_san.get(j["id"], {})
        rows_b.append({"id": j["id"], "task": j["task"], "mutant": j["mutant"]["id"],
                       "removed": j["mutant"]["note"], "line": j["mutant"]["line"], "status": st,
                       "verdict": verdict, "new_findings": new, "findings": len(mine),
                       "ref_findings": len(theirs), "time": _times(res), "kernels": _kernels(res),
                       "racecheck": san.get("racecheck"), "synccheck": san.get("synccheck"),
                       "san_trials": [r["trial"] for r in san.get("runs", [])]})
    for j in refs:
        res = results[j["id"]]
        st = _status(res)
        mine = _findings(res)
        san = audit_san.get(j["id"], {})
        rc = (san.get("racecheck") or {}).get("status", "not_run")
        flagged = st == "ok" and bool(mine)
        lib = [f for f in _all_findings(res) if _library(f)]
        rows_r.append({"id": j["id"], "task": j["task"], "group": None, "status": st, "flagged": flagged,
                       "library_only": st == "ok" and not mine and bool(lib), "library_pairs": len(lib),
                       "false_alarm": flagged and rc == "passed", "findings": mine, "time": _times(res),
                       "kernels": _kernels(res), "racecheck": san.get("racecheck"),
                       "synccheck": san.get("synccheck"), "san_trials": [r["trial"] for r in san.get("runs", [])],
                       "compile_errors": [{"path": u["path"], "stderr_tail": u["clang"].get("stderr_tail", "")}
                                          for u in res["units"] if u.get("status") == "compile_error"]})
    return {"broken": rows_b, "refs": rows_r}


# ------------------------------------------------------------------ table

def _q(xs: list[float]) -> str:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return "–"
    p90 = xs[min(len(xs) - 1, int(round(0.9 * (len(xs) - 1))))]
    return f"{statistics.median(xs):.2f} s (p90 {p90:.2f}, max {xs[-1]:.2f}, n={len(xs)})"


def _first_error(stderr: str) -> str:
    for line in stderr.splitlines():
        if "error" in line:
            return line.strip()[:200]
    return stderr.strip().splitlines()[-1][:200] if stderr.strip() else ""


def render(sc: dict, l4: dict | None, prov: dict, cost: dict, selfcheck: list | None = None) -> str:
    B, R = sc["broken"], sc["refs"]
    nb, nr = len(B), len(R)
    caught = [b for b in B if b["verdict"] == "caught"]
    missed = [b for b in B if b["verdict"] in ("missed", "missed_flagged_like_reference")]
    na_b = [b for b in B if b["verdict"] == "not_analysed"]
    rc_b = Counter((b["racecheck"] or {}).get("status", "not_run") for b in B)
    sc_b = Counter((b["synccheck"] or {}).get("status", "not_run") for b in B)
    ok_r = [r for r in R if r["status"] == "ok"]
    flagged = [r for r in R if r["flagged"]]
    fa = [r for r in R if r["false_alarm"]]
    rc_r = Counter((r["racecheck"] or {}).get("status", "not_run") for r in R)
    sy_r = Counter((r["synccheck"] or {}).get("status", "not_run") for r in R)
    flag_rc = [r for r in flagged if (r["racecheck"] or {}).get("status") == "failed"]
    flag_cdp = [r for r in flagged if (r["racecheck"] or {}).get("status") == "cdp_notice"]
    rc_only = [r for r in R if not r["flagged"] and (r["racecheck"] or {}).get("status") == "failed"]
    rst = Counter(r["status"] for r in R)
    progs = [x for x in B + R if x["status"] == "ok"]
    pass_wall = [x["time"]["wall_s"] for x in progs]
    pass_cpu = [x["time"]["cpu_s"] for x in progs]
    race_w = [(x["racecheck"] or {}).get("wall_s") for x in B + R]
    sync_w = [(x["synccheck"] or {}).get("wall_s") for x in B + R]
    md = [SECTION_START, "## Missing-barrier check without the sanitizer (LLVM pass)", "",
          "`barrier-race` (`deploy/computeeval/barrier_pass/`) reads each solution's device LLVM IR "
          "(clang `--cuda-device-only -emit-llvm`) and flags a shared-memory read that can see another "
          "thread's write with no barrier in between. Command: `uv run --with modal==1.6.4 python -m "
          "breakwater.computeeval barriers`. Raw rows: `barriers/`. Limits: `deploy/computeeval/README.md`.", "",
          f"Targets: the {nb} removed-barrier solutions the audit confirmed wrong with the sanitizer as the only "
          f"evidence, and the {nr} reference solutions."
          + (f" Self-check first (`barrier_pass/selfcheck/kernels.cu`): {sum(r['ok'] for r in selfcheck)}/"
             f"{len(selfcheck)} kernels flagged or left alone as their names say." if selfcheck else ""), "",
          "| | barrier-race pass | racecheck | synccheck |", "|---|---|---|---|",
          f"| removed-barrier solutions caught (of {nb}) | **{len(caught)}** | {rc_b['failed']} | {sc_b['failed']} |",
          f"| missed | {len(missed)} | {nb - rc_b['failed']} | {nb - sc_b['failed']} |",
          f"| not analysed (clang could not compile) | {len(na_b)} | – | – |",
          f"| references flagged (of {nr}) | {len(flagged)} | {rc_r['failed']} | {sy_r['failed']} |",
          f"| flagged by both (racecheck reports a race) | {len(flag_rc)} ({', '.join(r['task'] for r in flag_rc)}) | "
          f"{len(flag_rc)} | – |",
          f"| races racecheck reports that the pass does not flag | "
          f"{len(rc_only)} ({', '.join(r['task'] for r in rc_only)}) | – | – |",
          f"| flagged, racecheck gives no verdict (child-kernel launch not supported) | "
          f"{len(flag_cdp)} ({', '.join(r['task'] for r in flag_cdp) or '–'}) | {rc_r['cdp_notice']} | {sy_r['cdp_notice']} |",
          f"| false alarms (flagged, racecheck clean in every audit run) | **{len(fa)}** | – | – |",
          f"| references with pairs only inside CUDA's own headers (CUB/thrust; not counted) | "
          f"{sum(1 for r in R if r['library_only'])} | – | – |",
          f"| references with no verdict | {nr - len(ok_r)} (compile error {rst['compile_error']}, "
          f"no device code {rst['no_device_code']}, opt error {rst['opt_error']}) | "
          f"{rc_r['invalid'] + rc_r['not_run'] + rc_r['cdp_notice']} (timeout/invalid {rc_r['invalid']}, not run "
          f"{rc_r['not_run']}, child-kernel notice {rc_r['cdp_notice']}) | "
          f"{sy_r['invalid'] + sy_r['not_run'] + sy_r['cdp_notice']} |",
          f"| time per program, wall | {_q(pass_wall)} | {_q(race_w)} | {_q(sync_w)} |",
          f"| time per program, CPU | {_q(pass_cpu)} | – | – |",
          f"| time on the {nb} removed-barrier programs, wall | {_q([b['time']['wall_s'] for b in B if b['status'] == 'ok'])} "
          f"| {_q([(b['racecheck'] or {}).get('wall_s') for b in B])} | {_q([(b['synccheck'] or {}).get('wall_s') for b in B])} |",
          "| needs | the source and a CPU | a GPU, the built test binary and its inputs | same |", "",
          f"Pass times: clang + opt on a Modal CPU container "
          f"({prov.get('analyze', {}).get('cpu', '?').replace(', unknown', '')}), "
          "programs run one at a time per container, over every program clang compiled. Sanitizer times: "
          "the audit's sanitized gradings on RTX 4090 (median over runs per program; the test binary's own "
          "run time included, the nvcc build not). racecheck's 33/33 on the broken set is by construction: "
          "the set is the mutants racecheck confirmed.", ""]
    md += ["A racecheck run whose only hazard is the tool's \"CUDA Dynamic Parallelism is not supported\" notice "
           "is counted as no verdict, not as a race. The races racecheck reports and the pass misses: a kernel "
           "inside a math library has nothing for the pass to read, and an index that leaves out a thread "
           "dimension the launch uses (threads that differ only in threadIdx.z sharing [threadIdx.y][threadIdx.x]) "
           "is taken as one thread per element (README limits).", ""]
    md += ["### The removed-barrier solutions", "",
           "| problem | mutant | removed (line) | pass | first new pair (read ← write) | pass s | racecheck | synccheck |",
           "|---|---|---|---|---|---|---|---|"]
    for b in sorted(B, key=lambda x: (x["task"], x["mutant"])):
        nf = b["new_findings"][0] if b["new_findings"] else None
        pair = f"{nf['read']['line']} ← {nf['write']['line']}: {nf['why']}" if nf else "–"
        rc, sy = b["racecheck"] or {}, b["synccheck"] or {}
        md.append(f"| {b['task']} | `{b['mutant']}` | {b['removed'].replace('removed ', '')} ({b['line']}) | "
                  f"{b['verdict']} | {pair} | {b['time']['wall_s']:.2f} | {rc.get('status', '–')} "
                  f"{rc.get('wall_s') or 0:.1f} s | {sy.get('status', '–')} {sy.get('wall_s') or 0:.1f} s |")
    md += ["", "### References the pass flags", "",
           "| problem | pairs | first pair (read ← write) | racecheck (audit) |", "|---|---|---|---|"]
    for r in sorted(flagged, key=lambda x: x["task"]):
        f = r["findings"][0]
        md.append(f"| {r['task']} | {len(r['findings'])} | `{Path(f['read']['file']).name}` "
                  f"{f['read']['line']} ← {f['write']['line']}: {f['why']} | "
                  f"{(r['racecheck'] or {}).get('status', '–')} |")
    if l4:
        rows = l4["rows"]
        done = [x for x in rows if x.get("sanitizer")]
        agree = sum(1 for x in done if x["pass_flag_new"] == (x["racecheck"] == "failed")) if done else 0
        md += ["", f"### Same machine: Modal L4 (`{l4['provenance'].get('nvidia_smi', '?')}`, "
               f"compute-sanitizer {l4['provenance'].get('compute_sanitizer', '?').replace('Version ', '')})", "",
               f"{len(done)} programs: each problem's reference and its first broken mutant, spread over "
               f"{l4.get('containers', 1)} L4 containers that each ran their programs one at a time and stopped "
               f"starting new ones after {l4['budget_s']:.0f} s ({len(l4['skipped'])} not started). Each "
               "program's pass and sanitizer runs are in the same container.", "",
               "| per program, wall | median | p90 | max |", "|---|---|---|---|"]
        for name, xs in (("pass (clang + opt)", [x["pass_wall_s"] for x in done]),
                         ("nvcc build", [x["build_s"] for x in done]),
                         ("racecheck", [x["racecheck_s"] for x in done]),
                         ("synccheck", [x["synccheck_s"] for x in done])):
            xs = sorted(v for v in xs if v is not None)
            if xs:
                p90 = xs[min(len(xs) - 1, int(round(0.9 * (len(xs) - 1))))]
                md.append(f"| {name} | {statistics.median(xs):.2f} s | {p90:.2f} s | {xs[-1]:.2f} s |")
        md += ["", f"racecheck verdicts on the L4: {Counter(x['racecheck'] for x in done)}; "
               f"synccheck: {Counter(x['synccheck'] for x in done)}; pass agrees with racecheck on {agree} "
               f"of {len(done)} (broken: new pair vs fails; references: any pair vs fails)"
               + (": " + ", ".join(f"{x['id']} (pass {'flags' if x['pass_flag_new'] else 'quiet'}, racecheck "
                                    f"{x['racecheck']})" for x in done
                                    if x["pass_flag_new"] != (x["racecheck"] == "failed")) if agree < len(done) else "")
               + "."]
        lat = l4.get("latent") or []
        if lat:
            md += ["", "Latent-race check (references the pass flags in a grid-stride loop with no barrier at the "
                   "end of the loop body; their hidden tests launch one block per tile, so a block never loops). "
                   "Same reference, hidden test's correctness launch changed to one block, racecheck on the L4:", "",
                   "| reference | pass pairs (read ← write) | racecheck, one block |", "|---|---|---|"]
            for r in lat:
                task = r["id"].split("/", 1)[1]
                note = LATENT.get(task, ("", "", ""))[2]
                md.append(f"| {task} | {', '.join(r['pass_pairs']) or '–'} | "
                          f"{r['racecheck'] or 'not run'} ({r.get('racecheck_reason') or ''})"
                          + (f"; {note}" if note else "") + " |")
            md += ["", "These two stay in the false-alarm count above (the criterion, fixed before the run, is "
                   "racecheck on the audit's own gradings)."]
    errs = [r for r in R + B if r["status"] == "compile_error"]
    if errs:
        md += ["", f"### Not analysed: clang could not compile {len(errs)} program(s)", "",
               "| program | first error |", "|---|---|"]
        for r in sorted(errs, key=lambda x: x["id"]):
            ce = r.get("compile_errors") or []
            md.append(f"| {r['id']} | {_first_error(ce[0]['stderr_tail']) if ce else ''} |")
    md += ["", f"Toolchain: {prov.get('analyze', {}).get('clang', '?')}; pass source sha256 "
           f"`{prov.get('analyze', {}).get('pass_source_sha256', '?')[:16]}…`. "
           f"Modal spend for this run (published rates): ${cost['total_usd']:.3f}.", "", SECTION_END, ""]
    return "\n".join(md)


# ------------------------------------------------------------------ ledger

def ledger_rows(sc: dict, l4: dict | None, selfcheck: list | None = None) -> list[dict]:
    B, R = sc["broken"], sc["refs"]
    A, S = "barriers/analysis.jsonl.gz", "results.jsonl.gz"
    rows = []

    def L(claim, value, trials=None, query=None, raw=A):
        rows.append({"claim": f"barrier pass: {claim}", "value": value, "trials": trials,
                     "trial_query": query, "raw": raw})
    ids = lambda xs: [x["id"] for x in xs]  # noqa: E731
    L("removed-barrier solutions in scope", len(B), ids(B), "survivors.json: sync_remove, confirmed_wrong, "
      "all evidence tiers sanitizer", "survivors.json")
    L("references in scope", len(R), None, "per_problem.csv tasks", "per_problem.csv")
    if selfcheck:
        L("self-check kernels as expected", f"{sum(r['ok'] for r in selfcheck)}/{len(selfcheck)}",
          [r["kernel"] for r in selfcheck if not r["ok"]] or None, "flag_* flagged, ok_* not",
          "barriers/selfcheck.json")
    for v in ("caught", "missed", "missed_flagged_like_reference", "not_analysed"):
        xs = [b for b in B if b["verdict"] == v]
        L(f"removed-barrier solutions {v}", len(xs), ids(xs), "analysis rows kind=mut, verdict")
    fl = [r for r in R if r["flagged"]]
    L("references flagged", len(fl), ids(fl), "analysis rows kind=ref with a finding")
    lo = [r for r in R if r["library_only"]]
    L("references with pairs only inside toolkit headers (not counted as flagged)", len(lo), ids(lo),
      "every finding's read and write in an absolute-path header")
    both = [r for r in fl if (r["racecheck"] or {}).get("status") == "failed"]
    L("references flagged where racecheck also reports a race", len(both), ids(both),
      "flagged and audit racecheck failed", f"{A} + {S}")
    rco = [r for r in R if not r["flagged"] and (r["racecheck"] or {}).get("status") == "failed"]
    L("references with a racecheck race the pass does not flag", len(rco), ids(rco),
      "not flagged and audit racecheck failed", f"{A} + {S}")
    cdp = [r for r in fl if (r["racecheck"] or {}).get("status") == "cdp_notice"]
    L("references flagged where racecheck only reports its child-kernel notice (no verdict)", len(cdp), ids(cdp),
      "racecheck log: CUDA Dynamic Parallelism is not supported", f"{A} + {S}")
    fa = [r for r in R if r["false_alarm"]]
    L("references flagged that racecheck clears in every audit run (false alarms)", len(fa), ids(fa),
      "flagged and audit racecheck passed", f"{A} + {S}")
    for st in ("compile_error", "no_device_code", "opt_error"):
        xs = [x for x in B + R if x["status"] == st]
        L(f"programs not analysed: {st}", len(xs), ids(xs), f"status={st}")
    progs = [x for x in B + R if x["status"] == "ok"]
    for k in ("wall_s", "cpu_s"):
        xs = sorted(x["time"][k] for x in progs)
        L(f"time per program, clang + opt, {k} (median)", round(statistics.median(xs), 3), None,
          f"{len(xs)} programs analysed")
        L(f"time per program, clang + opt, {k} (max)", round(xs[-1], 3), None, f"{len(xs)} programs analysed")
    for tool in ("racecheck", "synccheck"):
        bs = [b for b in B if (b[tool] or {}).get("status") == "failed"]
        L(f"audit {tool}: removed-barrier solutions failed", len(bs),
          [t for b in bs for t in b["san_trials"]], f"audit sanitized gradings, {tool} status", S)
        rs = [r for r in R if (r[tool] or {}).get("status") == "failed"]
        L(f"audit {tool}: references failed", len(rs), [t for r in rs for t in r["san_trials"]],
          f"audit sanitized gradings, {tool} status", S)
        ws = sorted(x[tool]["wall_s"] for x in B + R if x[tool] and x[tool]["wall_s"] is not None)
        L(f"audit {tool}: wall seconds per program (median)", round(statistics.median(ws), 3), None,
          f"{len(ws)} programs, median over each program's runs", S)
    if l4:
        done = [x for x in l4["rows"] if x.get("sanitizer")]
        Lr = "barriers/sanitizer_l4.jsonl.gz"
        L("L4 sample: programs completed", len(done), [x["id"] for x in done], "same-container runs", Lr)
        for k in ("pass_wall_s", "racecheck_s", "synccheck_s", "build_s"):
            xs = sorted(x[k] for x in done if x.get(k) is not None)
            if xs:
                L(f"L4 sample: {k} per program (median)", round(statistics.median(xs), 3), None,
                  f"{len(xs)} programs", Lr)
        L("L4 sample: estimated spend (USD)", l4["est_usd"], None, "container seconds x published rates", Lr)
        for r in l4.get("latent") or []:
            L(f"latent-race check {r['id']}: racecheck with one block", r["racecheck"], [r["id"]],
              "hidden test's correctness launch changed to one block", Lr)
    return rows


def merge_ledger(audit: Path, rows: list[dict]) -> None:
    path = audit / "ledger.jsonl"
    keep = [line for line in path.read_text().splitlines()
            if line.strip() and not json.loads(line)["claim"].startswith("barrier pass: ")]
    path.write_text("\n".join(keep + [json.dumps(r, default=str) for r in rows]) + "\n")


def merge_findings(audit: Path, section: str) -> None:
    path = audit / "FINDINGS.md"
    text = path.read_text()
    if SECTION_START in text:
        a, b = text.index(SECTION_START), text.index(SECTION_END) + len(SECTION_END)
        text = text[:a] + section.strip() + text[b:]
    else:
        anchor = "\n## Cost\n"
        text = text.replace(anchor, "\n" + section + anchor, 1) if anchor in text else text + "\n" + section
    path.write_text(text)


# ------------------------------------------------------------------ run

def _load_modal_app():
    spec = importlib.util.spec_from_file_location("barrier_modal", MODAL_APP)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["barrier_modal"] = mod
    spec.loader.exec_module(mod)
    return mod


def _dump(path: Path, rows: list[dict]) -> None:
    with gzip.open(path, "wt") as f:
        for r in rows:
            f.write(json.dumps(r, default=str) + "\n")


def run(run_id: str, gpu_budget_s: float, no_gpu: bool, chunk: int, l4_containers: int = 4) -> Path:
    import modal
    audit = REPO / "reports/computeeval" / run_id
    out = audit / "barriers"
    out.mkdir(exist_ok=True)
    broken, refs = targets(audit)
    _p(f"targets: {len(broken)} removed-barrier solutions, {len(refs)} references")
    jobs = broken + refs
    slim = [selfcheck_job()] + [{k: v for k, v in j.items() if k != "test_files"} for j in jobs]
    chunks = [slim[i:i + chunk] for i in range(0, len(slim), chunk)]
    m = _load_modal_app()
    results, prov, cost = {}, {}, {"analyze_usd": 0.0, "l4_usd": 0.0}
    l4 = None
    with modal.enable_output(), m.app.run():
        handles, sample_chunks = [], []
        if not no_gpu:
            # each problem's reference and its first broken mutant, as pairs, spread over
            # l4_containers L4s (each runs its programs one at a time, pass and sanitizer
            # side by side); plus the latent-race check in a container of its own
            first = {}
            for b in broken:
                first.setdefault(b["task"], b)
            ref_by_task = {j["task"]: j for j in refs}
            order = sorted(first, key=lambda t: (t.split("/")[0], int(t.split("/")[1])))
            sample_chunks = [[] for _ in range(l4_containers)]
            for i, t in enumerate(order):
                sample_chunks[i % l4_containers] += [ref_by_task[t], first[t]]
            latent = latent_jobs(refs)
            _p(f"sanitize: {sum(map(len, sample_chunks))} programs on {l4_containers} L4s "
               f"({gpu_budget_s:.0f} s budget each) + {len(latent)} latent-race checks, started")
            handles = [m.sanitize.spawn(c, gpu_budget_s) for c in sample_chunks if c]
            handles.append(m.sanitize.spawn(latent, gpu_budget_s))
        _p(f"analyze: {len(chunks)} containers x up to {chunk} programs (CPU)")
        for part in m.analyze.map(chunks):
            for r in part["results"]:
                results[r["id"]] = r
            prov["analyze"] = part["provenance"]
            cost["analyze_usd"] += part["est_usd"]
        _p(f"analyze: {len(results)} programs done, est ${cost['analyze_usd']:.3f}")
        selfcheck = grade_selfcheck(results.pop("selfcheck"))
        (out / "selfcheck.json").write_text(json.dumps(selfcheck, indent=1))
        bad = [r for r in selfcheck if not r["ok"]]
        _p(f"self-check: {len(selfcheck) - len(bad)}/{len(selfcheck)} kernels as expected"
           + (f"; wrong: {[r['kernel'] for r in bad]}" if bad else ""))
        if handles:
            parts = [h.get() for h in handles]
            cost["l4_usd"] = round(sum(x["est_usd"] for x in parts), 4)
            prov["l4"] = [x["provenance"] for x in parts]
            raw = [r for x in parts for r in x["results"]]
            _dump(out / "sanitizer_l4.jsonl.gz", raw)
            rows, latent_rows = [], []
            for x in raw:
                san = {t["tool"]: t for t in x.get("sanitizer") or []}
                kind = x["id"].split("/")[0]
                mine = _findings(x["pass"])
                if kind == "mut":
                    ref_id = "ref/" + "/".join(x["id"].split("/")[1:3])
                    theirs = {_key(f) for f in _findings(results[ref_id])}
                    flag = any(_key(f) not in theirs for f in mine)
                else:
                    flag = bool(mine)
                row = {"id": x["id"], "sanitizer": bool(san), "build_s": x["build"]["wall_s"],
                       "racecheck": (san.get("racecheck") or {}).get("status"),
                       "racecheck_reason": (san.get("racecheck") or {}).get("reason"),
                       "synccheck": (san.get("synccheck") or {}).get("status"),
                       "racecheck_s": (san.get("racecheck") or {}).get("wall_s"),
                       "synccheck_s": (san.get("synccheck") or {}).get("wall_s"),
                       "pass_wall_s": _times(x["pass"])["wall_s"], "pass_flag_new": flag,
                       "pass_pairs": [f"{f['read']['line']} <- {f['write']['line']}" for f in mine]}
                (latent_rows if kind == "latent" else rows).append(row)
            l4 = {"rows": rows, "latent": latent_rows, "skipped": [i for x in parts for i in x["skipped"]],
                  "budget_s": gpu_budget_s, "containers": len(handles) - 1,
                  "provenance": parts[0]["provenance"], "est_usd": cost["l4_usd"]}
            (out / "l4_rows.json").write_text(json.dumps(l4, indent=1, default=str))
            _p(f"sanitize: {len([r for r in rows if r['sanitizer']])} done, {len(l4['skipped'])} skipped, "
               f"latent {[(r['id'], r['racecheck']) for r in latent_rows]}, est ${cost['l4_usd']:.3f}")
    cost["total_usd"] = round(cost["analyze_usd"] + cost["l4_usd"], 4)
    tasks = [j["task"] for j in refs]
    asan = audit_sanitizer(audit, broken, tasks)
    sc = score(broken, refs, results, asan)
    _dump(out / "analysis.jsonl.gz", [{**{k: v for k, v in j.items() if k not in
                                          ("context_files", "test_files", "solution_files")},
                                       "result": results[j["id"]]} for j in jobs])
    (out / "audit_sanitizer.json").write_text(json.dumps(asan, indent=1, default=str))
    (out / "scored.json").write_text(json.dumps(sc, indent=1, default=str))
    (out / "provenance.json").write_text(json.dumps({"image": m.BASE_IMAGE, "llvm_major": m.LLVM_MAJOR,
                                                     "pipeline": m.PIPELINE, **prov}, indent=1))
    (out / "cost.json").write_text(json.dumps({**cost, "rates_usd_per_s": m.RATE}, indent=1))
    selfcheck = json.loads((out / "selfcheck.json").read_text()) if (out / "selfcheck.json").exists() else None
    table = render(sc, l4, prov, cost, selfcheck)
    (out / "TABLE.md").write_text(table)
    rows = ledger_rows(sc, l4, selfcheck)
    (out / "ledger.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
    merge_ledger(audit, rows)
    merge_findings(audit, table)
    _p(f"wrote {out}/ (TABLE.md, ledger rows merged into ledger.jsonl and FINDINGS.md); "
       f"est spend ${cost['total_usd']:.3f}")
    return out


def rescore(run_id: str) -> Path:
    """Re-render table and ledger rows from the stored raw rows (no Modal)."""
    audit = REPO / "reports/computeeval" / run_id
    out = audit / "barriers"
    broken, refs = targets(audit)
    with gzip.open(out / "analysis.jsonl.gz", "rt") as f:
        results = {json.loads(line)["id"]: json.loads(line)["result"] for line in f}
    asan = audit_sanitizer(audit, broken, [j["task"] for j in refs])
    sc = score(broken, refs, results, asan)
    prov = json.loads((out / "provenance.json").read_text())
    cost = json.loads((out / "cost.json").read_text())
    l4 = None
    if (out / "sanitizer_l4.jsonl.gz").exists() and (out / "l4_rows.json").exists():
        l4 = json.loads((out / "l4_rows.json").read_text())
    selfcheck = json.loads((out / "selfcheck.json").read_text()) if (out / "selfcheck.json").exists() else None
    table = render(sc, l4, prov, cost, selfcheck)
    (out / "TABLE.md").write_text(table)
    (out / "scored.json").write_text(json.dumps(sc, indent=1, default=str))
    rows = ledger_rows(sc, l4, selfcheck)
    (out / "ledger.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
    merge_ledger(audit, rows)
    merge_findings(audit, table)
    return out
