# shellcheck shell=bash
# shellcheck disable=SC2034  # variables here are consumed by the scripts that source this file
# Shared helpers for scripts/aws/{up,down,scale}.sh. Source it; do not execute it.
# Written for bash 3.2 (macOS /bin/bash): no associative arrays, no mapfile, no ${var,,}.

AWS_SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$AWS_SCRIPTS_DIR/../.." && pwd)"
TF_DIR="${BW_TF_DIR:-$REPO_ROOT/deploy/terraform/aws}"
CHART_DIR="${BW_CHART_DIR:-$REPO_ROOT/deploy/helm/breakwater}"
VALUES_DIR="$TF_DIR/helm"

# Upstream chart versions (pinned; override with the environment variable if you must).
KPS_VERSION="${BW_KPS_VERSION:-92.17.1}"       # kube-prometheus-stack
KEDA_VERSION="${BW_KEDA_VERSION:-2.21.0}"
CHAOS_VERSION="${BW_CHAOS_VERSION:-2.8.7}"     # chaos-mesh
JAEGER_VERSION="${BW_JAEGER_VERSION:-4.16.1}"
OTEL_VERSION="${BW_OTEL_VERSION:-0.178.2}"     # opentelemetry-collector
ARGO_VERSION="${BW_ARGO_VERSION:-2.0.16}"      # argo-workflows

export AWS_PAGER=""

if [ -t 2 ]; then
  C_BLUE=$'\033[1;34m'; C_YELLOW=$'\033[1;33m'; C_RED=$'\033[1;31m'; C_BOLD=$'\033[1m'; C_OFF=$'\033[0m'
else
  C_BLUE=""; C_YELLOW=""; C_RED=""; C_BOLD=""; C_OFF=""
fi

log() { printf '%s==>%s %s\n' "$C_BLUE" "$C_OFF" "$*" >&2; }
warn() { printf '%sWARNING:%s %s\n' "$C_YELLOW" "$C_OFF" "$*" >&2; }
die() { printf '%sERROR:%s %s\n' "$C_RED" "$C_OFF" "$*" >&2; exit 1; }

require_cmds() {
  local missing="" c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
  done
  [ -z "$missing" ] || die "missing required tools:$missing (macOS: brew install awscli hashicorp/tap/terraform helm kubectl; docker: Docker Desktop)"
}

# --- region / identity -------------------------------------------------------------------------

# Region precedence: --region > BW_REGION > AWS_REGION > AWS_DEFAULT_REGION > aws config > us-east-1.
resolve_region() {
  local r="${REGION_ARG:-${BW_REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}}"
  if [ -z "$r" ]; then
    r="$(aws configure get region 2>/dev/null || true)"
  fi
  [ -n "$r" ] || r="us-east-1"
  REGION="$r"
  export AWS_REGION="$r" AWS_DEFAULT_REGION="$r" TF_VAR_region="$r"
}

# Cluster / stack name: BW_NAME (also exported as TF_VAR_name) > TF_VAR_name > "breakwater".
resolve_name() {
  if [ -n "${BW_NAME:-}" ]; then
    export TF_VAR_name="$BW_NAME"
  fi
  CLUSTER="${TF_VAR_name:-breakwater}"
  KCTX="${CLUSTER}-aws"
}

resolve_identity() {
  local out
  out="$(aws sts get-caller-identity --query '[Account,Arn]' --output text 2>&1)" ||
    die "cannot call AWS (aws sts get-caller-identity failed): $out
Configure credentials (AWS_PROFILE, 'aws sso login', or AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY) and retry."
  ACCOUNT_ID="$(printf '%s' "$out" | awk '{print $1}')"
  CALLER_ARN="$(printf '%s' "$out" | awk '{print $2}')"
  if [ -n "${BW_EXPECT_ACCOUNT:-}" ] && [ "$BW_EXPECT_ACCOUNT" != "$ACCOUNT_ID" ]; then
    die "BW_EXPECT_ACCOUNT=$BW_EXPECT_ACCOUNT but the current credentials belong to account $ACCOUNT_ID. Refusing to continue."
  fi
}

# Print what is about to happen and require --yes (YES=1) to proceed.
confirm_target() { # action [extra lines, already formatted as "  Label         : value"]
  {
    printf '\n%s%s%s\n' "$C_BOLD" "$1" "$C_OFF"
    printf '  %-14s: %s\n' "AWS account" "$ACCOUNT_ID"
    printf '  %-14s: %s\n' "Caller" "$CALLER_ARN"
    printf '  %-14s: %s\n' "Region" "$REGION"
    printf '  %-14s: %s (kubectl context %s)\n' "Stack/cluster" "$CLUSTER" "$KCTX"
    printf '  %-14s: %s\n' "Terraform dir" "$TF_DIR"
    if [ -n "${2:-}" ]; then printf '%s\n' "$2"; fi
    printf '\n'
  } >&2
  if [ "${YES:-0}" != "1" ]; then
    printf 'Nothing was changed. Check the account and region above, then re-run with --yes.\n' >&2
    exit 2
  fi
}

# --- terraform ----------------------------------------------------------------------------------

tf() { terraform -chdir="$TF_DIR" "$@"; }

tf_init() {
  tf init -input=false >/dev/null || die "terraform init failed (run it by hand in $TF_DIR to see why)"
}

tf_out() { tf output -raw "$1" 2>/dev/null; }

tf_has_state() {
  [ -n "$(tf state list 2>/dev/null | head -n 1)" ]
}

# --- kubernetes ---------------------------------------------------------------------------------

kc() { kubectl --context "$KCTX" "$@"; }
hc() { helm --kube-context "$KCTX" "$@"; }

cluster_exists() {
  aws eks describe-cluster --name "$CLUSTER" --region "$REGION" >/dev/null 2>&1
}

update_kubeconfig() {
  aws eks update-kubeconfig --name "$CLUSTER" --region "$REGION" --alias "$KCTX" >/dev/null ||
    die "aws eks update-kubeconfig failed for cluster $CLUSTER in $REGION"
}

# --- temp files ---------------------------------------------------------------------------------

TMP_DIRS=""
make_tmp_dir() { # sets MADE_TMP; registers it for removal on exit (never in a $(...) subshell)
  MADE_TMP="$(mktemp -d "${TMPDIR:-/tmp}/bw-aws.XXXXXX")"
  chmod 700 "$MADE_TMP"
  TMP_DIRS="$TMP_DIRS $MADE_TMP"
}
cleanup_tmp() {
  local d
  # shellcheck disable=SC2086  # intentional word splitting of the registered directory list
  for d in $TMP_DIRS; do rm -rf "$d"; done
}

# Create or update a Secret from files without putting the values in argv. kc_secret ns name key=file...
kc_secret() {
  local ns="$1" name="$2" kv
  local -a from=()
  shift 2
  for kv in "$@"; do from+=("--from-file=$kv"); done
  kc -n "$ns" create secret generic "$name" "${from[@]}" --dry-run=client -o yaml | kc apply -f - >/dev/null
}
