# ComputeEval grader audit - run `ce-2026-2`

Generated 2026-11-29 03:58 PST from 26214 ledger rows.

## Pins

- compute-eval `0970b85c86b5415f9571b69e3b0c92a877b0436a` (tag 2026.2.1)
- dataset `nvidia/compute-eval` @ `60301f090273ee64967105ebb2eb5bad0aed3595`, release 2026-2, problems.jsonl sha256 `323970eaecb8d0a4...`
- image `nvidia/cuda:13.1.0-devel-ubuntu24.04` (`sha256:7f32ae6e575a...`) + Dockerfile.eval layers
- GPU / driver / nvcc: see provenance.json

## Totals

```
{
 "generated": 1229,
 "compiled": 1201,
 "rejected_prebuild": 1,
 "survived": 695,
 "confirmed_wrong": 276,
 "equivalent": 385,
 "precision_only": 6,
 "inconclusive": 28,
 "flaky_ref": 0,
 "flaky_survivors": 3,
 "sanitizer_only_ref": 9,
 "sanitizer_only_survivors": 177,
 "sanitizer_invalid_passed": 19,
 "ref_fail_all": 3,
 "readback_measured": 215,
 "readback_le_16B": 11,
 "readback_le_64B": 52,
 "readback_le_256B": 111,
 "readback_le_1024B": 140,
 "readback_le_4096B": 146,
 "hardcoded_graded": 2,
 "hardcoded_passed_upstream": 2,
 "hardcoded_confirmed_wrong": 2,
 "tests_with_fixed_inputs": 506,
 "problems": 508,
 "ref_20_of_20": 505,
 "ref_not_20": 3,
 "ref_incomplete": 0,
 "problems_with_mutants": 320,
 "problems_with_confirmed": 172
}
```

## By operator

| operator | graded | compiled | survived | confirmed_wrong |
|---|---|---|---|---|
| atomic_plain | 37 | 37 | 6 | 0 |
| block_half | 29 | 29 | 14 | 1 |
| bound_off_by_one | 324 | 324 | 235 | 66 |
| count_minus_one | 258 | 244 | 105 | 75 |
| early_return | 145 | 145 | 57 | 2 |
| float_for_double | 28 | 16 | 15 | 4 |
| grid_half | 29 | 29 | 15 | 1 |
| oob_write | 142 | 141 | 110 | 79 |
| smem_shrink | 21 | 21 | 18 | 0 |
| sync_remove | 142 | 141 | 86 | 37 |
| tail_drop | 74 | 74 | 34 | 11 |

## Per problem (problems with any mutant or any non-clean reference)

