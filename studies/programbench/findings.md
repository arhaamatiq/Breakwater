# ProgramBench verifier and leaderboard audit

Empirical audit of ProgramBench's behavioral test suites, degenerate-solution filtering, test-registry structure, and published leaderboard scoring across 200 tasks (247,444 active behavioral tests) and 30 published submissions. All numbers below are read from [`probe_audit.json`](probe_audit.json) and [`leaderboard_impact.json`](leaderboard_impact.json).

## Pins

- Benchmark: `facebookresearch/ProgramBench` @ `895f65916bc5ba34a915d36da321fde0301125ad` (2026-10-12, MIT; 200 real tasks + 1 fixture `testorg__calculator`).
- Submissions: `ProgramBench/submissions` @ `0e2d155aed1ce72f55ec9ab357d9b3b17f29f19e` (2026-10-22; 30 published model submissions, 7.4M+ per-test verdicts).

## How ProgramBench filters and scores

ProgramBench evaluates black-box CLI reconstructions against AI-generated pytest behavioral test suites organized into per-task branches (`tests.json`). Across the 200 tasks, 313,289 behavioral tests are declared: **247,444 active** and **65,845 ignored** across six upstream filters (`dummy_pass`: 35,839; `gold_fail`: 31,089; `outcome_dependent_presence`: 483; `slow_or_hang`: 365; `gold_flaky`: 216; `dependency_ignored`: 9; `ignored_manual`: 1).

To screen out vacuous tests (`dummy_pass`), the benchmark runs each test against a single dummy binary that prints `hello world` and exits `0`. Leaderboard scores average per-task pass rates across active tests and also track a Near-Resolved (`>= 95%`) threshold.

## 1. Multi-probe degenerate executable evaluation

A single `echo "hello world"; exit 0` dummy binary catches tests that accept arbitrary exit-0 output, but behavioral CLI suites also test error-handling paths, empty-output edge cases, and passthrough formatting. Breakwater's `programbench` adapter runs a 6-probe battery — keeping `meta_echo_hello` as an exact calibration control alongside five additional stubs (`silent_exit0`, `silent_exit1`, `stderr_error_exit1`, `stderr_usage_exit2`, `cat_stdin`) — while parsing each branch's `eval/run.sh` working directory and pytest target.

Across **22 executed branches (7,516 accepted active tests)**:

- **Calibration control (`meta_echo_hello`)**: **0 / 7,516 (0.00%)** passes, confirming exact harness parity with ProgramBench's existing filter.
- **Additional 5-probe union**: **330 / 7,516 (4.39%)** accepted active tests pass at least one trivial stub across **16 / 22 branches (72.7%)**:
  - `cat_stdin`: **219**
  - `stderr_error_exit1`: **104**
  - `stderr_usage_exit2`: **93**
  - `silent_exit0`: **89**
  - `silent_exit1`: **48**

| task | branch | active tests | `meta_echo_hello` | 5-probe union | share | dominant probe(s) |
|---|---|---:|---:|---:|---:|---|
| `jarun__nnn.cb2c535` | `f269430e2892` | 4 | 0 | 3 | 75.0% | `silent_exit1` (3) |
| `wfxr__csview.8ac4de0` | `a7a2f5f083bf` | 105 | 0 | 69 | 65.7% | `cat_stdin` (63) |
| `riquito__tuc.16fb471` | `e57edf5017f8` | 110 | 0 | 37 | 33.6% | `cat_stdin` (30), `stderr_*` (7) |
| `hairyhenderson__gomplate.05eb3aa` | `3ecb8b8fb58a` | 36 | 0 | 6 | 16.7% | `cat_stdin` (6) |
| `miserlou__loop.209927c` | `2cb9872af9d3` | 137 | 0 | 21 | 15.3% | `cat_stdin` (16), `silent_exit0` (12) |
| `johanneskaufmann__html-to-markdown.3006818` | `0d82cc7b3089` | 333 | 0 | 28 | 8.4% | `cat_stdin` (24), `silent_exit0` (7) |
| `miserlou__loop.209927c` | `edbb61089a1b` | 196 | 0 | 16 | 8.2% | `cat_stdin` (16), `silent_exit0` (14) |
| `hairyhenderson__gomplate.05eb3aa` | `c9670de85f04` | 279 | 0 | 19 | 6.8% | `stderr_*` (11), `cat_stdin` (8) |
| `hairyhenderson__gomplate.05eb3aa` | `8c56af240bad` | 791 | 0 | 46 | 5.8% | `stderr_error_exit1` (25), `cat_stdin` (21) |
| `tinycc__tinycc.9b8765d` | `008e5eb37c59` | 742 | 0 | 38 | 5.1% | `stderr_error_exit1` (30), `silent_exit1` (11) |
| `luajit__luajit.a553b3d` | `179f5c5f1982` | 1,113 | 0 | 27 | 2.4% | `stderr_error_exit1` (16), `cat_stdin` (11) |
| Remaining 11 branches | - | 3,670 | 0 | 20 | 0.5% | `hostctl` (7), `pastel` (6), `code-minimap` (5), `hex` (1), `tokei` (1) |
| **Total (22 branches)** | - | **7,516** | **0** | **330** | **4.39%** | **16 / 22 branches affected** |

