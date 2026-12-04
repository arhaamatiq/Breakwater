# PR #2300: attributing the regraded score changes

[#2300](https://github.com/harbor-framework/terminal-bench/pull/2300) ("Migrate
18 task verifiers to RewardKit Workers", merged 2026-10-22) moved submitted-code
execution in 18 verifiers behind RewardKit's `Worker` isolation boundary. Its
historical regrade (1,792 leaderboard trials) reported 26 changed rewards
(v21 ^5) and stated that the changes "have not been attributed with
matched-main controls, so this PR does not claim clean score parity".

## The changes, by mechanism

From the PR's regrade report (per-trial verdicts by the hosted LLM reviewer):

| task | changed | direction | reviewer's reading |
|---|---:|---|---|
| vf2-speedup-networkx | 14 | v | Worker RPC overhead lowers the measured speedup below the unchanged 5,000x threshold |
| react-lead-form | 2 | v | `npm test` / `npm run submit` inside the Worker sandbox |
| wal-recovery-ordering | 3 | v2 ^1 | concurrent durable-prefix checks |
| retro-console-soc | 2 | v1 ^1 | 120 s build timeout now includes Worker overhead; ^ explained by ~10x faster build tools between runs |
| nextjs-performance | 2 | ^ | Playwright page-load / timing assertions |
| distributed-dedup | 1 | v | `test_submission_latency_within_budget` flipped on identical code |
| ks-solver-cpp | 1 | v | relative MSE 0.348 vs 1e-7 tolerance, not explained by the diff |
| jax-speedrun-gpu | 1 | ^ | fork-based isolation replaced (expected) |

20 of 26 involve a **timing or wall-clock budget** (speedup threshold, latency
budget, build timeout, Playwright waits). Those are exactly the checks where a
single regrade of a single recorded trial cannot separate "the new verifier
measures differently" from "this run was slow".

## What controlled re-measurement adds

Breakwater judges the same output bytes with both verifier versions, several
times, interleaving the arms, and compares the *measured margin*, not just the
verdict:

### VF2 on an idle host, three verifier versions, same reference bytes

Environment and solution are byte-identical across the three versions, so one
reference bundle was judged by three verifiers, 8 interleaved runs each
(`studies/terminal-bench/diff/vf2-idle/`):

| verifier | measured geomean speedup (8 runs) | median | verdict | verifier wall time |
|---|---|---:|---|---:|
| pre-#2300 `2347edec` (task 3.0.5) | 9,668-16,204x | 13,947x | **pass 8/8** | 28 s |
| #2300 `985ba26b` (task 3.1.0) | 2,203-2,954x | 2,426x | **fail 8/8** | 43 s |
| main `06a92e79` (task 3.2.0, after #1862) | 2,588-4,227x | 3,170x | **fail 8/8** | 189 s |

- pre-#2300 -> #2300: speedup ratio **0.174** (95% CI 0.152-0.231, Mann-Whitney
  p = 0.0009). The threshold is unchanged at 5,000x; the *measurement* fell
  ~83%. Any solution that measured below ~29,000x before #2300 on this host is
  pushed under the threshold - consistent with all 14 historical VF2 drops
  being one deterministic shift rather than agent noise.
- #2300 -> main: ratio **1.31** (95% CI 1.06-1.58, p = 0.007). #1862's
  hardening recovers part of the loss but the verifier now runs 4.3x longer,
  and on this host the task's own reference still fails main.
- The verdict is host-dependent by construction (an absolute speedup
  threshold); northset measured ~15kx for the reference on main on a faster
  host. The head/base *ratio* on identical bytes is what transfers.

An earlier run of the same pre-#2300 vs #2300 comparison on a heavily loaded
host gave ratio 0.18 (95% CI 0.11-0.22) - the shift is stable across load.

### ks-solver-cpp (linux/amd64)

| verifier | relative MSE of the reference (5 runs each) | verdict |
|---|---|---|
| pre-#2300 | 1.5118 x 1e-8 (bit-identical every run) | pass 5/5 |
| #2300 | 1.5118 x 1e-8 (bit-identical every run) | pass 5/5 |

#2300 does not change how KS judges the reference, so the single historical
KS drop (MSE 0.348) is specific to that agent's output, not a verifier shift.

## What is already known

- northset (AysajanE) measured that VF2's Worker transport overhead makes the
  harness understate honest speedup by about 3.2x on main
  ([#2135 comment](https://github.com/harbor-framework/terminal-bench/issues/2135)),
  and ran matched v4.0.0 controls over the 4.1 changes
  ([#2256](https://github.com/harbor-framework/terminal-bench/issues/2256)).
- html-js-filter's page-load regression from #2297 was reverted in #2471.

Breakwater's numbers below are independent measurements on a different host;
absolute speedups are host-dependent, the head/base ratio is the quantity of
interest.

## Limits

The 26 historical trials themselves are on Harbor Hub and need an
authenticated `harbor trial download`; with them, `breakwater diff --import
TASK:DIR` judges each recorded output under both versions with repeats.
