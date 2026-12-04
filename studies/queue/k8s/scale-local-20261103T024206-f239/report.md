# Breakwater scaling benchmark `scale-local-20261103T024206-f239`

Generated 2026-11-03T10:42:55.445+00:00. Fixed CPU workload: {"kind": "cpu", "units": 4, "rounds_per_unit": 250000, "trials_per_worker": 16, "min_trials": 16}.

## Environment

|  | value |
|---|---|
| cluster type | local-processes |
| kube context | - |
| nodes (total / workers) | 2 / 2 |
| instance type(s) | local (arm64) |
| worker count (ready) | 3 |
| worker image | - |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.15 (postgresql://breakwater:***@127.0.0.1:55432/bw_k8sbench) |
| harness git sha | 58cf8d938747f56c05cdec7a7e3f0b0860fcb751 (dirty files: 10) |

## Points

| nodes | workers | trials | steady trials/s | efficiency | count/window | window s | results in window | engaged | overall trials/s | e2e p50 | e2e p99 | queue p50 | queue p99 | exec p50 | exec p99 | ledger |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| - | 1 | 16 | 2.560 | 1.000 | 2.732 | 5.491 | 15 | 1/1 | 2.558 | 3.637 | 6.484 | 3.247 | 6.103 | 0.379 | 0.399 | ok |
| - | 2 | 32 | 4.975 | 0.972 | 5.280 | 5.682 | 30 | 2/2 | 4.955 | 3.703 | 6.748 | 3.320 | 6.364 | 0.381 | 0.484 | ok |
| - | 4 | 64 | 9.288 | 0.907 | 9.197 | 6.089 | 56 | 4/4 | 8.777 | 3.980 | 7.597 | 3.580 | 6.819 | 0.414 | 0.765 | ok |
| - | 8 | 128 | 10.179 | 0.497 | 10.378 | 10.888 | 113 | 8/8 | 10.478 | 7.436 | 12.540 | 6.776 | 11.896 | 0.635 | 1.532 | ok |

## Definitions

Steady-state window: from the instant every pinned worker has made its first claim, plus a warm-up of one median claim-to-result time, to the last first-claim of any trial (the queue ran dry and drain began). Steady throughput = the sum over workers of (results - 1) / (last - first result time) inside the window (completion-to-completion rate, independent of where the window edges fall); count/window = results in window / window length, a cross-check with up to +-1 completion per worker of edge quantization. Scaling efficiency E(N) = T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result per trial, safety invariants hold.
