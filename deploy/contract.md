# Breakwater on Kubernetes - shared interface contract

Every stream (core runtime, Helm/kind, Terraform/AWS, Argo, failure/bench harness)
builds against this file. Change it only by telling the orchestrator.

## Image and processes

One image, `breakwater:<tag>` (local: `breakwater:dev`; AWS: `<ecr>/breakwater:<git-sha>`),
built from `Dockerfile` at the repo root, non-root user, `python -m` entrypoints:

| process | command | ports |
|---|---|---|
| API + reaper | `python -m breakwater.core.api` | 8400 HTTP (`/healthz`, `/readyz`, `/metrics`, `/experiments...`) |
| worker | `python -m breakwater.core.worker --id $POD_NAME` | 9100 HTTP (`/metrics`, `/healthz`) |
| CLI | `breakwater ...` | - |

The API runs 2+ replicas; exactly one reaper is active at a time
(`pg_try_advisory_lock`), any replica can take over within one reaper interval.

## Environment (all optional, defaults in `src/breakwater/core/config.py`)

| var | k8s value | meaning |
|---|---|---|
| `BW_DSN` | from Secret `breakwater-db` key `dsn` | Postgres DSN |
| `BW_ARTIFACTS` | `s3://<bucket>` | artifact store |
| `BW_S3_ENDPOINT` | MinIO URL locally; empty on AWS (default endpoint, EKS Pod Identity creds) | |
| `BW_S3_KEY` / `BW_S3_SECRET` | MinIO creds locally; empty on AWS | empty = boto3 default chain |
| `BW_EXECUTOR` | `subprocess` | `docker` (default, local dev) or `subprocess` (pod is the sandbox) |
| `BW_POOL` | `default` | worker pool: experiments a process creates land in it, its workers claim only from it (the nightly audit runs its container trials in pool `nightly`) |
| `BW_WORKER_CONCURRENCY` | `1` | trial slots per worker pod; 1 pod = 1 worker |
| `BW_LEASE_SECONDS` / `BW_HEARTBEAT_SECONDS` / `BW_REAPER_INTERVAL` | `6` / `2` / `1` | failure-test settings |
| `BW_METRICS_PORT` | `9100` | worker metrics port |
| `BW_API_HOST` | `0.0.0.0` | |
| `BW_TRACING` | `1` | enable OpenTelemetry |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `http://otel-collector.observability:4317` | |
| `OTEL_SERVICE_NAME` | `breakwater-api` / `breakwater-worker` | |
| `POD_NAME`, `NODE_NAME` | downward API | recorded in `workers.node_name` and event payloads |

SIGTERM on a worker: stop claiming, release in-flight trials immediately
(requeue with `last_error='worker shutdown'`), exit within the grace period.

## Prometheus metrics

Worker (`:9100/metrics`):
- `bw_worker_trials_claimed_total`
- `bw_worker_trials_finished_total{outcome="pass|fail|error"}`
- `bw_worker_results_total{accepted="true|false"}` (false = duplicate suppressed by the ledger)
- `bw_worker_execution_errors_total{kind="execution|unexpected"}`
- `bw_worker_leases_lost_total`
- `bw_worker_trial_exec_seconds` (histogram)
- `bw_worker_claim_seconds` (histogram; DB claim round-trip)
- `bw_worker_queue_wait_seconds` (histogram; claim time - trial created_at)
- `bw_worker_requeue_to_claim_seconds` (histogram; claim time - trials.requeued_at, re-claims only)
- `bw_worker_trial_e2e_seconds` (histogram; accepted result - created_at)
- `bw_worker_slots`, `bw_worker_busy_slots` (gauges)

API (`:8400/metrics`, DB-derived gauges refreshed every ~5 s by whichever replica is scraped):
- `bw_queue_trials{state="queued|running|completed|failed"}`
- `bw_workers{state="alive|dead|stopped"}`
- `bw_results_total`, `bw_stale_submissions_total` (gauges read from the ledger)
- `bw_leases_reaped_total` (counter, this replica)
- `bw_reaper_active` (1 on the replica holding the reaper lock)
- `bw_db_up` (1/0)

Every series carries pod/node labels from the scrape config, not from the app.

## Tracing

One trace per trial. `POST /experiments` opens a short `trial.enqueue` span per trial
and stores its W3C `traceparent` in `trials.trace_context`. Workers continue that trace:
`trial.claim` -> `trial.execute` -> `artifacts.store` -> `ledger.submit`, one subtree per
attempt. Attributes: `bw.trial_id`, `bw.experiment_id`, `bw.attempt`, `bw.lease_epoch`,
`bw.worker_id`, `k8s.node.name`, `bw.outcome`, `bw.accepted`.
Collector: `otel-collector.observability:4317` -> Jaeger (`jaeger.observability:16686`).

## Schema additions (idempotent, in `schema.sql` upgrades section)

- `trials.requeued_at TIMESTAMPTZ` - set by reap and release, cleared on claim.
- `trials.trace_context TEXT`
- `workers.node_name TEXT`

## Namespaces and names

`breakwater` (api, workers, local postgres/minio), `monitoring` (Prometheus, Grafana,
Alertmanager), `keda`, `argo`, `chaos-mesh`, `observability` (otel-collector, jaeger).
Services: `breakwater-api:8400`, `breakwater-postgres:5432` (local only),
`breakwater-minio:9000` (local only). Worker Deployment: `breakwater-worker`.
Labels: `app.kubernetes.io/name=breakwater`, `app.kubernetes.io/component=api|worker`.

## Autoscaling (KEDA)

ScaledObject on `breakwater-worker`, `postgresql` trigger,
query `SELECT count(*) FROM trials t JOIN experiments e USING (experiment_id) WHERE t.state IN ('queued','running') AND e.pool = 'default'`
(the fleet's own pool only, see `BW_POOL`),
`targetQueryValue` = `BW_WORKER_CONCURRENCY`, min 1, max from values (64 local cap 12),
`pollingInterval` 5 s, `cooldownPeriod` 60 s. DSN via TriggerAuthentication from
Secret `breakwater-db`.

## Failure settings used for every recovery number

lease 6 s, heartbeat 2 s, reaper interval 1 s, worker pods tolerate
`node.kubernetes.io/{unreachable,not-ready}` for 10 s. Recovery time of an interrupted
trial = time of its next `claimed` event - fault injection time.
