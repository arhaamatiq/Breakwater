# Breakwater scaling benchmark `scale-aws-cpu-20261104T122137`

Generated 2026-11-04T12:29:48.151+00:00. Fixed CPU workload: {"kind": "cpu", "units": 16, "rounds_per_unit": 250000, "trials_per_worker": 12, "min_trials": 24}.

## Environment

|  | value |
|---|---|
| cluster type | eks |
| kube context | breakwater-aws |
| nodes (total / workers) | 6 / 6 |
| instance type(s) | {"c7g.xlarge": 6} |
| worker count (ready) | 1 |
| worker image | ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/breakwater:5bd249d5e3f4-dirty-baeb5ccc |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:60212/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 24) |

## Points

| nodes | workers | trials | steady trials/s | efficiency | count/window | window s | results in window | engaged | overall trials/s | e2e p50 | e2e p99 | queue p50 | queue p99 | exec p50 | exec p99 | ledger |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| - | 1 | 24 | 0.393 | 1.000 | 0.411 | 56.020 | 23 | 1/1 | 0.393 | 31.907 | 60.790 | 29.383 | 58.269 | 2.389 | 2.411 | ok |
| - | 2 | 24 | 0.793 | 1.009 | 0.816 | 25.729 | 21 | 2/2 | 0.774 | 16.977 | 31.101 | 14.475 | 28.557 | 2.383 | 2.407 | ok |
| - | 4 | 48 | 1.576 | 1.002 | 1.674 | 25.688 | 43 | 4/4 | 1.550 | 17.055 | 31.215 | 14.485 | 28.681 | 2.388 | 2.413 | ok |
| - | 8 | 96 | 3.169 | 1.007 | 3.258 | 25.785 | 84 | 8/8 | 3.089 | 17.132 | 31.334 | 14.607 | 28.806 | 2.385 | 2.411 | ok |
| - | 12 | 144 | 4.756 | 1.008 | 4.849 | 25.571 | 124 | 12/12 | 4.665 | 17.187 | 31.141 | 14.684 | 28.609 | 2.384 | 2.410 | ok |
| - | 16 | 192 | 6.333 | 1.006 | 6.455 | 25.716 | 166 | 16/16 | 6.158 | 17.100 | 31.264 | 14.594 | 28.726 | 2.389 | 2.420 | ok |
| - | 20 | 240 | 7.843 | 0.997 | 7.806 | 26.132 | 204 | 20/20 | 7.607 | 17.320 | 31.628 | 14.770 | 29.059 | 2.404 | 2.493 | ok |

## Definitions

Steady-state window: from the instant every pinned worker has made its first claim, plus a warm-up of one median claim-to-result time, to the last first-claim of any trial (the queue ran dry and drain began). Steady throughput = the sum over workers of (results - 1) / (last - first result time) inside the window (completion-to-completion rate, independent of where the window edges fall); count/window = results in window / window length, a cross-check with up to +-1 completion per worker of edge quantization. Scaling efficiency E(N) = T(N) / ((N/N0) * T(N0)), N0 = the smallest worker count measured (per node count). Latencies in seconds over all trials of the point. `ledger` = 0 lost, one result per trial, safety invariants hold.
