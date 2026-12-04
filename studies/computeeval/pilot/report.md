# ComputeEval grader audit - run `pilot`

Generated 2026-11-28 20:44 PST from 54 ledger rows.

## Pins

- compute-eval `0970b85c86b5415f9571b69e3b0c92a877b0436a` (tag 2026.2.1)
- dataset `nvidia/compute-eval` @ `60301f090273ee64967105ebb2eb5bad0aed3595`, release 2026-2, problems.jsonl sha256 `323970eaecb8d0a4...`
- image `nvidia/cuda:13.1.0-devel-ubuntu24.04` (`sha256:7f32ae6e575a...`) + Dockerfile.eval layers
- GPU / driver / nvcc: see provenance.json

## Totals

```
{
 "generated": 0,
 "compiled": 0,
 "rejected_prebuild": 0,
 "survived": 0,
 "confirmed_wrong": 0,
 "equivalent": 0,
 "precision_only": 0,
 "inconclusive": 0,
 "flaky_ref": 0,
 "flaky_survivors": 0,
 "sanitizer_only_ref": 0,
 "sanitizer_only_survivors": 0,
 "sanitizer_invalid_passed": 0,
 "problems": 27,
 "ref_20_of_20": 27,
 "ref_not_20": 0,
 "problems_with_mutants": 0,
 "problems_with_confirmed": 0
}
```

## By operator

| operator |
|---|

## Per problem (problems with any mutant or any non-clean reference)

| task | group | ref_pass | ref_san_pass | ref_san_status | generated | compiled | rejected_prebuild | survived | confirmed_wrong | equivalent | precision_only | inconclusive | flaky_ref | flaky_survivors | sanitizer_only_ref | sanitizer_only_survivors | sanitizer_invalid_passed |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|

Full table: per_problem.csv. Survivors with evidence: survivors.json. Every row: results.jsonl.gz. Claims -> trials: ledger.jsonl.

## Not runnable on this host

- 63 x cuda_python (CUDA-Python venv not installed on the audit host)
- 11 x needs compute capability 10.0 (GPU is 8.9)
- 5 x requires a datacenter GPU
- 4 x needs compute capability 9.0 (GPU is 8.9)
