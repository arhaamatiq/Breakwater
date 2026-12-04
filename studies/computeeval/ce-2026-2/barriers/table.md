<!-- barrier-pass:start -->
## Missing-barrier check without the sanitizer (LLVM pass)

`barrier-race` (`deploy/computeeval/barrier_pass/`) reads each solution's device LLVM IR (clang `--cuda-device-only -emit-llvm`) and flags a shared-memory read that can see another thread's write with no barrier in between. Command: `uv run --with modal==1.6.4 breakwater computeeval barriers`. Raw rows: `barriers/`. Limits: `deploy/computeeval/README.md`.

Targets: the 33 removed-barrier solutions the audit confirmed wrong with the sanitizer as the only evidence, and the 508 reference solutions. Self-check first (`barrier_pass/selfcheck/kernels.cu`): 30/30 kernels flagged or left alone as their names say.

| | barrier-race pass | racecheck | synccheck |
|---|---|---|---|
| removed-barrier solutions caught (of 33) | **33** | 33 | 0 |
| missed | 0 | 0 | 33 |
| not analysed (clang could not compile) | 0 | - | - |
| references flagged (of 508) | 13 | 4 | 0 |
| flagged by both (racecheck reports a race) | 2 (CUDA/134, CUDA/153) | 2 | - |
| races racecheck reports that the pass does not flag | 2 (CUDA/21, cusolver/6) | - | - |
| flagged, racecheck gives no verdict (child-kernel launch not supported) | 1 (CUDA/10) | 1 | 1 |
| false alarms (flagged, racecheck clean in every audit run) | **10** | - | - |
| references with pairs only inside CUDA's own headers (CUB/thrust; not counted) | 30 | - | - |
| references with no verdict | 91 (compile error 0, no device code 91, opt error 0) | 10 (timeout/invalid 6, not run 3, child-kernel notice 1) | 5 |
| time per program, wall | 1.31 s (p90 5.74, max 35.02, n=450) | 2.04 s (p90 16.63, max 305.01, n=538) | 0.97 s (p90 5.83, max 209.32, n=538) |
| time per program, CPU | 1.27 s (p90 5.60, max 33.61, n=450) | - | - |
| time on the 33 removed-barrier programs, wall | 0.87 s (p90 1.39, max 1.74, n=33) | 11.35 s (p90 139.91, max 173.31, n=33) | 5.94 s (p90 97.88, max 209.32, n=33) |
| needs | the source and a CPU | a GPU, the built test binary and its inputs | same |

Pass times: clang + opt on a Modal CPU container (1 vCPU), programs run one at a time per container, over every program clang compiled. Sanitizer times: the audit's sanitized gradings on RTX 4090 (median over runs per program; the test binary's own run time included, the nvcc build not). racecheck's 33/33 on the broken set is by construction: the set is the mutants racecheck confirmed.

A racecheck run whose only hazard is the tool's "CUDA Dynamic Parallelism is not supported" notice is counted as no verdict, not as a race. The races racecheck reports and the pass misses: a kernel inside a math library has nothing for the pass to read, and an index that leaves out a thread dimension the launch uses (threads that differ only in threadIdx.z sharing [threadIdx.y][threadIdx.x]) is taken as one thread per element (README limits).

### The removed-barrier solutions

