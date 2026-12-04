# Breakwater scaling benchmark `scale-aws-io-hi-20261104T124102`

Generated 2026-11-04T12:45:52.955+00:00. Fixed CPU workload: {"kind": "io", "wait_ms": 2000, "trials_per_worker": 15, "min_trials": 30}.

## Environment

|  | value |
|---|---|
| cluster type | eks |
| kube context | breakwater-aws |
| nodes (total / workers) | 6 / 6 |
| instance type(s) | {"c7g.xlarge": 6} |
| worker count (ready) | 64 |
| worker image | ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/breakwater:5bd249d5e3f4-dirty-baeb5ccc |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:62842/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 26) |

## Points

| nodes | workers | trials | steady trials/s | efficiency | count/window | window s | results in window | engaged | overall trials/s | e2e p50 | e2e p99 | queue p50 | queue p99 | exec p50 | exec p99 | ledger |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| - | 1 | 30 | 0.429 | 1.000 | 0.445 | 65.245 | 29 | 1/1 | 0.429 | 36.530 | 69.655 | 34.194 | 67.319 | 2.196 | 2.199 | ok |
| - | 96 | 1440 | 40.387 | 0.980 | 40.985 | 32.793 | 1344 | 96/96 | 38.005 | 21.100 | 37.848 | 18.757 | 35.511 | 2.212 | 2.594 | ok |
| - | 128 | 1920 | 53.474 | 0.973 | 53.643 | 32.772 | 1758 | 128/128 | 50.719 | 21.220 | 37.849 | 18.846 | 35.526 | 2.217 | 2.699 | ok |

## Definitions

Steady-state window: from the instant every pinned worker has made its first claim, plus a warm-up of one median claim-to-result time, to the last first-claim of any trial (the queue ran dry and drain began). Steady throughput = the sum over workers of (results - 1) / (last - first result time) inside the window (completion-to-completion rate, independent of where the window edges fall); count/window = results in window / window length, a cross-check with up to +-1 completion per worker of edge quantization. Scaling efficiency E(N) = T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result per trial, safety invariants hold.
