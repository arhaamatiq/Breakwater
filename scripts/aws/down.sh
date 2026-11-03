#!/usr/bin/env bash
# Tear down everything scripts/aws/up.sh created, in an order that cannot leave the VPC undeletable:
#   1. in-cluster: chaos experiments, Helm releases, LoadBalancer services / Ingresses, namespaces, PVCs (EBS)
#   2. wait for the load balancer ENIs to disappear (force-delete leftovers in this VPC if they do not)
#   3. terraform destroy (retried after sweeping detached ENIs / k8s security groups)
#   4. verify with the Resource Groups Tagging API that nothing tagged for this stack remains
# Idempotent: safe to re-run after a partial failure, or when nothing exists any more.
#
#   scripts/aws/down.sh --yes
# Several loops below intentionally split the whitespace-separated ids / ARNs printed by `aws ... --output text`.
# shellcheck disable=SC2046,SC2086
set -euo pipefail

# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"

usage() {
  cat <<'EOF'
Usage: scripts/aws/down.sh [options]

  --yes, -y         Actually destroy. Without it the script prints the AWS account and region and exits.
  --region REGION   AWS region (default: the region recorded in the Terraform state, else $AWS_REGION, aws config, us-east-1)
  --skip-k8s        Skip the in-cluster cleanup (cluster already gone or unreachable); VPC sweeps still run
  -h, --help        This help

Environment: BW_NAME (stack/cluster name), BW_EXPECT_ACCOUNT (abort unless the credentials belong to this account).
EOF
}

YES=0
SKIP_K8S=0
REGION_ARG=""

while [ $# -gt 0 ]; do
  case "$1" in
    --yes | -y) YES=1 ;;
    --region) [ $# -ge 2 ] || die "--region needs a value"; REGION_ARG="$2"; shift ;;
    --region=*) REGION_ARG="${1#--region=}" ;;
    --skip-k8s) SKIP_K8S=1 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
  shift
done

trap cleanup_tmp EXIT

VPC_ID=""

# ------------------------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------------------------
find_vpc() {
  VPC_ID="$(tf_out vpc_id || true)"
  if [ -z "$VPC_ID" ]; then
    VPC_ID="$(aws ec2 describe-vpcs --region "$REGION" \
      --filters "Name=tag:Project,Values=breakwater" "Name=tag:Cluster,Values=$CLUSTER" \
      --query 'Vpcs[0].VpcId' --output text 2>/dev/null || true)"
  fi
  if [ "$VPC_ID" = "None" ]; then VPC_ID=""; fi
}

# Number of ENIs in the VPC that belong to Kubernetes-created load balancers.
lb_eni_count() {
  aws ec2 describe-network-interfaces --region "$REGION" --filters "Name=vpc-id,Values=$VPC_ID" \
    --query "length(NetworkInterfaces[?starts_with(Description, 'ELB ')])" --output text 2>/dev/null || echo 0
}

wait_for_lb_enis() {
  local i=0 n
  while :; do
    n="$(lb_eni_count)"
    if [ "$n" = "0" ]; then return 0; fi
    i=$((i + 1))
    if [ "$i" -ge 36 ]; then
      warn "$n load balancer ENI(s) still present in $VPC_ID after 6 minutes"
      return 1
    fi
    if [ $((i % 6)) -eq 1 ]; then log "waiting for $n load balancer ENI(s) in $VPC_ID to disappear"; fi
    sleep 10
  done
}

