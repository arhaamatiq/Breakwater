# Breakwater scaling benchmark `scale-aws-io-20261104T123041`

Generated 2026-11-04T12:40:23.861+00:00. Fixed CPU workload: {"kind": "io", "wait_ms": 2000, "trials_per_worker": 15, "min_trials": 30}.

## Environment

|  | value |
|---|---|
| cluster type | eks |
| kube context | breakwater-aws |
| nodes (total / workers) | 6 / 6 |
| instance type(s) | {"c7g.xlarge": 6} |
| worker count (ready) | 20 |
| worker image | ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/breakwater:5bd249d5e3f4-dirty-baeb5ccc |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:60856/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 25) |

## Points

| nodes | workers | trials | steady trials/s | efficiency | count/window | window s | results in window | engaged | overall trials/s | e2e p50 | e2e p99 | queue p50 | queue p99 | exec p50 | exec p99 | ledger |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| - | 1 | 30 | 0.431 | 1.000 | 0.443 | 65.405 | 29 | 1/1 | 0.428 | 37.014 | 70.004 | 34.688 | 67.700 | 2.196 | 2.199 | ok |
| - | 2 | 30 | 0.860 | 0.999 | 0.879 | 30.723 | 27 | 2/2 | 0.847 | 19.262 | 35.655 | 16.937 | 33.343 | 2.198 | 2.204 | ok |
| - | 4 | 60 | 1.724 | 1.001 | 1.799 | 30.573 | 55 | 4/4 | 1.693 | 19.137 | 35.530 | 16.821 | 33.209 | 2.197 | 2.202 | ok |
| - | 8 | 120 | 3.433 | 0.996 | 3.515 | 30.728 | 108 | 8/8 | 3.366 | 19.259 | 35.887 | 16.929 | 33.570 | 2.198 | 2.203 | ok |
| - | 16 | 240 | 6.861 | 0.996 | 7.039 | 30.828 | 217 | 16/16 | 6.700 | 19.449 | 35.880 | 17.124 | 33.538 | 2.197 | 2.201 | ok |
| - | 32 | 480 | 13.729 | 0.996 | 14.200 | 30.845 | 438 | 32/32 | 13.371 | 19.450 | 36.043 | 17.133 | 33.698 | 2.198 | 2.223 | ok |
| - | 48 | 720 | 20.461 | 0.990 | 21.014 | 30.979 | 651 | 48/48 | 19.962 | 19.626 | 36.132 | 17.287 | 33.806 | 2.204 | 2.269 | ok |
| - | 64 | 960 | 27.164 | 0.986 | 27.739 | 31.184 | 865 | 64/64 | 26.475 | 19.691 | 36.403 | 17.334 | 34.072 | 2.207 | 2.366 | ok |

## Definitions

Steady-state window: from the instant every pinned worker has made its first claim, plus a warm-up of one median claim-to-result time, to the last first-claim of any trial (the queue ran dry and drain began). Steady throughput = the sum over workers of (results - 1) / (last - first result time) inside the window (completion-to-completion rate, independent of where the window edges fall); count/window = results in window / window length, a cross-check with up to +-1 completion per worker of edge quantization. Scaling efficiency E(N) = T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result per trial, safety invariants hold.
