# Breakwater scaling benchmark `scale-kind-20261103T030100-5680`

Generated 2026-11-03T11:03:05.727+00:00. Fixed CPU workload: {"kind": "cpu", "units": 4, "rounds_per_unit": 250000, "trials_per_worker": 16, "min_trials": 16}.

## Environment

|  | value |
|---|---|
| cluster type | kind |
| kube context | kind-breakwater |
| nodes (total / workers) | 4 / 3 |
| instance type(s) | {"unknown": 3} |
| worker count (ready) | 1 |
| worker image | breakwater:dev |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.15 (postgresql://breakwater:***@127.0.0.1:49591/breakwater?sslmode=disable) |
| harness git sha | 9eccd103260c64ae9694ee495742ddf936c19e84 (dirty files: 6) |

## Points

| nodes | workers | trials | steady trials/s | efficiency | count/window | window s | results in window | engaged | overall trials/s | e2e p50 | e2e p99 | queue p50 | queue p99 | exec p50 | exec p99 | ledger |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| - | 1 | 16 | 1.933 | 1.000 | 2.059 | 7.286 | 15 | 1/1 | 1.926 | 4.755 | 8.536 | 4.222 | 8.029 | 0.497 | 0.517 | ok |
| - | 2 | 32 | 3.705 | 0.958 | 3.852 | 7.789 | 30 | 2/2 | 3.572 | 5.041 | 9.029 | 4.496 | 8.506 | 0.512 | 0.582 | ok |
| - | 4 | 64 | 6.839 | 0.884 | 6.739 | 8.606 | 58 | 4/4 | 6.360 | 5.575 | 9.887 | 5.034 | 9.357 | 0.548 | 0.679 | ok |
| - | 8 | 128 | 9.981 | 0.645 | 9.501 | 12.526 | 119 | 8/8 | 8.833 | 8.159 | 14.325 | 7.391 | 13.629 | 0.717 | 1.056 | ok |
| - | 12 | 192 | 9.636 | 0.415 | 9.516 | 18.600 | 177 | 12/12 | 9.297 | 11.527 | 20.683 | 10.357 | 19.865 | 1.070 | 1.780 | ok |

## Definitions

Steady-state window: from the instant every pinned worker has made its first claim, plus a warm-up of one median claim-to-result time, to the last first-claim of any trial (the queue ran dry and drain began). Steady throughput = the sum over workers of (results - 1) / (last - first result time) inside the window (completion-to-completion rate, independent of where the window edges fall); count/window = results in window / window length, a cross-check with up to +-1 completion per worker of edge quantization. Scaling efficiency E(N) = T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result per trial, safety invariants hold.
