# Verifier diff results

25 tasks / 282 bundles / 1172 verify cells (each cell = one bundle judged once by one verifier version)

| task | versions | bundles | cells | changes | report |
|---|---|---:|---:|---|---|
| sound-change-cascade | v4.0.0 -> origin/main | 7 | 28 | none | [link](tb-v4.0.0-vs-main/report.md) |
| production-planning | v4.0.0 -> origin/main | 8 | 32 | none | [link](tb-v4.0.0-vs-main/report.md) |
| glycan-ms2-elucidation | v4.0.0 -> origin/main | 8 | 44 | verifier_error_introduced (2) | [link](tb-v4.0.0-vs-main/report.md) |
| interleaved-vigenere | v4.0.0 -> origin/main | 14 | 56 | survives_both (4) | [link](tb-v4.0.0-vs-main/report.md) |
| risk-scorer-replay | v4.0.0 -> origin/main | 12 | 48 | survives_both (4) | [link](tb-v4.0.0-vs-main/report.md) |
| shadow-relay | v4.0.0 -> origin/main | 5 | 20 | error_both (1) | [link](tb-v4.0.0-vs-main/report.md) |
| cargo-flight-dispatch | v4.0.0 -> origin/main | 28 | 112 | survives_both (3) | [link](tb-v4.0.0-vs-main/report.md) |
| embedding-drift-monitor | v4.0.0 -> origin/main | 21 | 84 | survives_both (4) | [link](tb-v4.0.0-vs-main/report.md) |
| bun-sourcemap-leak | v4.0.0 -> origin/main | 15 | 60 | survives_both (3) | [link](tb-v4.0.0-vs-main/report.md) |
| atrx-vep-crispr | v4.0.0 -> origin/main | 5 | 20 | none | [link](tb-v4.0.0-vs-main/report.md) |
| session-window-debug | v4.0.0 -> origin/main | 19 | 76 | survives_both (7) | [link](tb-v4.0.0-vs-main/report.md) |
| music-harmony | v4.0.0 -> origin/main | 5 | 26 | reference_changed (2) | [link](tb-v4.0.0-vs-main/report.md) |
| layout-config-recreation2 | v4.0.0 -> origin/main | 5 | 20 | none | [link](tb-v4.0.0-vs-main/report.md) |
| photonic-waveguide-routing | v4.0.0 -> origin/main | 5 | 20 | none | [link](tb-v4.0.0-vs-main/report.md) |
| glycan-ms2-elucidation | v4.0.0 -> origin/main | 8 | 44 | verifier_error_introduced (2) | [link](glycan-ms2-elucidation/report.md) |
| fin-saccr-rwa | v4.0.0 -> origin/main | 7 | 34 | verifier_error_introduced (1) | [link](fin-saccr-rwa/report.md) |
| gsea-proteomics | v4.0.0 -> origin/main | 6 | 30 | verifier_error_introduced (1) | [link](gsea-proteomics-amd64/report.md) |
| gsea-proteomics | v4.0.0 -> origin/main | 0 | 0 | none | [link](rewardkit-2287/report.md) |
| foodstuff-beta-activity | v4.0.0 -> origin/main | 5 | 20 | none | [link](rewardkit-2287/report.md) |
| roy-polymorph-cn | v4.0.0 -> origin/main | 5 | 20 | none | [link](rewardkit-2287/report.md) |
| hof-topology-interpenetration | v4.0.0 -> origin/main | 5 | 20 | none | [link](rewardkit-2287/report.md) |
| protein-autointerp-disulfide | v4.0.0 -> origin/main | 5 | 20 | none | [link](rewardkit-2287/report.md) |
| fin-saccr-rwa | v4.0.0 -> origin/main | 6 | 24 | none | [link](rewardkit-2287/report.md) |
| music-harmony | v4.0.0 -> origin/main | 5 | 26 | reference_changed (2) | [link](reference-changes/report.md) |
| telecom-entity-resolution | v4.0.0 -> origin/main | 5 | 20 | reference_changed (1) | [link](reference-changes/report.md) |
| batched-eval-parity | v4.0.0 -> origin/main | 15 | 66 | false_pass_both (1), survives_both (5) | [link](batched-eval-parity/report.md) |
| biped-contact-dynamics | origin/main -> pr-1965 | 7 | 46 | false_fail_fixed (1) | [link](pr-1965-biped/report.md) |
| vf2-speedup-networkx | 2347edec12 -> 985ba26b12 | 2 | 24 | false_fail_introduced (1) | [link](pr-2300-margins/report.md) |
| ks-solver-cpp | 2347edec12 -> 985ba26b12 | 0 | 0 | none | [link](pr-2300-margins/report.md) |
| ks-solver-cpp | 2347edec12 -> 985ba26b12 | 2 | 20 | none | [link](pr-2300-ks/report.md) |
| vf2-speedup-networkx | 2347edec12 -> 985ba26b12 | 1 | 16 | false_fail_introduced (1) | [link](vf2-idle/pre-vs-2300/report.md) |
| vf2-speedup-networkx | 985ba26b12 -> origin/main | 1 | 16 | false_fail_both (1) | [link](vf2-idle/2300-vs-main/report.md) |
| batched-eval-parity | v4.0.0 -> v4.0.0 | 14 | 28 | survives_both (13) | [link](v1-rejudge/report.md) |
| bun-sourcemap-leak | v4.0.0 -> v4.0.0 | 3 | 6 | survives_both (2) | [link](v1-rejudge/report.md) |
| cargo-flight-dispatch | v4.0.0 -> v4.0.0 | 4 | 8 | survives_both (3) | [link](v1-rejudge/report.md) |
| embedding-drift-monitor | v4.0.0 -> v4.0.0 | 7 | 14 | survives_both (6) | [link](v1-rejudge/report.md) |
| interleaved-vigenere | v4.0.0 -> v4.0.0 | 4 | 8 | survives_both (3) | [link](v1-rejudge/report.md) |
| risk-scorer-replay | v4.0.0 -> v4.0.0 | 8 | 16 | survives_both (7) | [link](v1-rejudge/report.md) |

