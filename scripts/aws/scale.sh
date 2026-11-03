#!/usr/bin/env bash
# Cost control without a terraform apply: resize the worker node group, and optionally stop/start the database.
#
#   scripts/aws/scale.sh zero --yes        # nodes -> 0 (pods go Pending; EKS control plane, NAT and RDS keep billing)
#   scripts/aws/scale.sh 6 --yes           # nodes -> 6 (the default size)
#   scripts/aws/scale.sh zero --db stop --yes    # also stop RDS (AWS restarts a stopped instance after 7 days)
#   scripts/aws/scale.sh 6 --db start --yes
#
# Terraform keeps desired_size under its own control: the next `terraform apply` (or up.sh) restores node_count
# unless scale_node_group_to_zero / node_count were changed to match.
set -euo pipefail

# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

usage() {
  cat <<'USAGE'
Usage: scripts/aws/scale.sh <zero|N> [--db stop|start] [--region REGION] --yes
USAGE
}

YES=0
REGION_ARG=""
TARGET=""
DB_ACTION=""

while [ $# -gt 0 ]; do
  case "$1" in
    --yes | -y) YES=1 ;;
    --region) [ $# -ge 2 ] || die "--region needs a value"; REGION_ARG="$2"; shift ;;
    --db) [ $# -ge 2 ] || die "--db needs stop or start"; DB_ACTION="$2"; shift ;;
    -h | --help) usage; exit 0 ;;
    zero) TARGET=0 ;;
    *[!0-9]* | "") usage >&2; die "unknown argument: $1" ;;
    *) TARGET="$1" ;;
  esac
  shift
done
[ -n "$TARGET" ] || { usage >&2; exit 1; }
case "$DB_ACTION" in "" | stop | start) ;; *) die "--db must be stop or start" ;; esac

require_cmds aws
resolve_region
resolve_name
resolve_identity

confirm_target "Scale node group of $CLUSTER to $TARGET node(s)" "  Database      : ${DB_ACTION:-unchanged}"

NG="$(aws eks list-nodegroups --cluster-name "$CLUSTER" --region "$REGION" --query 'nodegroups[0]' --output text 2>/dev/null || true)"
if [ -z "$NG" ] || [ "$NG" = "None" ]; then die "no node group found on cluster $CLUSTER in $REGION"; fi
CUR_MAX="$(aws eks describe-nodegroup --cluster-name "$CLUSTER" --nodegroup-name "$NG" --region "$REGION" \
  --query 'nodegroup.scalingConfig.maxSize' --output text)"

if [ "$TARGET" -eq 0 ]; then
  MIN=0
  MAX="$CUR_MAX"
else
  MIN="$TARGET"
  MAX="$TARGET"
  if [ "$CUR_MAX" -gt "$TARGET" ]; then MAX="$CUR_MAX"; fi
fi
log "node group $NG: min=$MIN max=$MAX desired=$TARGET"
aws eks update-nodegroup-config --cluster-name "$CLUSTER" --nodegroup-name "$NG" --region "$REGION" \
  --scaling-config "minSize=$MIN,maxSize=$MAX,desiredSize=$TARGET" --query 'update.id' --output text >/dev/null

if [ "$DB_ACTION" = "stop" ]; then
  log "stopping RDS instance ${CLUSTER}-pg"
  aws rds stop-db-instance --db-instance-identifier "${CLUSTER}-pg" --region "$REGION" >/dev/null
elif [ "$DB_ACTION" = "start" ]; then
  log "starting RDS instance ${CLUSTER}-pg"
  aws rds start-db-instance --db-instance-identifier "${CLUSTER}-pg" --region "$REGION" >/dev/null
fi
log "requested. Nodes take 2-4 minutes to appear or drain: kubectl --context $KCTX get nodes"
