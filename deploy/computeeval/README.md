# ComputeEval grader audit: the GPU host

The audit grades CUDA solutions with ComputeEval's own grader on one GPU
container. Breakwater's queue (Postgres), leases and artifact store (MinIO)
stay on the orchestrating machine; the GPU worker reaches them through an SSH
reverse tunnel.

The repository holds the code and each run's numbers, ledgers and logs. Files that
copy, patch or quote the ComputeEval dataset stay on the machine that ran the audit
and are listed in `.gitignore`: the issue and PR drafts, the per-finding diffs, the
instrumented evidence sources and their run output, the solution packs for the upstream
CLI, the two hardcoded solutions (`external/compute-eval-hardcoded/`; they embed the
hidden tests' expected values), and the full `results.jsonl.gz`,
`superseded_results*.jsonl.gz` and `survivors.json` (build logs quote solution lines,
test output prints test inputs). `breakwater report` writes `*.public.*` copies of those
three without that text (`src/breakwater/adapters/computeeval/redact.py`); those are committed.

## 1. The GPU container

Any NVIDIA-container-runtime host works. The audit used a Runpod pod:

| field | value |
|---|---|
| GPU | 1 x NVIDIA GeForce RTX 4090 (secure cloud: no community host had a CUDA >= 13.1 driver free) |
| image | `nvidia/cuda:13.1.0-devel-ubuntu24.04` (the `FROM` of compute-eval's `docker/Dockerfile.eval`) |
| host driver | CUDA >= 13.1 (`minCudaVersion: 13.1`) |
| disk | 50 GB container disk |
| ports | `22/tcp`, `startSsh: true` (injects the account's SSH key as `PUBLIC_KEY`) |
| entrypoint | `/bin/bash -c` |
| cmd | see below |

```
export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get install -y -qq openssh-server rsync >/var/log/bw-ssh-install.log 2>&1; mkdir -p /run/sshd /root/.ssh; echo "$PUBLIC_KEY" > /root/.ssh/authorized_keys; chmod 700 /root/.ssh; chmod 600 /root/.ssh/authorized_keys; export -p | grep -E '^declare -x (NVIDIA_|NV_|CUDA_|RUNPOD_POD_ID|RUNPOD_GPU|LD_LIBRARY_PATH)' > /etc/bw-pod-env.sh; /usr/sbin/sshd; sleep infinity
```

A Runpod pod cannot run nested containers, so `pod_setup.sh` turns the base
image into the evaluation image in place by replaying the `RUN` steps of
`docker/Dockerfile.eval` at the pinned commit (cuDNN 9.20.0.48-1,
cudnn-frontend v1.23.0, CUTLASS `e05f953a`, uv 0.9.5, CUPTI profiler,
the image `ENV`), plus the `grader` target's venv. The CUDA-Python venv is not
installed: the audit grades `cuda_cpp` problems only.

## 2. One command

```bash
breakwater audit -b computeeval --ssh root@HOST:PORT --run-id ce-2026-2
```

It starts Postgres/MinIO if needed, syncs the pinned compute-eval checkout and
Breakwater to the pod, runs `pod_setup.sh` (idempotent), records
`provenance.json` (GPU, driver, nvcc, cuDNN, CUTLASS, grader venv), opens the
tunnel, starts the worker (`pod_worker.sh start 6`), runs every stage, writes
`runs/computeeval/<run-id>/` (or the directory given with `--out`), and stops
the worker. Running it again resumes: trial ids are content addresses, so
graded trials are reused.

Without `--ssh` the same command only schedules and reads the ledger, for a
worker that is already consuming pool `ce-gpu`. The other steps are
subcommands:

```bash
breakwater computeeval survey                       # mutants and sites per problem, no GPU
breakwater computeeval pod setup --ssh root@HOST:PORT
breakwater computeeval drafts                       # drafts/mutants/<problem>/, from the ledger
breakwater computeeval verify                       # grade drafted fixes
breakwater computeeval upstream-repro --ssh root@HOST:PORT
breakwater report -b computeeval --run ce-2026-2    # render every table again, no grading
```

`audit --tasks/--groups/--limit` narrows one invocation only. A later
`report`, `drafts`, `verify` or `upstream-repro` covers every problem in the
ledger unless it is given the same flags. If the audit stops after its main
stages, the report for those stages is already on disk, and stopping the
command (Ctrl-C or SIGTERM) stops the GPU workers and the tunnel.

The published run is in `studies/computeeval/ce-2026-2/`. The subcommands use
it when no run of that id exists under `runs/`. It has no `run.json` (it was
made before run directories had one), so `breakwater report` does not accept
it; rendering it again needs the original ledger and the dataset.

This flow has not been run on a GPU host since the code moved under
`adapters/computeeval/`. The orchestration was compared against the previous
version with the host, the queue and the store replaced by fakes: same remote
commands, same trial ids, same result files. Treat the first real run as a
test of the port.

Terminate the pod yourself when done; the command never creates or deletes
cloud resources.

## 3. Pieces

- `src/breakwater/adapters/computeeval/grade.py`: upstream verdict in the container
- `src/breakwater/adapters/computeeval/runtime.py`: Breakwater runtime (`runtime: computeeval`)
- `src/breakwater/adapters/computeeval/mutate.py`: CUDA mutant operators
- `src/breakwater/adapters/computeeval/oracle.py`, `bw_d2h_dump.h`: independent oracle
- `src/breakwater/adapters/computeeval/pipeline.py`, `report.py`: stages, tables, ledger
- `src/breakwater/adapters/computeeval/fleet.py`: the SSH side (sync, setup, tunnel, workers)
- `src/breakwater/adapters/computeeval/__init__.py`: the adapter class the CLI loads

## 4. Missing barriers without the sanitizer

`deploy/computeeval/barrier_pass/BarrierRace.cpp` is an LLVM pass (new pass manager,
loaded by `opt`) that reads a solution's device IR and flags a shared-memory read that
can see another thread's write with no barrier in between. It needs the source and a CPU:
no GPU, no test binary, no inputs.

```bash
uv run --with modal==1.6.4 breakwater computeeval barriers
```

One command, on Modal (`deploy/computeeval/barrier_modal.py`). The image is the audit's
pinned `nvidia/cuda:13.1.0-devel-ubuntu24.04` with the same Dockerfile.eval layers as
`pod_setup.sh` (cuDNN, cudnn-frontend, CUTLASS), so every header resolves as it did in the
audit, plus clang/LLVM 23 from apt.llvm.org and the pass built against it. Per program:

1. every solution `.cu` file -> `clang++ -x cuda --cuda-device-only --cuda-gpu-arch=<the
   build's -gencode arch, else nvcc's default sm_75> -O3 -gline-tables-only -emit-llvm`,
   with the build command's `-I/-D/-std/-rdc` flags, CUDA 13's `include/cccl` (which nvcc
   searches implicitly) and `-fgpu-defer-diag` (clang reports host-only errors such as
   unqualified `min` in host code only for functions it emits, here none). Files clang cannot
   compile are logged (`barriers/table.md`, last section) and skipped; `.cpp` solutions have
   no device code. CCCL 3.1 declares four `basic_string_view` deduction guides `__host__`
   only, which clang 23 rejects; the image carries that one header with those four lines
   marked `__host__ __device__` (`/opt/cccl-clang/PATCH.diff`, in `barriers/provenance.json`);
   deduction guides generate no code.
2. `opt -load-pass-plugin=BarrierRace.so -passes='function(infer-address-spaces),barrier-race'`.

Before the targets it runs `barrier_pass/selfcheck/kernels.cu`: hand-written kernels named
`flag_*` (must be flagged) and `ok_*` (must not be), result in `barriers/selfcheck.json`.

Targets come from the audit's own files: the removed-barrier mutants it confirmed wrong
with the sanitizer as the only evidence (`survivors.json`, regenerated with `mutate.py`
and checked against the audit's mutant ids), and every runnable reference
(`per_problem.csv`). A mutant is caught when the pass reports a read/write pair on it that
it does not report on the reference (the barrier is the only difference). A reference the
pass flags while racecheck is clean in every audit run is a false alarm. Only pairs with at
least one access in the problem's own files count; pairs entirely inside CUDA's headers
(CUB, thrust, cooperative groups) or CUTLASS are kept in the raw rows and counted on a line
of their own. racecheck/synccheck verdicts and times for the same programs come from the
audit's sanitized gradings (`results.jsonl.gz`, RTX 4090). A sample (each problem's
reference and its first broken mutant) is re-run on Modal L4s with the pass in the same
container, so both are timed on one machine (`--l4-containers`, default 4, each with
`--gpu-budget-s`, default 900 s; `--no-gpu` skips it). Results:
`<run directory>/barriers/`, the table in `findings.md`, every number in
`ledger.jsonl` with its raw rows (`--rescore` re-renders without Modal).

How it decides. Per kernel, a forward dataflow over the CFG gives each shared access the
set of interval starts (kernel entry or a barrier) it is reachable from without crossing
another barrier, loop back edges included. Two accesses can run at the same time in two
threads if they share a start and one reaches the other with no barrier in between, or the
threads part ways at a branch whose condition differs between threads (every thread takes a
thread-uniform branch the same way, so the two sides of `if (n > 0)` never meet). For each
such read/write pair that may alias (atomic vs atomic excluded), ScalarEvolution compares
the byte offsets, and the pair is cleared when: it is the same thread-indexed expression (a
thread reads its own write); the difference is constant and no other thread's element, a
multiple of the thread stride away, overlaps the read; the ranges the two can touch over the
threads their `threadIdx.x` guards admit (and `threadIdx.x < blockDim.x`) and over loop trip
counts do not intersect (the `if (t < s) x[t] += x[t + s]` reduction); one side runs in one
thread and only that thread's element meets it; both are `threadIdx.x` plus multiples of
`blockDim.x` (block-stride loops); or they are bitonic partners `s[t]`/`s[t ^ j]` under
`(t ^ j) > t`. When the two may come from different iterations of a loop that can go round
with no barrier, only rules that hold for any two iterations are used. Everything else is
flagged, with the reason.

Limits:

- Data-dependent indexing. Addresses are compared as expressions. `s[idx[t]]` written
  and read through the same expression is taken as each thread's own slot (missed if two
  threads compute the same index); different data-dependent expressions are flagged because
  nothing proves them disjoint (possible false alarms). Index arithmetic is assumed not to
  wrap, and 2-D/3-D thread indexing is assumed injective: an index that leaves out a thread
  dimension the launch uses is read as one thread per element (CUDA/21 indexes its tiles by
  `[threadIdx.y][threadIdx.x]` in blocks with several `threadIdx.z`, a race racecheck
  reports and the pass misses; the launch shape is not in the kernel). Ranges are only derived from
  `threadIdx.x` guards, not from `threadIdx.y/z` or lane/warp ids; symbolic strides such as
  the Blelloch scan's `(t + 1) * 2s - 1`, buffers picked at run time (double buffering) and
  per-thread scratch regions are not proven disjoint.
- Code it cannot see. cuBLAS, cuDNN, cuFFT, cuSOLVER, cuSPARSE and cuRAND kernels ship
  as binaries: a solution that only calls them has nothing to analyse, and a race inside
  them is invisible (racecheck sees those kernels; the pass does not). The same holds for
  device functions compiled in another translation unit (`-rdc`), kernels in the problem's
  context files, and shared memory reached through generic pointers whose origin the kernel
  does not show. Inline asm is read by opcode only: its exact addresses are not modelled (it
  is taken to touch the whole array), and asm it does not recognise is ignored.
- Library templates are not judged. Pairs whose two accesses both sit in CUDA's or
  CUTLASS's headers are not counted: CUB's block primitives rely on a TempStorage protocol
  and warp-synchronous code the pass cannot model. A missing `__syncthreads()` between two
  uses of the same CUB TempStorage is therefore missed.
- What counts as a barrier. Any `llvm.nvvm.barrier*`/`llvm.nvvm.bar.*` intrinsic,
  barrier inline asm, or a call to a function containing one. `__syncwarp` counts as a
  barrier, so a cross-warp race across a `__syncwarp` is missed; named barriers with a
  thread count and `bar.arrive` count as full barriers; mbarrier/`cuda::barrier` waits do not.
- Not reported. Write-write races with no read, races on global memory, barrier
  divergence (synccheck's domain).
- Device code as clang sees it. clang compiles CUDA with its own front end and
  headers, and clang's optimiser, not nvcc's, shapes the IR (loops unrolled at `-O3` show up
  as several accesses). A file nvcc accepts may not compile (logged, skipped).