# Everything below only touches resources inside this stack's VPC; Terraform creates no load balancers,
# so any LB there came from a Kubernetes Service / Ingress.
sweep_vpc() {
  local x
  if [ -z "$VPC_ID" ]; then return 0; fi
  log "sweeping leftovers in $VPC_ID (load balancers, target groups, detached ENIs, k8s security groups)"

  for x in $(aws elbv2 describe-load-balancers --region "$REGION" \
    --query "LoadBalancers[?VpcId=='$VPC_ID'].LoadBalancerArn" --output text 2>/dev/null || true); do
    log "deleting ALB/NLB $x"
    aws elbv2 delete-load-balancer --region "$REGION" --load-balancer-arn "$x" || warn "could not delete $x"
  done
  for x in $(aws elb describe-load-balancers --region "$REGION" \
    --query "LoadBalancerDescriptions[?VPCId=='$VPC_ID'].LoadBalancerName" --output text 2>/dev/null || true); do
    log "deleting classic ELB $x"
    aws elb delete-load-balancer --region "$REGION" --load-balancer-name "$x" || warn "could not delete $x"
  done
  wait_for_lb_enis || true

  for x in $(aws elbv2 describe-target-groups --region "$REGION" \
    --query "TargetGroups[?VpcId=='$VPC_ID'].TargetGroupArn" --output text 2>/dev/null || true); do
    aws elbv2 delete-target-group --region "$REGION" --target-group-arn "$x" || true
  done

  # GuardDuty runtime monitoring (if enabled in the account) adds an endpoint + security group to EKS VPCs.
  for x in $(aws ec2 describe-vpc-endpoints --region "$REGION" \
    --filters "Name=vpc-id,Values=$VPC_ID" "Name=tag:GuardDutyManaged,Values=true" \
    --query 'VpcEndpoints[].VpcEndpointId' --output text 2>/dev/null || true); do
    aws ec2 delete-vpc-endpoints --region "$REGION" --vpc-endpoint-ids "$x" >/dev/null || true
  done

  for x in $(aws ec2 describe-network-interfaces --region "$REGION" \
    --filters "Name=vpc-id,Values=$VPC_ID" "Name=status,Values=available" \
    --query "NetworkInterfaces[?starts_with(Description, 'aws-K8S-') || starts_with(Description, 'ELB ')].NetworkInterfaceId" \
    --output text 2>/dev/null || true); do
    aws ec2 delete-network-interface --region "$REGION" --network-interface-id "$x" || true
  done

  for x in $(aws ec2 describe-security-groups --region "$REGION" --filters "Name=vpc-id,Values=$VPC_ID" \
    --query "SecurityGroups[?starts_with(GroupName, 'k8s-') || starts_with(GroupName, 'GuardDutyManagedSecurityGroup')].GroupId" \
    --output text 2>/dev/null || true); do
    aws ec2 delete-security-group --region "$REGION" --group-id "$x" || true
  done
}

# EBS volumes made by the CSI driver carry the stack tags (extraVolumeTags). If the cluster could not delete
# them (e.g. nodes were scaled to 0), delete the detached ones.
sweep_volumes() {
  local v
  for v in $(aws ec2 describe-volumes --region "$REGION" \
    --filters "Name=tag:Project,Values=breakwater" "Name=tag:Cluster,Values=$CLUSTER" "Name=status,Values=available" \
    --query 'Volumes[].VolumeId' --output text 2>/dev/null || true); do
    log "deleting detached EBS volume $v"
    aws ec2 delete-volume --region "$REGION" --volume-id "$v" || warn "could not delete volume $v"
  done
}

