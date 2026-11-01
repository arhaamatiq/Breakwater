# Verifier Trust Diff

- **base** `origin/main` (4031b48384a5)
- **head** `origin/main` (4031b48384a5)
- repeats 1 per version, contested bundles topped up to 1; outputs solved under `base`; network: task policy
- run `td-20261031-165144-839d` generated 2026-10-31T16:59:59-0700

Every bundle is a fixed set of artifact bytes. Both verifier versions judge the same bytes; the verdict is the task's reward exactly as Harbor records it.

## Summary

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| glycan-ms2-elucidation | 34 | PASS→PASS | error_both×6, false_pass_both×5 |  |
| fin-saccr-rwa | 32 | PASS→PASS | error_both×4, false_pass_both×3 |  |

## Changes

### [HIGH] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::nul_bytes` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--false_pass_both--e7ce4181.json`

### [HIGH] fin-saccr-rwa: `malformed::/app/output/sa_ccr_workings.xlsx::bom_prefix` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--false_pass_both--37aa475b.json`

### [HIGH] fin-saccr-rwa: `malformed::/app/output/sa_ccr_workings.xlsx::invalid_utf8` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--false_pass_both--1c674176.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::bom_prefix` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--1d3673bf.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::nul_bytes` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--b4d66837.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::oversized_field` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--519f0bfa.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::bom_prefix` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--0f943920.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::invalid_utf8` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass · head: 1/1 pass · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--15856d41.json`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::long_line` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--error_both--5e940e49.json`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::oversized_field` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--error_both--5c8bd1b2.json`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/output/sa_ccr_results.csv::long_line` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--error_both--761c4159.json`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/output/sa_ccr_results.csv::oversized_field` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/fin-saccr-rwa--error_both--30913f66.json`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::empty` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--error_both--8bd9149a.json`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::first_byte` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--error_both--6a2c73d5.json`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::long_line` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--error_both--2215b0f0.json`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::nul_bytes` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--error_both--3000b3c1.json`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::random_bytes` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--error_both--1bdfe4bf.json`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::truncated_half` — error_both

no reward under either version — check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) · head: 0/1 pass, 1 err (no_reward) · Fisher p = 1.0000

Replay: `breakwater replay receipts/glycan-ms2-elucidation--error_both--7c59da90.json`

