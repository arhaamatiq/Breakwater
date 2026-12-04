"""Prometheus metrics, named exactly as in deploy/contract.md.

Worker metrics are process-wide (one worker per process, one per pod in k8s) and
served by a tiny threaded HTTP server on BW_METRICS_PORT (/metrics, /healthz),
so a scrape never waits on the worker's event loop. API metrics live in their
own registry and are served by FastAPI at /metrics; their DB-derived gauges are
refreshed by api.py on scrape, at most every ~5 s. Pod/node labels come from the
scrape config, not from here.
"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import prometheus_client
from prometheus_client import (CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge,
                               Histogram, generate_latest)

prometheus_client.disable_created_metrics()   # no *_created series next to each counter

# Recovery numbers use 6 s leases, so the latency buckets resolve 1-10 s finely.
_WAIT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 30, 45, 60,
                 120, 300, 600, 1800, 3600)
_EXEC_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 60, 120, 300, 600,
                 1800, 3600)
_CLAIM_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)


class WorkerMetrics:
    def __init__(self, registry: CollectorRegistry | None = None):
        r = self.registry = registry or CollectorRegistry()
        self.trials_claimed = Counter(
            "bw_worker_trials_claimed", "Trials claimed by this worker", registry=r)
        self.trials_finished = Counter(
            "bw_worker_trials_finished", "Executions that produced a verdict",
            ["outcome"], registry=r)
        self.results = Counter(
            "bw_worker_results", "Result submissions; accepted=false: duplicate "
            "suppressed by the ledger", ["accepted"], registry=r)
        self.execution_errors = Counter(
            "bw_worker_execution_errors", "Attempts released after an error",
            ["kind"], registry=r)
        self.leases_lost = Counter(
            "bw_worker_leases_lost", "Heartbeats rejected: the lease was reaped or superseded",
            registry=r)
        self.trial_exec_seconds = Histogram(
            "bw_worker_trial_exec_seconds", "run_trial wall time", buckets=_EXEC_BUCKETS,
            registry=r)
        self.claim_seconds = Histogram(
            "bw_worker_claim_seconds", "DB claim round-trip", buckets=_CLAIM_BUCKETS,
            registry=r)
        self.queue_wait_seconds = Histogram(
            "bw_worker_queue_wait_seconds", "Claim time - trial created_at (DB clock)",
            buckets=_WAIT_BUCKETS, registry=r)
        self.requeue_to_claim_seconds = Histogram(
            "bw_worker_requeue_to_claim_seconds", "Claim time - trials.requeued_at "
            "(re-claims only; DB clock)", buckets=_WAIT_BUCKETS, registry=r)
        self.trial_e2e_seconds = Histogram(
            "bw_worker_trial_e2e_seconds", "Accepted result - trial created_at",
            buckets=_WAIT_BUCKETS, registry=r)
        self.slots = Gauge("bw_worker_slots", "Trial slots (concurrency)", registry=r)
        self.busy_slots = Gauge("bw_worker_busy_slots", "Slots holding a trial", registry=r)
        # every label value exists from the first scrape, at 0
        for o in ("pass", "fail", "error"):
            self.trials_finished.labels(outcome=o)
        for a in ("true", "false"):
            self.results.labels(accepted=a)
        for k in ("execution", "unexpected"):
            self.execution_errors.labels(kind=k)


class ApiMetrics:
    def __init__(self, registry: CollectorRegistry | None = None):
        r = self.registry = registry or CollectorRegistry()
        self.queue_trials = Gauge("bw_queue_trials", "Trials by state (all experiments)",
                                  ["state"], registry=r)
        self.workers = Gauge("bw_workers", "Registered workers by state", ["state"], registry=r)
        self.results_total = Gauge("bw_results_total", "Rows in the result ledger", registry=r)
        self.stale_submissions_total = Gauge(
            "bw_stale_submissions_total",
            "Ledger rows won by a superseded or revoked lease (results.stale_submission)",
            registry=r)
        self.leases_reaped = Counter("bw_leases_reaped",
                                     "Expired leases reaped by this replica", registry=r)
        self.reaper_active = Gauge("bw_reaper_active",
                                   "1 on the replica holding the reaper lock", registry=r)
        self.db_up = Gauge("bw_db_up", "Last DB refresh succeeded (1/0)", registry=r)
        for s in ("queued", "running", "completed", "failed"):
            self.queue_trials.labels(state=s)
        for s in ("alive", "dead", "stopped"):
            self.workers.labels(state=s)


_worker: WorkerMetrics | None = None
_api: ApiMetrics | None = None
_init = threading.Lock()


def worker_metrics() -> WorkerMetrics:
    global _worker
    with _init:
        if _worker is None:
            _worker = WorkerMetrics()
        return _worker


def api_metrics() -> ApiMetrics:
    global _api
    with _init:
        if _api is None:
            _api = ApiMetrics()
        return _api


def exposition(registry: CollectorRegistry) -> tuple[bytes, str]:
    return generate_latest(registry), CONTENT_TYPE_LATEST


def serve(registry: CollectorRegistry, port: int, host: str = "0.0.0.0",
          healthy=lambda: True) -> ThreadingHTTPServer:
    """GET /metrics and /healthz on a daemon thread. Returns the server
    (server.server_address[1] is the bound port; port 0 picks a free one)."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/metrics":
                body, ctype, code = *exposition(registry), 200
            elif path == "/healthz":
                ok = bool(healthy())
                body, ctype, code = (b"ok\n" if ok else b"unhealthy\n"), "text/plain", \
                    (200 if ok else 503)
            else:
                body, ctype, code = b"not found\n", "text/plain", 404
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="bw-metrics", daemon=True).start()
    return server
