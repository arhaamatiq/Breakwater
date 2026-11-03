# Kubernetes runs

Everything here ran on **kind on one laptop**: 1 control-plane + 3 worker
nodes as containers in an 8-CPU / 8 GB Docker VM. These numbers show that the
mechanisms work. They are not the multi-machine AWS numbers, which still need
an EKS run (`scripts/aws/up.sh`, then the AWS commands in
[docs/failure-testing.md](../../docs/failure-testing.md)).

Failure settings for every run: lease 6 s, heartbeat 2 s, reaper interval 1 s.

## Failure campaign — `campaign-kind-20261103T031514-5dc0/`

3,600 mixed trials, 12 workers pinned across 3 worker nodes, 9 injected faults
(3 pod kills, 2 worker stalls, 2 node losses, 1 Postgres restart, 1 network
partition between workers and Postgres).

| | result |
|---|---|
| results / trials | 3,600 / 3,600 |
| lost · duplicate result rows · invariant violations | 0 · 0 · 0 |
| re-executions · duplicate executions suppressed by the ledger | 27 · 4 |
| throughput, faults included | 11.31 trials/s |

Recovery = next claim of an interrupted trial − fault injection time, both on Postgres's clock:

| fault | interrupted trials | p50 | p95 | p99 | max |
|---|---:|---:|---:|---:|---:|
| worker and node faults | 13 | 1.82 s | 7.59 s | 7.60 s | 7.60 s |
| · pod kill | 3 | 1.54 s | 1.79 s | 1.81 s | 1.82 s |
| · worker stall | 2 | 6.99 s | 7.07 s | 7.08 s | 7.08 s |
| · node loss | 8 | 4.10 s | 7.59 s | 7.60 s | 7.60 s |
| Postgres restart | 8 | 8.09 s | 8.29 s | 8.31 s | 8.31 s |
| network partition | 6 | 9.97 s | 10.73 s | 10.92 s | 10.97 s |
| all faults | 27 | 7.57 s | 10.01 s | 10.72 s | 10.97 s |

The p99 is under 10 s for worker and node faults, but not for all faults:
the network partition's p99 was 10.92 s.

Pod kills recover in under 2 s because a worker releases its trials on SIGTERM.
Stalls and abrupt node kills wait out the 6 s lease.

## Scaling sweep — `scale-kind-20261103T030100-5680/`

CPU-bound workload, workers pinned, 0 lost and 0 duplicates at every point.

| workers | 1 | 2 | 4 | 8 | 12 |
|---|---:|---:|---:|---:|---:|
| steady trials/s | 1.93 | 3.71 | 6.84 | 9.98 | 9.64 |
| scaling efficiency | 1.00 | 0.96 | 0.88 | 0.65 | 0.42 |

Efficiency falls past 4 workers because every node shares the same 8 host CPUs.
The sweep shows the host's limit, not the queue's.

## Autoscaling check (docs/kubernetes.md)

On a 136-trial experiment, KEDA scaled workers from 1 to 12, spread 4/4/4
across the nodes, and back to 1 after the queue drained. All 136 results were
recorded, with invariants ok.

Earlier `campaign-local-*` / `scale-local-*` runs are process-level smoke tests without Kubernetes.
