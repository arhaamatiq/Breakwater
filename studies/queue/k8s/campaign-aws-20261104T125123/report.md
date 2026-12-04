# Breakwater failure campaign `campaign-aws-20261104T125123`

Generated 2026-11-04T12:59:24.127+00:00. Experiment(s): `k8sb-campaign-aws-20261104T125123`. Every number below is measured from Postgres (trials, results ledger, events) for this run.

## Environment

|  | value |
|---|---|
| cluster type | eks |
| kube context | breakwater-aws |
| nodes (total / workers) | 6 / 6 |
| instance type(s) | {"c7g.xlarge": 6} |
| worker count (ready) | 18 |
| worker image | ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/breakwater:5bd249d5e3f4-dirty-baeb5ccc |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:49763/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 27) |

## Correctness

| check | result |
|---|---|
| zero_lost | yes |
| one_result_per_finished_trial | yes |
| all_trials_finished | yes |
| safety_invariants_hold | yes |

| count | value |
|---|---|
| trials submitted | 8000 |
| results in ledger | 8000 |
| trials with exactly one result | 8000 |
| lost (no result, not failed) | 0 |
| failed (max_attempts exhausted) | 0 |
| unfinished at end | 0 |
| duplicate results recorded | 0 |
| trials with >1 result_accepted event | 0 |
| executions started (claims) | 8034 |
| re-executions (claims beyond the first) | 34 |
| trials executed more than once | 34 |
| duplicate executions completed (ledger suppressed) | 11 |
| stale submissions | 11 |
| stale results accepted (won the race) | 0 |

Executions per trial: `{"1": 7966, "2": 34}`

Safety invariants (`breakwater.core.invariants.verify_invariants`, `k8sb-campaign-aws-20261104T125123`): violations = `{}`, ok = yes

## Faults

Injected: 8 ({"node_loss": 2, "db_restart": 1, "pod_kill": 2, "worker_stall": 2, "network_partition": 1}); failed injections: 0; interrupted trials (re-claimed with a newer epoch): 28.

Skipped: pod_kill at +380.0s (workload already drained)

| fault | type | target | at +s | command s | affected | of which log-only | interrupted | finished by original | requeue causes | recovery p50 s | recovery max s | cleared after s | error |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| node_loss-01 | node_loss | {"kind": "fis", "template_id": "EXTBHvYS62V6B184Q", "nodes": ["ip-10-42-27-153.us-east-2.compute.internal"], "instances": ["i-0db2092c44c1759e4"]} | 25.285 | 17.401 | 81 | 75 | 0 | 81 | {} | - | - | - |  |
| db_restart-02 | db_restart | {"kind": "rds", "name": "breakwater-pg"} | 68.041 | 2.380 | 189 | 159 | 15 | 174 | {"lease_expired": 15} | 11.982 | 12.817 | 13.366 |  |
| pod_kill-03 | pod_kill | {"kind": "pod", "name": "breakwater-worker-54dbf6676f-dbh86"} | 115.478 | 2.319 | 4 | 3 | 1 | 3 | {"released": 1} | 1.496 | 1.496 | - |  |
| worker_stall-04 | worker_stall | {"kind": "pod", "name": "breakwater-worker-54dbf6676f-w24lr"} | 160.522 | 3.048 | 2 | 0 | 1 | 1 | {"lease_expired": 1} | 7.701 | 7.701 | 18.835 |  |
| network_partition-05 | network_partition | {"of": 18, "kind": "workers", "chaos": "bw-part-61104t125123-000338", "count": 9} | 206.008 | 5.680 | 86 | 68 | 9 | 77 | {"lease_expired": 9} | 11.758 | 12.607 | 23.085 |  |
| pod_kill-06 | pod_kill | {"kind": "pod", "name": "breakwater-worker-54dbf6676f-jw82f"} | 251.878 | 2.292 | 4 | 3 | 1 | 3 | {"released": 1} | 1.498 | 1.498 | - |  |
| worker_stall-07 | worker_stall | {"kind": "pod", "name": "breakwater-worker-54dbf6676f-w24lr"} | 295.000 | 2.880 | 5 | 3 | 1 | 4 | {"lease_expired": 1} | 8.002 | 8.002 | 18.772 |  |
| node_loss-08 | node_loss | {"kind": "fis", "template_id": "EXTBHvYS62V6B184Q", "nodes": ["ip-10-42-43-65.us-east-2.compute.internal"], "instances": ["i-03f256814cdce5b51"]} | 339.457 | 5.619 | 32 | 26 | 0 | 32 | {} | - | - | - |  |

