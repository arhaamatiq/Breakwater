#!/usr/bin/env bash
# Deploy Breakwater to AWS from nothing: VPC + EKS + RDS + S3 + ECR + IAM + FIS (Terraform), the container
# image (ECR), and the Helm releases (KEDA, kube-prometheus-stack, Chaos Mesh, Jaeger, OpenTelemetry
# collector, Argo Workflows, Breakwater). Safe to re-run: every step converges.
#
#   scripts/aws/up.sh --yes            # create / update everything
#   scripts/aws/up.sh                  # show the target account + region and stop (nothing is changed)
#
# Tear it down again with scripts/aws/down.sh --yes. Cost: roughly $2.3/hour on-demand, $1.1/hour on SPOT
# (see deploy/terraform/aws/README.md).
set -euo pipefail

# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

usage() {
  cat <<'EOF'
Usage: scripts/aws/up.sh [options] [-- extra terraform apply args]

  --yes, -y         Actually deploy. Without it the script prints the AWS account and region it would use and exits.
  --region REGION   AWS region (default: $AWS_REGION, $AWS_DEFAULT_REGION, aws config, else us-east-1)
  --nodes N         Worker node count (TF_VAR_node_count; default 6)
  --spot            Use SPOT capacity (TF_VAR_node_capacity_type=SPOT)
  --tag TAG         Image tag (default: git SHA, plus -dirty-<hash> when the build inputs have local changes)
  --rebuild         Rebuild and push the image even if the tag already exists in ECR
  --skip-build      Do not build or push; the tag must already exist in ECR
  --skip-helm       Terraform + image only
  --terraform-only  Terraform only (no image, no kubectl, no Helm)
  -h, --help        This help

Other terraform variables: deploy/terraform/aws/terraform.tfvars or TF_VAR_* (see variables.tf).
Environment: BW_NAME (stack/cluster name), BW_EXPECT_ACCOUNT (abort unless the credentials belong to this
account), AWS_PROFILE and the other usual AWS variables.
EOF
}

YES=0
SKIP_BUILD=0
REBUILD=0
SKIP_HELM=0
TF_ONLY=0
IMAGE_TAG=""
REGION_ARG=""
TF_EXTRA=()

while [ $# -gt 0 ]; do
  case "$1" in
    --yes | -y) YES=1 ;;
    --region) [ $# -ge 2 ] || die "--region needs a value"; REGION_ARG="$2"; shift ;;
    --region=*) REGION_ARG="${1#--region=}" ;;
    --nodes) [ $# -ge 2 ] || die "--nodes needs a value"; export TF_VAR_node_count="$2"; shift ;;
    --spot) export TF_VAR_node_capacity_type="SPOT" ;;
    --tag) [ $# -ge 2 ] || die "--tag needs a value"; IMAGE_TAG="$2"; shift ;;
    --rebuild) REBUILD=1 ;;
    --skip-build) SKIP_BUILD=1 ;;
    --skip-helm) SKIP_HELM=1 ;;
    --terraform-only) TF_ONLY=1 ;;
    -h | --help) usage; exit 0 ;;
    --) shift; TF_EXTRA=("$@"); break ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
  shift
done

trap cleanup_tmp EXIT

