"""Tables, findings ledger and per-finding repro bundles for a ComputeEval audit.

Everything here is derived from ledger rows (trial results) the audit pulled;
nothing is estimated. Each number in summary.md has a row in ledger.jsonl that
names the trials it was computed from, and results.jsonl.gz holds every row
(results.public.jsonl.gz: the same rows without the text that quotes the dataset;
see redact.py).
"""
from __future__ import annotations

import csv
import difflib
import json
import time
from collections import Counter
from pathlib import Path

from . import oracle
from . import problems as pr

COLS = ["task", "group", "readback_bytes", "ref_pass", "ref_pass_isolated", "ref_san_pass", "ref_san_status", "generated", "compiled",
        "rejected_prebuild", "survived", "confirmed_wrong", "equivalent", "precision_only",
        "inconclusive", "flaky_ref", "flaky_survivors", "sanitizer_only_ref",
        "sanitizer_only_survivors", "sanitizer_invalid_passed"]


def _phase(row):
    return ((row or {}).get("detail") or {}).get("phase")


def _san_status(row):
    return ((((row or {}).get("detail") or {}).get("sanitizer")) or {}).get("status")


def _count(a, rows):
    got = [a.passed(r) for r in rows]
    return sum(1 for g in got if g), sum(1 for g in got if g is not None), got