`log-only` = affected leases the event-log reconstruction found that the fault's stored snapshot missed (claim committed after it, or claimed while the injecting command was in flight).

### Fleet progress after each fault (all workers, seconds)

Longest stretch with no `claimed` event / no accepted result from the fault until 20 s after it was cleared (or the next fault, if sooner); for comparison, the steady gap between claims is a fraction of a second at this fleet size.

| fault | max claim gap | max result gap | first claim after | cleared after |
|---|---|---|---|---|
| node_loss-01 | 0.322 | 0.325 | 0.029 | - |
| db_restart-02 | 5.225 | 5.550 | 0.039 | 13.366 |
| pod_kill-03 | 0.277 | 0.274 | 0.097 | - |
| worker_stall-04 | 0.283 | 0.277 | 0.009 | 18.835 |
| network_partition-05 | 0.356 | 0.356 | 0.060 | 23.085 |
| pod_kill-06 | 0.230 | 0.231 | 0.054 | - |
| worker_stall-07 | 0.268 | 0.265 | 0.002 | 18.772 |
| node_loss-08 | 4.791 | 5.315 | 0.007 | - |

### Recovery time (next `claimed` - `fault_injected`, seconds)

Worker/node faults stop individual workers; `db_restart` and `network_partition` cut the database path for many workers at once, so they are listed separately and only folded in on the last, labelled row.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** (node_loss, pod_kill, worker_stall) | 4 | 4.600 | 7.957 | 7.993 | 8.002 | 4.674 |
| node_loss | 0 | - | - | - | - | - |
| pod_kill | 2 | 1.497 | 1.498 | 1.498 | 1.498 | 1.497 |
| worker_stall | 2 | 7.852 | 7.987 | 7.999 | 8.002 | 7.852 |
| db_restart (reported separately) | 15 | 11.982 | 12.782 | 12.810 | 12.817 | 12.250 |
| network_partition (reported separately) | 9 | 11.758 | 12.585 | 12.602 | 12.607 | 11.675 |
| all faults incl. db_restart + network_partition | 28 | 11.821 | 12.766 | 12.803 | 12.817 | 10.983 |

### Time to result for interrupted trials (accepted result - fault, seconds)

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** (node_loss, pod_kill, worker_stall) | 4 | 6.173 | 9.027 | 9.127 | 9.152 | 6.381 |
| node_loss | 0 | - | - | - | - | - |
| pod_kill | 2 | 4.028 | 4.029 | 4.029 | 4.029 | 4.028 |
| worker_stall | 2 | 8.735 | 9.111 | 9.144 | 9.152 | 8.735 |
| db_restart (reported separately) | 15 | 13.302 | 14.253 | 14.260 | 14.262 | 13.330 |
| network_partition (reported separately) | 9 | 12.664 | 14.307 | 14.912 | 15.064 | 12.886 |
| all faults incl. db_restart + network_partition | 28 | 12.889 | 14.258 | 14.847 | 15.064 | 12.195 |

## Throughput and latency

Results 8000 over 353.838 s (first claim to last result): 22.609 trials/s overall, faults included.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| end-to-end (result - created) | 8000 | 181.377 | 332.015 | 345.097 | 354.170 | 180.965 |
| queue wait (first claim - created) | 8000 | 180.483 | 331.540 | 344.368 | 347.914 | 180.252 |
| exec (winning execution) | 8000 | 0.226 | 1.340 | 2.413 | 2.479 | 0.551 |
| claim to result (winning) | 8000 | 0.469 | 1.508 | 2.553 | 2.977 | 0.687 |

## Workload

`{"trials": 8000, "by_task": {"anagram_check": 235, "balanced_brackets": 256, "binary_search": 222, "cpu-u16": 379, "cpu-u2": 1559, "cpu-u4": 1222, "cpu-u8": 819, "dedupe_preserve_order": 251, "env_hash_order": 252, "fibonacci": 261, "flaky_timing": 231, "float_exact_mean": 236, "leaky_lookup": 223, "matrix_transpose": 197, "reverse_string": 249, "run_length_encode": 240, "sort_shallow": 211, "sum_list": 229, "verifier_fatigue": 221, "weak_accepts_empty": 231, "word_count_top2": 276}, "cpu_work_units_total": 20622, "rounds_per_unit": 250000}`

## Definitions

Recovery time of an interrupted trial = its next `claimed` event (lease epoch greater than the epoch in the fault snapshot) minus the `fault_injected` event time, both Postgres `now()`. The fault event is written before the injecting command runs, so the command's latency is included. Affected trials = trials of this run running on the targeted worker(s)/node at that instant.