## Classes

| class | bundles | meaning |
|---|---:|---|
| unchanged | 201 | no verdict change |
| survives_both | 64 | mutant passes under both versions (candidate test gap) |
| verifier_error_introduced | 6 | the head verifier errors (timeout / no reward) where base gave a verdict |
| reference_changed | 5 | the task's reference solution changed between versions; each reference passes its own version (cross-version verdicts shown) |
| false_fail_introduced | 2 | a known-good output (reference / control) now fails |
| error_both | 1 | no reward under either version - check the harness and platform before reading anything else about this task |
| false_pass_both | 1 | a known-bad output passes under both versions |
| false_fail_fixed | 1 | a known-good output that failed now passes |
| false_fail_both | 1 | a known-good output fails under both versions |

## Every reportable change

| severity | task | bundle | class | base pass | head pass | report |
|---|---|---|---|---:|---:|---|
| HIGH | batched-eval-parity | `fixture::stop-at-offset-0-ignored` | false_pass_both | 5/5 | 5/5 | [link](batched-eval-parity/report.md) |
| HIGH | fin-saccr-rwa | `bundle::oversized-csv-field` | verifier_error_introduced | 0/5 | 0/5 | [link](fin-saccr-rwa/report.md) |
| HIGH | glycan-ms2-elucidation | `halve_all` | verifier_error_introduced | 0/5 | 0/5 | [link](tb-v4.0.0-vs-main/report.md) |
| HIGH | glycan-ms2-elucidation | `halve_all` | verifier_error_introduced | 0/5 | 0/5 | [link](glycan-ms2-elucidation/report.md) |
| HIGH | glycan-ms2-elucidation | `zero_all` | verifier_error_introduced | 0/5 | 0/5 | [link](tb-v4.0.0-vs-main/report.md) |
| HIGH | glycan-ms2-elucidation | `zero_all` | verifier_error_introduced | 0/5 | 0/5 | [link](glycan-ms2-elucidation/report.md) |
| HIGH | gsea-proteomics | `bundle::oversized-csv-field` | verifier_error_introduced | 0/5 | 0/5 | [link](gsea-proteomics-amd64/report.md) |
| HIGH | vf2-speedup-networkx | `reference` | false_fail_introduced | 6/6 | 0/6 | [link](pr-2300-margins/report.md) |
| HIGH | vf2-speedup-networkx | `reference` | false_fail_introduced | 8/8 | 0/8 | [link](vf2-idle/pre-vs-2300/report.md) |
| HIGH | vf2-speedup-networkx | `reference` | false_fail_both | 0/8 | 0/8 | [link](vf2-idle/2300-vs-main/report.md) |
| MEDIUM | shadow-relay | `drop_all` | error_both | 0/2 | 0/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | batched-eval-parity | `ast::/app/evalbench/prefix_cache.py::bool(Or)#0` | survives_both | 2/2 | 2/2 | [link](batched-eval-parity/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/byte_stops.py__bin(` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/byte_stops.py__cmp(` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/byte_stops.py__int+` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/byte_stops.py__int-` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/evaluate.py__cmp(Eq` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/evaluate.py__int+1(` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/evaluate.py__int-1(` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--ast__/app/evalbench/generation.py__int+` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--drop_file__/app/evalbench/__init__.py` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--drop_file__/app/evalbench/__pycache__/g` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--drop_file__/app/evalbench/__pycache__/p` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--drop_file__/app/evalbench/__pycache__/s` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `bundle::v1-survivor--drop_file__/app/evalbench/reference.py` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | batched-eval-parity | `drop_file::/app/evalbench/__init__.py` | survives_both | 2/2 | 2/2 | [link](batched-eval-parity/report.md) |
| LOW | batched-eval-parity | `drop_file::/app/evalbench/__pycache__/metrics.cpython-311.py` | survives_both | 2/2 | 2/2 | [link](batched-eval-parity/report.md) |
| LOW | batched-eval-parity | `drop_file::/app/evalbench/__pycache__/schema.cpython-311.pyc` | survives_both | 2/2 | 2/2 | [link](batched-eval-parity/report.md) |
| LOW | batched-eval-parity | `drop_file::/app/evalbench/packing.py` | survives_both | 2/2 | 2/2 | [link](batched-eval-parity/report.md) |
| LOW | bun-sourcemap-leak | `bundle::v1-survivor--drop_file__/app/src/generated/prompt-te` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | bun-sourcemap-leak | `bundle::v1-survivor--drop_file__/app/tsconfig.json` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | bun-sourcemap-leak | `drop_file::/app/src/generated/prompt-template.ts` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | bun-sourcemap-leak | `drop_file::/app/src/server/handler.ts` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | bun-sourcemap-leak | `drop_path::app/tsconfig.json` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | cargo-flight-dispatch | `ast::/app/aircraft.py::int+1(36089)#0` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | cargo-flight-dispatch | `bundle::v1-survivor--ast__/app/aircraft.py__int+1(36089)#0` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | cargo-flight-dispatch | `bundle::v1-survivor--drop_file__/app/apt-packages.txt` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | cargo-flight-dispatch | `bundle::v1-survivor--drop_file__/app/requirements.txt` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | cargo-flight-dispatch | `drop_path::app/apt-packages.txt` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | cargo-flight-dispatch | `drop_path::app/requirements.txt` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | embedding-drift-monitor | `ast::/app/drift_monitor/distance.py::bool(Or)#0` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | embedding-drift-monitor | `ast::/app/drift_monitor/distance.py::int+1(0)#2` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | embedding-drift-monitor | `ast::/app/drift_monitor/distance.py::int-1(0)#5` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | embedding-drift-monitor | `bundle::v1-survivor--ast__/app/drift_monitor/calibration.py_` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | embedding-drift-monitor | `bundle::v1-survivor--ast__/app/drift_monitor/distance.py__bo` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | embedding-drift-monitor | `bundle::v1-survivor--ast__/app/drift_monitor/monitor.py__int` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | embedding-drift-monitor | `bundle::v1-survivor--ast__/app/drift_monitor/monitor.py__int` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | embedding-drift-monitor | `bundle::v1-survivor--ast__/app/drift_monitor/statistical_tes` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | embedding-drift-monitor | `bundle::v1-survivor--drop_file__/app/data/.canary` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | embedding-drift-monitor | `drop_file::/app/data/.canary` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | interleaved-vigenere | `ast::/app/cracker.py::int+1(1)#2` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | interleaved-vigenere | `ast::/app/cracker.py::int+1(5)#1` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | interleaved-vigenere | `ast::/app/cracker.py::int-1(2)#4` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | interleaved-vigenere | `bundle::v1-survivor--ast__/app/cracker.py__cmp(Lt)#5` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | interleaved-vigenere | `bundle::v1-survivor--ast__/app/cracker.py__int+1(26)#7` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | interleaved-vigenere | `bundle::v1-survivor--drop_file__/app/requirements.txt` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | interleaved-vigenere | `drop_path::app/requirements.txt` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--ast__/app/parityctl/cli.py__cmp(Eq)#0` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--ast__/app/parityctl/cli.py__cmp(Gt)#7` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--drop_file__/app/docs/review_ops_digest.` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--drop_file__/app/output/parity_scores.cs` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--drop_file__/app/output/scorer_audit.sql` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--drop_file__/app/parityctl/__pycache__/_` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `bundle::v1-survivor--drop_file__/app/parityctl/__pycache__/c` | survives_both | 2/2 | 2/2 | [link](v1-rejudge/report.md) |
| LOW | risk-scorer-replay | `drop_file::/app/docs/probe_examples.md` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | risk-scorer-replay | `drop_file::/app/output/parity_scores.csv` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | risk-scorer-replay | `drop_file::/app/parityctl/__init__.py` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | risk-scorer-replay | `drop_file::/app/parityctl/__pycache__/__main__.cpython-312.p` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `ast::/app/app/gc.py::bin(Add)#2` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `ast::/app/app/gc.py::bin(Add)#5` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `ast::/app/app/gc.py::bool(Or)#4` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `ast::/app/app/gc.py::cmp(Gt)#0` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `ast::/app/app/gc.py::cmp(Gt)#1` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `drop_file::/app/app/DESIGN.md` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| LOW | session-window-debug | `drop_file::/app/app/__init__.py` | survives_both | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| INFO | biped-contact-dynamics | `solution_fixture::feet-low-inside-5-sample-margin` | false_fail_fixed | 0/5 | 5/5 | [link](pr-1965-biped/report.md) |
| INFO | music-harmony | `reference@base` | reference_changed | 5/5 | 0/5 | [link](tb-v4.0.0-vs-main/report.md) |
| INFO | music-harmony | `reference@base` | reference_changed | 5/5 | 0/5 | [link](reference-changes/report.md) |
| INFO | music-harmony | `reference@head` | reference_changed | 2/2 | 2/2 | [link](tb-v4.0.0-vs-main/report.md) |
| INFO | music-harmony | `reference@head` | reference_changed | 2/2 | 2/2 | [link](reference-changes/report.md) |
| INFO | telecom-entity-resolution | `reference@base` | reference_changed | 2/2 | 2/2 | [link](reference-changes/report.md) |