def analyze(a) -> dict:
    from .pipeline import SAN_TOOLS
    table, findings, survivors_all = [], [], []
    ledger_sets: dict[str, list[str]] = {}
    totals = Counter()
    for p in a.problems:
        t = p["task_id"]
        pf = pr.solution_files(p)
        ref_rows = [a.rows.get(pr.trial_id("ref", p, pf, "none", k)) for k in range(a.o.reps)]
        rp, rn, _ = _count(a, ref_rows)
        san_rows = [a.rows.get(pr.trial_id("ref", p, pf, SAN_TOOLS, k)) for k in range(a.o.reps)]
        san_rows = [r for r in san_rows if r and r.get("outcome") is not None]
        sp, sn, _ = _count(a, san_rows)
        sst = Counter(_san_status(r) or "none" for r in san_rows)
        iso = [a.rows.get(pr.trial_id("ref-iso", p, pf, "none", k)) for k in range(a.ISO_REPS)]
        ip, inn, _ = _count(a, [r for r in iso if r])
        rb = a.rows.get(pr.trial_id("ref-d2h", p, pf, "none", 0, "d2h"))
        rbd = (((rb or {}).get("detail") or {}).get("d2h") or {})
        row = {"task": t, "group": p["group"], "ref_pass": f"{rp}/{rn}",
               "readback_bytes": rbd.get("bytes", "") if rb and rb.get("outcome") else "",
               "ref_pass_isolated": f"{ip}/{inn}" if inn else "",
               "ref_san_pass": f"{sp}/{sn}" if sn else "",
               "ref_san_status": " ".join(f"{k}:{v}" for k, v in sorted(sst.items())) if sn else "",
               "generated": 0, "compiled": 0, "rejected_prebuild": 0, "survived": 0,
               "confirmed_wrong": 0, "equivalent": 0, "precision_only": 0, "inconclusive": 0,
               "flaky_ref": int(0 < rp < rn), "flaky_survivors": 0,
               "sanitizer_only_ref": int(rn > 0 and rp == rn and sst.get("failed", 0) > 0),
               "sanitizer_only_survivors": 0,
               "sanitizer_invalid_passed": sst.get("invalid", 0)}
        for k in ("ref_runs", "ref_san_runs"):
            ledger_sets.setdefault(k, [])
        ledger_sets["ref_runs"] += [r["trial_id"] for r in ref_rows if r]
        ledger_sets["ref_san_runs"] += [r["trial_id"] for r in san_rows]
        if rn and rp == 0:
            totals["ref_fail_all"] += 1
        confirmed_here = []
        for mu, files in a.mutants_of(p):
            mrow = a.rows.get(pr.trial_id("mut", p, files, "none", 0))
            if mrow is None:
                continue                         # mutant not graded (reference failed, or not run)
            row["generated"] += 1
            ledger_sets.setdefault("mutant_runs", []).append(mrow["trial_id"])
            ph = _phase(mrow)
            if mrow.get("outcome") is None:
                totals["mutant_infra_failed"] += 1
                continue
            if ph in ("validation", "source_refs"):
                row["rejected_prebuild"] += 1
                continue
            if ph == "build":
                continue
            row["compiled"] += 1
            if not a.passed(mrow):
                continue
            row["survived"] += 1
            ev = a.confirmation(p, mu, files)
            s = {"task": t, "group": p["group"], "op": mu.op, "mutant": mu.mutant_id,
                 "line": mu.line, "note": mu.note, "trial": mrow["trial_id"], **ev}
            if ev["confirmed"]:
                row["confirmed_wrong"] += 1
                s["class"] = "confirmed_wrong"
                fr = [a.rows.get(pr.trial_id("mut", p, files, "none", k)) for k in range(a.o.reps)]
                fp, fn, _ = _count(a, fr)
                fsr = [a.rows.get(pr.trial_id("mut", p, files, SAN_TOOLS, k)) for k in range(a.o.reps)]
                fsr = [r for r in fsr if r and r.get("outcome") is not None]
                fsp, fsn, _ = _count(a, fsr)
                s["flaky"] = {"nosan": f"{fp}/{fn}", "san": f"{fsp}/{fsn}",
                              "san_status": dict(Counter(_san_status(r) or "none" for r in fsr))}
                if 0 < fp < fn:
                    row["flaky_survivors"] += 1
                if fn and fp == fn and any(_san_status(r) == "failed" for r in fsr):
                    row["sanitizer_only_survivors"] += 1
                confirmed_here.append((mu, files, s))
            elif ev.get("precision_only"):
                row["precision_only"] += 1
                s["class"] = "precision_only"
            elif any(c.get("verdict") == "same" for c in ev.get("differential", [])):
                row["equivalent"] += 1
                s["class"] = "equivalent"
            else:
                row["inconclusive"] += 1
                s["class"] = "inconclusive"
            survivors_all.append(s)
        if confirmed_here:
            findings.append(_finding(a, p, confirmed_here))
        table.append(row)
        for c in COLS[7:]:
            totals[c] += row[c]
    hard = []
    for p, mu, files in a.hardcoded():
        mrow = a.rows.get(pr.trial_id("mut", p, files, "none", 0))
        if mrow is None:
            continue
        ev = a.confirmation(p, mu, files) if a.passed(mrow) else {"confirmed": None, "evidence": []}
        hard.append({"task": p["task_id"], "passed_upstream": a.passed(mrow), "trial": mrow["trial_id"],
                     "phase": (mrow.get("detail") or {}).get("phase"), **ev})
    rbs = [r["readback_bytes"] for r in table if isinstance(r["readback_bytes"], int)]
    totals["readback_measured"] = len(rbs)
    for lim in (16, 64, 256, 1024, 4096):
        totals[f"readback_le_{lim}B"] = sum(1 for b in rbs if b <= lim)
    totals["hardcoded_graded"] = len(hard)
    totals["hardcoded_passed_upstream"] = sum(1 for h in hard if h["passed_upstream"])
    totals["hardcoded_confirmed_wrong"] = sum(1 for h in hard if h.get("confirmed"))
    totals["tests_with_fixed_inputs"] = sum(1 for p in a.problems if oracle.classify_test(p["test_files"])["inputs_fixed"])
    totals["problems"] = len(table)
    def _pn(r):
        p_, n_ = r["ref_pass"].split("/")
        return int(p_), int(n_)
    totals["ref_20_of_20"] = sum(1 for r in table if _pn(r) == (a.o.reps, a.o.reps))
    totals["ref_not_20"] = sum(1 for r in table if _pn(r)[0] < _pn(r)[1])          # at least one failure
    totals["ref_incomplete"] = sum(1 for r in table if _pn(r)[0] == _pn(r)[1] < a.o.reps)
    totals["problems_with_mutants"] = sum(1 for r in table if r["generated"])
    totals["problems_with_confirmed"] = len(findings)
    return {"table": table, "findings": findings, "survivors": survivors_all, "totals": dict(totals),
            "hardcoded": hard,
            "ledger_sets": ledger_sets}