# ------------------------------------------------------------------------------------------------
# 1. In-cluster cleanup
# ------------------------------------------------------------------------------------------------
k8s_cleanup() {
  local rel name ns kinds i n

  if ! aws eks update-kubeconfig --name "$CLUSTER" --region "$REGION" --alias "$KCTX" >/dev/null 2>&1; then
    warn "could not write a kubeconfig for $CLUSTER; skipping in-cluster cleanup"
    return 0
  fi
  if ! kc get namespaces >/dev/null 2>&1; then
    warn "the Kubernetes API of $CLUSTER is not reachable from here (credentials or endpoint access list); skipping in-cluster cleanup"
    return 0
  fi

  log "deleting Chaos Mesh experiments and Argo workflows (finalizers would block their namespaces)"
  kinds="$(kc api-resources --api-group=chaos-mesh.org --verbs=delete -o name 2>/dev/null | paste -sd, - || true)"
  if [ -n "$kinds" ]; then
    kc delete "$kinds" --all --all-namespaces --wait=false --ignore-not-found --timeout=60s || true
  fi
  kinds="$(kc api-resources --api-group=argoproj.io --verbs=delete -o name 2>/dev/null |
    grep -E '^(workflows|cronworkflows)\.' | paste -sd, - || true)"
  if [ -n "$kinds" ]; then
    kc delete "$kinds" --all --all-namespaces --wait=false --ignore-not-found --timeout=60s || true
  fi

  # Reverse install order, so the ScaledObject goes before KEDA and CRs before their operators.
  for rel in breakwater:breakwater argo-workflows:argo otel-collector:observability jaeger:observability \
    chaos-mesh:chaos-mesh keda:keda kube-prometheus-stack:monitoring; do
    name="${rel%%:*}"
    ns="${rel##*:}"
    if hc status "$name" --namespace "$ns" >/dev/null 2>&1; then
      log "helm uninstall $name ($ns)"
      hc uninstall "$name" --namespace "$ns" --wait --timeout 10m || warn "helm uninstall $name failed; continuing"
    fi
  done
  # Anything else Helm still tracks (releases someone added by hand).
  hc list --all-namespaces 2>/dev/null | awk 'NR > 1 {print $1, $2}' | while read -r name ns; do
    if [ -n "$name" ]; then
      log "helm uninstall $name ($ns)"
      hc uninstall "$name" --namespace "$ns" --wait --timeout 10m || warn "helm uninstall $name failed; continuing"
    fi
  done || true

  log "deleting LoadBalancer services and Ingresses"
  kc get services --all-namespaces \
    -o jsonpath='{range .items[?(@.spec.type=="LoadBalancer")]}{.metadata.namespace}{" "}{.metadata.name}{"\n"}{end}' 2>/dev/null |
    while read -r ns name; do
      if [ -n "$name" ]; then
        kc -n "$ns" delete service "$name" --wait=false --ignore-not-found || true
      fi
    done || true
  kc delete ingress --all --all-namespaces --wait=false --ignore-not-found >/dev/null 2>&1 || true

  log "deleting namespaces (and with them PVCs, which deletes the EBS volumes)"
  kc delete namespace breakwater argo monitoring observability keda chaos-mesh \
    --ignore-not-found --wait=true --timeout=300s || warn "some namespaces are still terminating"
  kc delete pvc --all --all-namespaces --ignore-not-found --wait=true --timeout=120s >/dev/null 2>&1 || true

  i=0
  while :; do
    n="$(kc get pv --no-headers 2>/dev/null | wc -l | tr -d ' ')"
    if [ "$n" = "0" ]; then break; fi
    i=$((i + 1))
    if [ "$i" -ge 36 ]; then
      warn "$n PersistentVolume(s) still exist after 3 minutes; leftover detached EBS volumes are swept after the destroy"
      break
    fi
    sleep 5
  done
}

# ------------------------------------------------------------------------------------------------
# 4. Verification
# ------------------------------------------------------------------------------------------------
# A resource the tagging API still lists but that is already terminated / deleted in its own service.
is_stale_arn() {
  local arn="$1" r st
  r="$(printf '%s' "$arn" | cut -d: -f4)"
  case "$arn" in
    arn:*:ec2:*:*:instance/*)
      st="$(aws ec2 describe-instances --region "$r" --instance-ids "${arn##*/}" \
        --query 'Reservations[0].Instances[0].State.Name' --output text 2>/dev/null || echo terminated)"
      [ "$st" = "terminated" ] || [ "$st" = "None" ]
      ;;
    arn:*:ec2:*:*:natgateway/*)
      st="$(aws ec2 describe-nat-gateways --region "$r" --nat-gateway-ids "${arn##*/}" \
        --query 'NatGateways[0].State' --output text 2>/dev/null || echo deleted)"
      [ "$st" = "deleted" ]
      ;;
    *) return 1 ;;
  esac
}