# ------------------------------------------------------------------------------------------------
# Docker: a throw-away DOCKER_CONFIG, because the user's credential helper hangs on a keychain prompt.
# ------------------------------------------------------------------------------------------------
setup_docker() {
  local host="" plugins="" d

  # The daemon endpoint comes from the user's docker context, which lives in the config dir we are about
  # to replace, so resolve it first. (Reading contexts never invokes the credential helper.)
  if [ -z "${DOCKER_HOST:-}" ]; then
    host="$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
    case "$host" in
      unix://*) if [ ! -S "${host#unix://}" ]; then host=""; fi ;;
    esac
    if [ -z "$host" ]; then
      for d in "$HOME/.docker/run/docker.sock" /var/run/docker.sock; do
        if [ -S "$d" ]; then host="unix://$d"; break; fi
      done
    fi
    if [ -n "$host" ]; then export DOCKER_HOST="$host"; fi
  fi
  unset DOCKER_CONTEXT

  make_tmp_dir
  DOCKER_TMP="$MADE_TMP"
  for d in "$HOME/.docker/cli-plugins" /usr/local/lib/docker/cli-plugins /opt/homebrew/lib/docker/cli-plugins \
    /Applications/Docker.app/Contents/Resources/cli-plugins; do
    if [ -d "$d" ]; then plugins="$plugins${plugins:+,}\"$d\""; fi
  done
  printf '{"cliPluginsExtraDirs":[%s]}\n' "$plugins" >"$DOCKER_TMP/config.json"
  export DOCKER_CONFIG="$DOCKER_TMP"

  docker version --format '{{.Server.Version}}' >/dev/null 2>&1 ||
    die "cannot reach the Docker daemon (DOCKER_HOST=${DOCKER_HOST:-unset}). Start Docker Desktop, or use --skip-build with a tag that is already in ECR."
}

# Deterministic image tag: HEAD sha, plus a content hash of the build inputs when they have local changes.
compute_image_tag() {
  local sha inputs="Dockerfile .dockerignore pyproject.toml uv.lock README.md LICENSE src" dirty h f
  if [ -n "$IMAGE_TAG" ]; then return 0; fi
  if ! git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    die "not a git checkout; pass --tag TAG"
  fi
  sha="$(git -C "$REPO_ROOT" rev-parse --short=12 HEAD)"
  # shellcheck disable=SC2086
  dirty="$(git -C "$REPO_ROOT" status --porcelain -- $inputs 2>/dev/null || true)"
  if [ -z "$dirty" ]; then
    IMAGE_TAG="$sha"
  else
    h="$(
      cd "$REPO_ROOT"
      {
        # shellcheck disable=SC2086
        git diff HEAD -- $inputs
        # shellcheck disable=SC2086
        git ls-files -o --exclude-standard -- $inputs | while IFS= read -r f; do shasum "$f"; done
      } | shasum | cut -c1-8
    )"
    IMAGE_TAG="${sha}-dirty-${h}"
    warn "build inputs have uncommitted changes; image tag is $IMAGE_TAG"
  fi
}

ecr_image_exists() {
  aws ecr describe-images --repository-name "$ECR_NAME" --image-ids "imageTag=$IMAGE_TAG" \
    --region "$REGION" >/dev/null 2>&1
}

build_and_push() {
  compute_image_tag
  if [ "$REBUILD" != "1" ] && ecr_image_exists; then
    log "image $ECR_URL:$IMAGE_TAG is already in ECR (use --rebuild to force)"
  elif [ "$SKIP_BUILD" = "1" ]; then
    die "--skip-build given but $ECR_URL:$IMAGE_TAG is not in ECR"
  else
    log "logging in to $ECR_REGISTRY (temporary DOCKER_CONFIG, nothing is stored in ~/.docker)"
    aws ecr get-login-password --region "$REGION" |
      docker login --username AWS --password-stdin "$ECR_REGISTRY" >/dev/null
    log "building $ECR_URL:$IMAGE_TAG for $PLATFORM (first build on Apple Silicon is slow: it cross-compiles)"
    docker build --platform "$PLATFORM" -t "$ECR_URL:$IMAGE_TAG" -f "$REPO_ROOT/Dockerfile" "$REPO_ROOT"
    log "pushing $ECR_URL:$IMAGE_TAG"
    docker push "$ECR_URL:$IMAGE_TAG"
  fi
  IMAGE_DIGEST="$(aws ecr describe-images --repository-name "$ECR_NAME" --image-ids "imageTag=$IMAGE_TAG" \
    --region "$REGION" --query 'imageDetails[0].imageDigest' --output text)"
}

