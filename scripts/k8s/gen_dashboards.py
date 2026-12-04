"""Generate the Grafana dashboards shipped in the Helm chart.

    uv run python scripts/k8s/gen_dashboards.py

Writes deploy/helm/breakwater/dashboards/*.json; the chart turns each file into
a ConfigMap labelled for the Grafana sidecar (grafana_dashboard=1). Edit the
panels here, not the JSON. Metric names follow deploy/contract.md; every series
carries pod/node/namespace labels from the scrape config.
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "breakwater" / "dashboards"
DS = {"type": "prometheus", "uid": "${datasource}"}
NS = 'namespace=~"$namespace"'
RI = "$__rate_interval"


class Layout:
    """Left-to-right, top-to-bottom placement on Grafana's 24-column grid."""

    def __init__(self):
        self.x = self.y = self.row_h = 0
        self.next_id = 1

    def place(self, panel: dict, w: int, h: int) -> dict:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        panel["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        panel["id"] = self.next_id
        self.next_id += 1
        self.x += w
        self.row_h = max(self.row_h, h)
        return panel

    def row(self, title: str) -> dict:
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        p = {"type": "row", "title": title, "collapsed": False, "panels": []}
        p = self.place(p, 24, 1)
        self.x, self.y, self.row_h = 0, self.y + 1, 0
        return p


def target(expr: str, legend: str = "", ref: str = "A", instant: bool = False) -> dict:
    t = {"datasource": DS, "expr": expr, "legendFormat": legend or "__auto", "refId": ref}
    if instant:
        t["instant"] = True
        t["range"] = False
    return t


def targets(*pairs, instant=False) -> list:
    return [target(e, l, chr(ord("A") + i), instant) for i, (e, l) in enumerate(pairs)]


def timeseries(title, tgts, unit="short", desc="", stack=False, min0=True) -> dict:
    custom = {"lineWidth": 1, "fillOpacity": 10, "showPoints": "never", "spanNulls": True}
    if stack:
        custom["stacking"] = {"mode": "normal", "group": "A"}
        custom["fillOpacity"] = 30
    defaults = {"unit": unit, "custom": custom}
    if min0:
        defaults["min"] = 0
    return {
        "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "targets": tgts,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def stat(title, tgts, unit="short", desc="", thresholds=None, mappings=None, decimals=None) -> dict:
    steps = thresholds or [{"color": "blue", "value": None}]
    defaults = {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps},
                "mappings": mappings or []}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "type": "stat", "title": title, "description": desc, "datasource": DS,
        "targets": tgts,
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "background", "graphMode": "area", "textMode": "auto",
                    "justifyMode": "auto", "orientation": "auto"},
    }


def quantiles(metric: str, window: str = RI, qs=(0.5, 0.95, 0.99)) -> list:
    return targets(*[
        (f"histogram_quantile({q}, sum by (le) (rate({metric}_bucket{{{NS}}}[{window}])))",
         f"p{int(q * 100)}") for q in qs])


def templating() -> dict:
    return {"list": [
        {"name": "datasource", "label": "Data source", "type": "datasource",
         "query": "prometheus", "current": {}, "hide": 0, "refresh": 1,
         "options": [], "includeAll": False, "multi": False},
        {"name": "namespace", "label": "Namespace", "type": "query", "datasource": DS,
         "definition": 'label_values(up{component=~"api|worker"}, namespace)',
         "query": {"query": 'label_values(up{component=~"api|worker"}, namespace)',
                   "refId": "namespace"},
         "current": {"selected": True, "text": "breakwater", "value": "breakwater"},
         "refresh": 2, "includeAll": False, "multi": False, "hide": 0, "sort": 1,
         "options": []},
    ]}


def dashboard(uid: str, title: str, panels: list, desc: str) -> dict:
    return {
        "uid": uid, "title": title, "description": desc,
        "tags": ["breakwater"], "timezone": "browser", "editable": True,
        "schemaVersion": 39, "version": 1, "refresh": "5s",
        "time": {"from": "now-30m", "to": "now"},
        "timepicker": {"refresh_intervals": ["5s", "10s", "30s", "1m", "5m"]},
        "graphTooltip": 1, "fiscalYearStartMonth": 0, "liveNow": False,
        "templating": templating(), "annotations": {"list": []}, "links": [
            {"title": "Breakwater", "type": "dashboards", "tags": ["breakwater"],
             "asDropdown": False, "includeVars": True, "keepTime": True}],
        "panels": panels,
    }


