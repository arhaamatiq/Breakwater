# Kubernetes runs

Two environments, reported separately:

- **AWS (EKS)**, 2026-11-04: six machines, a managed Postgres, real cloud faults. These are the
  multi-machine numbers.
- **kind on one laptop**, 2026-11-03: four node containers sharing one 8-CPU Docker VM. They show
  the mechanisms work, not how they scale.

Failure settings for every run: lease 6 s, heartbeat 2 s, reaper interval 1 s.

## AWS (EKS)

| | |
|---|---|
| cluster | EKS 1.33, us-east-2, deployed by `scripts/aws/up.sh` (Terraform + Helm) |
| nodes | 6 x `c7g.xlarge` (Graviton3, 4 vCPU, 8 GiB) on-demand across 3 availability zones: 24 vCPU |
| database | RDS PostgreSQL 16.13, `db.m7g.large`, single-AZ |
| artifacts | S3, reached through EKS Pod Identity |
| API / workers | 3 API replicas (one holds the reaper lock), workers 1 trial each, subprocess executor |
| harness | `scripts/aws/bench.sh` on a laptop, reaching RDS through `breakwater-db-proxy` |

The AWS account id in the reports is replaced by `ACCOUNT_ID`, and the RDS host id by `xxxxxxxxxxxx`.

What the account allowed shaped the runs. Its organization policies allow only us-east-2, deny
spot instances and IAM OIDC providers, and its on-demand quota is 32 vCPU. So: on-demand nodes,
EKS Pod Identity instead of IRSA, no spot interruption test, and CPU-bound sweeps stop at 20
workers. Worker counts above that use I/O-bound trials (below).

### Failure campaigns

| run | trials | faults injected | lost | duplicate results | invariant violations |
|---|---:|---|---:|---:|---:|
| `campaign-aws-20261104T125123` | 8,000 | 2 pod kills, 2 worker stalls, 2 FIS node terminations, 1 RDS reboot, 1 network partition (9 workers vs RDS, 20 s) | 0 | 0 | 0 |
| `campaign-aws-nodeloss-20261104T130048` | 5,000 | 3 hard node losses (`ec2 stop-instances --force`) | 0 | 0 | 0 |

18 pinned workers, mixed workload (half built-in suite tasks, half CPU tasks of 2-16 units). The
first campaign ran at 22.6 trials/s with its faults included. It re-executed 34 trials, and the
ledger suppressed 11 duplicate completions. A ninth fault (a third pod kill) was skipped because
the queue had already drained.

Recovery = next claim of an interrupted trial minus the fault's injection time, both on
Postgres's clock. Injection is recorded before the injecting command runs, so these numbers
include the command's own latency (the `command s` column in each report).

| fault | interrupted trials | p50 | p99 | max | how the trials came back |
|---|---:|---:|---:|---:|---|
| pod kill | 2 | 1.50 s | 1.50 s | 1.50 s | worker released them on SIGTERM |
| worker stall (SIGSTOP) | 2 | 7.85 s | 8.00 s | 8.00 s | lease expired |
| **worker faults (pod kill + stall)** | 4 | 4.60 s | 7.99 s | 8.00 s | |
| hard node loss (forced EC2 stop) | 7 | 8.93 s | 10.13 s | 10.13 s | 3 released, 4 lease expired; the stop call took about 3.7 s of that |
| FIS node termination | 0 | - | - | - | EC2 terminate shuts the OS down gracefully; the node's workers finished their trials first |
| RDS reboot | 15 | 11.98 s | 12.81 s | 12.82 s | leases expired while the database was down |
| network partition to RDS | 9 | 11.76 s | 12.60 s | 12.61 s | leases expired; Chaos Mesh took about 5.7 s to apply it |

The p99 is under 10 s for worker faults (8.0 s). It is not under 10 s for hard node loss
(10.1 s, timed from issuing the stop), the RDS reboot (12.8 s) or the partition (12.6 s).
Faults on the database path wait out the 6 s lease on top of the fault's own setup time.

The FIS node terminations interrupted nothing, but the fleet kept moving: the longest gap between
any two claims after one was 4.8 s.

### Scaling

Steady-state throughput with a pinned worker count (KEDA paused). Scaling efficiency is
T(N) / (N x T(1)). There were 0 lost results and every result was correct at every point.

CPU-bound trials, 16 work units each (about 2.5 s on one Graviton3 core), 6 nodes
(`scale-aws-cpu-20261104T122137`):

| workers | 1 | 2 | 4 | 8 | 12 | 16 | 20 |
|---|---:|---:|---:|---:|---:|---:|---:|
| trials/s | 0.393 | 0.794 | 1.576 | 3.169 | 4.756 | 6.333 | 7.843 |
| efficiency | 1.00 | 1.01 | 1.00 | 1.01 | 1.01 | 1.01 | 1.00 |

I/O-bound trials that each wait 2 s, like an eval trial waiting on a model API or a container, 6
nodes, worker requests lowered to 100m CPU / 256 MiB for these runs
(`scale-aws-io-20261104T123041`, `scale-aws-io-hi-20261104T124102`):