| task | group | readback_bytes | ref_pass | ref_pass_isolated | ref_san_pass | ref_san_status | generated | compiled | rejected_prebuild | survived | confirmed_wrong | equivalent | precision_only | inconclusive | flaky_ref | flaky_survivors | sanitizer_only_ref | sanitizer_only_survivors | sanitizer_invalid_passed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| CUDA/151 | cccl | 1224 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/152 | cccl | 70476 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/160 | cccl | 258 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/164 | cccl |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/170 | cccl | 336 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/175 | cccl |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/176 | cccl |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/178 | cccl |  | 20/20 |  | 1/1 | passed:1 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/179 | cccl | 232 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/181 | cccl | 144 | 20/20 |  | 1/1 | passed:1 | 6 | 5 | 0 | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/182 | cccl | 3332056 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/187 | cccl | 26656056 | 20/20 |  | 1/1 | passed:1 | 5 | 4 | 0 | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/188 | cccl |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/192 | cccl | 180 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/196 | cccl | 83848 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/205 | cccl | 128328 | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/228 | cccl | 204 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/31 | cccl |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/32 | cccl |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/33 | cccl |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/34 | cccl |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/51 | cccl |  | 20/20 |  | 2/3 | none:1 passed:2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/68 | cccl |  | 20/20 |  | 0/3 | failed:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| cublas_applications/154 | cublas |  | 20/20 |  | 1/1 | passed:1 | 6 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_applications/155 | cublas | 0 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 5 | 2 | 0 | 0 | 3 | 0 | 0 | 0 | 2 | 0 |
| cublas_applications/159 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_applications/162 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_applications/183 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_applications/184 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_applications/93 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_emulation/0 | cublas | 144 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_emulation/1 | cublas | 144 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/0 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/1 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/10 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/11 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cublas_extensions/12 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/13 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/14 | cublas | 80 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/15 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/16 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/17 | cublas | 56 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/2 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/3 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/4 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/5 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/6 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/7 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/8 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_extensions/9 | cublas | 80 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/0 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/1 | cublas | 0 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/10 | cublas | 80 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/12 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/13 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/2 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/3 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/4 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/5 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/6 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/7 | cublas | 0 | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| cublas_level1/8 | cublas | 80 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/0 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/1 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/10 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/11 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/12 | cublas | 32 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/13 | cublas | 32 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cublas_level2/14 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/15 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/16 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/17 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/18 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/19 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/2 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/20 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/21 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/22 | cublas | 24 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/3 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/4 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/5 | cublas | 72 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/6 | cublas | 72 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/7 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level2/8 | cublas | 56 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cublas_level2/9 | cublas | 56 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cublas_level3/0 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/1 | cublas |  | 20/20 |  | 1/1 | passed:1 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/10 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/11 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/12 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/13 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/14 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/15 | cublas |  | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/2 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/3 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cublas_level3/4 | cublas |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/5 | cublas | 72 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/6 | cublas | 72 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/7 | cublas | 72 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/8 | cublas | 72 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cublas_level3/9 | cublas | 40 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/10 | cuda-kernels | 16392 | 20/20 |  | 0/3 | failed:3 | 12 | 12 | 0 | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| CUDA/100 | cuda-kernels | 352 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 6 | 4 | 1 | 1 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/102 | cuda-kernels | 0 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 0 | 0 | 1 | 0 | 0 | 0 | 2 | 0 |
| CUDA/104 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/105 | cuda-kernels | 8840 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 6 | 2 | 4 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/106 | cuda-kernels | 712 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/107 | cuda-kernels | 1835064 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/109 | cuda-kernels | 672 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/11 | cuda-kernels | 520 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/110 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 4 | 0 |
| CUDA/111 | cuda-kernels | 656 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/112 | cuda-kernels | 420 | 20/20 |  | 1/1 | passed:1 | 10 | 10 | 0 | 7 | 2 | 5 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/113 | cuda-kernels | 1608 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/114 | cuda-kernels | 40388 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/115 | cuda-kernels | 3670128 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/116 | cuda-kernels | 3670072 | 20/20 |  | 3/3 | invalid:1 passed:2 | 5 | 5 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 1 |
| CUDA/117 | cuda-kernels | 480 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/118 | cuda-kernels | 84 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/119 | cuda-kernels | 560 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 8 | 2 | 6 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/12 | cuda-kernels | 40008 | 20/20 |  | 1/1 | passed:1 | 10 | 10 | 0 | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/120 | cuda-kernels | 132 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/121 | cuda-kernels | 18392 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/122 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/123 | cuda-kernels | 412 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/124 | cuda-kernels | 2828 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 6 | 2 | 4 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/125 | cuda-kernels | 84 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/126 | cuda-kernels | 148 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/127 | cuda-kernels | 40 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/128 | cuda-kernels | 96 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 5 | 3 | 2 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/129 | cuda-kernels | 268 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 6 | 2 | 4 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/130 | cuda-kernels | 715968 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/131 | cuda-kernels | 1403960 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 5 | 1 | 3 | 1 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/132 | cuda-kernels | 184 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/133 | cuda-kernels | 876 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/134 | cuda-kernels | 240 | 20/20 |  | 0/3 | failed:3 | 9 | 9 | 0 | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| CUDA/135 | cuda-kernels | 308 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 7 | 1 | 6 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/136 | cuda-kernels | 84 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/137 | cuda-kernels | 140 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 7 | 3 | 4 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/138 | cuda-kernels | 504 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 6 | 2 | 4 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/139 | cuda-kernels | 366 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 8 | 2 | 6 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/14 | cuda-kernels | 67108872 | 20/20 |  | 3/3 | invalid:3 | 9 | 9 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| CUDA/140 | cuda-kernels | 836 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 6 | 1 | 5 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/141 | cuda-kernels | 1403960 | 20/20 |  | 3/3 | passed:3 | 8 | 8 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 1 | 0 | 1 | 0 |
| CUDA/142 | cuda-kernels | 392 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 6 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/143 | cuda-kernels | 1668 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/144 | cuda-kernels | 1403448 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/145 | cuda-kernels | 46156 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/147 | cuda-kernels | 204 | 20/20 |  | 1/1 | passed:1 | 13 | 13 | 0 | 7 | 3 | 4 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/148 | cuda-kernels | 196 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 7 | 3 | 2 | 2 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/15 | cuda-kernels | 48 | 20/20 |  | 1/1 | passed:1 | 11 | 11 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/153 | cuda-kernels | 2588520 | 20/20 |  | 0/3 | failed:3 | 6 | 6 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| CUDA/158 | cuda-kernels | 230 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/163 | cuda-kernels | 840752 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/165 | cuda-kernels | 77780 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/166 | cuda-kernels | 80200 | 20/20 |  | 3/3 | passed:3 | 5 | 5 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/167 | cuda-kernels | 1403448 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/168 | cuda-kernels | 20541496 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 4 | 1 | 3 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/169 | cuda-kernels | 1176 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 6 | 1 | 5 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/17 | cuda-kernels | 36 | 20/20 |  | 3/3 | invalid:1 passed:2 | 6 | 6 | 0 | 4 | 1 | 3 | 0 | 0 | 0 | 1 | 0 | 0 | 1 |
| CUDA/172 | cuda-kernels | 256042656 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| CUDA/173 | cuda-kernels | 42012744 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 4 | 1 | 3 | 0 | 0 | 0 | 1 | 0 | 0 | 0 |
| CUDA/174 | cuda-kernels | 1084456 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/18 | cuda-kernels | 21528 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/185 | cuda-kernels | 20000136 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/189 | cuda-kernels | 2040156 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/190 | cuda-kernels | 17860728 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/191 | cuda-kernels | 1761632 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/193 | cuda-kernels | 1403448 | 20/20 |  | 1/1 | passed:1 | 10 | 10 | 0 | 8 | 2 | 6 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/194 | cuda-kernels | 1403960 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/195 | cuda-kernels | 280056 | 20/20 |  | 1/1 | passed:1 | 12 | 12 | 0 | 7 | 1 | 6 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/197 | cuda-kernels | 7864632 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/198 | cuda-kernels | 448056 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/20 | cuda-kernels | 67108872 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/200 | cuda-kernels | 8760 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/201 | cuda-kernels | 96 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 7 | 4 | 3 | 0 | 0 | 0 | 0 | 0 | 4 | 0 |
| CUDA/203 | cuda-kernels | 136 | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/204 | cuda-kernels | 11005660 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/207 | cuda-kernels | 18875700 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/209 | cuda-kernels | 7311416 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 4 | 0 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/21 | cuda-kernels | 1048592 | 20/20 |  | 0/3 | failed:3 | 11 | 11 | 0 | 11 | 0 | 11 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| CUDA/211 | cuda-kernels | 28412216 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/212 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/215 | cuda-kernels | 8323128 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/216 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/217 | cuda-kernels | 2080824 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/218 | cuda-kernels | 84 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/219 | cuda-kernels | 84 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/22 | cuda-kernels | 3145736 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/220 | cuda-kernels | 5592120 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 5 | 3 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/221 | cuda-kernels | 2400544 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 3 | 2 | 0 | 0 | 1 | 0 | 0 | 0 | 2 | 0 |
| CUDA/222 | cuda-kernels | 520248 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/223 | cuda-kernels | 2000240 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/224 | cuda-kernels | 13310836 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/226 | cuda-kernels | 873784 | 20/20 |  | 1/1 | passed:1 | 12 | 12 | 0 | 9 | 0 | 9 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/227 | cuda-kernels | 7128360 | 20/20 |  | 1/1 | passed:1 | 8 | 8 | 0 | 6 | 0 | 6 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/229 | cuda-kernels | 7224 | 20/20 |  | 1/1 | passed:1 | 13 | 13 | 0 | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/230 | cuda-kernels | 16400056 | 20/20 |  | 1/1 | passed:1 | 10 | 10 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/231 | cuda-kernels | 412132 | 20/20 |  | 1/1 | passed:1 | 10 | 10 | 0 | 5 | 1 | 4 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/25 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/26 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/27 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/28 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/29 | cuda-kernels | 168 | 20/20 |  | 3/3 | invalid:1 passed:2 | 2 | 2 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 |
| CUDA/7 | cuda-kernels | 77514452 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/9 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/90 | cuda-kernels | 108 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 6 | 4 | 2 | 0 | 0 | 0 | 0 | 0 | 4 | 0 |
| CUDA/91 | cuda-kernels | 264 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 4 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/92 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/95 | cuda-kernels | 91 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/96 | cuda-kernels | 0 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | 0 | 0 |
| CUDA/97 | cuda-kernels | 231 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/98 | cuda-kernels | 336 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 4 | 3 | 1 | 0 | 0 | 0 | 0 | 0 | 3 | 0 |
| CUDA/99 | cuda-kernels |  | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/0 | cuda-runtime | 0 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | 0 | 0 |
| CUDA/1 | cuda-runtime | 0 | 20/20 |  | 0/3 | failed:3 | 3 | 3 | 0 | 3 | 0 | 0 | 0 | 3 | 0 | 0 | 1 | 0 | 0 |
| CUDA/101 | cuda-runtime | 336 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 4 | 1 | 3 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/103 | cuda-runtime | 600 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/108 | cuda-runtime | 436 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/13 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/150 | cuda-runtime | 168 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/16 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 10 | 10 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/180 | cuda-runtime | 450156 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/186 | cuda-runtime | 184 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/19 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/199 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/2 | cuda-runtime | 0 | 20/20 |  | 1/1 | passed:1 | 5 | 5 | 0 | 4 | 0 | 0 | 0 | 4 | 0 | 0 | 0 | 0 | 0 |
| CUDA/202 | cuda-runtime | 0 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 4 | 0 | 0 | 0 | 4 | 0 | 0 | 0 | 0 | 0 |
| CUDA/206 | cuda-runtime | 0 | 20/20 |  | 1/1 | passed:1 | 9 | 9 | 0 | 6 | 3 | 0 | 0 | 3 | 0 | 0 | 0 | 2 | 0 |
| CUDA/208 | cuda-runtime | 1600120 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/210 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/213 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/214 | cuda-runtime | 197 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/23 | cuda-runtime | 262152 | 20/20 |  | 1/1 | passed:1 | 12 | 12 | 0 | 7 | 4 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/24 | cuda-runtime | 804 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| CUDA/3 | cuda-runtime | 0 | 20/20 |  | 0/3 | failed:3 | 2 | 2 | 0 | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 1 | 0 | 0 |
| CUDA/30 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/5 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| CUDA/8 | cuda-runtime | 262152 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| CUDA/94 | cuda-runtime |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| cudnn/31 | cudnn |  | 0/20 | 0/3 | 0/3 | none:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cudnn/39 | cudnn | 50200 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cudnn/44 | cudnn | 131080 | 20/20 |  | 1/1 | passed:1 | 12 | 11 | 1 | 5 | 3 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cudnn/59 | cudnn | 4194312 | 20/20 |  | 1/1 | passed:1 | 13 | 13 | 0 | 3 | 0 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cudnn/65 | cudnn | 786456 | 20/20 |  | 1/1 | passed:1 | 13 | 13 | 0 | 5 | 0 | 5 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cudnn/76 | cudnn |  | 0/20 | 0/3 | 0/3 | none:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cudnn/78 | cudnn |  | 0/20 | 0/3 | 0/3 | none:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cudnn/92 | cudnn | 4104 | 20/20 |  | 1/1 | passed:1 | 2 | 1 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cutlass/2 | cutlass |  | 20/20 |  | 0/3 | failed:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| cufft/0 | mathlibs | 136 | 20/20 |  | 1/1 | passed:1 | 7 | 7 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| cufft/1 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cufft/2 | mathlibs | 72 | 20/20 |  | 1/1 | passed:1 | 6 | 6 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cufft/3 | mathlibs | 104 | 20/20 |  | 1/1 | passed:1 | 7 | 5 | 0 | 5 | 2 | 3 | 0 | 0 | 0 | 0 | 0 | 2 | 0 |
| cufft/4 | mathlibs | 136 | 20/20 |  | 1/1 | passed:1 | 8 | 7 | 0 | 6 | 4 | 0 | 2 | 0 | 0 | 0 | 0 | 2 | 0 |
| curand/0 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/1 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/10 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/13 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/16 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/17 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/18 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/2 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/20 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/21 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/22 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/24 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/25 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/26 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/27 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/28 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/29 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/30 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/31 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/33 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/34 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/4 | mathlibs |  | 20/20 |  | 3/3 | invalid:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| curand/5 | mathlibs |  | 20/20 |  | 3/3 | invalid:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| curand/6 | mathlibs |  | 20/20 |  | 3/3 | invalid:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| curand/7 | mathlibs |  | 20/20 |  | 3/3 | invalid:3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 3 |
| curand/8 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| curand/9 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/0 | mathlibs | 8200 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/1 | mathlibs | 1032 | 20/20 |  | 3/3 | invalid:1 passed:2 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1 |
| cusolver/10 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/11 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/12 | mathlibs | 224 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/13 | mathlibs | 124 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/14 | mathlibs | 124 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/15 | mathlibs | 124 | 20/20 |  | 1/1 | passed:1 | 4 | 4 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/16 | mathlibs | 124 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/17 | mathlibs | 136 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/18 | mathlibs | 148 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/19 | mathlibs | 208 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/2 | mathlibs | 120 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/20 | mathlibs | 32 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/21 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cusolver/22 | mathlibs | 144 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/23 | mathlibs | 476 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/24 | mathlibs | 552 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/25 | mathlibs | 32 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/26 | mathlibs | 112 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/27 | mathlibs | 112 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/28 | mathlibs | 148 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/3 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 0 |
| cusolver/4 | mathlibs | 280 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/5 | mathlibs | 144 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 1 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/6 | mathlibs | 704 | 20/20 |  | 0/3 | failed:3 | 3 | 3 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 1 | 0 | 0 |
| cusolver/7 | mathlibs | 120 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/8 | mathlibs | 56 | 20/20 |  | 1/1 | passed:1 | 4 | 3 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusolver/9 | mathlibs | 240 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/0 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/1 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/10 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/12 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/14 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/15 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/16 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/18 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/2 | mathlibs |  | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/22 | mathlibs | 24 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/23 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/24 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/27 | mathlibs | 24 | 20/20 |  | 1/1 | passed:1 | 2 | 2 | 0 | 2 | 0 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/28 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/3 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/4 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/5 | mathlibs | 40 | 20/20 |  | 1/1 | passed:1 | 3 | 3 | 0 | 3 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/6 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/7 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| cusparse/8 | mathlibs |  | 20/20 |  | 3/3 | passed:3 | 2 | 2 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

