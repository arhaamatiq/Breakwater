# Breakwater failure campaign `trace-aws-20261104T121955`

Generated 2026-11-04T12:21:02.930+00:00. Experiment(s): `k8sb-trace-aws-20261104T121955`. Every number below is measured from Postgres (trials, results ledger, events) for this run.

## Environment

|  | value |
|---|---|
| cluster type | eks |
| kube context | breakwater-aws |
| nodes (total / workers) | 6 / 6 |
| instance type(s) | {"c7g.xlarge": 6} |
| worker count (ready) | 36 |
| worker image | ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/breakwater:5bd249d5e3f4-dirty-baeb5ccc |
| executor | subprocess |
| lease / heartbeat / reaper (s) | 6 / 2 / 1 |
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:60085/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 23) |

## Correctness

| check | result |
|---|---|
| zero_lost | yes |
| one_result_per_finished_trial | yes |
| all_trials_finished | yes |
| safety_invariants_hold | yes |

| count | value |
|---|---|
| trials submitted | 34 |
| results in ledger | 34 |
| trials with exactly one result | 34 |
| lost (no result, not failed) | 0 |
| failed (max_attempts exhausted) | 0 |
| unfinished at end | 0 |
| duplicate results recorded | 0 |
| trials with >1 result_accepted event | 0 |
| executions started (claims) | 34 |
| re-executions (claims beyond the first) | 0 |
| trials executed more than once | 0 |
| duplicate executions completed (ledger suppressed) | 0 |
| stale submissions | 0 |
| stale results accepted (won the race) | 0 |

Executions per trial: `{"1": 34}`

Safety invariants (`breakwater.core.invariants.verify_invariants`, `k8sb-trace-aws-20261104T121955`): violations = `{}`, ok = yes

## Faults

Injected: 0 ({}); failed injections: 0; interrupted trials (re-claimed with a newer epoch): 0.

### Recovery time (next `claimed` - `fault_injected`, seconds)

Worker/node faults stop individual workers; `db_restart` and `network_partition` cut the database path for many workers at once, so they are listed separately and only folded in on the last, labelled row.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** () | 0 | - | - | - | - | - |

### Time to result for interrupted trials (accepted result - fault, seconds)

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| **worker/node faults** () | 0 | - | - | - | - | - |

## Throughput and latency

Results 34 over 0.708 s (first claim to last result): 48.012 trials/s overall, faults included.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| end-to-end (result - created) | 34 | 0.530 | 0.672 | 0.702 | 0.713 | 0.525 |
| queue wait (first claim - created) | 34 | 0.103 | 0.258 | 0.308 | 0.331 | 0.124 |
| exec (winning execution) | 34 | 0.209 | 0.274 | 0.280 | 0.280 | 0.214 |
| claim to result (winning) | 34 | 0.400 | 0.461 | 0.477 | 0.483 | 0.401 |

## Workload

`{"trials": 20, "by_task": {"balanced_brackets": 1, "binary_search": 5, "dedupe_preserve_order": 2, "flaky_timing": 1, "leaky_lookup": 2, "reverse_string": 1, "run_length_encode": 2, "sum_list": 1, "verifier_fatigue": 1, "weak_accepts_empty": 2, "word_count_top2": 2}, "cpu_work_units_total": 0, "rounds_per_unit": 250000}`

## Definitions

Recovery time of an interrupted trial = its next `claimed` event (lease epoch greater than the epoch in the fault snapshot) minus the `fault_injected` event time, both Postgres `now()`. The fault event is written before the injecting command runs, so the command's latency is included. Affected trials = trials of this run running on the targeted worker(s)/node at that instant.
