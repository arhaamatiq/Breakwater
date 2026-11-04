#!/usr/bin/env bash
# Run the failure campaign or the scaling sweep (python -m breakwater.k8sbench) against the stack that
# up.sh deployed. Every AWS-specific argument comes from Terraform outputs; anything after the
# subcommand is passed through to k8sbench (and wins over the defaults below).
#
#   scripts/aws/bench.sh campaign --trials 1200 \
#       --faults pod_kill=3,worker_stall=2,node_loss=2,spot_interruption=1,db_restart=1,network_partition=1
#   scripts/aws/bench.sh scale --worker-counts 1,2,4,8,16 --units 16                 # CPU-bound
#   scripts/aws/bench.sh scale --workload io --io-ms 2000 --worker-counts 1,8,16,32,64   # scheduler-bound
#   scripts/aws/bench.sh scale --workload io --worker-counts 16 --node-counts 2,4,6 --nodes-scale  # resize nodes too
#
# The harness runs here and reaches the private RDS instance through breakwater-db-proxy (db-proxy.yaml)
# and kubectl port-forward. The DSN is read from the breakwater-db Secret and never printed.
set -euo pipefail

# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

[ $# -ge 1 ] || die "usage: scripts/aws/bench.sh campaign|scale [k8sbench args...]"
MODE="$1"
shift
case "$MODE" in campaign | scale) ;; *) die "unknown mode: $MODE (campaign or scale)" ;; esac

NODES_SCALE=0
PASS=()
for a in "$@"; do
  if [ "$a" = "--nodes-scale" ]; then NODES_SCALE=1; else PASS+=("$a"); fi
done

require_cmds aws terraform kubectl uv
REGION_ARG=""
resolve_name
REGION="$(tf_out region)" || die "no terraform outputs in $TF_DIR (run scripts/aws/up.sh first)"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
kc get ns breakwater >/dev/null 2>&1 || update_kubeconfig

DB_HOST="$(tf_out db_endpoint)"
DB_HOST="${DB_HOST%%:*}"
NG="$(tf_out node_group_name)"

log "db proxy -> $DB_HOST"
sed "s|__DB_HOST__|$DB_HOST|" "$AWS_SCRIPTS_DIR/db-proxy.yaml" | kc apply -f - >/dev/null
kc -n breakwater rollout status deploy/breakwater-db-proxy --timeout=180s >/dev/null

ARGS=(--backend aws --context "$KCTX" --aws-region "$REGION"
  --dsn-secret breakwater-db --port-forward --pg-service breakwater-db-proxy
  --reports-root "$REPO_ROOT/reports/k8s")
if [ "$MODE" = "campaign" ]; then
  ARGS+=(--rds-instance-id "$(tf_out db_identifier)" --db-host "$DB_HOST")
  # Empty when enable_fis = false: node_loss then uses ec2 terminate-instances, and spot_interruption is unavailable.
  FIS_NODE="$(tf_out fis_terminate_node_template_id || true)"
  FIS_SPOT="$(tf_out fis_spot_interruption_template_id || true)"
  if [ -n "$FIS_NODE" ]; then ARGS+=(--fis-node-template "$FIS_NODE"); fi
  if [ -n "$FIS_SPOT" ]; then ARGS+=(--fis-spot-template "$FIS_SPOT"); fi
fi
if [ "$MODE" = "scale" ] && [ "$NODES_SCALE" = "1" ]; then
  ARGS+=(--node-selector "eks.amazonaws.com/nodegroup=$NG"
    --node-scale-cmd "aws eks update-nodegroup-config --region $REGION --cluster-name $CLUSTER --nodegroup-name $NG --scaling-config minSize={n},maxSize={n},desiredSize={n}")
fi

cd "$REPO_ROOT"
log "k8sbench $MODE ${PASS[*]:-}"
exec uv run python -m breakwater.k8sbench "$MODE" "${ARGS[@]}" ${PASS[@]+"${PASS[@]}"}
