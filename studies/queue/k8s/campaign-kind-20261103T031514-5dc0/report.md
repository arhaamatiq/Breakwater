# Breakwater failure campaign `campaign-kind-20261103T031514-5dc0`

Generated 2026-11-03T11:21:05.945+00:00. Experiment(s): `k8sb-campaign-kind-20261103T031514-5dc0`. Every number below is measured from Postgres (trials, results ledger, events) for this run.

## Environment

|  | value |
|---|---|
| cluster type | kind |
| kube context | kind-breakwater |
| nodes (total / workers) | 4 / 3 |
| instance type(s) | {"unknown": 3} |
| worker count (ready) | 12 |
| worker image | breakwater:dev |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.15 (postgresql://breakwater:***@127.0.0.1:50296/breakwater?sslmode=disable) |
| harness git sha | 9eccd103260c64ae9694ee495742ddf936c19e84 (dirty files: 8) |

## Correctness

| check | result |
|---|---|
| zero_lost | yes |
| one_result_per_finished_trial | yes |
| all_trials_finished | yes |
| safety_invariants_hold | yes |

| count | value |
|---|---|
| trials submitted | 3600 |
| results in ledger | 3600 |
| trials with exactly one result | 3600 |
| lost (no result, not failed) | 0 |
| failed (max_attempts exhausted) | 0 |
| unfinished at end | 0 |
| duplicate results recorded | 0 |
| trials with >1 result_accepted event | 0 |
| executions started (claims) | 3627 |
| re-executions (claims beyond the first) | 27 |
| trials executed more than once | 27 |
| duplicate executions completed (ledger suppressed) | 4 |
| stale submissions | 4 |
| stale results accepted (won the race) | 0 |

Executions per trial: `{"1": 3573, "2": 27}`

Safety invariants (`breakwater.core.invariants.verify_invariants`, `k8sb-campaign-kind-20261103T031514-5dc0`): violations = `{}`, ok = yes

## Faults

Injected: 9 ({"pod_kill": 3, "worker_stall": 2, "node_loss": 2, "db_restart": 1, "network_partition": 1}); failed injections: 0; interrupted trials (re-claimed with a newer epoch): 27.

| fault | type | target | at +s | command s | affected | of which log-only | interrupted | finished by original | requeue causes | recovery p50 s | recovery max s | cleared after s | error |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pod_kill-01 | pod_kill | {"kind": "pod", "name": "breakwater-worker-f88ccc989-lzqt6"} | 19.358 | 1.415 | 3 | 2 | 1 | 2 | {"released": 1} | 1.384 | 1.384 | - |  |
| worker_stall-02 | worker_stall | {"kind": "pod", "name": "breakwater-worker-f88ccc989-tzlfh"} | 33.902 | 1.380 | 2 | 0 | 1 | 1 | {"lease_expired": 1} | 7.080 | 7.080 | 17.366 |  |
| node_loss-03 | node_loss | {"kind": "node", "name": "breakwater-worker"} | 56.587 | 1.753 | 9 | 1 | 4 | 5 | {"lease_expired": 4} | 7.106 | 7.603 | 32.207 |  |
| pod_kill-04 | pod_kill | {"kind": "pod", "name": "breakwater-worker-f88ccc989-mpc9s"} | 91.908 | 1.316 | 1 | 0 | 1 | 0 | {"released": 1} | 1.817 | 1.817 | - |  |
| db_restart-05 | db_restart | {"kind": "pod", "service": "breakwater-postgres"} | 106.723 | - | 38 | 30 | 8 | 30 | {"lease_expired": 8} | 8.092 | 8.313 | 5.558 |  |
| network_partition-06 | network_partition | {"of": 12, "kind": "workers", "chaos": "bw-part-t031514-5dc0-537332", "count": 6} | 130.069 | 1.735 | 25 | 14 | 6 | 19 | {"lease_expired": 6} | 9.975 | 10.966 | 17.518 |  |
| worker_stall-07 | worker_stall | {"kind": "pod", "name": "breakwater-worker-f88ccc989-dxpp9"} | 155.407 | 1.335 | 1 | 0 | 1 | 0 | {"lease_expired": 1} | 6.897 | 6.897 | 29.303 |  |
| node_loss-08 | node_loss | {"kind": "node", "name": "breakwater-worker2"} | 176.066 | 7.300 | 7 | 3 | 4 | 3 | {"released": 4} | 1.537 | 1.668 | 31.742 |  |
| pod_kill-09 | pod_kill | {"kind": "pod", "name": "breakwater-worker-f88ccc989-dxpp9"} | 212.885 | 1.403 | 2 | 0 | 1 | 1 | {"released": 1} | 1.539 | 1.539 | - |  |

`log-only` = affected leases the event-log reconstruction found that the fault's stored snapshot missed (claim committed after it, or claimed while the injecting command was in flight).

### Fleet progress after each fault (all workers, seconds)

Longest stretch with no `claimed` event / no accepted result from the fault until 20 s after it was cleared (or the next fault, if sooner); for comparison, the steady gap between claims is a fraction of a second at this fleet size.

| fault | max claim gap | max result gap | first claim after | cleared after |
|---|---|---|---|---|
| pod_kill-01 | 0.531 | 0.531 | 0.102 | - |
| worker_stall-02 | 0.479 | 0.470 | 0.053 | 17.366 |
| node_loss-03 | 0.447 | 0.462 | 0.047 | 32.207 |
| pod_kill-04 | 1.123 | 1.237 | 0.074 | - |
| db_restart-05 | 2.915 | 3.161 | 0.037 | 5.558 |
| network_partition-06 | 0.747 | 0.842 | 0.183 | 17.518 |
| worker_stall-07 | 0.749 | 0.748 | 0.054 | 29.303 |
| node_loss-08 | 0.593 | 0.591 | 0.043 | 31.742 |
| pod_kill-09 | 0.543 | 0.552 | 0.056 | - |

### Recovery time (next `claimed` - `fault_injected`, seconds)

Worker/node faults stop individual workers; `db_restart` and `network_partition` cut the database path for many workers at once, so they are listed separately and only folded in on the last, labelled row.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** (node_loss, pod_kill, worker_stall) | 13 | 1.817 | 7.585 | 7.600 | 7.603 | 4.094 |
| node_loss | 8 | 4.096 | 7.593 | 7.601 | 7.603 | 4.314 |
| pod_kill | 3 | 1.539 | 1.789 | 1.812 | 1.817 | 1.580 |
| worker_stall | 2 | 6.988 | 7.071 | 7.078 | 7.080 | 6.988 |
| db_restart (reported separately) | 8 | 8.092 | 8.293 | 8.309 | 8.313 | 7.864 |
| network_partition (reported separately) | 6 | 9.975 | 10.728 | 10.918 | 10.966 | 9.759 |
| all faults incl. db_restart + network_partition | 27 | 7.573 | 10.012 | 10.718 | 10.966 | 6.470 |

### Time to result for interrupted trials (accepted result - fault, seconds)

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** (node_loss, pod_kill, worker_stall) | 13 | 3.856 | 8.369 | 8.739 | 8.831 | 5.177 |
| node_loss | 8 | 5.407 | 8.562 | 8.777 | 8.831 | 5.469 |
| pod_kill | 3 | 2.178 | 3.688 | 3.822 | 3.856 | 2.690 |
| worker_stall | 2 | 7.740 | 8.021 | 8.046 | 8.053 | 7.740 |
| db_restart (reported separately) | 8 | 8.898 | 9.735 | 9.779 | 9.790 | 8.972 |
| network_partition (reported separately) | 6 | 10.299 | 11.980 | 11.999 | 12.004 | 10.673 |
| all faults incl. db_restart + network_partition | 27 | 8.252 | 11.455 | 11.979 | 12.004 | 7.523 |

## Throughput and latency

Results 3600 over 318.377 s (first claim to last result): 11.307 trials/s overall, faults included.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| end-to-end (result - created) | 3600 | 167.408 | 304.144 | 315.989 | 318.541 | 164.291 |
| queue wait (first claim - created) | 3600 | 166.574 | 303.485 | 315.104 | 317.760 | 163.398 |
| exec (winning execution) | 3600 | 0.490 | 2.266 | 3.365 | 4.874 | 0.747 |
| claim to result (winning) | 3600 | 0.595 | 2.409 | 3.619 | 5.095 | 0.851 |

## Workload

`{"trials": 3600, "by_task": {"anagram_check": 102, "balanced_brackets": 104, "binary_search": 87, "cpu-u16": 165, "cpu-u2": 701, "cpu-u4": 572, "cpu-u8": 385, "dedupe_preserve_order": 103, "env_hash_order": 116, "fibonacci": 102, "flaky_timing": 100, "float_exact_mean": 110, "leaky_lookup": 104, "matrix_transpose": 86, "reverse_string": 111, "run_length_encode": 105, "sort_shallow": 105, "sum_list": 105, "verifier_fatigue": 101, "weak_accepts_empty": 113, "word_count_top2": 123}, "cpu_work_units_total": 9410, "rounds_per_unit": 250000}`

## Definitions

Recovery time of an interrupted trial = its next `claimed` event (lease epoch greater than the epoch in the fault snapshot) minus the `fault_injected` event time, both Postgres `now()`. The fault event is written before the injecting command runs, so the command's latency is included. Affected trials = trials of this run running on the targeted worker(s)/node at that instant.
