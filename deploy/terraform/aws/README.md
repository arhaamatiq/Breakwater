# Breakwater on AWS (EKS + RDS + S3)

Terraform for the infrastructure, `scripts/aws/up.sh` for everything else (image, Helm releases).

```bash
scripts/aws/up.sh            # shows the AWS account + region it would use, then stops
scripts/aws/up.sh --yes      # deploys (~35-45 min from nothing)
scripts/aws/down.sh --yes    # destroys everything and verifies nothing tagged remains
scripts/aws/scale.sh zero --yes   # cost control: nodes to 0 without a terraform apply
```

Prerequisites on your machine: `aws` (v2, credentials configured), `terraform` >= 1.9, `helm` 3/4, `kubectl`,
`docker` (the image is built locally and pushed to ECR), `git`. On Apple Silicon the image is cross-built for
`linux/amd64` (the c6i nodes are x86), so the first build is slow.

`up.sh` uses a throw-away `DOCKER_CONFIG` (plus `cliPluginsExtraDirs` so `docker buildx` still works) and logs in to
ECR with `aws ecr get-login-password | docker login --password-stdin`. Your `~/.docker/config.json` and its
credential helper are never touched.

## What gets created

| Piece | Details |
|---|---|
| VPC | 2-3 AZs (those that offer the node type), /20 private subnets for nodes + pods, /24 public subnets, **one** NAT gateway (`single_nat_gateway`), free S3 gateway endpoint so artifact and ECR-layer traffic skips the NAT |
| EKS | `kubernetes_version` 1.33, public+private endpoint, access entries, EKS Pod Identity. Add-ons: `vpc-cni` (network policy enforcement on), `kube-proxy`, `eks-pod-identity-agent`, `coredns`, `aws-ebs-csi-driver`. No IRSA: **Pod Identity is the one identity mechanism** (EBS CSI, Breakwater, Argo), so no IAM OIDC provider is needed (some organization policies deny creating one) |
| Nodes | One managed node group, exactly `node_count` = 6 x `c6i.2xlarge` (8 vCPU / 16 GiB), 100 GiB gp3 encrypted root, AL2023, IMDSv2, SSM access. `ON_DEMAND` or `SPOT` (then `spot_additional_instance_types` adds 4 pools of the same size) |
| RDS | PostgreSQL 16, `db.t4g.medium`, single-AZ (`db_multi_az`), gp3 50 GiB (autoscaling to 200), encrypted, private subnets, security group open to the **node security group only**, `rds.force_ssl=1`, `max_connections=600`, idle-in-transaction timeout, TCP keepalives. Master password from `random_password`, stored with the DSN in Secrets Manager (`<name>/rds/master`) |
| S3 | `<name>-<account>-<region>-artifacts` (lifecycle expiry after 30 days) and `...-reports` (versioned, noncurrent versions expire after 90 days). Both: block public access, SSE-S3, TLS-only bucket policy, `force_destroy` so `down.sh` can finish |
| ECR | `breakwater` repository, scan on push, keep newest 30 images, `force_delete` |
| IAM | Pod Identity roles `<name>-workload` (SA `breakwater/breakwater`: read/write both buckets, nothing else), `<name>-argo` (Argo workflow + server SAs: read artifacts, read/write reports), `<name>-ebs-csi` |
| FIS | Role + two experiment templates (below) |
| Tags | `Project=breakwater`, `Cluster=<name>`, `Environment`, `ManagedBy=terraform` (+ `extra_tags`) on everything, including EC2 instances, EBS volumes created by the CSI driver, and the EKS log group |

Helm releases (installed by `up.sh` with the helm CLI, values in `helm/`):

| Release | Chart (pinned) | Namespace | Reach it |
|---|---|---|---|
| kube-prometheus-stack | 92.11.0 | `monitoring` | `svc/kube-prometheus-stack-grafana:80`, `svc/kube-prometheus-stack-prometheus:9090` |
| keda | 2.21.0 | `keda` | |
| chaos-mesh | 2.8.5 | `chaos-mesh` | `svc/chaos-dashboard:2333` |
| jaeger (v2, all-in-one, in-memory) | 4.16.1 | `observability` | `svc/jaeger:16686` (UI), `:4317` (OTLP) |
| otel-collector | 0.176.0 | `observability` | `otel-collector.observability:4317` -> Jaeger |
| argo-workflows | 2.0.13 | `argo` | `svc/argo-workflows-server:2746` |
| breakwater | `deploy/helm/breakwater` | `breakwater` | `svc/breakwater-api:8400` |