GREEN_RED = [{"color": "red", "value": None}, {"color": "green", "value": 1}]
UPDOWN = [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                        "1": {"text": "UP", "color": "green"}}}]


def overview() -> dict:
    L, P = Layout(), []
    P.append(L.row("Queue and fleet"))
    for state, color in [("queued", "blue"), ("running", "orange"),
                         ("completed", "green"), ("failed", "red")]:
        P.append(L.place(stat(
            f"Trials {state}",
            targets((f'max(bw_queue_trials{{{NS},state="{state}"}})', state), instant=True),
            thresholds=[{"color": color, "value": None}],
            desc="Trials table by state (DB-derived gauge from the API)."), 3, 4))
    P.append(L.place(stat(
        "Workers alive", targets((f'max(bw_workers{{{NS},state="alive"}})', "alive"), instant=True),
        thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}]), 3, 4))
    P.append(L.place(stat(
        "Worker pods scraped", targets((f'count(up{{{NS},component="worker"}} == 1)', "pods"),
                                       instant=True),
        desc="Worker pods Prometheus currently scrapes successfully."), 3, 4))
    P.append(L.place(stat(
        "DB up", targets((f"max(bw_db_up{{{NS}}})", "db"), instant=True),
        thresholds=GREEN_RED, mappings=UPDOWN), 3, 4))
    P.append(L.place(stat(
        "Active reapers", targets((f"sum(bw_reaper_active{{{NS}}})", "reapers"), instant=True),
        thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1},
                    {"color": "orange", "value": 2}],
        desc="Exactly one API replica should hold the reaper advisory lock."), 3, 4))

    P.append(L.place(timeseries(
        "Queue depth by state",
        targets((f"max by (state) (bw_queue_trials{{{NS}}})", "{{state}}"))), 12, 8))
    P.append(L.place(timeseries(
        "Throughput (trials finished / s)",
        targets((f"sum by (outcome) (rate(bw_worker_trials_finished_total{{{NS}}}[{RI}]))",
                 "{{outcome}}"),
                (f'sum(rate(bw_worker_results_total{{{NS},accepted="true"}}[{RI}]))',
                 "accepted results"),
                (f"sum(rate(bw_worker_trials_claimed_total{{{NS}}}[{RI}]))", "claims")),
        unit="ops"), 12, 8))

    P.append(L.row("Latency"))
    P.append(L.place(timeseries(
        "End-to-end latency (created -> accepted result)",
        quantiles("bw_worker_trial_e2e_seconds"), unit="s"), 12, 8))
    P.append(L.place(timeseries(
        "Queue wait (created -> claim)", quantiles("bw_worker_queue_wait_seconds"), unit="s"),
        12, 8))
    P.append(L.place(timeseries(
        "Execution time", quantiles("bw_worker_trial_exec_seconds"), unit="s"), 12, 8))
    P.append(L.place(timeseries(
        "Claim round-trip (DB)", quantiles("bw_worker_claim_seconds"), unit="s"), 12, 8))

    P.append(L.row("Workers"))
    P.append(L.place(timeseries(
        "Workers by state (DB heartbeats)",
        targets((f"max by (state) (bw_workers{{{NS}}})", "{{state}}"))), 8, 8))
    P.append(L.place(timeseries(
        "Worker pods per node",
        targets((f"count by (node) (bw_worker_slots{{{NS}}})", "{{node}}")), stack=True,
        desc="Scraped worker pods grouped by the node label from service discovery."), 8, 8))
    P.append(L.place(timeseries(
        "Busy slots per node",
        targets((f"sum by (node) (bw_worker_busy_slots{{{NS}}})", "{{node}}"),
                (f"sum(bw_worker_slots{{{NS}}})", "total slots")), stack=False), 8, 8))
    P.append(L.place(timeseries(
        "Worker replicas (KEDA / HPA)",
        targets((f'max(kube_deployment_spec_replicas{{{NS},deployment="breakwater-worker"}})',
                 "desired"),
                (f'max(kube_deployment_status_replicas_available{{{NS},deployment="breakwater-worker"}})',
                 "available"),
                (f'max(kube_horizontalpodautoscaler_status_desired_replicas{{{NS},horizontalpodautoscaler=~"keda-hpa-breakwater-worker"}})',
                 "HPA desired"))), 12, 8))
    P.append(L.place(timeseries(
        "Execution errors / s",
        targets((f"sum by (kind) (rate(bw_worker_execution_errors_total{{{NS}}}[{RI}]))",
                 "{{kind}}")), unit="ops"), 12, 8))
    return dashboard("breakwater-overview", "Breakwater / Overview", P,
                     "Queue, throughput, latency percentiles and the worker fleet.")


