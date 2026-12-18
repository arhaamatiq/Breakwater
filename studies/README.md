# Studies

Published results, with the evidence behind them. Every number in the
top-level README comes from a file under this directory.

Tools write to `runs/`, which is not committed. A run is copied here when it
is published. Console and worker logs stay local; the numbers come from the
result files.

| study | benchmark | what is here |
|---|---|---|
| [`terminal-bench/`](terminal-bench/) | Terminal-Bench 4 (Harbor) | verifier diffs, conformance against official Harbor, write-ups, fixtures, overlap index |
| [`e2e-swe/`](e2e-swe/findings.md) | E2E-SWE (Harbor) | 186-task static verifier census across 11 languages |
| [`programbench/`](programbench/findings.md) | ProgramBench | 6-probe degenerate executable study, test-registry survey, 30-model leaderboard reconciliation |
| [`gaia2/`](gaia2/findings.md) | Gaia2 / ARE | 160-scenario live trajectory DAG mutation audit |
| [`computeeval/`](computeeval/ce-2026-2/findings.md) | NVIDIA ComputeEval 2026-2 | grader audit: mutants, oracle confirmation, stability |
| [`humaneval/`](humaneval/) | HumanEval | falsification audit results and receipts |
| [`terminal-bench-classic/`](terminal-bench-classic/) | Terminal-Bench classic | planted-flaw receipts, and the quarantine of harness false positives |
| [`builtin-suite/`](builtin-suite/) | built-in suite | audit of the planted-flaw tasks |
| [`queue/`](queue/k8s/README.md) | none: the queue itself | chaos demo, Kubernetes failure campaigns and scaling sweeps |
| [`reapi/`](reapi/README.md) | REAPI v2 execution engine | `docker` vs `reapi` audit comparison, Linux OverlayFS/`setns` staging, Buck2 firmware vs NativeLink, 100k-action fault campaign |

## terminal-bench/

`diff/` holds one directory per verifier diff. Each has `report.md`,
`trustdiff.json` (every cell's verdict, per-check vectors, margins, wall
times), `receipts/`, and the `bundles/` behind every reported change.
`diff/summary.md` aggregates them.

| run | question | versions |
|---|---|---|
| `tb-v4.0.0-vs-main/` | did any verdict move between Terminal-Bench 4.0 and main? Mechanical corpus: reference, no-op, degenerate, path/file/AST mutants | v4.0.0 -> main `06a92e79` |
| `glycan-ms2-elucidation/`, `fin-saccr-rwa/`, `rewardkit-2287/`, `gsea-proteomics-amd64/` | RewardKit `SUBMISSION_ERRORS` allowlists (PR #2287) on malformed outputs | v4.0.0 -> main |
| `batched-eval-parity/` | stop string at offset 0 (fixture) plus the full corpus | v4.0.0 -> main |
| `reference-changes/` | tasks whose reference solution changed (music-harmony, telecom-entity-resolution) | v4.0.0 -> main |
| `pr-1965-biped/` | does PR #1965 move the verdict it documents, and only that one? | main -> PR head |
| `pr-2300-margins/`, `pr-2300-ks/` | PR #2300's effect on measured margins (VF2 speedup, KS relative MSE) on identical bytes | pre-#2300 -> #2300 |
| `vf2-idle/` | VF2 speedup across pre-#2300, #2300 and main on an otherwise idle host | three versions |
| `v1-rejudge/` | the September "survivors" from the first runtime, judged again under the current one | v4.0.0 |

Also here:

| path | what |
|---|---|
| `findings/` | write-ups: what was observed, on which versions and bytes, how to reproduce it |
| `fixtures/` | hand-written diff inputs the write-ups cite |
| `conformance/` | Breakwater against official Harbor (`harbor run`, `harbor trial regrade`) on identical bytes |
| `known-findings/` | overlap index of every public Terminal-Bench 4.x verifier finding (Tokenless, Preference Model, northset, GitHub issues) |
| `upstream-prs/` | patches and evidence prepared for upstream |
| `v1-runtime/` | September runs on the first runtime. `scripts/legacy/README.md` lists its fidelity gaps. Superseded wherever something was measured again |

## Replaying

Receipts under `studies/` are found by id like any other:

```bash
breakwater replay <finding-id>                          # from findings.json or a report
breakwater replay studies/builtin-suite/receipts/leaky_lookup--ANSWER_LEAKAGE.json
breakwater replay <diff-finding-id> --repo path/to/terminal-bench
```

A diff receipt needs a clone of the benchmark repository to materialize the
two task versions. ComputeEval findings need a GPU host and the dataset, see
`deploy/computeeval/README.md`.