| workers | 1 | 2 | 4 | 8 | 16 | 32 | 48 | 64 | 96 | 128 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| trials/s | 0.431 | 0.860 | 1.724 | 3.433 | 6.861 | 13.730 | 20.461 | 27.164 | 40.387 | 53.474 |
| efficiency | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 0.99 | 0.99 | 0.98 | 0.97 |

The 96 and 128 points come from a second run with its own 1-worker baseline (0.430 trials/s).

Machine count: the node group resized to 2, 4 and 6 nodes, 3 CPU-bound workers per node
(`scale-aws-nodes{2,4,6}-20261104T132025`):

| nodes (workers) | 2 (6) | 4 (12) | 6 (18) |
|---|---:|---:|---:|
| trials/s | 2.341 | 4.688 | 7.097 |
| efficiency vs 2 nodes | 1.00 | 1.00 | 1.01 |

### Autoscaling, tracing and metrics

- KEDA (`keda-aws-20261104T121503`): on a 600-trial queue it scaled workers from 1 to 36, six on
  each of the 6 nodes, and every trial got exactly one result. KEDA asked for the maximum of 64
  (one worker per queued or running trial). 36 were running when the queue drained 73 s in: at
  500m CPU each, plus the platform's requests, that is about all the CPU the nodes can schedule.
  The run does not separate that from the autoscaler's scale-up rate.
- OpenTelemetry (`trace-aws-20261104T121955`): all 34 trials submitted through the API have the
  full five-span trace in Jaeger, from `trial.enqueue` (breakwater-api) through `trial.claim`,
  `trial.execute`, `artifacts.store` and `ledger.submit` (breakwater-worker). Trials the harness
  writes straight to Postgres have the four worker spans only.
- Prometheus scraped every target: the 3 API replicas, workers, KEDA, Argo, the OTel collector
  and the node exporters. All 8 Breakwater alert rules were loaded, and `bw_reaper_active` was 1
  on exactly one API replica.
- Nightly audit (`nightly-aws-20261104/`): Argo ran the detect → audit → report pipeline against
  Terminal-Bench `main` and wrote its reports and state to S3, but no verifier verdict came out.
  The cluster's workers stole the audit's container trials, then the failure stayed cached, and
  finally the task asked for more CPUs than a 4-vCPU node has. Worker pools fix the first cause,
  and the report no longer says "Clean" when nothing was compared. Neither fix has run on AWS. The
  cached failure and the node size are still open. Details in its README.

## kind (one laptop)

These ran on kind on one laptop: 1 control-plane + 3 worker nodes as containers in an 8-CPU / 8 GB
Docker VM.

### Failure campaign: `campaign-kind-20261103T031514-5dc0/`

3,600 mixed trials, 12 workers pinned across 3 worker nodes, 9 injected faults
(3 pod kills, 2 worker stalls, 2 node losses, 1 Postgres restart, 1 network
partition between workers and Postgres).

| | result |
|---|---|
| results / trials | 3,600 / 3,600 |
| lost · duplicate result rows · invariant violations | 0 · 0 · 0 |
| re-executions · duplicate executions suppressed by the ledger | 27 · 4 |
| throughput, faults included | 11.31 trials/s |

| fault | interrupted trials | p50 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|
| worker and node faults | 13 | 1.82 s | 7.59 s | 7.60 s | 7.60 s |
| · pod kill | 3 | 1.54 s | 1.79 s | 1.81 s | 1.82 s |
| · worker stall | 2 | 6.99 s | 7.07 s | 7.08 s | 7.08 s |
| · node loss (`docker kill` of the node) | 8 | 4.10 s | 7.59 s | 7.60 s | 7.60 s |
| Postgres restart | 8 | 8.09 s | 8.29 s | 8.31 s | 8.31 s |
| network partition | 6 | 9.97 s | 10.73 s | 10.92 s | 10.97 s |
| all faults | 27 | 7.57 s | 10.01 s | 10.72 s | 10.97 s |

Pod kills recover in under 2 s because a worker releases its trials on SIGTERM.
Stalls and abrupt node kills wait out the 6 s lease.

### Scaling sweep: `scale-kind-20261103T030100-5680/`

CPU-bound workload, workers pinned, 0 lost and 0 duplicates at every point.

| workers | 1 | 2 | 4 | 8 | 12 |
|---|---:|---:|---:|---:|---:|
| steady trials/s | 1.93 | 3.71 | 6.84 | 9.98 | 9.64 |
| scaling efficiency | 1.00 | 0.96 | 0.88 | 0.65 | 0.42 |

Efficiency falls past 4 workers because every node shares the same 8 host CPUs.
The sweep shows the host's limit, not the queue's.

### Autoscaling check (docs/kubernetes.md)

On a 136-trial experiment, KEDA scaled workers from 1 to 12, spread 4/4/4
across the nodes, and back to 1 after the queue drained. All 136 results were
recorded, with invariants ok.

Earlier `campaign-local-*` / `scale-local-*` runs are process-level smoke tests without Kubernetes.
