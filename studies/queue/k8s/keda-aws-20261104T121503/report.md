# Breakwater failure campaign `keda-aws-20261104T121503`

Generated 2026-11-04T12:17:28.969+00:00. Experiment(s): `k8sb-keda-aws-20261104T121503`. Every number below is measured from Postgres (trials, results ledger, events) for this run.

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
| postgres | 16.13 (postgresql://breakwater:***@127.0.0.1:59616/breakwater?sslmode=require) |
| harness git sha | 5bd249d5e3f4b9a363d73078fc3caccc5b0aad2f (dirty files: 22) |

## Correctness

| check | result |
|---|---|
| zero_lost | yes |
| one_result_per_finished_trial | yes |
| all_trials_finished | yes |
| safety_invariants_hold | yes |

| count | value |
|---|---|
| trials submitted | 600 |
| results in ledger | 600 |
| trials with exactly one result | 600 |
| lost (no result, not failed) | 0 |
| failed (max_attempts exhausted) | 0 |
| unfinished at end | 0 |
| duplicate results recorded | 0 |
| trials with >1 result_accepted event | 0 |
| executions started (claims) | 600 |
| re-executions (claims beyond the first) | 0 |
| trials executed more than once | 0 |
| duplicate executions completed (ledger suppressed) | 0 |
| stale submissions | 0 |
| stale results accepted (won the race) | 0 |

Executions per trial: `{"1": 600}`

Safety invariants (`breakwater.core.invariants.verify_invariants`, `k8sb-keda-aws-20261104T121503`): violations = `{}`, ok = yes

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

Results 600 over 68.829 s (first claim to last result): 8.717 trials/s overall, faults included.

|  | n | p50 | p95 | p99 | max | mean |
|---|---|---|---|---|---|---|
| end-to-end (result - created) | 600 | 52.688 | 68.179 | 69.094 | 69.452 | 48.601 |
| queue wait (first claim - created) | 600 | 50.493 | 65.999 | 67.515 | 67.951 | 46.921 |
| exec (winning execution) | 600 | 1.436 | 2.004 | 2.179 | 2.338 | 1.514 |
| claim to result (winning) | 600 | 1.617 | 2.221 | 2.538 | 2.899 | 1.680 |

## Workload

`{"trials": 600, "by_task": {"cpu-u8": 600}, "cpu_work_units_total": 4800, "rounds_per_unit": 250000}`

## Definitions

Recovery time of an interrupted trial = its next `claimed` event (lease epoch greater than the epoch in the fault snapshot) minus the `fault_injected` event time, both Postgres `now()`. The fault event is written before the injecting command runs, so the command's latency is included. Affected trials = trials of this run running on the targeted worker(s)/node at that instant.
