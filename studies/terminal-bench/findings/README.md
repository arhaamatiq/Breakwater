# Findings

Each write-up states what was observed, on which versions and bytes, how to
reproduce it, and how it relates to prior public reports. Nothing here has
been filed upstream yet.

| finding | kind | status |
|---|---|---|
| [Malformed submissions crash migrated RewardKit verifiers](rewardkit-submission-errors.md) (`glycan-ms2-elucidation`, `fin-saccr-rwa`, `gsea-proteomics`) | verdict-semantics regression introduced by PR #2287 | confirmed on 3/3 exposed tasks (official harness on glycan) |
| [batched-eval-parity never tests a stop string at offset 0](batched-eval-parity-stop-at-offset-0.md) | test-depth gap, present at v4.0.0 and main | mutant survives; divergence witness |
| [PR #2300 shifted VF2's measured speedup on identical code](pr-2300-score-changes.md) | measurement change behind historical score drops | confirmed on this host; related to northset's main-branch measurement |
| [PR #1965 moves exactly the documented verdict](pr-1965-biped-margin.md) | differential evidence for an open upstream fix | confirmed; receipt replays |

## Candidates (not findings)

Mutants that pass both verifier versions are leads until a divergence witness
ties them to the task's own specification and an overlap check clears them:

- `session-window-debug` `gc.py`: `+ retention` -> `- retention` and the
  max-lifetime `or` -> `and` both pass. These independently re-derive gaps
  already reported by Preference Model and Tokenless (#2430, #2334). So the
  mutant corpus does find real holes, and these two are not reported again.
- `embedding-drift-monitor` `distance.py`: removing or weakening the zero-norm
  guard passes; whether the specification constrains zero vectors has not
  been checked.
- `interleaved-vigenere` `cracker.py` (`top_k`, frequency increment) and
  dropped build files (`requirements.txt`, `tsconfig.json`, `__init__.py`,
  `.pyc`) - very likely benign.