Nothing is exposed publicly; everything is a `kubectl port-forward` (commands are printed at the end of `up.sh`).
Grafana's admin password is generated once into Secret `grafana-admin`. Argo runs with `authModes: [server]`, so
the port-forward is the access control.

## Capacity

6 x c6i.2xlarge = 48 vCPU / 96 GiB (about 44 vCPU / 88 GiB allocatable). The default 64 workers request 500m / 512 MiB
each (32 vCPU / 32 GiB), leaving ~10 vCPU for Prometheus, KEDA, Argo, Chaos Mesh, Jaeger, OTel and system pods. Pod
density is 58 per c6i.2xlarge (VPC CNI without prefix delegation), 348 for the group. For more than 64 workers raise
`node_count` (and `keda.maxReplicas`), do not just raise `keda.maxReplicas`.

## Cost (us-east-1, on-demand list prices, approximate)

Prices change and exclude data transfer, NAT per-GB charges (0.045 $/GB), CloudWatch, KMS; treat as a ballpark and
check the AWS Pricing Calculator before leaving it running. Spot prices fluctuate (c6i.2xlarge is typically
60-65 % below on-demand).

| Item | Unit price | ON_DEMAND $/h | SPOT $/h |
|---|---|---|---|
| EKS control plane | 0.10 $/h | 0.100 | 0.100 |
| 6 x c6i.2xlarge | 0.34 $/h on-demand; ~0.14 $/h spot | 2.040 | 0.840 |
| 6 x 100 GiB gp3 root volumes | 0.08 $/GiB-month | 0.066 | 0.066 |
| NAT gateway (1) + its public IPv4 | 0.045 + 0.005 $/h | 0.050 | 0.050 |
| RDS db.t4g.medium PostgreSQL, single-AZ | 0.065 $/h | 0.065 | 0.065 |
| RDS 50 GiB gp3 | 0.115 $/GiB-month | 0.008 | 0.008 |
| Prometheus 50 GiB gp3 PVC | 0.08 $/GiB-month | 0.006 | 0.006 |
| S3, ECR, Secrets Manager, FIS (idle) | negligible | ~0.001 | ~0.001 |
| **Total** | | **~2.34 $/h (56 $/day)** | **~1.14 $/h (27 $/day)** |

Variations: Multi-AZ RDS +0.073 $/h; one NAT gateway per AZ +0.10 $/h; nodes scaled to zero ~0.23 $/h (control plane,
NAT, RDS, volumes); RDS stopped as well ~0.16 $/h (storage + control plane + NAT).

Cost controls: tags everywhere (`Project`, `Cluster`); `scale_node_group_to_zero = true` (Terraform) or
`scripts/aws/scale.sh zero --yes` (immediate, also `--db stop`); `down.sh` when finished. Terraform owns
`desired_size`, so the next `terraform apply`/`up.sh` restores `node_count` unless the variables match.
`scale_node_group_to_zero` is for an existing cluster, not for the first apply (CoreDNS and the EBS CSI driver need nodes
to become healthy).

## Failure injection (AWS FIS)

`terraform output` / the end of `up.sh` print the template ids:

```bash
aws fis start-experiment --experiment-template-id "$(terraform -chdir=deploy/terraform/aws output -raw fis_terminate_node_template_id)"      # kill one random worker node
aws fis start-experiment --experiment-template-id "$(terraform -chdir=deploy/terraform/aws output -raw fis_spot_interruption_template_id)"  # spot notice to one node
```

* `terminate-one-node`: `aws:ec2:terminate-instances`, `COUNT(1)` running instance tagged `Cluster=<name>`. The node group
  replaces the node.
* `spot-interruption`: `aws:ec2:send-spot-instance-interruptions` (lead time `fis_spot_interruption_lead_time`, default
  `PT2M`) to one running spot instance of the cluster. It only finds a target with `node_capacity_type = "SPOT"`; on
  on-demand nodes the experiment ends with "no targets".
* The FIS role can only terminate/interrupt instances carrying the stack's `Cluster` tag.

## Assumptions about the Breakwater Helm chart (`deploy/helm/breakwater`)

`values-aws.yaml` is static; `up.sh` adds a generated second values file. They use these value names of the chart's
`values.yaml` (checked by rendering the chart with them):

* `image.repository|tag|id|pullPolicy` (generated: ECR URL, git SHA tag, image digest)
* `serviceAccount.name` = `breakwater` (generated; its IAM role comes from an EKS Pod Identity association, no annotation). The chart has **one**
  ServiceAccount for API, workers and the schema job, so they share the `<name>-workload` role (read/write on both buckets). Splitting
  worker and API permissions needs per-component service accounts in the chart.
