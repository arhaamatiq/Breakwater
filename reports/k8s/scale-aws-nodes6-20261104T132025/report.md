# Breakwater scaling benchmark `scale-aws-nodes6-20261104T132025`

Generated 2026-11-04T13:30:01.383+00:00. Fixed CPU workload: {"kind": "cpu", "units": 16, "rounds_per_unit": 250000, "trials_per_worker": 12, "min_trials": 24}.

## Environment

|  | value |
|---|---|
| cluster type | eks |
| kube context | breakwater-aws |
| nodes (total / workers) | 4 / 4 |
| instance type(s) | {"c7g.xlarge": 4} |
| worker count (ready) | 12 |
| worker image | ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/breakwater:5bd249d5e3f4-dirty-baeb5ccc |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:61711/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 33) |

## Points

| nodes | workers | trials | steady trials/s | efficiency | count/window | window s | results in window | engaged | overall trials/s | e2e p50 | e2e p99 | queue p50 | queue p99 | exec p50 | exec p99 | ledger |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 6 | 18 | 216 | 7.097 | 1.000 | 7.261 | 26.578 | 193 | 18/18 | 6.742 | 17.301 | 31.911 | 14.762 | 29.294 | 2.390 | 2.574 | ok |

## Definitions

Steady-state window: from the instant every pinned worker has made its first claim, plus a warm-up of one median claim-to-result time, to the last first-claim of any trial (the queue ran dry and drain began). Steady throughput = the sum over workers of (results - 1) / (last - first result time) inside the window (completion-to-completion rate, independent of where the window edges fall); count/window = results in window / window length, a cross-check with up to +-1 completion per worker of edge quantization. Scaling efficiency E(N) = T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result per trial, safety invariants hold.