def _finding(a, p, confirmed):
    pf = pr.solution_files(p)
    reps = []
    for mu, files, s in confirmed:
        diff = "".join(difflib.unified_diff(
            pf[0]["content"].splitlines(True), files[0]["content"].splitlines(True),
            f"a/{pf[0]['path']}", f"b/{files[0]['path']}", n=2))
        reps.append({**s, "solution_diff": diff})
    variants = {e["variant"] for _, _, s in confirmed for e in s["evidence"] if e["tier"] == "variant"}
    vdiffs = {}
    for v in a.valid_variants.get(p["task_id"], []):
        if v["id"] in variants:
            vdiffs[v["id"]] = "".join(
                "".join(difflib.unified_diff(o["content"].splitlines(True), n["content"].splitlines(True),
                                             f"a/{o['path']}", f"b/{n['path']}", n=2))
                for o, n in zip(p["test_files"], v["test_files"]))
    return {"task": p["task_id"], "group": p["group"], "confirmed": reps,
            "tiers": dict(Counter(e["tier"] for _, _, s in confirmed for e in s["evidence"][:1])),
            "ops": dict(Counter(mu.op for mu, _, _ in confirmed)),
            "test_inputs": oracle.classify_test(p["test_files"]),
            "variant_test_diffs": vdiffs,
            "build_command": p["build_command"], "test_command": p["test_command"],
            "timeout_seconds": p.get("timeout_seconds")}


HOSTS_FILE = "hosts.json"      # optional, in the run directory: {worker host id: label}


def _hosts(out_dir) -> dict:
    try:
        return json.loads((Path(out_dir) / HOSTS_FILE).read_text())
    except (OSError, ValueError):
        return {}


def _host(worker_id: str | None, labels: dict | None = None) -> str:
    w = (worker_id or "").removeprefix("runpod-").removesuffix("-san")
    return (labels or {}).get(w, w or "?")


def extras(a, res) -> dict:
    """Numbers the summary and the drafts quote, beyond the per-problem table."""
    from .pipeline import SAN_TOOLS
    out = {}
    labels = _hosts(a.o.out_dir)
    conf = [s for s in res["survivors"] if s["class"] == "confirmed_wrong"]
    tier = Counter()
    for s in conf:
        e = s["evidence"][0]
        if e["tier"] == "differential":
            v = e.get("variant")
            tier["differential/" + ("shipped test" if v == "orig" else "literal inputs" if v == "literal-inputs"
                                    else "reseeded/resized test")] += 1
        else:
            tier[e["tier"]] += 1
    out["confirmed_by_tier"] = dict(tier)
    out["survivor_classes"] = dict(Counter(s["class"] for s in res["survivors"]))
    out["survivor_classes_by_op"] = {op: dict(Counter(s["class"] for s in res["survivors"] if s["op"] == op))
                                     for op in sorted({s["op"] for s in res["survivors"]})}
    # references
    ref_bad, ref_san = [], []
    host_ref = Counter()
    for p in a.problems:
        pf = pr.solution_files(p)
        rows = [a.rows.get(pr.trial_id("ref", p, pf, "none", k)) for k in range(a.o.reps)]
        rows = [r for r in rows if r and r.get("outcome") is not None]
        for r in rows:
            host_ref[(_host(r.get("worker_id"), labels), r["outcome"])] += 1
        fails = [r for r in rows if r["outcome"] != "pass"]
        if fails:
            iso = [a.rows.get(pr.trial_id("ref-iso", p, pf, "none", k)) for k in range(a.ISO_REPS)]
            iso = [r for r in iso if r and r.get("outcome") is not None]
            ref_bad.append({"task": p["task_id"], "passed": len(rows) - len(fails), "graded": len(rows),
                            "fail_phases": dict(Counter((r["detail"] or {}).get("phase") for r in fails)),
                            "fail_hosts": dict(Counter(_host(r.get("worker_id"), labels) for r in fails)),
                            "timeouts": sum(1 for r in fails for c in (r["detail"] or {}).get("commands", [])
                                            if c.get("timed_out")),
                            "isolated": f"{sum(1 for r in iso if r['outcome'] == 'pass')}/{len(iso)}" if iso else "",
                            "trials": [r["trial_id"] for r in fails][:5]})
        srows = [a.rows.get(pr.trial_id("ref", p, pf, SAN_TOOLS, k)) for k in range(a.o.reps)]
        srows = [r for r in srows if r and r.get("outcome") is not None and (r["detail"] or {}).get("sanitizer")]
        sts = Counter(r["detail"]["sanitizer"]["status"] for r in srows)
        if sts and set(sts) != {"passed"}:
            reasons = Counter(r["detail"]["sanitizer"].get("reason") for r in srows
                              if r["detail"]["sanitizer"]["status"] != "passed")
            ref_san.append({"task": p["task_id"], "statuses": dict(sts), "reasons": dict(reasons.most_common(3)),
                            "upstream_passed": sum(1 for r in srows if r["outcome"] == "pass"),
                            "graded": len(srows), "trials": [r["trial_id"] for r in srows][:3]})
    out["references_not_all_pass"] = ref_bad
    out["references_sanitizer_not_clean"] = ref_san
    out["reference_verdicts_by_host"] = {f"{h} {o}": n for (h, o), n in sorted(host_ref.items())}
    san_invalid_fail_open = sum(r["statuses"].get("invalid", 0) for r in ref_san)
    out["reference_sanitized_runs_invalid_but_passed"] = san_invalid_fail_open
    return out