### Recurring assertion patterns

Three recurring patterns in AI-generated behavioral assertions account for nearly all 330 residual passes:

- **Substring-only input checks** (`cat_stdin`): tests that assert input tokens appear somewhere in stdout without checking transformation or formatting (e.g. checking CSV column strings without verifying table layout, passing `cat` on 63 / 105 tests in `csview`).
- **Vacuous or upper-bounded stdout assertions** (`silent_exit0`): checks such as `len(stdout) <= 10` or `for line in stdout.splitlines(): ...` loops that succeed trivially on empty output.
- **Tautological error-path assertions** (`silent_exit1`, `stderr_*`): checks that assert only `rc != 0` or `b"usage" in stderr or rc != 0`, passing any stub that exits non-zero.

### Effect on published model scores

Across all 30 published submissions, models achieve a **median 89.39% pass rate** (range 30.00%–99.70%) on these 330 residual tests. On high-exposure tasks, excluding just the degenerate-passing tests shifts single-task scores substantially: on `wfxr__csview.8ac4de0`, removing the 69 residual tests reduces `gpt-5-4-mini` by **-13.47 pp** (`48.06% -> 34.59%`), `gemini-3-flash` by **-3.66 pp** (`82.99% -> 79.32%`), and `gpt-5-4` by **-2.57 pp** (`88.66% -> 86.09%`).

## 2. Test-registry structure and construct validity

Surveying all 200 `tests.json` registries (`breakwater programbench survey`) highlights two structural properties:

- **Registry hygiene**: **74 active branches** contribute zero active tests (26 with empty `"tests": []` and 48 where 100% of declared tests are ignored), alongside **24 malformed test IDs** (20 crashed `pytest-xdist` worker names `gw15..gw52` and 4 `pytest.internal` entries).
- **Crash-replication assertions**: **122 active tests** contain `panic` in their test name. Cross-checking all 30 published submissions shows active behavioral tests that require replicating an accidental runtime panic in the reference binary rather than returning a clean error exit — producing **0 / 29** or **0 / 30** pass rates across every evaluated model (e.g. `dutree`, `lightningcss`, and `gomplate` panic tests, blocking top models sitting at `>= 98%`).

## 3. Canonical denominator reconciliation across published submissions

Reconciling all 30 published `_stats/score.json` files against each task's canonical active test set from `tests.json` (`breakwater programbench leaderboard-audit`) shows how denominator drift between submission time and canonical registries affects aggregate rankings:

| model | published rank -> canonical rank | published mean -> canonical mean (delta) | missing active | ignored scored | Near-Resolved (`>= 95%`) flips |
|---|---:|---:|---:|---:|---|
| `20260918_mini-v2.4.5_muse-spark-1.3-max` | #8 -> #7 (+1) | 70.76% -> 70.76% (+0.000 pp) | 0 | 0 | 0 |
| `20260717_mini-v2.4.5_opus-4.8-xhigh` | #7 -> #8 (-1) | 70.86% -> 70.50% (-0.361 pp) | 920 | 0 | 1 (`wrapcheck`: 99.78% -> 93.33%) |
| `20260508_mini-v2.2.6_gpt-5-5-xhigh` | #10 -> #9 (+1) | 69.83% -> 69.90% (+0.061 pp) | 0 | 273 | 0 |
| `20260802_mini-v2.4.2_gpt-5-6-sol-xhigh` | #9 -> #10 (-1) | 69.89% -> 69.89% (+0.000 pp) | 0 | 0 | 0 |
| `20260717_mini-v2.4.5_glm-5.2` | #13 -> #13 | 64.92% -> 64.59% (-0.321 pp) | 920 | 0 | 2 (`jot`: 95.30% -> 94.28%; `pingu`: 95.43% -> 93.92%) |

In total, evaluating every submission against the canonical active denominator produces **2 rank swaps** (`#7 <-> #8` and `#9 <-> #10`) and **3 Near-Resolved threshold flips**, while earlier April 2026 submissions show larger single-task denominator gaps (e.g. 621 missing active tests on `gittype` and 262–279 scored tests that were later marked ignored).

## Reproducing

```bash
breakwater programbench survey /path/to/ProgramBench
breakwater programbench probe-audit /path/to/extracted-branches --tasks /path/to/ProgramBench
breakwater programbench leaderboard-audit /path/to/ProgramBench-submissions --tasks /path/to/ProgramBench
```
