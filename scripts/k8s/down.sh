#!/usr/bin/env bash
# Delete the local Breakwater kind cluster (all nodes, their volumes and every
# image loaded into them). Idempotent. The breakwater:dev image in the host's
# Docker store is kept unless --rmi is given.
#
#   scripts/k8s/down.sh [--rmi]
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
source "$ROOT/scripts/k8s/lib.sh"
require kind docker

if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  log "deleting kind cluster '$CLUSTER'"
  kind delete cluster --name "$CLUSTER"
else
  log "kind cluster '$CLUSTER' does not exist"
fi

if [ "${1:-}" = "--rmi" ] && docker image inspect "$IMAGE" >/dev/null 2>&1; then
  log "removing $IMAGE"
  docker image rm "$IMAGE" >/dev/null
fi
