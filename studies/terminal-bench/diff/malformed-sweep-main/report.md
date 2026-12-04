# Verifier diff

- base: `origin/main` (4031b48384a5)
- head: `origin/main` (4031b48384a5)
- repeats 1 per version, contested bundles topped up to 1; outputs solved under `base`; network: task policy
- run `td-20261031-165144-839d` generated 2026-10-31T16:59:59-0700

Every bundle is a fixed set of artifact bytes. Both verifier versions judge the same bytes; the verdict is the task's reward exactly as Harbor records it.

## Summary

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| glycan-ms2-elucidation | 34 | PASS->PASS | error_both (6), false_pass_both (5) |  |
| fin-saccr-rwa | 32 | PASS->PASS | error_both (4), false_pass_both (3) |  |

## Changes

### [HIGH] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::nul_bytes` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay 2a9dd735b8c8`

### [HIGH] fin-saccr-rwa: `malformed::/app/output/sa_ccr_workings.xlsx::bom_prefix` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay edd7857ed17d`

### [HIGH] fin-saccr-rwa: `malformed::/app/output/sa_ccr_workings.xlsx::invalid_utf8` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay ecef6728af35`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::bom_prefix` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay bac064936aa5`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::nul_bytes` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay 1dbf0ac8c1dc`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::oversized_field` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay 865c8f9d1be4`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::bom_prefix` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay a36b58fd7b64`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::invalid_utf8` - false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 1/1 pass / head: 1/1 pass / Fisher p = 1.0000

Replay: `breakwater replay 9cd86c4847e2`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::long_line` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 37d852f5f85f`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::oversized_field` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay f940aeb9cc76`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/output/sa_ccr_results.csv::long_line` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 961c75f0ae23`

### [MEDIUM] fin-saccr-rwa: `malformed::/app/output/sa_ccr_results.csv::oversized_field` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 0187e8473cd7`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::empty` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay d9774ed17894`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::first_byte` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 4c5719363ec3`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::long_line` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 33d03e1548fc`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::nul_bytes` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 80badeddbcae`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::random_bytes` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay fadec1684339`

### [MEDIUM] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::truncated_half` - error_both

no reward under either version - check the harness and platform before reading anything else about this task. Bundle kind `malformed`, expected `fail`.

- base: 0/1 pass, 1 err (no_reward) / head: 0/1 pass, 1 err (no_reward) / Fisher p = 1.0000

Replay: `breakwater replay 2354525ecf8c`