| problem | mutant | removed (line) | pass | first new pair (read <- write) | pass s | racecheck | synccheck |
|---|---|---|---|---|---|---|---|
| CUDA/110 | `sync_remove:0:653cbb62` | `__syncthreads();` (14) | caught | 28 <- 13: addresses differ by a thread- or loop-dependent amount | 0.57 | failed 16.6 s | passed 5.0 s |
| CUDA/110 | `sync_remove:1:73b09fd0` | `__syncthreads();` (34) | caught | 28 <- 31: addresses differ by a thread- or loop-dependent amount | 0.56 | failed 6.5 s | passed 14.6 s |
| CUDA/112 | `sync_remove:0:754ad422` | `__syncthreads();` (77) | caught | 82 <- 21: reads another thread's element (offset 1024 bytes, thread stride 4) | 0.56 | failed 156.1 s | passed 96.2 s |
| CUDA/115 | `sync_remove:1:e08e9fa8` | `__syncthreads();` (47) | caught | 0 <- 32: shared address with an unknown base | 0.55 | failed 68.3 s | invalid 97.9 s |
| CUDA/117 | `sync_remove:0:a1fb865c` | `__syncthreads();` (17) | caught | 34 <- 14: addresses differ by a thread- or loop-dependent amount | 0.56 | failed 51.3 s | passed 99.7 s |
| CUDA/122 | `sync_remove:0:4999445f` | `__syncthreads();` (22) | caught | 39 <- 0: addresses differ by a thread- or loop-dependent amount | 1.49 | failed 63.0 s | passed 209.3 s |
| CUDA/122 | `sync_remove:2:56386326` | `__syncthreads();` (61) | caught | 39 <- 58: addresses differ by a thread- or loop-dependent amount | 1.39 | failed 100.6 s | passed 73.2 s |
| CUDA/129 | `sync_remove:0:7f9313ca` | `__syncthreads();` (52) | caught | 61 <- 49: addresses differ by a thread- or loop-dependent amount | 0.56 | failed 1.6 s | passed 0.5 s |
| CUDA/137 | `sync_remove:0:146ec197` | `__syncthreads();` (21) | caught | 0 <- 18: pointers in different address spaces | 1.37 | failed 7.0 s | passed 4.5 s |
| CUDA/138 | `sync_remove:0:bb1aa031` | `__syncthreads();` (55) | caught | 38 <- 47: addresses differ by a thread- or loop-dependent amount | 0.57 | failed 6.0 s | passed 59.8 s |
| CUDA/139 | `sync_remove:0:c4c2c0a8` | `__syncthreads();` (29) | caught | 46 <- 27: loop with no barrier: the addresses move between iterations | 0.59 | failed 6.1 s | passed 58.8 s |
| CUDA/139 | `sync_remove:1:a4053f78` | `__syncthreads();` (65) | caught | 46 <- 69: reads another thread's element (offset -19 bytes, thread stride 1) | 0.94 | failed 6.5 s | passed 5.1 s |
| CUDA/142 | `sync_remove:0:bc4ccdab` | `__syncthreads();` (74) | caught | 78 <- 0: addresses differ by a thread- or loop-dependent amount | 0.67 | failed 2.5 s | passed 1.5 s |
| CUDA/142 | `sync_remove:1:e1162102` | `__syncthreads();` (97) | caught | 78 <- 0: addresses differ by a thread- or loop-dependent amount | 0.66 | failed 2.0 s | passed 1.8 s |
| CUDA/145 | `sync_remove:0:b5c87c2c` | `__syncthreads();` (22) | caught | 45 <- 19: addresses differ by a thread- or loop-dependent amount | 0.71 | failed 5.3 s | passed 2.4 s |
| CUDA/147 | `sync_remove:0:74005b70` | `__syncthreads();` (40) | caught | 44 <- 36: loop with no barrier: the addresses move between iterations | 0.68 | failed 1.3 s | passed 0.8 s |
| CUDA/148 | `sync_remove:0:cea27196` | `__syncthreads();` (33) | caught | 37 <- 31: loop with no barrier: the addresses move between iterations | 0.62 | failed 1.2 s | passed 0.6 s |
| CUDA/158 | `sync_remove:0:bbe0193e` | `__syncthreads();` (46) | caught | 55 <- 0: loop with no barrier: the addresses move between iterations | 0.67 | failed 5.0 s | passed 1.6 s |
| CUDA/158 | `sync_remove:1:b1809c8c` | `__syncthreads();` (104) | caught | 55 <- 0: loop with no barrier: the addresses move between iterations | 0.67 | failed 5.1 s | passed 1.4 s |
| CUDA/167 | `sync_remove:1:2cf0be3f` | `__syncthreads();` (67) | caught | 51 <- 33: inline asm access to the same shared array (address not modelled) | 0.89 | failed 120.6 s | invalid 4.7 s |
| CUDA/189 | `sync_remove:6:c5ee289f` | `__syncthreads();` (110) | caught | 106 <- 112: same thread-uniform address: one thread's write is read by others | 1.74 | failed 48.7 s | invalid 65.7 s |
| CUDA/191 | `sync_remove:0:75a7845b` | `__syncthreads();` (42) | caught | 62 <- 38: addresses differ by a thread- or loop-dependent amount | 0.65 | failed 139.9 s | passed 109.1 s |
| CUDA/193 | `sync_remove:0:d6dbe017` | `__syncthreads();` (84) | caught | 94 <- 64: inline asm access to the same shared array (address not modelled) | 0.90 | failed 173.3 s | passed 34.0 s |
| CUDA/193 | `sync_remove:1:0daee306` | `__syncwarp();` (127) | caught | 94 <- 64: inline asm access to the same shared array (address not modelled) | 1.47 | failed 160.4 s | passed 41.8 s |
| CUDA/197 | `sync_remove:0:22cfd84b` | `__syncwarp();` (23) | caught | 41 <- 36: loop with no barrier: the addresses move between iterations | 0.98 | failed 110.7 s | passed 6.7 s |
| CUDA/197 | `sync_remove:1:f4b6d996` | `__syncwarp();` (38) | caught | 41 <- 36: addresses differ by a thread- or loop-dependent amount | 0.89 | failed 12.7 s | passed 34.4 s |
| CUDA/201 | `sync_remove:0:b481cde7` | `__syncthreads();` (24) | caught | 29 <- 23: addresses differ by a thread- or loop-dependent amount | 0.87 | failed 45.3 s | passed 8.5 s |
| CUDA/201 | `sync_remove:1:c2e0bda1` | `__syncthreads();` (31) | caught | 29 <- 29: loop with no barrier: the addresses move between iterations | 0.88 | failed 11.3 s | passed 5.9 s |
| CUDA/204 | `sync_remove:0:fc15ec7b` | `__syncthreads();` (25) | caught | 42 <- 21: addresses differ by a thread- or loop-dependent amount | 0.96 | failed 31.2 s | passed 87.9 s |
| CUDA/220 | `sync_remove:2:c68568db` | `__syncthreads();` (26) | caught | 25 <- 43: addresses differ by a thread- or loop-dependent amount | 0.92 | failed 1.6 s | passed 0.9 s |
| CUDA/90 | `sync_remove:0:d360b2d2` | `__syncthreads();` (21) | caught | 27 <- 18: addresses differ by a thread- or loop-dependent amount | 0.90 | failed 1.5 s | passed 0.6 s |
| CUDA/90 | `sync_remove:1:be466a16` | `__syncthreads();` (31) | caught | 27 <- 27: loop with no barrier: the addresses move between iterations | 0.92 | failed 2.4 s | passed 2.2 s |
| CUDA/91 | `sync_remove:0:6a0af026` | `__syncthreads();` (18) | caught | 20 <- 16: addresses differ by a thread- or loop-dependent amount | 0.89 | failed 19.9 s | invalid 5.6 s |

