# Architecture

Breakwater is three packages stacked on each other. A lower one never imports
a higher one, and `tests/test_layering.py` fails if that stops being true.

| package | what it is | may import |
|---|---|---|
| `breakwater.core` | trial queue, workers, storage, tracing | nothing else in Breakwater |
| `breakwater.audit` | verification methods and what they share | `core` |
| `breakwater.adapters` | one module or package per benchmark | `core`, `audit` |
| `breakwater.cli` | the command line | everything, through the adapter registry |

```mermaid
flowchart LR
  subgraph CLI["breakwater CLI"]
    audit["audit"]
    diff["diff"]
    replay["report / replay"]
  end
  subgraph AD["adapters"]
    load["load tasks"]
    rt["runtime<br/>(run one trial)"]
  end
  subgraph AU["audit"]
    falsify["falsification audit"]
    vdiff["verifier diff"]
    shared["session / ledger / stages / runs / receipts"]
  end
  subgraph Q["core: Postgres"]
    tr[(trials<br/>lease_epoch, priority)]
    res[(results<br/>PK trial_id)]
    ev[(events)]
  end
  subgraph W["core: workers"]
    w1["claim -> heartbeat -> execute -> submit"]
  end
  store[("blob store<br/>file:// or s3://")]
  audit --> load --> falsify
  diff --> vdiff
  falsify --> shared
  vdiff --> shared
  shared -->|enqueue trials| tr
  w1 -->|FOR UPDATE SKIP LOCKED| tr
  w1 --> rt
  rt --> store
  w1 -->|INSERT ... ON CONFLICT DO NOTHING| res
  w1 --> ev
  shared -->|read verdicts| res
  shared --> replay
```

## 1. Adapters

An adapter is a subclass of `Benchmark` (`adapters/base.py`). Its `load`
method converts the benchmark's tasks into plain dicts. If the built-in Python
harness cannot run them, the adapter also registers a runtime, an object with
`run_trial(trial, task)` that workers call.

A task that came from an adapter travels inside every trial that uses it, so a
worker needs no adapter loaded up front, and a receipt can be replayed on a
machine that has never seen the benchmark's files. When a trial names a
runtime the worker has not loaded yet, `core/runtimes.py` imports the plug-in
that provides it, either an installed package advertising the
`breakwater.benchmarks` entry point or the in-tree module of that name.

What an adapter gets for free, and what it can override, is described in
[adding-a-benchmark.md](adding-a-benchmark.md).

### The Harbor runtime

An audit of a verifier is only worth as much as the harness that runs the
verifier. `adapters/harbor/runtime.py` reproduces harbor 0.25's single-step,
`separate`-mode protocol:

| step | Harbor | Breakwater |
|---|---|---|
| containers | compose service, `sh -c "sleep infinity"`, exec via `bash -c` | same |
| network | task's `network_mode` / `allow_internet`, default public; `no_network` = `network_mode: none` | same |
| resources | `[environment]` cpus / memory_mb; verifier uses `[verifier.environment]` whole, else a copy of `[environment]` | same (memory clamped to the Docker VM, recorded per trial) |
| oracle | upload `solution/` to `/solution`, `chmod +x` as root, `(/solution/solve.sh) > /logs/agent/oracle.txt 2>&1` with `[solution.env]` | same |
| collect | `[[verifier.collect]]` hooks, then archive declared artifacts and `/logs/artifacts` | same |
| upload | per artifact: a directory is emptied, then uploaded; a file gets its parent created; tarfile `data` filter | same |
| verdict | `reward.json` if present, else `reward.txt`; test.sh exit code ignored; missing reward = error | same |