def reliability() -> dict:
    L, P = Layout(), []
    P.append(L.row("Recovery (requeue -> next claim)"))
    for q in (0.5, 0.95, 0.99):
        P.append(L.place(stat(
            f"Recovery p{int(q * 100)} (time range)",
            targets((f"histogram_quantile({q}, sum by (le) "
                     f"(increase(bw_worker_requeue_to_claim_seconds_bucket{{{NS}}}[$__range])))",
                     f"p{int(q * 100)}"), instant=True),
            unit="s", decimals=2,
            desc="Time from a trial being requeued (lease reaped or released) to its next "
                 "claim, over the dashboard time range."), 4, 4))
    P.append(L.place(stat(
        "Re-claims (time range)",
        targets((f"sum(increase(bw_worker_requeue_to_claim_seconds_count{{{NS}}}[$__range]))",
                 "re-claims"), instant=True), decimals=0), 4, 4))
    P.append(L.place(stat(
        "Duplicates suppressed (ledger)",
        targets((f"max(bw_stale_submissions_total{{{NS}}})", "stale"), instant=True),
        decimals=0, desc="Stale submissions the result ledger rejected (all time)."), 4, 4))
    P.append(L.place(stat(
        "Results in ledger", targets((f"max(bw_results_total{{{NS}}})", "results"), instant=True),
        decimals=0), 4, 4))
    P.append(L.place(timeseries(
        "Recovery latency percentiles",
        quantiles("bw_worker_requeue_to_claim_seconds", window="1m"), unit="s"), 24, 8))

    P.append(L.row("Leases and duplicates"))
    P.append(L.place(timeseries(
        "Leases reaped / lost (per minute)",
        targets((f"sum(increase(bw_leases_reaped_total{{{NS}}}[1m]))", "reaped (API reaper)"),
                (f"sum(increase(bw_worker_leases_lost_total{{{NS}}}[1m]))", "lost (worker side)"))),
        12, 8))
    P.append(L.place(timeseries(
        "Duplicate submissions suppressed (per minute)",
        targets((f'sum(increase(bw_worker_results_total{{{NS},accepted="false"}}[1m]))',
                 "suppressed by ledger"),
                (f'sum(increase(bw_worker_results_total{{{NS},accepted="true"}}[1m]))',
                 "accepted"))), 12, 8))

    P.append(L.row("Control plane"))
    P.append(L.place(timeseries(
        "DB up (per API replica)",
        targets((f"bw_db_up{{{NS}}}", "{{pod}}")), min0=True), 8, 7))
    P.append(L.place(timeseries(
        "Reaper active (per API replica)",
        targets((f"bw_reaper_active{{{NS}}}", "{{pod}} @ {{node}}"))), 8, 7))
    P.append(L.place(timeseries(
        "Scrape targets up",
        targets((f'sum by (component) (up{{{NS},component=~"api|worker"}})', "{{component}} up"),
                (f'count by (component) (up{{{NS},component=~"api|worker"}} == 0)',
                 "{{component}} down"))), 8, 7))
    P.append(L.place(timeseries(
        "Workers alive vs dead (DB)",
        targets((f'max(bw_workers{{{NS},state="alive"}})', "alive"),
                (f'max(bw_workers{{{NS},state="dead"}})', "dead"),
                (f'max(bw_workers{{{NS},state="stopped"}})', "stopped"))), 12, 8))
    P.append(L.place(timeseries(
        "Worker pods per node",
        targets((f'count by (node) (up{{{NS},component="worker"}} == 1)', "{{node}}")),
        stack=True), 12, 8))
    return dashboard("breakwater-reliability", "Breakwater / Reliability", P,
                     "Lease expiry, duplicate suppression, recovery time and control-plane health.")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, d in [("overview", overview()), ("reliability", reliability())]:
        path = OUT / f"{name}.json"
        path.write_text(json.dumps(d, indent=1) + "\n")
        print(f"wrote {path} ({len(d['panels'])} panels)")


if __name__ == "__main__":
    main()