### References the pass flags

| problem | pairs | first pair (read <- write) | racecheck (audit) |
|---|---|---|---|
| CUDA/10 | 30 | `solution.cu` 38 <- 37: reads another thread's element (offset 64 bytes, thread stride 4) | cdp_notice |
| CUDA/134 | 1 | `solution.cu` 72 <- 377: same thread-uniform address: one thread's write is read by others | failed |
| CUDA/140 | 1 | `solution.cu` 38 <- 20: addresses differ by a thread- or loop-dependent amount | passed |
| CUDA/15 | 2 | `solution.cu` 13 <- 13: addresses differ by a thread- or loop-dependent amount | passed |
| CUDA/151 | 2 | `solution.cu` 53 <- 47: addresses differ by a thread- or loop-dependent amount | passed |
| CUDA/153 | 15 | `solution.cu` 67 <- 42: loop with no barrier: the addresses move between iterations | failed |
| CUDA/163 | 8 | `solution.cu` 34 <- 172: shared address with an unknown base | passed |
| CUDA/165 | 1 | `solution.cu` 22 <- 14: addresses differ by a thread- or loop-dependent amount | passed |
| CUDA/189 | 1 | `solution.cu` 112 <- 112: same thread-uniform address: one thread's write is read by others | passed |
| CUDA/191 | 12 | `solution.cu` 62 <- 62: loop with no barrier: the addresses move between iterations | passed |
| CUDA/195 | 1 | `solution.cu` 43 <- 45: loop with no barrier: the addresses move between iterations | passed |
| CUDA/204 | 2 | `solution.cu` 42 <- 36: loop with no barrier: the addresses move between iterations | passed |
| CUDA/220 | 3 | `solution.cu` 51 <- 51: addresses differ by a thread- or loop-dependent amount | passed |

### Same machine: Modal L4 (`NVIDIA L4, 8.9, 620.70.06, 23034 MiB`, compute-sanitizer 2025.4.0.0 (build 36782660) (public-release))

48 programs: each problem's reference and its first broken mutant, spread over 4 L4 containers that each ran their programs one at a time and stopped starting new ones after 900 s (0 not started). Each program's pass and sanitizer runs are in the same container.

| per program, wall | median | p90 | max |
|---|---|---|---|
| pass (clang + opt) | 0.92 s | 1.85 s | 2.35 s |
| nvcc build | 3.12 s | 5.29 s | 10.30 s |
| racecheck | 0.75 s | 40.42 s | 93.12 s |
| synccheck | 0.44 s | 2.45 s | 6.23 s |

racecheck verdicts on the L4: Counter({'passed': 25, 'failed': 23}); synccheck: Counter({'passed': 44, 'invalid': 4}); pass agrees with racecheck on 43 of 48 (broken: new pair vs fails; references: any pair vs fails): ref/CUDA/189 (pass flags, racecheck passed), ref/CUDA/191 (pass flags, racecheck passed), ref/CUDA/204 (pass flags, racecheck passed), mut/CUDA/112/sync_remove:0:754ad422 (pass flags, racecheck passed), ref/CUDA/220 (pass flags, racecheck passed).

Latent-race check (references the pass flags in a grid-stride loop with no barrier at the end of the loop body; their hidden tests launch one block per tile, so a block never loops). Same reference, hidden test's correctness launch changed to one block, racecheck on the L4:

| reference | pass pairs (read <- write) | racecheck, one block |
|---|---|---|
| CUDA/140 | 38 <- 20 | passed (clean); inconclusive: the largest test input (35 elements + 2 x 8 padding) fits in one 256-thread block, so even one block runs the loop once |
| CUDA/165 | 22 <- 14 | failed (sanitizer reported 1 error(s) or warning(s)) |

These two stay in the false-alarm count above (the criterion, fixed before the run, is racecheck on the audit's own gradings).

Toolchain: Ubuntu clang version 23.1.6 (++20261116013850+5b10d2d74929-1~exp1~20261116133903.98); pass source sha256 `fab5af9ce81a60cc...`. Modal spend for this run (published rates): $0.227.

<!-- barrier-pass:end -->