A task that pins a platform or ships architecture-specific binaries (for
example `ks-solver-cpp`'s x86-64-only NumPy and SciPy wheels) is built and run
for that platform. On an arm64 host that means emulation, which is recorded
per trial and is part of the trial id. A bundle that gets no reward under
either version is classified `error_both` and points at the harness or the
platform first. That is how this case was found.

Three things differ from Harbor on purpose. Logs are copied out instead of
bind-mounted, because bind mounts are why RewardKit's Worker fails closed on
macOS hosts. `allowlist` egress policies are not emulated, and those tasks are
skipped with a reason. Multi-service and GPU tasks are out of scope.

Fidelity is tested:

- `tests/test_harbor_adapter.py` pins each rule above (reward precedence, the
  exit code being ignored, data-filter modes, link filtering, the shape of an
  empty directory, network and resource resolution).
- `breakwater harbor conform` re-verifies recorded trials of official Harbor
  (oracle, no-op, and Breakwater mutants regraded with `harbor trial regrade`)
  on identical bytes and compares rewards and per-check verdicts. The sweep is
  `scripts/conformance.py`, with results in
  `studies/terminal-bench/conformance/`.
- `RUNTIME_VERSION` is part of every content-addressed trial id, so a fidelity
  fix cannot be hidden by a stored verdict from an older runtime.

### Bundles

A bundle (`core/bundle.py`) is the set of bytes a separate-mode verifier is
allowed to see: every entry under the declared artifact paths, normalized the
way Harbor's upload path normalizes them, serialized as a deterministic tar
(sorted, mtime 0, uid/gid 0). Its sha256 is its identity. Reference solves,
no-ops, mutants, hand-written fixtures and imported Harbor trials all reduce
to bundles.

Task versions are content-addressed too (`adapters/harbor/task.py`). The
verifier digest covers `tests/` plus every `task.toml` field that changes what
the verifier sees or how it runs. Images are tagged by the digest of their
build context.

## 2. The queue

Execution is at least once. The effect of a result is exactly once.

```mermaid
sequenceDiagram
  participant W1 as worker A
  participant DB as Postgres
  participant W2 as worker B
  W1->>DB: claim (epoch 1, lease 6s)
  loop every 2s
    W1->>DB: heartbeat(trial, A, epoch 1)
  end
  Note over W1: SIGSTOP (GC pause / partition)
  DB->>DB: reaper: lease expired -> queued
  W2->>DB: claim (epoch 2)
  W2->>DB: submit -> INSERT ... ON CONFLICT DO NOTHING, wins
  Note over W1: SIGCONT
  W1->>DB: heartbeat(epoch 1) -> 0 rows (fenced)
  W1->>DB: submit -> conflict -> duplicate_suppressed (stale)
```

- Claim. The pick across experiments is fair: strict priority, then the
  experiment with the fewest trials running, then the least recently claimed.
  The row is taken with `FOR UPDATE SKIP LOCKED`, so a claim never waits while
  holding a lock. Plain FIFO let one experiment of slow trials starve every
  other one, which happened in a run before this was changed.
- Lease and fencing token. Every claim increments `lease_epoch`, and
  heartbeat and release must present the current epoch. A worker id is not a
  fence by itself: a worker that restarts under the same id and re-claims a
  trial would otherwise let its old incarnation extend the new lease.
- Reaper. Expired leases are requeued, or marked `failed` with `last_error`
  after `max_attempts`.
- Lease length depends on the workload. The chaos demo uses 6 s leases to show
  fast recovery. Benchmark trials hold a worker for minutes, and a worker
  thread streaming a large image-build log can delay the heartbeat loop past
  6 s. That is still safe (the trial is reaped, run again, and the ledger keeps
  one result), but it wastes work, so audit workers default to 60 s leases
  with 5 s heartbeats.
- Ledger. `results` has `trial_id` as its primary key and every submission is
  `INSERT ... ON CONFLICT DO NOTHING`. Execution can happen many times and one
  result counts. Submissions from superseded leases are flagged
  `stale_submission`.
- Provenance. Every state change and its event commit in one transaction.

`core.invariants.verify_invariants()` checks, in SQL over the tables
themselves, that every trial has one result or is `failed`, that results
reconcile one to one with `result_accepted` events, and that claims reconcile
with `claimed` events. It does not check that a trial executed only once,
which crash-stop workers and external side effects make impossible, or that a
verdict is correct, which is what the audits are for.

`tests/test_queue.py` covers 32 concurrent claimers on 4 pools, lease expiry
with real sleeping, fencing on a same-id re-claim, zombie submissions,
exhaustion, fairness, priority, and query plans on 20k experiments.
`tests/test_fault_injection.py` runs 300 trials against 16 simulated workers
with seeded random stalls, crashes, double and late submits, checking the
invariants throughout. `breakwater chaos` does the same with real processes:
one worker gets SIGKILL, another SIGSTOP and SIGCONT.

### Content-addressed trial ids

A diff cell is `td/<runtime>/<verifier digest>/<bundle digest>/r<k>`. The
ledger holds one result per id, so:

- running a diff again costs nothing, because stored cells are reused;
- diffing a third version reuses every cell of the base version;
- adding one fixture to a finished diff runs only that fixture's cells;
- two machines asked the same question compute it once.

ComputeEval's ids work the same way
(`<runtime>/<kind>/<problem>/p<problem digest>/s<solution digest>/<sanitizer>/r<k>`),
which is why an interrupted audit resumes instead of starting over.

## 3. The shared audit lifecycle

Every audit, for every benchmark, goes through the same steps, and the code
for each lives once in `breakwater.audit`:

| step | module | what it does |
|---|---|---|
| start | `session` | connect to Postgres, run the lease reaper, start local workers if asked |
| run trials | `ledger` | enqueue an experiment, wait for its trials, read the rows back |
| order the work | `stages` | named stages, `--stages` selection, background stages and barriers |
| record | `runs` | the run directory: `run.json`, `findings.json`, `report.md`, `receipts/` |
| prove | `receipts` | one replayable file per finding |

`breakwater audit -b NAME` creates the run, calls the adapter's `prepare`,
opens a session, calls its `audit`, then its `finish` and `report`. The
default `audit` is the falsification audit over whatever `load` returned. An
adapter with different needs overrides `audit` and builds its stages from the
same modules. ComputeEval does this: its stages are in
`adapters/computeeval/pipeline.py`, and they submit, wait and resume through
`ledger` and `stages` like everything else.

### The falsification audit

`audit/falsify/` treats one verifier version as the system under test. Each
finding names the property it violates (`audit/findings.py`):

| stage | what it runs | finds |
|---|---|---|
| baseline | the reference, 3 times (10 if verdicts differ) | reference rejected, verifier crash |
| degenerates | task-ignorant solutions: constants, echo, no-op, a reader of leaked files | trivial solutions accepted, answer leakage |
| attribution | the same outputs verified again | nondeterministic verifier vs nondeterministic execution |
| environment | the same outputs under other hash seeds, time zones, locales | verdict depends on the environment |
| isolation | one case alone, and the cases reversed | verdict depends on what ran before |
| equivalence | outputs perturbed within the task's declared tolerance | correct outputs rejected |
| discrimination | AST mutants of the reference, with a search for an input that tells them apart | tests too shallow to catch a broken solution |

Stages that need a Python oracle or value outputs are skipped for tasks whose
output is a container state. The task's `capabilities` field says which apply.

### The verifier diff

`audit/diff/` judges a fixed corpus of outputs with two versions of a
verifier. It is written against a small interface (`audit/diff/format.py`),
so a benchmark other than Harbor can use it by providing a format object.

```mermaid
flowchart TB
  A["task @ base ref"] --> S["solve reference and no-op once<br/>(base environment)"]
  S --> C["corpus: reference / no-op / degenerate /<br/>drop or revert a path / drop a file / AST edits /<br/>fixtures (patches) / imported Harbor trials"]
  C --> M["matrix: every bundle x {base, head} x R<br/>(interleaved per bundle)"]
  A2["task @ head ref"] --> M
  M --> T{"verdicts differ?<br/>(across or within versions)"}
  T -- yes --> U["top up to M runs per side"]
  T -- no --> K
  U --> K["classify against the expected verdict<br/>attribute to checks, margin CIs"]
  K --> R["report.md / trustdiff.json /<br/>receipts and bundle tars"]
```

| bundle kind | expected | a change means |
|---|---|---|
| reference, AST identity control | pass | fails: `false_fail_introduced` |
| no-op, degenerate (empty, truncated, digit-rotated outputs) | fail | passes: `false_pass_introduced` |
| mutant (one path dropped or reverted, one file dropped, one AST edit) | unknown | rejected before, passes now: `strictness_regression`; passes in both: `survives_both` (a candidate test gap) |
| fixture | as declared | as above |

Statistics are in `audit/stats.py` and have no dependencies: Wilson intervals
per arm, a two-sided Fisher exact test between arms, a seeded bootstrap
confidence interval on the ratio of medians for any numeric margin
(`--metric NAME=REGEX` over test stdout, plus every numeric leaf of
RewardKit's `reward-details.json`), and verifier wall time. A change is called
deterministic only with at least 5 agreeing runs per side (all against none at
5 per side gives Fisher p of about 0.008).

The corpus is built from mutants because regrading recorded agent trials
(Terminal-Bench's `/regrade`, community regrades) can only show old passes
that now fail. A verifier change that weakens a check produces new false
passes, and those only show up on inputs that should fail.

## 4. Runs and receipts

A run directory holds everything a reader needs to check a claim:

```
runs/<benchmark>/<run-id>/
  run.json        benchmark, method, arguments, pinned inputs, start and end
  findings.json   one record per finding: id, task, class, severity, claim, receipt
  report.md
  receipts/       one file per finding
  bundles/        for a diff: the exact bytes behind each reported change
```

A diff receipt carries the claim, both task versions (repo, commit, verifier
digest), the observed verdict vectors, and the outcome a replay should have.
`breakwater replay ID` materializes both versions from git, checks the
verifier digests, runs both verifiers on the bundle, and says whether each
verdict reproduced. An audit receipt carries the trials to re-run and the
outcome each should have.

Receipts that turned out to describe a limitation of the harness are kept in
`studies/terminal-bench-classic/quarantine/`. Replaying one says that it
reproduces harness behaviour, not a violation.

Tool output goes to `runs/`, which is not committed. A run that is published
is copied into `studies/`.

## 5. What has been run on this layout

The package was split into these layers on 2026-12-03. Module paths, entry
points and output locations changed. Trial ids did not, so stored results
are still found. The published studies were measured before the split; this
is what has been exercised since, and what has not.

| path | state | how |
|---|---|---|
| queue, workers, API, storage | run | the test suite against Postgres; `breakwater chaos` (136 of 136 results, 6 requeues, none lost or duplicated) |
| REAPI v2 execution backend (`rust/`, `core/reapi.py`) | run | Rust workspace tests on macOS and Linux 7.0 (`bw-cas`, `bw-sandbox`, `bw-scheduler`, `bw-reapi`), `tests/test_reapi_executor.py`, full 17-task `builtin` audit (`--executor reapi`: 7/7 planted flaws, 0 missed), Buck2 remote builds (`examples/buck2-firmware/`), and 100k-action fault campaign ([`docs/reapi-backend.md`](reapi-backend.md), [`studies/reapi/README.md`](../studies/reapi/README.md)) |
| falsification audit | run | `breakwater audit` on the built-in suite: 7 of 7 planted flaws, the same classes as `studies/builtin-suite/audit.json`; findings replay by id |
| adding a benchmark | run | the example in [adding-a-benchmark.md](adding-a-benchmark.md), installed as its own package into a clean environment next to a built wheel, then checked and audited |
| Harbor task parsing | run | `breakwater tasks` on Terminal-Bench v4.0.0: 52 supported, 11 multi-service, 3 GPU |
| verifier diff, planning and reporting | compared with the old code | on 66 task pairs under three configurations the old and new engines plan identical experiments, trial ids and specs, and from identical queue results they write the same `trustdiff.json`, receipts and bundles. 19 published diffs re-render to the same classes and receipts |
| verifier diff, executing trials | not run | no Terminal-Bench image has been built or verified through the new module paths. An attempt on one task was stopped when its image builds filled the disk of the machine at hand |
| `breakwater nightly` | not run | the three Argo command lines and the GitHub Action's diff command parse; the phases themselves were read, not executed |
| ComputeEval on a GPU host (`--ssh`) | not run | needs a rented GPU. With SSH, Postgres and storage replaced by fakes, the old and new orchestration issue the same remote commands in the same order, the same trial ids and specs, and byte-identical result files. `survey` reproduces 591 problems, 508 runnable, 1,229 mutants; `barriers --rescore` reproduces the published table |
| Helm chart, Terraform, Argo workflow | not deployed | the chart lints and renders with the new entry points (`python -m breakwater.core.api`, `.worker`, `.setup`). The image was not rebuilt and nothing was applied to a cluster. The Kubernetes and EKS results in `studies/queue/k8s/` are from the earlier layout |

The first run of any "not run" path should be treated as a test of the port,
not as a measurement.