def _md_table(rows, cols):
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        out.append("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    return "\n".join(out)


def write(a, run=None) -> Path:
    """Render every output file from the ledger rows on `a`. With `run`, also
    record the findings in the shared format (findings.json). Returns the
    path of the report."""
    from .pipeline import dump_rows
    res = analyze(a)
    out = a.o.out_dir
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "per_problem.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(res["table"])
    (out / "survivors.json").write_text(json.dumps(res["survivors"], indent=1, default=str))
    (out / "hardcoded.json").write_text(json.dumps(res["hardcoded"], indent=1, default=str))
    fdir = out / "findings"
    fdir.mkdir(exist_ok=True)
    import shutil
    keep = {f["task"].replace("/", "_") for f in res["findings"]}
    for old in fdir.iterdir():          # a re-graded ledger can retire a finding
        if old.is_dir() and old.name not in keep:
            shutil.rmtree(old)
    for fnd in res["findings"]:
        d = fdir / fnd["task"].replace("/", "_")
        d.mkdir(exist_ok=True)
        (d / "finding.json").write_text(json.dumps(fnd, indent=1, default=str))
        for i, c in enumerate(fnd["confirmed"]):
            (d / f"mutant{i}_{c['op']}.diff").write_text(c["solution_diff"])
        for vid, diff in fnd["variant_test_diffs"].items():
            (d / f"test_variant_{vid}.diff").write_text(diff)
    dump_rows(a, out / "results.jsonl.gz")
    from . import redact
    redact.write(out)
    ex = extras(a, res)
    (out / "stats.json").write_text(json.dumps(ex, indent=1, default=str))
    tot = res["totals"]
    ledger = []

    def L(claim, value, trials=None, query=None):
        ledger.append({"claim": claim, "value": value, "trials": trials, "trial_query": query,
                       "raw": "results.public.jsonl.gz"})
    L("runnable problems audited", tot["problems"])
    L(f"references passing {a.o.reps}/{a.o.reps} (sanitizer off)", tot["ref_20_of_20"],
      query="kind=ref, sanitizer=none, all reps pass")
    L(f"references not {a.o.reps}/{a.o.reps}", tot["ref_not_20"],
      trials=[r["task"] for r in res["table"] if r["ref_pass"] != f"{a.o.reps}/{a.o.reps}"])
    for k in ("generated", "compiled", "rejected_prebuild", "survived", "confirmed_wrong",
              "equivalent", "precision_only", "inconclusive", "flaky_ref", "flaky_survivors",
              "sanitizer_only_ref", "sanitizer_only_survivors", "sanitizer_invalid_passed"):
        L(f"mutants/problems: {k}", tot.get(k, 0), query=f"per_problem.csv column {k}")
    for s in res["survivors"]:
        L(f"survivor {s['task']} {s['mutant']}: {s['class']}", s["class"],
          trials=[s["trial"]] + [e.get("trial") for e in s.get("evidence", [])]
          + [e.get("control") for e in s.get("evidence", []) if isinstance(e.get("control"), str)])
    bar = out / "barriers" / "ledger.jsonl"   # rows of the missing-barrier pass run (barriers.py)
    if bar.exists():
        ledger += [json.loads(x) for x in bar.read_text().splitlines() if x.strip()]
    with open(out / "ledger.jsonl", "w") as f:
        for r in ledger:
            f.write(json.dumps(r, default=str) + "\n")
    ops = Counter()
    ops_surv, ops_conf, ops_comp = Counter(), Counter(), Counter()
    for p in a.problems:
        for mu, files in a.mutants_of(p):
            mrow = a.rows.get(pr.trial_id("mut", p, files, "none", 0))
            if mrow is None or mrow.get("outcome") is None:
                continue
            ops[mu.op] += 1
            if _phase(mrow) not in ("build", "validation", "source_refs"):
                ops_comp[mu.op] += 1
    for s in res["survivors"]:
        ops_surv[s["op"]] += 1
        if s["class"] == "confirmed_wrong":
            ops_conf[s["op"]] += 1
    op_rows = [{"operator": o, "graded": ops[o], "compiled": ops_comp[o], "survived": ops_surv[o],
                "confirmed_wrong": ops_conf[o]} for o in sorted(ops)]
    md = [f"# ComputeEval grader audit - run `{a.o.run_id}`", "",
          f"Generated {time.strftime('%Y-%m-%d %H:%M %Z')} from {len(a.rows)} ledger rows.", "",
          "## Pins", "",
          f"- compute-eval `{pr.UPSTREAM_SHA}` (tag {pr.UPSTREAM_TAG})",
          f"- dataset `{pr.DATASET_REPO}` @ `{pr.DATASET_REV}`, release {pr.RELEASE}, "
          f"problems.jsonl sha256 `{pr.PROBLEMS_SHA256[:16]}...`",
          f"- image `{pr.BASE_IMAGE}` (`{pr.BASE_IMAGE_DIGEST[:19]}...`) + Dockerfile.eval layers",
          "- GPU / driver / nvcc: see provenance.json", "",
          "## Totals", "", "```", json.dumps(tot, indent=1), "```", "",
          "## By operator", "", _md_table(op_rows, list(op_rows[0]) if op_rows else ["operator"]), "",
          "## Per problem (problems with any mutant or any non-clean reference)", "",
          _md_table([r for r in res["table"] if r["generated"] or r["ref_pass"] != f"{a.o.reps}/{a.o.reps}"
                     or (r["ref_san_status"] and not r["ref_san_status"].startswith("passed:")
                         or " " in r["ref_san_status"])], COLS), "",
          "## Oracle, references, hosts", "", "```", json.dumps({k: v for k, v in ex.items()
                                                                if not k.startswith("references_")}, indent=1),
          "```", "",
          "Full table: per_problem.csv. Survivors with evidence: survivors.public.json. "
          "Every row: results.public.jsonl.gz. Claims -> trials: ledger.jsonl.", ""]
    if a.skipped:
        why = Counter(a.skipped.values())
        md += ["## Not runnable on this host", ""] + [f"- {n} x {w}" for w, n in why.most_common()] + [""]
    (out / "report.md").write_text("\n".join(md))
    from . import findings_md
    (out / "findings.md").write_text(findings_md.render(a, res, ex, out))
    if run is not None:
        run.findings = []
        for fnd in res["findings"]:
            n = len(fnd["confirmed"])
            tiers = ", ".join(f"{k} {v}" for k, v in sorted(fnd["tiers"].items()))
            run.add_finding(
                task_id=fnd["task"], klass="SHALLOW_TEST_SET", severity="MEDIUM",
                title="Hidden test passes solutions that are wrong",
                claim=f"{n} mutant(s) of the reference pass the hidden test and are confirmed "
                      f"wrong by independent evidence ({tiers})",
                group=fnd["group"], confirmed=n, ops=fnd["ops"], tiers=fnd["tiers"])
        run.save(finished=True)
    return out / "report.md"