## Oracle, references, hosts

```
{
 "confirmed_by_tier": {
  "sanitizer": 179,
  "differential/shipped test": 74,
  "differential/literal inputs": 2,
  "variant": 18,
  "differential/reseeded/resized test": 3
 },
 "survivor_classes": {
  "confirmed_wrong": 276,
  "equivalent": 385,
  "inconclusive": 28,
  "precision_only": 6
 },
 "survivor_classes_by_op": {
  "atomic_plain": {
   "equivalent": 6
  },
  "block_half": {
   "inconclusive": 8,
   "equivalent": 5,
   "confirmed_wrong": 1
  },
  "bound_off_by_one": {
   "confirmed_wrong": 66,
   "equivalent": 164,
   "precision_only": 2,
   "inconclusive": 3
  },
  "count_minus_one": {
   "equivalent": 27,
   "confirmed_wrong": 75,
   "inconclusive": 2,
   "precision_only": 1
  },
  "early_return": {
   "equivalent": 49,
   "confirmed_wrong": 2,
   "inconclusive": 4,
   "precision_only": 2
  },
  "float_for_double": {
   "confirmed_wrong": 4,
   "equivalent": 10,
   "precision_only": 1
  },
  "grid_half": {
   "inconclusive": 8,
   "equivalent": 6,
   "confirmed_wrong": 1
  },
  "oob_write": {
   "confirmed_wrong": 79,
   "equivalent": 30,
   "inconclusive": 1
  },
  "smem_shrink": {
   "equivalent": 16,
   "inconclusive": 2
  },
  "sync_remove": {
   "equivalent": 49,
   "confirmed_wrong": 37
  },
  "tail_drop": {
   "confirmed_wrong": 11,
   "equivalent": 23
  }
 },
 "reference_verdicts_by_host": {
  "pod1 (RTX 4090 48 GB-modified, EU-CZ-1) fail": 35,
  "pod1 (RTX 4090 48 GB-modified, EU-CZ-1) pass": 5707,
  "pod2 (RTX 4090 24 GB, EU-CZ-1) fail": 25,
  "pod2 (RTX 4090 24 GB, EU-CZ-1) pass": 4266,
  "pod3 (RTX 4090, EU-RO-1) pass": 127
 },
 "reference_sanitized_runs_invalid_but_passed": 19
}
```

Full table: per_problem.csv. Survivors with evidence: survivors.public.json. Every row: results.public.jsonl.gz. Claims -> trials: ledger.jsonl.

## Not runnable on this host

- 63 x cuda_python (CUDA-Python venv not installed on the audit host)
- 11 x needs compute capability 10.0 (GPU is 8.9)
- 5 x requires a datacenter GPU
- 4 x needs compute capability 9.0 (GPU is 8.9)
