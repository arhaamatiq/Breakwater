#!/usr/bin/env bash
# Bring up Breakwater on a local multi-node kind cluster. Idempotent: re-running
# it reuses the cluster, rebuilds/reloads the image only when it changed, and
# `helm upgrade --install`s every release.
#
#   scripts/k8s/up.sh                 # everything
#   scripts/k8s/up.sh --skip-build    # reuse the existing breakwater:dev image
#   scripts/k8s/up.sh --app-only      # only rebuild/reload the image + breakwater chart
#
# Cluster: deploy/kind/cluster.yaml (kind-breakwater: 1 control-plane + 3 workers).
# Infra (Prometheus/Grafana/Alertmanager, KEDA, Argo, Chaos Mesh controller,
# OTel collector, Jaeger, bundled Postgres/MinIO) runs on the control-plane
# node; Breakwater api/workers run on the three workers.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/scripts/k8s/lib.sh"

SKIP_BUILD=0
APP_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --skip-build) SKIP_BUILD=1 ;;
    --app-only) APP_ONLY=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) die "unknown argument: $arg" ;;
  esac
done

require docker kind helm kubectl

# ------------------------------------------------------------------ cluster
if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  log "cluster '$CLUSTER' exists"
  # Nodes may be stopped after a Docker restart; start them again.
  for node in $(kind get nodes --name "$CLUSTER"); do
    if [ "$(docker inspect -f '{{.State.Running}}' "$node")" != "true" ]; then
      log "starting stopped node $node"
      docker start "$node" >/dev/null
    fi
  done
else
  # Each kind node copies the node image's /var (preloaded images) into its own
  # volume: ~0.8 GB per node before any workload image, all of it growing the
  # Docker VM disk on the host. A full host disk makes the Docker VM return I/O
  # errors to every container, so refuse to start below the threshold.
  free_gb=$(df -g "$HOME" | awk 'NR==2 {print $4}')
  need_gb=${BW_MIN_FREE_GB:-8}
  [ "$free_gb" -ge "$need_gb" ] || die "only ${free_gb} GB free on the host disk; need >= ${need_gb} GB for a 4-node cluster plus images (override: BW_MIN_FREE_GB)"
  log "creating kind cluster '$CLUSTER' (1 control-plane + 3 workers)"
  kind create cluster --config "$ROOT/deploy/kind/cluster.yaml" --wait 180s
fi
kubectl config use-context "$CTX" >/dev/null
k wait --for=condition=Ready node --all --timeout=180s >/dev/null

# ------------------------------------------------------------------ images
check_disk 3 "build and load images"
if [ "$SKIP_BUILD" = 0 ]; then
  log "building $IMAGE"
  # No provenance/SBOM attestations: kind load imports a plain single-platform image.
  docker build --provenance=false --sbom=false -t "$IMAGE" "$ROOT"
fi
docker image inspect "$IMAGE" >/dev/null 2>&1 || die "$IMAGE not found; run without --skip-build"

# Breakwater pods only run on the worker nodes; the bundled Postgres/MinIO only
# on the control-plane. Load each image only where it runs (kind skips nodes
# that already have the same image ID).
WORKERS=$(kind get nodes --name "$CLUSTER" | grep -v control-plane | sort | paste -sd, -)
CONTROL=$(kind get nodes --name "$CLUSTER" | grep control-plane)
log "loading $IMAGE into $WORKERS"
kind load docker-image "$IMAGE" --name "$CLUSTER" --nodes "$WORKERS"
prune_old_app_images "$WORKERS"
if [ "$APP_ONLY" = 0 ]; then
  for img in postgres:16-alpine minio/minio:latest; do
    load_local_image "$img" "$CONTROL"
  done
fi
IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$IMAGE")

# ------------------------------------------------------------------ third-party
for ns in breakwater monitoring keda argo chaos-mesh observability; do
  k create namespace "$ns" --dry-run=client -o yaml | k apply -f - >/dev/null
