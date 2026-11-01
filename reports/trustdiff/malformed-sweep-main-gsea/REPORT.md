# Verifier Trust Diff

- **base** `origin/main` (4031b48384a5)
- **head** `origin/main` (4031b48384a5)
- repeats 1 per version, contested bundles topped up to 1; outputs solved under `base`; network: task policy
- run `td-20261031-165145-0c61` generated 2026-10-31T17:04:40-0700

Every bundle is a fixed set of artifact bytes. Both verifier versions judge the same bytes; the verdict is the task's reward exactly as Harbor records it.

## Summary

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| gsea-proteomics | 32 | PASS→PASS | error_both×4 |  |

## Changes

### [MEDIUM] gsea-proteomics: `malformed::/results/gsea_stats.tsv::long_line` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/gsea-proteomics--error_both--65ddbfdd.json`

### [MEDIUM] gsea-proteomics: `malformed::/results/gsea_stats.tsv::oversized_field` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/gsea-proteomics--error_both--ed852aeb.json`

### [MEDIUM] gsea-proteomics: `malformed::/results/output.csv::long_line` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/gsea-proteomics--error_both--ed269965.json`

### [MEDIUM] gsea-proteomics: `malformed::/results/output.csv::oversized_field` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/gsea-proteomics--error_both--dc5d095b.json`