# ------------------------------------------------------------------------------------------------
# Cluster bootstrap and Helm releases
# ------------------------------------------------------------------------------------------------
wait_for_nodes() {
  local want="$1" ready=0 i=0
  log "waiting for $want node(s) to be Ready"
  while :; do
    ready="$(kc get nodes --no-headers 2>/dev/null | awk '$2 == "Ready" {n++} END {print n + 0}')"
    if [ "$ready" -ge "$want" ]; then break; fi
    i=$((i + 1))
    if [ "$i" -ge 120 ]; then die "only $ready/$want nodes Ready after 20 minutes"; fi
    sleep 10
  done
  log "$ready node(s) Ready"
}

bootstrap_cluster() {
  local ns pw
  log "namespaces, gp3 StorageClass, secrets"
  for ns in breakwater argo monitoring observability keda chaos-mesh; do
    kc create namespace "$ns" --dry-run=client -o yaml | kc apply -f - >/dev/null
  done

  # gp3 as the default StorageClass (EKS ships gp2).
  kc apply -f - >/dev/null <<'EOF'
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: gp3
  annotations:
    storageclass.kubernetes.io/is-default-class: "true"
provisioner: ebs.csi.aws.com
volumeBindingMode: WaitForFirstConsumer
allowVolumeExpansion: true
reclaimPolicy: Delete
parameters:
  type: gp3
  encrypted: "true"
EOF
  if kc get storageclass gp2 >/dev/null 2>&1; then
    kc patch storageclass gp2 -p '{"metadata":{"annotations":{"storageclass.kubernetes.io/is-default-class":"false"}}}' >/dev/null
  fi

  # Secret breakwater-db / key dsn (deploy/CONTRACT.md). The DSN is read from Terraform and handed to
  # kubectl through a 0600 temp file, so the RDS password never appears in argv or in Helm values.
  tf_out db_dsn >"$GEN_DIR/dsn" || die "terraform output db_dsn failed"
  for ns in breakwater argo; do
    kc_secret "$ns" breakwater-db "dsn=$GEN_DIR/dsn"
  done

  # Grafana admin password: generated once, then left alone on re-runs.
  if ! kc -n monitoring get secret grafana-admin >/dev/null 2>&1; then
    pw="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
    printf '%s' "admin" >"$GEN_DIR/grafana-user"
    printf '%s' "$pw" >"$GEN_DIR/grafana-password"
    kc_secret monitoring grafana-admin "admin-user=$GEN_DIR/grafana-user" "admin-password=$GEN_DIR/grafana-password"
  fi
}

