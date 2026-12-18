# Breakwater

Breakwater tests the graders of AI benchmarks. Given a benchmark's tasks, it
checks whether the verifier can be fooled, whether its verdict is stable, and
whether a new version of the verifier changes any verdict. Every finding comes
with a receipt that anyone can replay.

[![ci](https://github.com/arhaamatiq/Breakwater/actions/workflows/ci.yml/badge.svg)](https://github.com/arhaamatiq/Breakwater/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%2B-blue)
![rust](https://img.shields.io/badge/rust-1.85%2B-orange)
![license](https://img.shields.io/badge/license-MIT-green)

![Breakwater demo: listing benchmarks, auditing the built-in suite, replaying a finding, queue tests](docs/demo.svg)

<sub>A 50-second recording of real output with idle gaps compressed
([`docs/demo.cast`](docs/demo.cast)). `scripts/record_demo.py` records it and
`scripts/cast_to_svg.py` renders it.</sub>

## Why

Agent benchmarks such as [Terminal-Bench](https://github.com/harbor-framework/terminal-bench)
grade with code: test suites, numeric thresholds, sandboxed workers. That code
changes all the time. On 22 October 2026 alone, ten Terminal-Bench PRs migrated
57 of its 66 task verifiers to RewardKit. The usual safety check is to regrade
recorded agent trials with the new verifier and look for rewards that changed.

Regrading misses two things. Recorded trials are mostly passes and ordinary
failures, so a regrade can show a good output that now fails, but it cannot
show a bad output that now passes, or a verifier that now crashes where it used
to score. Finding those takes inputs whose correct verdict is known to be
"fail".

Breakwater builds those inputs mechanically (no-ops, degenerate outputs,
single-edit mutants of the reference solution, hand-written fixtures) and runs
each one through the verifier repeatedly on byte-identical inputs.

## Benchmarks

A benchmark is a plug-in. `breakwater benchmarks` lists what is installed:

| name | what it is | methods |
|---|---|---|
| `harbor` | Terminal-Bench 4.x & E2E-SWE tasks (Harbor format) | audit, diff, audit-static |
| `programbench` | ProgramBench (black-box CLI reconstruction, behavioral test suites) | audit, survey, probe-audit, leaderboard-audit |
| `gaia2` | Gaia2 / ARE (multi-turn agent-trajectory DAG verification) | audit, survey, audit-trajectories |
| `tbench` | Terminal-Bench classic tasks | audit |
| `humaneval` | HumanEval / MBPP-style problems | audit |
| `computeeval` | NVIDIA ComputeEval, CUDA problems graded on a GPU | audit |
| `builtin` | small validation suite with planted verifier flaws | audit |

Adding one is a single class with a `load` method. The queue, the audit
stages, reports, receipts and replay are shared. See
[docs/adding-a-benchmark.md](docs/adding-a-benchmark.md).

## Quickstart

Requires Docker and Python 3.11 or later.

```bash
uv tool install git+https://github.com/arhaamatiq/Breakwater   # or pip install git+...
breakwater up        # Postgres in Docker, plus the schema
breakwater doctor    # checks Docker, Postgres, disk

# the built-in suite: every planted flaw should be reported
breakwater audit
breakwater audit --executor reapi   # optional Rust REAPI v2 backend (requires `cargo build --release` in rust/)

# Terminal-Bench
git clone https://github.com/harbor-framework/terminal-bench tb
breakwater tasks tb/tasks                        # what can run here, and why not
breakwater check tb/tasks/sound-change-cascade   # reference must pass, no-op must fail
breakwater diff --repo tb --base v4.0.0 --head origin/main --tasks glycan-ms2-elucidation

breakwater runs                  # every run so far
breakwater report --run latest   # re-render a report from stored results
breakwater replay <finding-id>   # re-run the evidence behind one finding
```

Other benchmarks use the same commands:

```bash
breakwater audit -b humaneval --source HumanEval.jsonl.gz
breakwater audit -b tbench --source terminal-bench/original-tasks
breakwater audit -b computeeval --ssh root@GPU_HOST:PORT
```

`breakwater diff` with no `--tasks` diffs every task whose verifier changed.
Add hand-written inputs with `--fixture TASK:NAME:EXPECT:PATCH` (a diff applied
to the reference output) or `--solution-fixture` (a diff applied to the
reference solution, which is then solved once). Pull numeric margins out of
test output with `--metric 'speedup=Geomean speedup:\s+([0-9.]+)x'`. For CI
there is a [GitHub Action](action.yml) and an
[example workflow](examples/verifier-diff.yml).

Runs are written to `./runs/<benchmark>/<run-id>/` (set `BW_RUNS` to move
them). Each holds `run.json`, `findings.json`, `report.md` and `receipts/`.

## How it works

```
 benchmark adapter         audit method                  queue                 run directory
 load tasks, or      ->    plan trials: reference,  ->   Postgres, leases, ->  report.md
 task versions             no-op, mutants, repeats       workers in Docker     findings.json
                                                                               receipts/
```

There are three layers, and each can be used without the ones above it.

- `core` is a distributed trial queue. Every trial is a row in Postgres,
  claimed by a worker under a lease with a fencing token, and its result is
  recorded once. Trial ids can be content addresses, so running an audit again
  only computes what is new.
- `audit` holds the verification methods. The falsification audit takes one
  verifier version and tries degenerate solutions, verify-only replays,
  environment changes, case reordering and reference mutants against it. The
  diff takes two versions and judges the same output bundles with both. They
  share the code that submits trials, waits for them, runs stages, and writes
  runs and receipts.
- `adapters` translate a benchmark into tasks, and add a runtime when the
  benchmark needs its own way of executing a trial.

For Terminal-Bench the runtime follows the official Harbor harness: the reward
file is the verdict, the declared artifacts are the only bytes the verifier
sees, and the task's own network, CPU and memory policy applies. `breakwater
harbor conform` checks that against official Harbor on identical bytes.

A diff classifies each change against what the input is known to be. A
reference that starts failing is a false fail. A no-op or degenerate output
that starts passing is a false pass. A mutant the old verifier rejected and the
new one accepts is a loss of strictness. A verdict that becomes
nondeterministic on identical bytes is instability. Each change is attributed
to the checks whose pass rates moved, with Fisher exact p-values, and numeric
margins get bootstrap confidence intervals.

More in [docs/architecture.md](docs/architecture.md).

## Results so far

Everything quoted here is under [`studies/`](studies/README.md) with its raw
data.

Terminal-Bench 4. Diffing v4.0.0 against main found verifiers that crash on
malformed submissions where they used to score them
([write-up](studies/terminal-bench/findings/rewardkit-submission-errors.md)),
and a stop-string check that never tests offset 0
([write-up](studies/terminal-bench/findings/batched-eval-parity-stop-at-offset-0.md)).
The runtime agrees with official Harbor 0.25 on 23 of 23 comparable
verifications ([conformance](studies/terminal-bench/conformance/summary.md)).

ComputeEval 2026-2. Of 1,229 mutated reference solutions, 695 passed the
upstream grader. An independent oracle confirmed 276 of them wrong, across 172
problems, and upstream's own CLI passed the broken solution for 171 of those
172. 505 of 508 reference solutions pass 20 times out of 20
([findings](studies/computeeval/ce-2026-2/findings.md)).

E2E-SWE. Static verifier census across all 186 Harbor tasks (11 languages):
142 (76.3%) derive `reward.txt` strictly from process exit code without
checking `ctrf.json`, and 123 (66.1%) invoke `pytest` without config or plugin
isolation ([findings](studies/e2e-swe/findings.md)).

ProgramBench. Across 22 executed branches (7,516 active tests), the single
baseline dummy passes 0 / 7,516 (0.00%) while five additional degenerate stubs
pass 330 / 7,516 (4.39%) across 16 branches. Reconciling all 30 published
submissions against canonical `tests.json` active sets swaps 2 leaderboard
ranks and flips 3 Near-Resolved (`>= 95%`) thresholds
([findings](studies/programbench/findings.md)).

Gaia2 / ARE. Across all 160 `mini.parquet` validation scenarios, unmodified
`GraphPerEventJudge` rejects ARE's own `run_oracle_mode` trace on 24 / 160
scenarios (21 / 32 `ambiguity`) and exhibits 100% defect rates on early/post-SMU
turn-boundary mutations, uninvited calendar attendees, numeric
punctuation-stripping perturbations, and soft-judge marker probes
([findings](studies/gaia2/findings.md)).

HumanEval. The audit rediscovered known gaps in test depth (HumanEval/0's `<`
vs `<=` boundary, HumanEval/35's singleton list) and three checks that only
test truthiness (HumanEval/52, /56, /61).

Built-in suite. 7 of 7 planted verifier flaws are detected with the intended
class, with no CRITICAL or HIGH finding on the 10 tasks that have no planted
flaw.

Findings that turned out to be limitations of the harness are kept in
[a quarantine](studies/terminal-bench-classic/quarantine/README.md) with the
evidence that explains each one.

## The queue

| guarantee | mechanism | evidence |
|---|---|---|
| no double claims | `FOR UPDATE SKIP LOCKED`; a claim never waits while holding a lock | 32 concurrent claimers x 600 trials, `tests/test_queue.py` |
| a crashed or stalled worker loses no work | leases and heartbeats (6 s / 2 s in the chaos demo, 60 s / 5 s for benchmark workers); a reaper requeues expired leases | lease expiry and re-claim in tests; the chaos demo SIGKILLs a worker |
| a zombie cannot corrupt a re-claimed trial | `lease_epoch` fencing token on heartbeat and release (a worker id alone is not a fence) | same-worker-id re-claim test |
| results counted once | ledger keyed by trial id, `INSERT ... ON CONFLICT DO NOTHING`; stale submissions flagged | 30 concurrent submits, 1 winner; seeded fault injection (300 trials x 16 workers: stalls, crashes, double and late submits) |
| no starvation | strict priority, then the experiment with fewest running trials, then least recently claimed | a 1-trial experiment behind a 200-trial one is served within 2 claims (FIFO would be position 198) |
| accounting can be checked | every state change commits together with its event; `verify_invariants()` reconciles ledger and events in SQL | used by tests and the chaos demo |
| schema upgrades in place | idempotent DDL shipped as package data | a v1 database with live rows, upgraded twice, matches a fresh install |

Chaos run (`breakwater chaos`: 136 trials in Docker, 4 workers, one worker
SIGKILLed and another SIGSTOPped past its lease and then resumed;
[`studies/queue/chaos.json`](studies/queue/chaos.json)):

| | |
|---|---|
| results / trials | 136 / 136 |
| executions started (at least once) | 142 |
| requeued after lease expiry / recovered by a different worker | 6 / 6 |
| zombie submissions suppressed (all from superseded leases) | 3 |
| lost results / duplicate result rows / safety violations | 0 / 0 / 0 |
| ledger and event log | 136 results = 136 `result_accepted` events |

The queue does not give exactly-once execution, which crash-stop workers make
impossible. It gives exactly-once accounting: a trial may run more than once,
and one result is recorded.

The same queue ran on Kubernetes (kind and EKS) under injected faults and at
several fleet sizes: [docs/kubernetes.md](docs/kubernetes.md),
[docs/failure-testing.md](docs/failure-testing.md),
[results](studies/queue/k8s/README.md). A scheduled audit that watches an
upstream repository is described in [docs/nightly-audits.md](docs/nightly-audits.md).

## Rust REAPI v2 execution backend

An optional Rust/Tokio Remote Execution API v2 engine lives under `rust/`
(`breakwater-exec`). It runs either as a drop-in Breakwater executor
(`--executor reapi`, `BW_EXECUTOR=reapi`) or as a standalone Buck2 remote
execution and caching server (`breakwater exec serve`, `breakwater exec worker`).
See [docs/reapi-backend.md](docs/reapi-backend.md) and
[studies/reapi/README.md](studies/reapi/README.md).

| workload | baseline | `breakwater-exec` | notes |
|---|---|---|---|
| built-in 17-task audit (772 trials, uncached) | `docker`: 243.3 s (2,855 ms exec p50) | 23.8 s (37.4 ms exec p50) | 10.2x wall, 76.4x exec p50; 7/7 planted flaws, 0 missed; verify phases always bypass cache |
| 5,000-file incremental staging (64 actions, Linux 7.0) | hardlinks: 664.1 ms / copy: 987.7 ms | 74.2 ms (Merkle subtree OverlayFS) | 9.0x vs hardlinks, 13.3x vs copy; 320,000 file links avoided |
| Buck2 ARM Cortex-M4 firmware + 1,500-header HAL (42 actions) | NativeLink v1.10.0 (8w): 12.27 s cold, 1,948 MB RSS | 2.27 s cold, 27.5 MB RSS | 5.4x faster cold and header invalidation; exact SHA-256 binary parity ([example](examples/buck2-firmware/README.md)) |
| 2,000-action cold thundering herd (1,500 live clients) | NativeLink v1.10.0 (`cache_lookup`): 283 ms, 6 failures | 186 ms (10,755 act/s), 0 failures | 1,950/2,000 coalesced/cached; 44,316 act/s warm; Linux namespaces + shared empty netns (`setns`) |
| 100,000-action fault campaign (64 workers, 4,765 faults) | - | 7.70 s (12,987 act/s) | 50/50 AC integrity repairs; 0 lost, 0 duplicates, 0 epoch mismatches |

## Upstream work

- [terminal-bench#1964](https://github.com/harbor-framework/terminal-bench/pull/1964)
  (merged): `risk-scorer-replay`'s verifier crashed on a transient SQLite
  journal file. Found by replaying the unmodified reference, which failed 1 run
  in 3.
- [terminal-bench#1965](https://github.com/harbor-framework/terminal-bench/pull/1965)
  (open): a fix to the biped jump margin. The diff shows it moves the one
  verdict it documents and no other
  ([write-up](studies/terminal-bench/findings/pr-1965-biped-margin.md)).
- Before anything is filed it is checked against every public report
  (Tokenless, Preference Model, northset, the issue tracker):
  [`studies/terminal-bench/known-findings/`](studies/terminal-bench/known-findings/index.md).

## Limitations

- Harbor support covers single-step, `separate`-mode tasks on one Docker host:
  52 of Terminal-Bench's 66. Multi-service tasks (11) and GPU tasks (3) are
  reported as unsupported with the reason. `allowlist` egress policies are not
  emulated.
- Verifiers gated on timing measure the host. Breakwater controls for that
  (same bytes, interleaved arms, repeats, confidence intervals on ratios), but
  absolute margins depend on the machine. Tasks that ship x86-64-only binaries
  run under emulation on arm64 hosts, which is slower and is recorded per
  trial.
- A mutant that passes is a lead. It becomes a finding only with evidence
  from something other than the test it passed, and after an overlap check
  against prior reports.
- Recorded agent outputs live on Harbor Hub behind an authenticated download.
  `breakwater diff --import` judges them once they are downloaded.
- The ComputeEval audit needs a GPU host. Its dataset is not redistributed
  here, so the committed results carry no problem text.
- The code was reorganised into layers after the published studies were
  measured. Some paths have not been run since: a Terminal-Bench diff end to
  end, the ComputeEval GPU flow, the nightly audit, and the Kubernetes
  deployment. [docs/architecture.md](docs/architecture.md#5-what-has-been-run-on-this-layout)
  lists what was checked instead.

## Repository map

```
src/breakwater/
  cli.py          the breakwater command
  core/           queue, workers, storage, tracing, REAPI client; knows no benchmark
  audit/          falsification audit, verifier diff, nightly audit, and what they share
  adapters/       one module or package per benchmark, plus the contract (base.py)
  k8sbench/       failure campaigns and scaling sweeps for the queue
rust/             optional Rust/Tokio REAPI v2 execution engine (breakwater-exec)
examples/         CI workflow and Buck2 embedded firmware remote execution example
deploy/           Helm chart, Terraform, Argo workflow, GPU host scripts
docs/             architecture, REAPI backend, adding a benchmark, Kubernetes, failure testing
studies/          published results with the evidence behind them
tests/
```

MIT licensed.
