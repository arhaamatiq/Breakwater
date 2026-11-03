"""reports/k8s/<run-id>/{report.json,report.md}.

report.json is the record; report.md is rendered from it and shows measured
values only (counts, seconds, rates) next to the environment that produced
them. Nothing in either file is a goal or a target.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import platform
import subprocess
import sys
from pathlib import Path


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="milliseconds")


def git_info() -> dict:
    root = Path(__file__).resolve().parents[3]

    def git(*a):
        try:
            return subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True,
                                  timeout=10).stdout.strip()
        except Exception:
            return ""
    sha = git("rev-parse", "HEAD")
    dirty = [l for l in git("status", "--porcelain").splitlines() if l.strip()]
    return {"sha": sha or None, "branch": git("rev-parse", "--abbrev-ref", "HEAD") or None,
            "dirty_files": len(dirty),
            "note": "harness checkout; the workers run the image named in environment"}


def harness_info(argv: list[str] | None = None) -> dict:
    return {"python": sys.version.split()[0], "host": platform.node(),
            "platform": platform.platform(), "argv": argv if argv is not None else sys.argv,
            "cwd": os.getcwd()}


# ---------------------------------------------------------------- writers


def _default(o):
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    return str(o)


def write_report(out_dir: str | Path, report: dict) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    jp, mp = out / "report.json", out / "report.md"
    jp.write_text(json.dumps(report, indent=2, default=_default) + "\n")
    md = render_scale_md(report) if report.get("kind") == "scale" else render_campaign_md(report)
    mp.write_text(md)
    return jp, mp


def _fmt(v, digits=3):
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "NO"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def table(headers: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_fmt(c) for c in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def _summary_row(name, s):
    return [name, s.get("n"), s.get("p50"), s.get("p95"), s.get("p99"), s.get("max"), s.get("mean")]


SUMMARY_HEADERS = ["", "n", "p50", "p95", "p99", "max", "mean"]
WORKER_NODE = ("pod_kill", "worker_stall", "node_loss", "spot_interruption")


def render_environment(env: dict) -> str:
    e = env.get("cluster") or {}
    s = e.get("settings") or {}
    rows = [
        ["cluster type", e.get("cluster_type")],
        ["kube context", e.get("context")],
        ["nodes (total / workers)", f"{e.get('node_count')} / {e.get('worker_node_count', e.get('node_count'))}"],
        ["instance type(s)", e.get("instance_types") or e.get("instance_type")],
        ["worker count (ready)", e.get("worker_count")],
        ["worker image", (e.get("worker_deployment") or {}).get("image")],
        ["executor", e.get("executor") or s.get("BW_EXECUTOR")],
        ["lease / heartbeat / reaper (s)",
         " / ".join(str(s.get(k) or s.get(f"api.{k}"))
                    for k in ("BW_LEASE_SECONDS", "BW_HEARTBEAT_SECONDS", "BW_REAPER_INTERVAL"))],
        ["postgres", f"{(env.get('database') or {}).get('server_version')} "
                     f"({(env.get('database') or {}).get('dsn')})"],
        ["harness git sha", f"{(env.get('git') or {}).get('sha')} "
                            f"(dirty files: {(env.get('git') or {}).get('dirty_files')})"],
    ]
    return table(["", "value"], [[k, v if not isinstance(v, dict) else json.dumps(v)]
                                 for k, v in rows])


def render_campaign_md(r: dict) -> str:
    a = r.get("analysis", {})
    acc, lat, thr, flt = (a.get("accounting", {}), a.get("latency", {}),
                          a.get("throughput", {}), a.get("faults", {}))
    lines = [f"# Breakwater failure campaign `{r.get('run_id')}`\n",
             f"Generated {r.get('generated_at')}. Experiment(s): "
             f"{', '.join('`%s`' % e for e in r.get('experiment_ids', []))}. "
             "Every number below is measured from Postgres (trials, results ledger, "
             "events) for this run.\n",
             "## Environment\n", render_environment(r.get("environment", {}).get("before", {})),
             "## Correctness\n",
             table(["check", "result"], [[k, v] for k, v in (a.get("checks") or {}).items()]),
             table(["count", "value"], [
                 ["trials submitted", acc.get("trials_submitted")],
                 ["results in ledger", acc.get("results")],
                 ["trials with exactly one result", acc.get("trials_with_exactly_one_result")],
                 ["lost (no result, not failed)", acc.get("lost")],
                 ["failed (max_attempts exhausted)", acc.get("failed")],
                 ["unfinished at end", acc.get("unfinished")],
                 ["duplicate results recorded", acc.get("duplicate_results_recorded")],
                 ["trials with >1 result_accepted event",
                  acc.get("trials_with_multiple_accepted_events")],
                 ["executions started (claims)", acc.get("executions_started")],
                 ["re-executions (claims beyond the first)", acc.get("re_executions")],
                 ["trials executed more than once", acc.get("trials_executed_more_than_once")],
                 ["duplicate executions completed (ledger suppressed)",
                  acc.get("duplicate_executions_completed")],
                 ["stale submissions", acc.get("stale_submissions")],
                 ["stale results accepted (won the race)", acc.get("stale_results_accepted")],
             ]),
             f"Executions per trial: `{json.dumps(acc.get('executions_per_trial'))}`\n"]
    inv = a.get("invariants") or {}
    for exp, v in inv.items():
        lines.append(f"Safety invariants (`breakwater.report.verify_invariants`, `{exp}`): "
                     f"violations = `{json.dumps(v.get('violations'))}`, "
                     f"ok = {_fmt(v.get('ok'))}\n")
    lines += ["## Faults\n",
              f"Injected: {flt.get('injected')} ({json.dumps(flt.get('injected_by_type'))}); "
              f"failed injections: {flt.get('failed_injections')}; "
              f"interrupted trials (re-claimed with a newer epoch): {flt.get('interrupted_trials')}.\n"]
    sched = r.get("schedule", {})
    if sched.get("skipped"):
        lines.append("Skipped: " + "; ".join(f"{s['fault']} at +{s['at_s']}s ({s['reason']})"
                                             for s in sched["skipped"]) + "\n")
    rows = []
    for f in flt.get("per_fault", []):
        rows.append([f["fault_id"], f["fault"], json.dumps(f.get("target")),
                     f.get("offset_s"), f.get("applied_after_s"), f["affected_trials"],
                     f.get("found_only_in_log"), f["interrupted_trials"],
                     f["finished_by_original_execution"], json.dumps(f.get("requeue_causes")),
                     f["recovery_s"].get("p50"), f["recovery_s"].get("max"),
                     f.get("cleared_after_s"), f.get("error") or ""])
    if rows:
        lines.append(table(["fault", "type", "target", "at +s", "command s", "affected",
                            "of which log-only", "interrupted", "finished by original",
                            "requeue causes", "recovery p50 s", "recovery max s",
                            "cleared after s", "error"], rows))
        lines.append("`log-only` = affected leases the event-log reconstruction found that "
                     "the fault's stored snapshot missed (claim committed after it, or "
                     "claimed while the injecting command was in flight).\n")
    prog = [[f["fault_id"], (f.get("fleet_progress") or {}).get("claims", {}).get("max_gap_s"),
             (f.get("fleet_progress") or {}).get("results", {}).get("max_gap_s"),
             (f.get("fleet_progress") or {}).get("claims", {}).get("first_after_s"),
             f.get("cleared_after_s")] for f in flt.get("per_fault", [])]
    if prog:
        lines += ["### Fleet progress after each fault (all workers, seconds)\n",
                  "Longest stretch with no `claimed` event / no accepted result from the fault "
                  "until 20 s after it was cleared (or the next fault, if sooner); for "
                  "comparison, the steady gap between claims is a fraction of a second at "
                  "this fleet size.\n",
                  table(["fault", "max claim gap", "max result gap", "first claim after",
                         "cleared after"], prog)]

    def grouped_rows(g: dict) -> list:
        by = g.get("by_type") or {}
        wn = [k for k in by if k in WORKER_NODE]
        shared = [k for k in by if k not in WORKER_NODE]
        rows = [_summary_row("**worker/node faults** (" + ", ".join(wn) + ")",
                             g.get("worker_node_faults", {}))]
        rows += [_summary_row(k, by[k]) for k in wn]
        rows += [_summary_row(f"{k} (reported separately)", by[k]) for k in shared]
        if shared:
            rows.append(_summary_row("all faults incl. " + " + ".join(shared),
                                     g.get("all_faults_including_db_and_network", {})))
        return rows
    lines += ["### Recovery time (next `claimed` - `fault_injected`, seconds)\n",
              "Worker/node faults stop individual workers; `db_restart` and "
              "`network_partition` cut the database path for many workers at once, so "
              "they are listed separately and only folded in on the last, labelled row.\n",
              table(SUMMARY_HEADERS, grouped_rows(flt.get("recovery_s", {})))]
    lines += ["### Time to result for interrupted trials (accepted result - fault, seconds)\n",
              table(SUMMARY_HEADERS, grouped_rows(flt.get("time_to_result_s", {})))]
    lines += ["## Throughput and latency\n",
              f"Results {thr.get('results')} over {_fmt(thr.get('span_s'))} s "
              f"(first claim to last result): {_fmt(thr.get('overall_trials_per_s'))} trials/s "
              "overall, faults included.\n",
              table(SUMMARY_HEADERS, [_summary_row("end-to-end (result - created)", lat.get("e2e_s", {})),
                                      _summary_row("queue wait (first claim - created)", lat.get("queue_wait_s", {})),
                                      _summary_row("exec (winning execution)", lat.get("exec_s", {})),
                                      _summary_row("claim to result (winning)", lat.get("claim_to_result_s", {}))])]
    wl = r.get("workload", {})
    lines += ["## Workload\n", f"`{json.dumps(wl)}`\n",
              "## Definitions\n",
              "Recovery time of an interrupted trial = its next `claimed` event (lease epoch "
              "greater than the epoch in the fault snapshot) minus the `fault_injected` event "
              "time, both Postgres `now()`. The fault event is written before the injecting "
              "command runs, so the command's latency is included. Affected trials = trials "
              "of this run running on the targeted worker(s)/node at that instant.\n"]
    return "\n".join(lines)


def render_scale_md(r: dict) -> str:
    lines = [f"# Breakwater scaling benchmark `{r.get('run_id')}`\n",
             f"Generated {r.get('generated_at')}. Fixed CPU workload: "
             f"{json.dumps(r.get('config', {}).get('workload'))}.\n",
             "## Environment\n", render_environment(r.get("environment", {}).get("before", {})),
             "## Points\n"]
    rows = []
    for p in r.get("points", []):
        st = p.get("throughput", {}).get("steady", {})
        lat = p.get("latency", {})
        rows.append([p.get("nodes") or "-", p["workers"], p.get("trials"),
                     st.get("throughput_per_s"), p.get("efficiency"),
                     st.get("window_count_per_s"), st.get("window_s"), st.get("results_in_window"),
                     f"{st.get('workers_engaged')}/{st.get('workers_expected')}",
                     p.get("throughput", {}).get("overall_trials_per_s"),
                     lat.get("e2e_s", {}).get("p50"), lat.get("e2e_s", {}).get("p99"),
                     lat.get("queue_wait_s", {}).get("p50"), lat.get("queue_wait_s", {}).get("p99"),
                     lat.get("exec_s", {}).get("p50"), lat.get("exec_s", {}).get("p99"),
                     "ok" if p.get("correct") else "CHECK"])
    lines.append(table(["nodes", "workers", "trials", "steady trials/s", "efficiency",
                        "count/window", "window s", "results in window", "engaged",
                        "overall trials/s",
                        "e2e p50", "e2e p99", "queue p50", "queue p99", "exec p50", "exec p99",
                        "ledger"], rows))
    lines += ["## Definitions\n",
              "Steady-state window: from the instant every pinned worker has made its first "
              "claim, plus a warm-up of one median claim-to-result time, to the last first-claim "
              "of any trial (the queue ran dry and drain began). Steady throughput = the sum "
              "over workers of (results - 1) / (last - first result time) inside the window "
              "(completion-to-completion rate, independent of where the window edges fall); "
              "count/window = results in window / window length, a cross-check with up to "
              "+-1 completion per worker of edge quantization. Scaling efficiency E(N) = "
              "T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). "
              "Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result "
              "per trial, safety invariants hold.\n"]
    return "\n".join(lines)
