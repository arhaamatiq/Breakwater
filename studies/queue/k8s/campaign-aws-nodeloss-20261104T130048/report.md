# Breakwater failure campaign `campaign-aws-nodeloss-20261104T130048`

Generated 2026-11-04T13:06:42.851+00:00. Experiment(s): `k8sb-campaign-aws-nodeloss-20261104T130048`. Every number below is measured from Postgres (trials, results ledger, events) for this run.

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
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:52880/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 29) |

## Correctness

| check | result |
|---|---|
| zero_lost | yes |
| one_result_per_finished_trial | yes |
| all_trials_finished | yes |
| safety_invariants_hold | yes |

| count | value |
|---|---|
| trials submitted | 5000 |
| results in ledger | 5000 |
| trials with exactly one result | 5000 |
| lost (no result, not failed) | 0 |
| failed (max_attempts exhausted) | 0 |
| unfinished at end | 0 |
| duplicate results recorded | 0 |
| trials with >1 result_accepted event | 0 |
| executions started (claims) | 5007 |
| re-executions (claims beyond the first) | 7 |
| trials executed more than once | 7 |
| duplicate executions completed (ledger suppressed) | 0 |
| stale submissions | 0 |
| stale results accepted (won the race) | 0 |

Executions per trial: `{"1": 4993, "2": 7}`

Safety invariants (`breakwater.core.invariants.verify_invariants`, `k8sb-campaign-aws-nodeloss-20261104T130048`): violations = `{}`, ok = yes

## Faults

Injected: 3 ({"node_loss": 3}); failed injections: 0; interrupted trials (re-claimed with a newer epoch): 7.

| fault | type | target | at +s | command s | affected | of which log-only | interrupted | finished by original | requeue causes | recovery p50 s | recovery max s | cleared after s | error |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| node_loss-01 | node_loss | {"kind": "node", "name": "ip-10-42-24-124.us-east-2.compute.internal"} | 34.479 | 3.693 | 10 | 8 | 2 | 8 | {"released": 2} | 2.942 | 2.965 | - |  |
| node_loss-02 | node_loss | {"kind": "node", "name": "ip-10-42-33-230.us-east-2.compute.internal"} | 94.386 | 3.834 | 9 | 6 | 2 | 7 | {"released": 1, "lease_expired": 1} | 6.361 | 9.584 | - |  |
| node_loss-03 | node_loss | {"kind": "node", "name": "ip-10-42-2-1.us-east-2.compute.internal"} | 155.423 | 3.610 | 21 | 15 | 3 | 18 | {"lease_expired": 3} | 10.081 | 10.133 | - |  |

`log-only` = affected leases the event-log reconstruction found that the fault's stored snapshot missed (claim committed after it, or claimed while the injecting command was in flight).

### Fleet progress after each fault (all workers, seconds)

Longest stretch with no `claimed` event / no accepted result from the fault until 20 s after it was cleared (or the next fault, if sooner); for comparison, the steady gap between claims is a fraction of a second at this fleet size.

| fault | max claim gap | max result gap | first claim after | cleared after |
|---|---|---|---|---|
| node_loss-01 | 0.205 | 0.200 | 0.021 | - |
| node_loss-02 | 0.287 | 0.206 | 0.054 | - |
| node_loss-03 | 0.858 | 0.858 | 0.025 | - |

### Recovery time (next `claimed` - `fault_injected`, seconds)

Worker/node faults stop individual workers; `db_restart` and `network_partition` cut the database path for many workers at once, so they are listed separately and only folded in on the last, labelled row.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** (node_loss) | 7 | 8.931 | 10.118 | 10.130 | 10.133 | 6.822 |
| node_loss | 7 | 8.931 | 10.118 | 10.130 | 10.133 | 6.822 |

### Time to result for interrupted trials (accepted result - fault, seconds)

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** (node_loss) | 7 | 9.264 | 10.513 | 10.537 | 10.543 | 7.654 |
| node_loss | 7 | 9.264 | 10.513 | 10.537 | 10.543 | 7.654 |

## Throughput and latency

Results 5000 over 250.377 s (first claim to last result): 19.970 trials/s overall, faults included.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| end-to-end (result - created) | 5000 | 115.710 | 240.053 | 247.397 | 250.820 | 122.586 |
| queue wait (first claim - created) | 5000 | 115.141 | 239.404 | 246.601 | 248.378 | 121.815 |
| exec (winning execution) | 5000 | 0.469 | 1.343 | 2.417 | 2.609 | 0.557 |
| claim to result (winning) | 5000 | 0.580 | 2.489 | 2.575 | 37.183 | 0.765 |

## Workload

`{"trials": 5000, "by_task": {"anagram_check": 137, "balanced_brackets": 152, "binary_search": 136, "cpu-u16": 233, "cpu-u2": 972, "cpu-u4": 780, "cpu-u8": 524, "dedupe_preserve_order": 165, "env_hash_order": 154, "fibonacci": 143, "flaky_timing": 140, "float_exact_mean": 146, "leaky_lookup": 144, "matrix_transpose": 127, "reverse_string": 154, "run_length_encode": 157, "sort_shallow": 133, "sum_list": 142, "verifier_fatigue": 143, "weak_accepts_empty": 144, "word_count_top2": 174}, "cpu_work_units_total": 12984, "rounds_per_unit": 250000}`

## Definitions

Recovery time of an interrupted trial = its next `claimed` event (lease epoch greater than the epoch in the fault snapshot) minus the `fault_injected` event time, both Postgres `now()`. The fault event is written before the injecting command runs, so the command's latency is included. Affected trials = trials of this run running on the targeted worker(s)/node at that instant.
