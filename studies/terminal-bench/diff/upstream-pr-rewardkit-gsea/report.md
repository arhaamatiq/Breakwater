# Verifier diff

- base: `origin/main` (4031b48384a5)
- head: `bw/rewardkit-unparseable-submissions` (ec23b5217aba)
- repeats 2 per version, contested bundles topped up to 5; outputs solved under `base`; network: task policy
- run `td-20261031-170505-b85e` generated 2026-10-31T17:59:12-0700

Every bundle is a fixed set of artifact bytes. Both verifier versions judge the same bytes; the verdict is the task's reward exactly as Harbor records it.

## Summary

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| gsea-proteomics | 38 | PASS->PASS | verifier_error_fixed (4) |  |

## Changes

### [INFO] gsea-proteomics: `malformed::/results/gsea_stats.tsv::long_line` - verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) / head: 0/5 pass / Fisher p = 0.0079 (fail count), deterministic
- checks that moved: `test_borderline_groups_nom_p` -->0.00, `test_csv_has_negative_correlation_header` -->1.00, `test_csv_has_positive_correlation_header` -->1.00, `test_csv_is_parseable` -->1.00, `test_de_gene_set_size` -->0.00, `test_entries_follow_naming_convention` -->1.00, `test_leading_edge_intersection` -->1.00, `test_leading_edge_size_per_group` -->0.00
- verifier wall time head/base = 0.95 (95% CI 0.58 to 1.68)

### [INFO] gsea-proteomics: `malformed::/results/gsea_stats.tsv::oversized_field` - verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) / head: 0/5 pass / Fisher p = 0.0079 (fail count), deterministic
- checks that moved: `test_borderline_groups_nom_p` -->0.00, `test_csv_has_negative_correlation_header` -->1.00, `test_csv_has_positive_correlation_header` -->1.00, `test_csv_is_parseable` -->1.00, `test_de_gene_set_size` -->0.00, `test_entries_follow_naming_convention` -->1.00, `test_leading_edge_intersection` -->1.00, `test_leading_edge_size_per_group` -->0.00
- verifier wall time head/base = 1.09 (95% CI 0.60 to 1.90)

### [INFO] gsea-proteomics: `malformed::/results/output.csv::long_line` - verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) / head: 0/5 pass / Fisher p = 0.0079 (fail count), deterministic
- checks that moved: `test_borderline_groups_nom_p` -->1.00, `test_csv_has_negative_correlation_header` -->0.00, `test_csv_has_positive_correlation_header` -->0.00, `test_csv_is_parseable` -->0.00, `test_de_gene_set_size` -->1.00, `test_entries_follow_naming_convention` -->0.00, `test_leading_edge_intersection` -->1.00, `test_leading_edge_size_per_group` -->1.00
- verifier wall time head/base = 0.87 (95% CI 0.71 to 1.30)

### [INFO] gsea-proteomics: `malformed::/results/output.csv::oversized_field` - verifier_error_fixed

head gives a verdict where base errored. Bundle kind `malformed`, expected `fail`.

- base: 0/5 pass, 5 err (no_reward) / head: 0/5 pass / Fisher p = 0.0079 (fail count), deterministic
- checks that moved: `test_borderline_groups_nom_p` -->1.00, `test_csv_has_negative_correlation_header` -->1.00, `test_csv_has_positive_correlation_header` -->1.00, `test_csv_is_parseable` -->0.00, `test_de_gene_set_size` -->1.00, `test_entries_follow_naming_convention` -->0.00, `test_leading_edge_intersection` -->1.00, `test_leading_edge_size_per_group` -->1.00
- verifier wall time head/base = 0.73 (95% CI 0.62 to 1.40)

