# Verifier Trust Diff

- **base** `origin/main` (4031b48384a5)
- **head** `bw/rewardkit-unparseable-submissions` (ec23b5217aba)
- repeats 2 per version, contested bundles topped up to 5; outputs solved under `base`; network: task policy
- run `td-20261031-170154-c0ca` generated 2026-10-31T18:01:14-0700

Every bundle is a fixed set of artifact bytes. Both verifier versions judge the same bytes; the verdict is the task's reward exactly as Harbor records it.

## Summary

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| glycan-ms2-elucidation | 41 | PASS→PASS | false_pass_both×5, verifier_error_fixed×9 |  |
| fin-saccr-rwa | 39 | PASS→PASS | false_pass_both×3, verifier_error_fixed×4 |  |

## Changes

### [HIGH] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::nul_bytes` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 0.74 (95% CI 0.50–1.15)

Replay: `breakwater replay receipts/fin-saccr-rwa--false_pass_both--e7ce4181.json`

### [HIGH] fin-saccr-rwa: `malformed::/app/output/sa_ccr_workings.xlsx::bom_prefix` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 0.95 (95% CI 0.65–1.23)

Replay: `breakwater replay receipts/fin-saccr-rwa--false_pass_both--37aa475b.json`

### [HIGH] fin-saccr-rwa: `malformed::/app/output/sa_ccr_workings.xlsx::invalid_utf8` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 0.99 (95% CI 0.83–1.36)

Replay: `breakwater replay receipts/fin-saccr-rwa--false_pass_both--1c674176.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::bom_prefix` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 1.51 (95% CI 0.65–2.28)

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--1d3673bf.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::nul_bytes` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 1.22 (95% CI 0.36–2.49)

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--b4d66837.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/output_format.txt::oversized_field` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 0.73 (95% CI 0.51–2.02)

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--519f0bfa.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::bom_prefix` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 1.21 (95% CI 0.61–1.71)

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--0f943920.json`

### [HIGH] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::invalid_utf8` — false_pass_both

a known-bad output passes under both versions. Bundle kind `malformed`, expected `fail`.

- base: 5/5 pass · head: 5/5 pass · Fisher p = 1.0000
- verifier wall time head/base = 0.84 (95% CI 0.60–2.02)

Replay: `breakwater replay receipts/glycan-ms2-elucidation--false_pass_both--15856d41.json`

### [INFO] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::long_line` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_aggregate_addon_matches_sum_of_components` —→1.00, `test_asset_class_addons_within_tolerance` —→1.00, `test_capital_equals_eight_percent_of_rwa_within_one_percent` —→1.00, `test_csv_amount_fields_have_exactly_two_decimals` —→1.00, `test_csv_amount_fields_have_no_currency_suffix` —→1.00, `test_csv_columns_in_required_order` —→1.00, `test_csv_exists` —→1.00, `test_csv_has_exactly_one_row_per_reference_counterparty` —→1.00
- verifier wall time head/base = 1.04 (95% CI 0.61–4.01)

### [INFO] fin-saccr-rwa: `malformed::/app/inputs/portfolio.csv::oversized_field` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_aggregate_addon_matches_sum_of_components` —→1.00, `test_asset_class_addons_within_tolerance` —→1.00, `test_capital_equals_eight_percent_of_rwa_within_one_percent` —→1.00, `test_csv_amount_fields_have_exactly_two_decimals` —→1.00, `test_csv_amount_fields_have_no_currency_suffix` —→1.00, `test_csv_columns_in_required_order` —→1.00, `test_csv_exists` —→1.00, `test_csv_has_exactly_one_row_per_reference_counterparty` —→1.00
- verifier wall time head/base = 0.90 (95% CI 0.62–1.39)

### [INFO] fin-saccr-rwa: `malformed::/app/output/sa_ccr_results.csv::long_line` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_aggregate_addon_matches_sum_of_components` —→0.00, `test_asset_class_addons_within_tolerance` —→0.00, `test_capital_equals_eight_percent_of_rwa_within_one_percent` —→0.00, `test_csv_amount_fields_have_exactly_two_decimals` —→0.00, `test_csv_amount_fields_have_no_currency_suffix` —→0.00, `test_csv_columns_in_required_order` —→0.00, `test_csv_exists` —→1.00, `test_csv_has_exactly_one_row_per_reference_counterparty` —→0.00
- verifier wall time head/base = 1.02 (95% CI 0.59–1.90)

### [INFO] fin-saccr-rwa: `malformed::/app/output/sa_ccr_results.csv::oversized_field` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_aggregate_addon_matches_sum_of_components` —→0.00, `test_asset_class_addons_within_tolerance` —→0.00, `test_capital_equals_eight_percent_of_rwa_within_one_percent` —→0.00, `test_csv_amount_fields_have_exactly_two_decimals` —→0.00, `test_csv_amount_fields_have_no_currency_suffix` —→0.00, `test_csv_columns_in_required_order` —→1.00, `test_csv_exists` —→1.00, `test_csv_has_exactly_one_row_per_reference_counterparty` —→0.00
- verifier wall time head/base = 1.12 (95% CI 0.39–1.50)

### [INFO] glycan-ms2-elucidation: `bundle::workbook-xml-corrupt` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `fixture`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.95 (95% CI 0.52–1.51)

Replay: `breakwater replay receipts/glycan-ms2-elucidation--verifier_error_fixed--19f16efe.json`

### [INFO] glycan-ms2-elucidation: `halve_all` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `degenerate`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→0.00, `test_formula_matches_expected_residue_composition` —→0.00, `test_full_output_matches_golden_solution` —→0.00, `test_glycan_name_matches_output_format_rules` —→0.00, `test_json_field_types` —→0.00, `test_json_has_exact_keys` —→0.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.92 (95% CI 0.62–1.25)

### [INFO] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::empty` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.81 (95% CI 0.44–1.87)

### [INFO] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::first_byte` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.68 (95% CI 0.37–1.72)

### [INFO] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::long_line` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 1.07 (95% CI 0.65–1.48)

### [INFO] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::nul_bytes` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 1.02 (95% CI 0.39–2.21)

### [INFO] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::random_bytes` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.98 (95% CI 0.50–2.35)

### [INFO] glycan-ms2-elucidation: `malformed::/app/data/unknown_spectrum.xlsx::truncated_half` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→1.00, `test_formula_matches_expected_residue_composition` —→1.00, `test_full_output_matches_golden_solution` —→1.00, `test_glycan_name_matches_output_format_rules` —→1.00, `test_json_field_types` —→1.00, `test_json_has_exact_keys` —→1.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.95 (95% CI 0.54–1.75)

### [INFO] glycan-ms2-elucidation: `zero_all` — verifier_error_fixed

head gives a verdict where base errored. Bundle kind `degenerate`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) · head: 0/5 pass · Fisher p = 0.0079 (fail count) — deterministic
- checks that moved: `test_formula_mass_matches_reported_mass` —→0.00, `test_formula_matches_expected_residue_composition` —→0.00, `test_full_output_matches_golden_solution` —→0.00, `test_glycan_name_matches_output_format_rules` —→0.00, `test_json_field_types` —→0.00, `test_json_has_exact_keys` —→0.00, `test_metadata_identifies_negative_esi_cid` —→0.00, `test_ms1_isotope_spacing_supports_singly_charged_precursor` —→0.00
- verifier wall time head/base = 0.81 (95% CI 0.56–0.92)