* `db.secret.create=false`: `up.sh` creates Secret `breakwater-db` (key `dsn`) from the sensitive `db_dsn` output in `breakwater` and `argo`,
  so the RDS password never enters Helm values or the Helm release Secret. DSN uses `?sslmode=require`.
* `artifacts.url=s3://<bucket>` (generated), `artifacts.s3.endpoint|accessKey|secretKey=""` (the app must then use the default AWS credential
  chain; see "Known gaps").
* `postgres.enabled=false`, `minio.enabled=false`.
* `config.*` (executor `subprocess`, concurrency 1, lease 6 / heartbeat 2 / reaper 1, tracing on, OTLP `http://otel-collector.observability:4317`),
  `config.extraEnv` gets `AWS_REGION`, `AWS_DEFAULT_REGION`, `BW_REPORTS=s3://<reports bucket>` (informational).
* `api.replicas=3`, `worker.resources`, `worker.nodeFailureTolerationSeconds=10` (the chart renders the `unreachable` / `not-ready`
  tolerations), `keda.{minReplicas 1, maxReplicas 64, pollingInterval 5, cooldownPeriod 60}`, `monitoring.*` on.
* The schema Job keeps the chart default (`post-install,pre-upgrade` hook), so the release is installed **without** `--wait`
  and `up.sh` waits with `kubectl rollout status` afterwards.
* Dashboards live in the `breakwater` namespace; Grafana's sidecar searches `ALL` namespaces and Prometheus selects all
  ServiceMonitors / PodMonitors / PrometheusRules regardless of labels.

Argo: `controller.workflowNamespaces` = `argo_workflow_namespaces` (default `argo`, `breakwater`); a ServiceAccount `argo-workflow` is created
in each, annotated with the `<name>-argo` role; artifacts (and logs) go to the reports bucket through the SDK credential chain.

## Known gaps

* Never planned or applied against a real account (no credentials where this was written): `terraform validate`, chart renders
  and stubbed script runs only. Expect to fix small provider/API details on the first real `up.sh --yes`.
* `src/breakwater/storage.py` `s3_client()` currently passes `BW_S3_ENDPOINT`/`BW_S3_KEY`/`BW_S3_SECRET` straight to boto3. The contract
  says empty means "default credential chain (EKS Pod Identity)"; the runtime must map empty strings to `None`, or S3 access fails on AWS.
* API, workers and the schema job share one Pod Identity role (single chart ServiceAccount).
* Jaeger stores traces in memory (lost on restart); Prometheus is a single replica on an EBS volume in one AZ.
* No ingress / load balancer / TLS: access is `kubectl port-forward` only.
* VPC CNI prefix delegation is off (58 pods per node).

## Remote state

State is local (`terraform.tfstate` here, git-ignored). To use S3, create a bucket and lock table yourself, uncomment the
`backend "s3"` block in `versions.tf`, and run `terraform init -migrate-state`. `down.sh` reads the cluster name and
region from the state, so keep the state around until it has run.

## Layout

```
versions.tf   providers + commented S3 backend      nodes.tf    node group, launch template, CoreDNS/EBS CSI add-ons
variables.tf  all inputs                            rds.tf      Postgres, parameter group, Secrets Manager
locals.tf     AZ selection, architecture, sizing    s3.tf ecr.tf buckets, repository
vpc.tf eks.tf network, control plane + early add-ons iam.tf     Pod Identity roles
fis.tf        fault injection                       outputs.tf  consumed by scripts/aws/*.sh
helm/         values for the upstream charts        values-aws.yaml  Breakwater chart values
```

## Teardown details

`down.sh` order: delete Chaos Mesh/Argo custom resources (finalizers) -> `helm uninstall` (reverse order) -> delete
`LoadBalancer` services and Ingresses -> delete namespaces (PVCs, so EBS volumes) -> wait for `ELB ` ENIs to leave the VPC
(otherwise delete the load balancers, target groups, `k8s-*` security groups found in that VPC) -> `terraform destroy`
(up to 3 attempts, sweeping detached ENIs between them) -> delete leftover detached EBS volumes -> check the Resource
Groups Tagging API for `Project=breakwater,Cluster=<name>` and `kubernetes.io/cluster/<name>` (also in us-east-1 for global
IAM resources). The EKS module's KMS key is disabled on purpose: a KMS key can only be scheduled for deletion (7+ days) and
would show up as a leftover.
