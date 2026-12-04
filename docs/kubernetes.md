# Breakwater on Kubernetes

This page covers the container image, the Helm chart, and the local
multi-node kind cluster. The binding interface (image, processes, env vars,
metric names, namespaces, KEDA and failure settings) is
[`deploy/contract.md`](../deploy/contract.md); this page describes how the
packaging implements it.

| path | what |
|---|---|
| `Dockerfile`, `.dockerignore` | slim multi-stage Python 3.11 image, deps from `uv.lock` |
| `deploy/helm/breakwater/` | the chart (`values.yaml` documented, `values-local.yaml` for kind) |
| `deploy/kind/cluster.yaml` | kind cluster `breakwater`: 1 control-plane + 3 workers |
| `deploy/local/` | values for the third-party charts + a Jaeger manifest (local only) |
| `scripts/k8s/up.sh`, `down.sh`, `lib.sh` | bring the local stack up / tear it down |
| `scripts/k8s/gen_dashboards.py` | generates the Grafana dashboard JSON in the chart |

## Quick start (local)

Needs Docker, `kind`, `helm` and `kubectl`. The Docker VM used for development
has 8 CPUs / 8 GB, so every request and limit is small.

```bash
scripts/k8s/up.sh            # create cluster, build + load image, install everything
scripts/k8s/up.sh --app-only # rebuild/reload the image and upgrade only the breakwater chart
scripts/k8s/down.sh          # delete the cluster (and every image loaded into it)
```

`up.sh` is idempotent. It reuses an existing cluster, and kind skips nodes that
already have the image. It skips a third-party release whose chart version and
values file are unchanged, and `helm upgrade --install`s the breakwater chart,
whose pods roll only when the image ID or DSN changed. All Docker commands run
with `DOCKER_CONFIG=$HOME/.breakwater/docker-config`, because the user's
credential helper can block on a keychain prompt and hang every pull and build.

Port-forwards (printed by `up.sh`):

```bash
kubectl --context kind-breakwater -n breakwater    port-forward svc/breakwater-api 8400:8400
kubectl --context kind-breakwater -n monitoring    port-forward svc/kube-prometheus-stack-grafana 3000:80
kubectl --context kind-breakwater -n monitoring    port-forward svc/kube-prometheus-stack-prometheus 9090:9090
kubectl --context kind-breakwater -n observability port-forward svc/jaeger 16686:16686
kubectl --context kind-breakwater -n argo          port-forward svc/argo-workflows-server 2746:2746
```

Submit an experiment through the API:

```bash
curl -s -XPOST localhost:8400/experiments -H 'content-type: application/json' \
  -d '{"name":"smoke","replicates":4,"solution":"oracle"}'
curl -s localhost:8400/experiments/<id>
```

KEDA scales `breakwater-worker` from 1 up to 12 pods locally (64 by default).
It targets one pod per `BW_WORKER_CONCURRENCY` queued-or-running trials.

## Cluster layout

```
kind-breakwater
+-- breakwater-control-plane   (tainted NoSchedule; infra tolerates it)
|     Prometheus, Alertmanager, Grafana, Prometheus Operator, kube-state-metrics,
|     KEDA, Argo controller + server, Chaos Mesh controller, OTel collector, Jaeger,
|     bundled Postgres + MinIO, chaos-daemon
+-- breakwater-worker   breakwater.io/node=node-a +
+-- breakwater-worker2  breakwater.io/node=node-b + breakwater.io/pool=workers:
+-- breakwater-worker3  breakwater.io/node=node-c + API replicas, worker pods, chaos-daemon
```

Infra lives on the control-plane node on purpose. That node is outside the
failure domain the node-failure tests attack, the way RDS, S3 and a managed
monitoring stack sit outside an EKS node group. Killing a worker node never
takes down the database, the artifact store or the Prometheus that measures
the recovery. Tests can target a node by label
(`kubectl get node -l breakwater.io/node=node-b`).

Namespaces follow the contract: `breakwater`, `monitoring`, `keda`, `argo`,
`chaos-mesh`, `observability`. `breakwater` and `chaos-mesh` are labelled
`pod-security.kubernetes.io/enforce=privileged`, because the nightly
CronWorkflow uses a dind sidecar and chaos-daemon is privileged.

## Image

`docker build -t breakwater:dev .` builds the image (`up.sh` adds
`--provenance=false --sbom=false` so `kind load` gets a plain image).

- Builder stage: `uv sync --frozen --no-dev` installs from `uv.lock`, without
  re-resolving, into `/opt/venv`. Dependencies go in their own layer, then the
  project goes in as a non-editable wheel.
- Runtime stage: the same digest-pinned `python:3.11-slim`, plus `git` (for
  `breakwater nightly`) and the venv. It has no uv, no compilers, no source
  tree and no Docker daemon. It runs as uid/gid 10001 with `breakwater` on
  `PATH`. Default command: `python -m breakwater.core.api`.