install_platform() {
  local ns
  log "Helm: kube-prometheus-stack $KPS_VERSION (Prometheus, Alertmanager, Grafana)"
  hc upgrade --install kube-prometheus-stack kube-prometheus-stack \
    --repo https://prometheus-community.github.io/helm-charts --version "$KPS_VERSION" \
    --namespace monitoring -f "$VALUES_DIR/kube-prometheus-stack.yaml" --wait --timeout 20m

  log "Helm: KEDA $KEDA_VERSION"
  hc upgrade --install keda keda \
    --repo https://kedacore.github.io/charts --version "$KEDA_VERSION" \
    --namespace keda -f "$VALUES_DIR/keda.yaml" --wait --timeout 10m

  log "Helm: Chaos Mesh $CHAOS_VERSION"
  hc upgrade --install chaos-mesh chaos-mesh \
    --repo https://charts.chaos-mesh.org --version "$CHAOS_VERSION" \
    --namespace chaos-mesh -f "$VALUES_DIR/chaos-mesh.yaml" --wait --timeout 10m

  log "Helm: Jaeger $JAEGER_VERSION"
  hc upgrade --install jaeger jaeger \
    --repo https://jaegertracing.github.io/helm-charts --version "$JAEGER_VERSION" \
    --namespace observability -f "$VALUES_DIR/jaeger.yaml" --wait --timeout 10m

  log "Helm: OpenTelemetry collector $OTEL_VERSION"
  hc upgrade --install otel-collector opentelemetry-collector \
    --repo https://open-telemetry.github.io/opentelemetry-helm-charts --version "$OTEL_VERSION" \
    --namespace observability -f "$VALUES_DIR/otel-collector.yaml" --wait --timeout 10m

  {
    echo "controller:"
    echo "  workflowNamespaces:"
    # shellcheck disable=SC2086  # intentional word splitting of the comma-separated namespace list
    for ns in ${ARGO_NAMESPACES//,/ }; do echo "    - $ns"; done
    # No eks.amazonaws.com/role-arn annotations: the IAM role ($ARGO_ROLE) reaches these service accounts
    # through EKS Pod Identity associations (iam.tf); an IRSA annotation would override them and fail.
    echo "workflow:"
    echo "  serviceAccount:"
    echo "    name: $ARGO_WF_SA"
    echo "artifactRepository:"
    echo "  s3:"
    echo "    bucket: $REPORTS_BUCKET"
    echo "    region: $REGION"
  } >"$GEN_DIR/argo-workflows.yaml"
  log "Helm: Argo Workflows $ARGO_VERSION"
  hc upgrade --install argo-workflows argo-workflows \
    --repo https://argoproj.github.io/argo-helm --version "$ARGO_VERSION" \
    --namespace argo -f "$VALUES_DIR/argo-workflows.yaml" -f "$GEN_DIR/argo-workflows.yaml" --wait --timeout 10m
}

install_breakwater() {
  local pull_policy="IfNotPresent"
  if [ "$REBUILD" = "1" ]; then pull_policy="Always"; fi
  cat >"$GEN_DIR/breakwater.yaml" <<EOF
image:
  repository: ${ECR_URL}
  tag: "${IMAGE_TAG}"
  id: "${IMAGE_DIGEST}"
  pullPolicy: ${pull_policy}
serviceAccount:
  name: ${WORKLOAD_SA}  # IAM role ${WORKLOAD_ROLE} via an EKS Pod Identity association (iam.tf)
artifacts:
  url: s3://${ARTIFACTS_BUCKET}
config:
  extraEnv:
    - {name: AWS_REGION, value: "${REGION}"}
    - {name: AWS_DEFAULT_REGION, value: "${REGION}"}
    - {name: BW_REPORTS, value: "s3://${REPORTS_BUCKET}"}
EOF
  # No --wait: the chart's schema Job is a post-install hook, which Helm runs (and waits for) itself on a
  # first install; the pods wait for the schema in an init container. Readiness is checked below.
  log "Helm: breakwater (image $ECR_URL:$IMAGE_TAG)"
  hc upgrade --install breakwater "$CHART_DIR" \
    --namespace breakwater -f "$TF_DIR/values-aws.yaml" -f "$GEN_DIR/breakwater.yaml" --timeout 15m
}

wait_ready() {
  local i=0
  log "waiting for the Breakwater API and workers"
  kc -n breakwater rollout status deployment/breakwater-api --timeout=10m
  kc -n breakwater rollout status deployment/breakwater-worker --timeout=10m
  kc -n breakwater wait --for=condition=Ready scaledobject/breakwater-worker --timeout=5m ||
    warn "KEDA ScaledObject breakwater-worker is not Ready yet: kubectl --context $KCTX -n breakwater describe scaledobject breakwater-worker"
  # Through the Service, from inside the cluster: the EKS control plane cannot reach pod port 8400 (the node
  # security group only admits it on webhook/kubelet ports), so an API-server proxy request would hang.
  until kc -n breakwater exec deploy/breakwater-api -- python -c \
    "import urllib.request; urllib.request.urlopen('http://breakwater-api.breakwater.svc:8400/readyz', timeout=5)" \
    >/dev/null 2>&1; do
    i=$((i + 1))
    if [ "$i" -ge 30 ]; then
      warn "breakwater-api /readyz did not answer through its Service within 2 minutes"
      return 0
    fi
    sleep 4
  done
  log "breakwater-api /readyz OK"
}

# Nightly upstream audit (deploy/argo): RBAC, NetworkPolicy and the CronWorkflow, with the image and artifact
# parameters pointed at this stack (the files' defaults are for kind + MinIO). The audit step runs a privileged
# docker:dind sidecar, so the namespace must admit privileged pods.
install_nightly() {
  log "Argo: nightly audit CronWorkflow (deploy/argo)"
  kc label namespace breakwater pod-security.kubernetes.io/enforce=privileged --overwrite >/dev/null
  kc apply -n breakwater -f "$REPO_ROOT/deploy/argo/rbac.yaml" -f "$REPO_ROOT/deploy/argo/network-policy.yaml" >/dev/null
  sed -e "s|^      value: breakwater:dev\$|      value: \"$ECR_URL:$IMAGE_TAG\"|" \
    -e "s|^      value: s3://breakwater-artifacts\$|      value: s3://$ARTIFACTS_BUCKET|" \
    -e "s|^      value: http://breakwater-minio.breakwater.svc:9000\$|      value: \"\"|" \
    "$REPO_ROOT/deploy/argo/nightly-audit.yaml" >"$GEN_DIR/nightly-audit.yaml"
  grep -q "$ECR_URL:$IMAGE_TAG" "$GEN_DIR/nightly-audit.yaml" || die "could not set the nightly-audit image parameter"
  kc apply -n breakwater -f "$GEN_DIR/nightly-audit.yaml" >/dev/null
}

print_summary() {
  cat <<EOF

${C_BOLD}Breakwater is up on EKS cluster ${CLUSTER} (${REGION}, account ${ACCOUNT_ID}).${C_OFF}
  image        ${ECR_URL}:${IMAGE_TAG}
  artifacts    s3://${ARTIFACTS_BUCKET}
  reports      s3://${REPORTS_BUCKET}
  database     ${DB_ENDPOINT} (DSN in Secret breakwater-db, AWS Secrets Manager ${DB_SECRET_ARN})

Port-forwards (run each in its own terminal):
  Grafana      kubectl --context ${KCTX} -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80
               http://localhost:3000   user: admin
               password: kubectl --context ${KCTX} -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
  Prometheus   kubectl --context ${KCTX} -n monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090
  Jaeger       kubectl --context ${KCTX} -n observability port-forward svc/jaeger 16686:16686
               http://localhost:16686
  Argo         kubectl --context ${KCTX} -n argo port-forward svc/argo-workflows-server 2746:2746
               http://localhost:2746
  Breakwater   kubectl --context ${KCTX} -n breakwater port-forward svc/breakwater-api 8400:8400
  Chaos Mesh   kubectl --context ${KCTX} -n chaos-mesh port-forward svc/chaos-dashboard 2333:2333

Fault injection (AWS FIS, role ${FIS_ROLE_ARN}):
  kill one random node:        aws fis start-experiment --region ${REGION} --experiment-template-id ${FIS_TERMINATE_ID}
  spot interruption (SPOT):    aws fis start-experiment --region ${REGION} --experiment-template-id ${FIS_SPOT_ID}

Cost control:  scripts/aws/scale.sh zero --yes   (nodes to 0; ~\$0.2/hour remains)   |   scripts/aws/down.sh --yes   (everything)
Finished in $((SECONDS / 60)) min $((SECONDS % 60)) s.
EOF
}

# ------------------------------------------------------------------------------------------------
# main
# ------------------------------------------------------------------------------------------------
resolve_region
resolve_name

require_cmds aws terraform
if [ "$TF_ONLY" != "1" ]; then
  require_cmds kubectl helm git
  if [ "$SKIP_BUILD" != "1" ]; then
    require_cmds docker
    [ -f "$REPO_ROOT/Dockerfile" ] || die "Dockerfile not found at $REPO_ROOT/Dockerfile (use --skip-build with an existing image tag)"
  fi
  if [ "$SKIP_HELM" != "1" ]; then
    [ -f "$CHART_DIR/Chart.yaml" ] || die "Helm chart not found at $CHART_DIR (use --skip-helm)"
    [ -f "$TF_DIR/values-aws.yaml" ] || die "missing $TF_DIR/values-aws.yaml"
  fi
fi
if [ "$TF_ONLY" != "1" ] && [ "$SKIP_BUILD" != "1" ]; then
  setup_docker # fail before spending 20 minutes on EKS if Docker is not usable
fi

resolve_identity
make_tmp_dir
GEN_DIR="$MADE_TMP"

confirm_target "Deploy Breakwater to AWS" "  Plan          : terraform apply (VPC, EKS, RDS, S3, ECR, IAM, FIS), image build+push, Helm releases
  Cost          : ~\$2.3/hour on-demand, ~\$1.1/hour SPOT, billed until scripts/aws/down.sh --yes
  Variables     : terraform.tfvars and TF_VAR_* (defaults: 6 x c6i.2xlarge ON_DEMAND, db.t4g.medium, 1 NAT gateway)"

SECONDS=0
log "terraform init"
tf_init
log "terraform validate"
tf validate >/dev/null || die "terraform validate failed"
log "terraform apply (a fresh EKS cluster + RDS takes about 20-25 minutes)"
tf apply -auto-approve -input=false -var "region=$REGION" ${TF_EXTRA[@]+"${TF_EXTRA[@]}"}

# Terraform is the source of truth for names from here on.
CLUSTER="$(tf_out cluster_name)"
KCTX="${CLUSTER}-aws"
ECR_URL="$(tf_out ecr_repository_url)"
ECR_REGISTRY="$(tf_out ecr_registry)"
ECR_NAME="${ECR_URL#*/}"
ARTIFACTS_BUCKET="$(tf_out artifacts_bucket)"
REPORTS_BUCKET="$(tf_out reports_bucket)"
WORKLOAD_ROLE="$(tf_out workload_role_arn)"
WORKLOAD_SA="$(tf_out workload_service_account)"
ARGO_WF_SA="$(tf_out argo_workflow_service_account)"
ARGO_ROLE="$(tf_out argo_role_arn)"
ARGO_NAMESPACES="$(tf_out argo_workflow_namespaces)"
PLATFORM="$(tf_out docker_platform)"
EXPECTED_NODES="$(tf_out node_count)"
DB_ENDPOINT="$(tf_out db_endpoint)"
DB_SECRET_ARN="$(tf_out db_secret_arn)"
FIS_ROLE_ARN="$(tf_out fis_role_arn)"
FIS_TERMINATE_ID="$(tf_out fis_terminate_node_template_id)"
FIS_SPOT_ID="$(tf_out fis_spot_interruption_template_id)"

if [ "$TF_ONLY" = "1" ]; then
  log "terraform-only run finished (cluster $CLUSTER). kubeconfig: $(tf_out kubeconfig_command)"
  exit 0
fi

update_kubeconfig
if [ "$EXPECTED_NODES" -lt 1 ]; then
  die "the node group is scaled to 0 (scale_node_group_to_zero / node_count=0); infrastructure is up but nothing can run. Scale up with scripts/aws/scale.sh <N> --yes or set the variable back and re-run."
fi
wait_for_nodes "$EXPECTED_NODES"

if [ "$SKIP_HELM" = "1" ] && [ "$SKIP_BUILD" = "1" ]; then
  log "--skip-helm --skip-build: done"
  exit 0
fi

build_and_push

if [ "$SKIP_HELM" = "1" ]; then
  log "--skip-helm: infrastructure and image are ready ($ECR_URL:$IMAGE_TAG)"
  exit 0
fi

bootstrap_cluster
install_platform
install_breakwater
wait_ready
install_nightly
print_summary