done
# The nightly CronWorkflow (deploy/argo) runs a privileged docker:dind sidecar
# in the breakwater namespace; chaos-daemon is privileged too.
k label namespace breakwater chaos-mesh pod-security.kubernetes.io/enforce=privileged --overwrite >/dev/null

if [ "$APP_ONLY" = 0 ]; then
  # Order matters only for CRDs: Prometheus Operator CRDs first (KEDA and the
  # breakwater chart create ServiceMonitors), KEDA before the breakwater chart.
  chart_install kube-prometheus-stack monitoring kube-prometheus-stack \
    https://prometheus-community.github.io/helm-charts "$KPS_VERSION" kube-prometheus-stack.yaml
  chart_install keda keda keda https://kedacore.github.io/charts "$KEDA_VERSION" keda.yaml
  chart_install otel-collector observability opentelemetry-collector \
    https://open-telemetry.github.io/opentelemetry-helm-charts "$OTEL_VERSION" otel-collector.yaml
  log "applying jaeger (observability)"
  k apply -n observability -f "$ROOT/deploy/local/jaeger.yaml" >/dev/null
  chart_install argo-workflows argo argo-workflows https://argoproj.github.io/argo-helm \
    "$ARGO_VERSION" argo-workflows.yaml
  chart_install chaos-mesh chaos-mesh chaos-mesh https://charts.chaos-mesh.org \
    "$CHAOS_VERSION" chaos-mesh.yaml

  log "waiting for KEDA (its CRDs/APIService back the ScaledObject)"
  k -n keda rollout status deploy --timeout=600s >/dev/null
fi

# ------------------------------------------------------------------ breakwater
# No --wait: on first install the schema job is a post-install hook and the
# api/worker pods wait for the schema in an init container (see values.yaml).
# Helm still waits for the hook Job itself to finish.
log "installing breakwater chart (image id ${IMAGE_ID:7:12})"
helm upgrade --install breakwater "$ROOT/deploy/helm/breakwater" \
  --kube-context "$CTX" -n breakwater \
  -f "$ROOT/deploy/helm/breakwater/values-local.yaml" \
  --set-string image.id="$IMAGE_ID" \
  --timeout 10m

# ------------------------------------------------------------------ readiness
log "waiting for workloads to become ready"
if [ "$APP_ONLY" = 0 ]; then
  # The operator creates the Prometheus/Alertmanager StatefulSets asynchronously.
  for _ in $(seq 90); do
    k -n monitoring get sts prometheus-kube-prometheus-stack-prometheus \
      alertmanager-kube-prometheus-stack-alertmanager >/dev/null 2>&1 && break
    sleep 2
  done
  for ns in monitoring keda observability argo chaos-mesh; do wait_ready "$ns"; done
fi
wait_ready breakwater

log "pods:"
k get pods -A -o wide --sort-by=.spec.nodeName | grep -Ev '^kube-system|^local-path-storage' || true

cat <<EOF

Breakwater is up on kind-$CLUSTER. Port-forwards (one per terminal):

  kubectl --context $CTX -n breakwater    port-forward svc/breakwater-api 8400:8400
  kubectl --context $CTX -n monitoring    port-forward svc/kube-prometheus-stack-grafana 3000:80
  kubectl --context $CTX -n monitoring    port-forward svc/kube-prometheus-stack-prometheus 9090:9090
  kubectl --context $CTX -n monitoring    port-forward svc/kube-prometheus-stack-alertmanager 9093:9093
  kubectl --context $CTX -n observability port-forward svc/jaeger 16686:16686
  kubectl --context $CTX -n argo          port-forward svc/argo-workflows-server 2746:2746

  API:      http://localhost:8400/readyz
  Grafana:  http://localhost:3000  (anonymous viewer; folder "Breakwater"; admin password:
            kubectl --context $CTX -n monitoring get secret kube-prometheus-stack-grafana -o jsonpath='{.data.admin-password}' | base64 -d)
  Jaeger:   http://localhost:16686  (services breakwater-api / breakwater-worker)
  Argo:     http://localhost:2746

Tear down: scripts/k8s/down.sh
EOF