- Size: about 100 MB of venv on top of the slim base.

## The chart

Resource names are fixed by the contract and do not depend on the release
name, so install one release per namespace.

| object | notes |
|---|---|
| Deployment/Service `breakwater-api` | 2 replicas. Hard topology spread across nodes (tainted nodes ignored) plus soft anti-affinity. Readiness `/readyz`, liveness `/healthz`. PDB `minAvailable: 1`. |
| Deployment `breakwater-worker` | `python -m breakwater.core.worker --id $(POD_NAME)`, env per contract. `POD_NAME`/`NODE_NAME` come from the downward API. Tolerates `node.kubernetes.io/{unreachable,not-ready}` for 10 s. `terminationGracePeriodSeconds: 20`. Soft topology spread. No `spec.replicas` while KEDA owns it. Headless Service for DNS discovery. |
| Job `breakwater-schema` | `python -m breakwater.core.setup` as a Helm hook (`post-install,pre-upgrade`). It applies `schema.sql` (idempotent) and creates the bucket. |
| init container `wait-for-schema` | api/worker pods wait in `Init` until the tables exist, instead of crash-looping before the hook has run. |
| Secret `breakwater-db` (`dsn`) | Created when `db.dsn` is set or the bundled Postgres is enabled. Otherwise the chart expects an existing Secret with that name (e.g. from Terraform). |
| Secret `breakwater-s3` (`accessKey`, `secretKey`) | Created for MinIO or explicit keys. Absent on AWS (EKS Pod Identity). There, `BW_S3_KEY`/`BW_S3_SECRET`/`BW_S3_ENDPOINT` are set to empty strings so boto3 uses its default chain and endpoint. |
| TriggerAuthentication + ScaledObject `breakwater-worker` | `postgresql` trigger with the contract query. `targetQueryValue = config.workerConcurrency`, polling 5 s, cooldown 60 s, min 1, max `keda.maxReplicas`. The DSN comes from `breakwater-db`. |
| ServiceMonitor `breakwater-api`, PodMonitor `breakwater-worker` | 5 s scrape of `/metrics`. Relabelling adds `node` (from service discovery) and `component`. |
| PrometheusRule `breakwater` | Alerts listed below. |
| ConfigMaps `breakwater-dashboard-*` | Grafana dashboards labelled `grafana_dashboard=1`, in folder `Breakwater`. |
| StatefulSet/Service `breakwater-postgres`, Deployment/Service `breakwater-minio` | Optional (`postgres.enabled`, `minio.enabled`). On locally, off by default for AWS. emptyDir unless `persistence.enabled`. |

**Hook ordering.** On the first install the schema Job runs post-install,
because it needs the release's Secret and the bundled Postgres. Pods wait for
it in their init container. For that reason `up.sh` does not pass `--wait` to
`helm install`; it waits with `kubectl rollout status` afterwards. On upgrades
the Job runs pre-upgrade, so new columns exist before new pods roll. With an
external database and an externally managed Secret, set
`schemaJob.hooks: pre-install,pre-upgrade` and `--wait` works as usual.

**Bundled Postgres TCP keepalives.** The bundled Postgres sets
`tcp_keepalives_idle=5`, `interval=2`, `count=3` and `tcp_user_timeout=10s`.
Without these, a client on a dead node (for example the API replica holding
the reaper advisory lock) keeps its session, and its locks, until the kernel
default of about 2 hours. On RDS the same parameters belong in the parameter
group.

### Alerts (`PrometheusRule breakwater`)

| alert | fires when |
|---|---|
| `BreakwaterWorkersDownWhileQueueNonEmpty` | trials are queued and no worker is alive for 1 m |
| `BreakwaterQueueStalled` | trials are queued and the result ledger did not grow in 5 m |
| `BreakwaterHighErrorRate` | (execution errors + `error` outcomes) / claims > 25 % over 5 m |
| `BreakwaterLeaseExpirySpike` | more than 5 leases reaped in 5 m |
| `BreakwaterDatabaseDown` | no API replica reports `bw_db_up=1` for 1 m |
| `BreakwaterReaperInactive` | no replica holds the reaper lock for 1 m |
| `BreakwaterMultipleReapers` | more than one replica reports `bw_reaper_active=1` |
| `BreakwaterScrapeTargetDown` | an api/worker target is down for 1 m |

### Dashboards (Grafana folder "Breakwater")

- Breakwater / Overview: trials by state, workers alive, scraped worker
  pods, DB up, active reapers. Queue depth by state, throughput by outcome
  plus accepted results and claims. Percentiles (p50/p95/p99) of end-to-end
  latency, queue wait, execution time and claim round-trip. Workers by DB
  state, worker pods and busy slots per node, KEDA/HPA desired vs available
  replicas, execution errors by kind.
