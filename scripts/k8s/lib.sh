# Shared settings and helpers for scripts/k8s/*.sh (sourced, not executed).

CLUSTER=${BW_KIND_CLUSTER:-breakwater}
CTX=kind-$CLUSTER
IMAGE=${BW_IMAGE:-breakwater:dev}

# Pinned third-party chart versions (helm --repo, no `helm repo add` needed).
KPS_VERSION=92.17.1        # kube-prometheus-stack (Prometheus Operator v0.94.2, Grafana 13.3)
KEDA_VERSION=2.21.0        # keda
ARGO_VERSION=2.0.16        # argo-workflows (Argo Workflows v4.1.6)
CHAOS_VERSION=2.8.7        # chaos-mesh
OTEL_VERSION=0.178.2       # opentelemetry-collector (collector 0.163.2)

# The user's Docker credential helper can block on a keychain prompt with no
# terminal attached, which hangs every pull and build. Use Breakwater's own
# credential-less client config (public images need no credentials).
export DOCKER_CONFIG=${BW_DOCKER_CONFIG:-$HOME/.breakwater/docker-config}
mkdir -p "$DOCKER_CONFIG"

log() { printf '\033[1;34m[k8s]\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33m[k8s]\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31m[k8s]\033[0m %s\n' "$*" >&2; exit 1; }

require() {
  local c
  for c in "$@"; do command -v "$c" >/dev/null || die "missing required command: $c"; done
}

k() { kubectl --context "$CTX" "$@"; }

# check_disk MIN_GB WHAT: abort before an operation that grows the Docker VM disk.
check_disk() {
  local free_gb
  free_gb=$(df -g "$HOME" | awk 'NR==2 {print $4}')
  [ "$free_gb" -ge "$1" ] || die "only ${free_gb} GB free on the host disk; need >= $1 GB to $2"
}

# chart_install RELEASE NAMESPACE CHART REPO VERSION VALUES_FILE(deploy/local/...)
# Skips the upgrade when the deployed revision already has this chart version
# and this values file (sha stored in the release description).
chart_install() {
  local release=$1 ns=$2 chart=$3 repo=$4 version=$5 values="$ROOT/deploy/local/$6"
  local sha desc hist
  sha=$(shasum -a 256 "$values" | cut -c1-12)
  desc="bw-values=$sha"
  hist=$(helm history "$release" -n "$ns" --kube-context "$CTX" --max 1 -o json 2>/dev/null || true)
  if grep -q '"status":"deployed"' <<<"$hist" && grep -q "\"chart\":\"$chart-$version\"" <<<"$hist" \
     && grep -q "\"description\":\"$desc\"" <<<"$hist"; then
    log "$release: $chart $version already deployed with current values"
    return 0
  fi
  log "$release: helm upgrade --install $chart $version -n $ns"
  helm upgrade --install "$release" "$chart" --repo "$repo" --version "$version" \
    --kube-context "$CTX" -n "$ns" -f "$values" --description "$desc" --timeout 10m
}

# load_local_image IMAGE NODE: copy an image from the host Docker store into one
# kind node, best effort. `kind load` imports with --all-platforms, which fails
# for pulled multi-arch images when the Docker Desktop containerd store holds
# only this machine's platform; fall back to a single-platform save. If both
# fail the node simply pulls the image from its registry when a pod needs it.
load_local_image() {
  local img=$1 node=$2 plat
  docker image inspect "$img" >/dev/null 2>&1 || return 0
  if docker exec "$node" crictl inspecti -q "$img" >/dev/null 2>&1; then
    log "$img already present on $node"
    return 0
  fi
  if kind load docker-image "$img" --name "$CLUSTER" --nodes "$node" >/dev/null 2>&1; then
    log "loaded $img into $node"
    return 0
  fi
  plat="linux/$(docker version -f '{{.Server.Arch}}')"
  if docker save --platform "$plat" "$img" \
      | docker exec -i "$node" ctr --namespace=k8s.io images import --digests \
          --snapshotter=overlayfs - >/dev/null 2>&1; then
    log "loaded $img ($plat) into $node"
  else
    warn "could not load $img into $node; it will be pulled from its registry"
  fi
}

# Remove superseded (untagged) breakwater images from the given kind nodes
# (comma-separated), so repeated rebuild+load cycles do not pile up on disk.
prune_old_app_images() {
  local node
  for node in ${1//,/ }; do
    docker exec "$node" sh -c \
      "crictl images 2>/dev/null | awk '\$1 ~ /breakwater\$/ && \$2 == \"<none>\" {print \$3}' | xargs -r crictl rmi >/dev/null 2>&1" || true
  done
}

# wait_ready NAMESPACE [TIMEOUT_SECONDS]
# Every Deployment/StatefulSet/DaemonSet rolled out and every non-terminated pod Ready.
wait_ready() {
  local ns=$1 timeout=${2:-600} deadline notready
  deadline=$((SECONDS + timeout))
  while :; do
    notready=$(k -n "$ns" get pods --no-headers \
      -o 'custom-columns=NAME:.metadata.name,PHASE:.status.phase,READY:.status.conditions[?(@.type=="Ready")].status' \
      2>/dev/null | awk '$2 != "Succeeded" && $2 != "Failed" && $3 != "True" {print $1}')
    if [ -z "$notready" ] && [ -n "$(k -n "$ns" get pods --no-headers 2>/dev/null)" ]; then
      if k -n "$ns" rollout status deploy --timeout=5s >/dev/null 2>&1 \
         && { [ -z "$(k -n "$ns" get sts -o name)" ] || k -n "$ns" rollout status sts --timeout=5s >/dev/null 2>&1; } \
         && { [ -z "$(k -n "$ns" get ds -o name)" ] || k -n "$ns" rollout status ds --timeout=5s >/dev/null 2>&1; }; then
        log "$ns: all pods ready"
        return 0
      fi
    fi
    if [ $SECONDS -ge $deadline ]; then
      warn "$ns: not ready after ${timeout}s: $(echo $notready)"
      k -n "$ns" get pods -o wide >&2 || true
      return 1
    fi
    sleep 5
  done
}