# Prints the ARNs still tagged for this stack. Returns 2 when the tagging API cannot be queried.
remaining_arns() {
  local regions="$REGION" r out arn all=""
  # IAM and other global resources are reported by us-east-1 only.
  if [ "$REGION" != "us-east-1" ]; then regions="$regions us-east-1"; fi
  for r in $regions; do
    out="$(aws resourcegroupstaggingapi get-resources --region "$r" \
      --tag-filters "Key=Project,Values=breakwater" "Key=Cluster,Values=$CLUSTER" \
      --query 'ResourceTagMappingList[].ResourceARN' --output text 2>&1)" || { printf '%s\n' "$out" >&2; return 2; }
    all="$all $out"
    out="$(aws resourcegroupstaggingapi get-resources --region "$r" \
      --tag-filters "Key=kubernetes.io/cluster/$CLUSTER" \
      --query 'ResourceTagMappingList[].ResourceARN' --output text 2>&1)" || { printf '%s\n' "$out" >&2; return 2; }
    all="$all $out"
  done
  for arn in $(printf '%s\n' $all | sort -u); do
    if [ "$arn" = "None" ]; then continue; fi
    if ! is_stale_arn "$arn"; then printf '%s\n' "$arn"; fi
  done
}

verify_clean() {
  local i=0 left rc
  log "verifying that nothing tagged Project=breakwater / Cluster=$CLUSTER remains (the tagging API lags by a few minutes)"
  while :; do
    rc=0
    left="$(remaining_arns)" || rc=$?
    if [ "$rc" = "2" ]; then
      warn "could not query the Resource Groups Tagging API (needs tag:GetResources); verify manually in the console"
      return 1
    fi
    if [ -z "$left" ]; then
      log "nothing tagged for this stack remains"
      return 0
    fi
    i=$((i + 1))
    if [ "$i" -ge 12 ]; then break; fi
    sleep 30
  done
  warn "these tagged resources still exist (or the tagging index has not caught up yet):"
  printf '  %s\n' $left >&2
  warn "re-run scripts/aws/down.sh --yes in a few minutes; if they persist, delete them by hand (they keep billing)"
  return 1
}

# ------------------------------------------------------------------------------------------------
# main
# ------------------------------------------------------------------------------------------------
require_cmds aws terraform kubectl helm
resolve_region
resolve_name
resolve_identity
tf_init

# The state knows which cluster and region this checkout deployed; prefer it over the environment.
if tf_has_state; then
  STATE_REGION="$(tf_out region || true)"
  STATE_CLUSTER="$(tf_out cluster_name || true)"
  if [ -n "$STATE_REGION" ] && [ "$STATE_REGION" != "$REGION" ]; then
    warn "Terraform state says region $STATE_REGION (not $REGION); using $STATE_REGION"
    REGION="$STATE_REGION"
    export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" TF_VAR_region="$REGION"
  fi
  if [ -n "$STATE_CLUSTER" ]; then
    CLUSTER="$STATE_CLUSTER"
    KCTX="${CLUSTER}-aws"
  fi
fi

confirm_target "DESTROY Breakwater on AWS" "  Deletes       : the EKS cluster, RDS database (no final snapshot unless db_skip_final_snapshot=false), S3 buckets
                  (all objects and versions unless force_destroy_buckets=false), ECR images, IAM roles and the VPC"

find_vpc

if [ "$SKIP_K8S" = "1" ]; then
  log "--skip-k8s: skipping in-cluster cleanup"
elif cluster_exists; then
  k8s_cleanup
else
  log "EKS cluster $CLUSTER not found in $REGION; skipping in-cluster cleanup"
fi

if [ -n "$VPC_ID" ]; then
  if ! wait_for_lb_enis; then sweep_vpc; fi
fi

if tf_has_state; then
  attempt=1
  while :; do
    log "terraform destroy (attempt $attempt of 3)"
    if tf destroy -auto-approve -input=false -var "region=$REGION"; then break; fi
    if [ "$attempt" -ge 3 ]; then
      die "terraform destroy failed 3 times. Read the error above; re-running this script is safe."
    fi
    warn "terraform destroy failed; sweeping leftover network objects and retrying in 30 s"
    sweep_vpc
    attempt=$((attempt + 1))
    sleep 30
  done
else
  log "no Terraform state: nothing to destroy"
fi

sweep_volumes
verify_clean