- Breakwater / Reliability: recovery percentiles
  (`bw_worker_requeue_to_claim_seconds`) over the selected time range and over
  time, re-claims, duplicates suppressed (ledger), results in the ledger.
  Leases reaped and lost per minute, duplicate vs accepted submissions,
  per-replica `bw_db_up` and `bw_reaper_active`, scrape targets up/down,
  workers alive/dead/stopped, worker pods per node.

To change a panel, edit `scripts/k8s/gen_dashboards.py`, then run
`uv run --no-project python scripts/k8s/gen_dashboards.py` and
`scripts/k8s/up.sh --app-only`.

## Third-party components (local)

All are pinned in `scripts/k8s/lib.sh` and installed with `helm --repo`, so no
`helm repo add` is needed.

| release (namespace) | chart version | slimming |
|---|---|---|
| kube-prometheus-stack (`monitoring`) | 92.17.1 | No node-exporter, no apiserver/etcd/scheduler/controller-manager/proxy/coredns scrapes, no default rules or dashboards, no admission webhooks. 6 h / 512 MB retention, emptyDir. Grafana is anonymous-viewer with dashboard and alert sidecars watching all namespaces. All selectors are nil (picks up every ServiceMonitor/PodMonitor/rule). |
| keda (`keda`) | 2.21.0 | Admission webhooks off; operator metrics scraped. |
| argo-workflows (`argo`) | 2.0.16 | Minified CRDs (no installer Job). Server auth mode `server`. Workflow namespaces `argo` and `breakwater`. |
| chaos-mesh (`chaos-mesh`) | 2.8.7 | One controller replica, no dashboard, no DNS server. Runtime `containerd`, socket `/run/containerd/containerd.sock`. |
| otel-collector (`observability`) | 0.178.2 | `opentelemetry-collector-k8s` image. OTLP in, OTLP out to Jaeger. Jaeger/Zipkin/Prometheus receivers removed. |
| jaeger (`observability`) | `quay.io/jaegertracing/jaeger:2.22.0` manifest | In-memory storage capped at 20k traces. UI on `jaeger:16686`. |

## Verified locally (2026-11-03, kind v0.33, node v1.34.3)

These runs used the image and entry points of that date. The worker, API and
setup commands have since moved to `python -m breakwater.core.worker`, `.api`
and `.setup`. The chart was updated and renders with them (`helm lint`,
`helm template`), but the image has not been rebuilt or deployed since.

- All pods Ready. API replicas land on two different worker nodes, and infra
  runs on the control-plane. A second `up.sh` run took 17 s and recreated no
  pods (only the pre-upgrade schema Job).
- Prometheus scrapes 2 API targets and every worker pod (`up`, with `node`
  and `component` labels). It has the 8 alerts and 3 recording rules.
  Grafana lists both dashboards.
- KEDA ScaledObject `Ready=True`. An experiment of 136 trials
  (`replicates: 8`) scaled `breakwater-worker` from 1 to 12 pods, spread 4/4/4
  over the nodes. Every trial completed. `verify_invariants` returned
  `ok: true`, with 0 lost, 0 duplicate rows and 0 double claims. Workers
  scaled back to 1 about 60 s after the queue drained, and the 11 removed
  workers ended `stopped`.
- Jaeger holds one trace per trial: `trial.enqueue` (breakwater-api), then
  `trial.claim`, `trial.execute`, `artifacts.store` and `ledger.submit`
  (breakwater-worker). Jaeger 2.22's query API is `/api/v3/...`;
  `/api/services` returns 404.
- Footprint: Docker VM memory was about 3.1 GiB on the control-plane node and
  250-380 MiB on each worker node at idle. The 12 worker pods peaked at about
  790 MiB together. Disk: the control-plane node's containerd uses about
  4.8 GB (Grafana alone is 454 MB compressed), and each worker node about
  1.7 GB. The whole cluster grows the Docker VM disk by roughly 10 GB, so
  `up.sh` refuses to create a cluster with less than 8 GB free on the host.

Image loading: `kind load` imports with `--all-platforms`. That fails for
multi-arch images pulled into Docker Desktop's containerd store, which only
holds the local platform (Postgres, MinIO). `lib.sh` falls back to
`docker save --platform linux/<arch> | ctr import`, and lets the node pull from
the registry if that also fails.

## AWS

The defaults in `values.yaml` describe a cloud install. Set `image.repository`
to the ECR repo and `image.tag` to the git SHA. Leave `postgres`/`minio`
disabled. Provide the DSN, either as `db.dsn` (with `sslmode=require`) or as an
existing Secret `breakwater-db`. Set `artifacts.url: s3://<bucket>` and give
the service account an S3 role (Terraform creates an EKS Pod Identity
association; IRSA via `serviceAccount.annotations` also works). KEDA and kube-prometheus-stack must
already be installed. If your Prometheus selects ServiceMonitors by label, set
`monitoring.labels` to match.
