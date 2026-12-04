# Breakwater failure campaign `campaign-local-20261103T023847-c638`

Generated 2026-11-03T10:39:53.064+00:00. Experiment(s): `k8sb-campaign-local-20261103T023847-c638`. Every number below is measured from Postgres (trials, results ledger, events) for this run.

## Environment

|  | value |
|---|---|
| cluster type | local-processes |
| kube context | - |
| nodes (total / workers) | 2 / 2 |
| instance type(s) | local (arm64) |
| worker count (ready) | 4 |
| worker image | - |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.15 (postgresql://breakwater:***@127.0.0.1:55432/bw_k8sbench) |
| harness git sha | 58cf8d938747f56c05cdec7a7e3f0b0860fcb751 (dirty files: 9) |

## Correctness

| check | result |
|---|---|
| zero_lost | yes |
| one_result_per_finished_trial | yes |
| all_trials_finished | yes |
| safety_invariants_hold | yes |

| count | value |
|---|---|
| trials submitted | 400 |
| results in ledger | 400 |
| trials with exactly one result | 400 |
| lost (no result, not failed) | 0 |
| failed (max_attempts exhausted) | 0 |
| unfinished at end | 0 |
| duplicate results recorded | 0 |
| trials with >1 result_accepted event | 0 |
| executions started (claims) | 404 |
| re-executions (claims beyond the first) | 4 |
| trials executed more than once | 3 |
| duplicate executions completed (ledger suppressed) | 1 |
| stale submissions | 1 |
| stale results accepted (won the race) | 0 |

Executions per trial: `{"1": 397, "2": 2, "3": 1}`

Safety invariants (`breakwater.core.invariants.verify_invariants`, `k8sb-campaign-local-20261103T023847-c638`): violations = `{}`, ok = yes

## Faults

Injected: 5 ({"pod_kill": 2, "node_loss": 1, "worker_stall": 2}); failed injections: 0; interrupted trials (re-claimed with a newer epoch): 4.

| fault | type | target | at +s | affected | interrupted | finished by original | requeue causes | recovery p50 s | recovery max s | cleared after s | error |
|---|---|---|---|---|---|---|---|---|---|---|---|
| pod_kill-01 | pod_kill | {"kind": "pod", "name": "k8sbc638-node0-w1"} | 5.344 | 1 | 1 | 0 | {"lease_expired": 1} | 6.806 | 6.806 | - |  |
| node_loss-02 | node_loss | {"kind": "node", "name": "node1"} | 12.741 | 2 | 2 | 0 | {"lease_expired": 2} | 6.604 | 6.624 | 8.377 |  |
| worker_stall-03 | worker_stall | {"kind": "pod", "name": "k8sbc638-node0-w3"} | 20.002 | 1 | 0 | 1 | {} | - | - | 10.462 |  |
| pod_kill-04 | pod_kill | {"kind": "pod", "name": "k8sbc638-node1-w6"} | 26.268 | 0 | 0 | 0 | {} | - | - | - |  |
| worker_stall-05 | worker_stall | {"kind": "pod", "name": "k8sbc638-node1-w8"} | 33.606 | 1 | 1 | 0 | {"lease_expired": 1} | 6.013 | 6.013 | 10.325 |  |

### Recovery time (next `claimed` - `fault_injected`, seconds)

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| all faults | 4 | 6.604 | 6.779 | 6.801 | 6.806 | 6.506 |
| node_loss | 2 | 6.604 | 6.622 | 6.623 | 6.624 | 6.604 |
| pod_kill | 1 | 6.806 | 6.806 | 6.806 | 6.806 | 6.806 |
| worker_stall | 1 | 6.013 | 6.013 | 6.013 | 6.013 | 6.013 |

### Time to result for interrupted trials (accepted result - fault, seconds)

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| all faults | 4 | 7.290 | 13.569 | 14.454 | 14.675 | 8.993 |
| node_loss | 2 | 6.997 | 7.249 | 7.272 | 7.277 | 6.997 |
| pod_kill | 1 | 14.675 | 14.675 | 14.675 | 14.675 | 14.675 |
| worker_stall | 1 | 7.303 | 7.303 | 7.303 | 7.303 | 7.303 |

## Throughput and latency

Results 400 over 51.598 s (first claim to last result): 7.752 trials/s overall, faults included.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| end-to-end (result - created) | 400 | 17.619 | 47.719 | 50.146 | 51.613 | 23.463 |
| queue wait (first claim - created) | 400 | 16.841 | 47.525 | 49.718 | 50.153 | 22.980 |
| exec (winning execution) | 400 | 0.228 | 1.117 | 1.623 | 1.984 | 0.322 |
| claim to result (winning) | 400 | 0.234 | 1.287 | 2.037 | 10.695 | 0.414 |

## Workload

`{"trials": 400, "by_task": {"anagram_check": 13, "balanced_brackets": 14, "binary_search": 5, "cpu-u16": 18, "cpu-u2": 85, "cpu-u4": 56, "cpu-u8": 54, "dedupe_preserve_order": 12, "env_hash_order": 16, "fibonacci": 6, "flaky_timing": 8, "float_exact_mean": 15, "leaky_lookup": 11, "matrix_transpose": 8, "reverse_string": 12, "run_length_encode": 13, "sort_shallow": 10, "sum_list": 13, "verifier_fatigue": 6, "weak_accepts_empty": 14, "word_count_top2": 11}, "cpu_work_units_total": 1114, "rounds_per_unit": 250000}`

## Definitions

Recovery time of an interrupted trial = its next `claimed` event (lease epoch greater than the epoch in the fault snapshot) minus the `fault_injected` event time, both Postgres `now()`. The fault event is written before the injecting command runs, so the command's latency is included. Affected trials = trials of this run running on the targeted worker(s)/node at that instant.
