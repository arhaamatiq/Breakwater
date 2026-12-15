# REAPI v2 execution engine benchmarks

Measured on a Linux 7.0.14-linuxkit container host (8 vCPUs, 2 GiB `/dev/shm`
tmpfs) alongside a macOS arm64 host running local `postgres:16-alpine` for the
Breakwater queue comparison. Every number below comes from the JSON files in
this directory.

## 1. Breakwater built-in falsification audit (`docker` vs `reapi`)

Source: [`audit-comparison.json`](audit-comparison.json).

Both executors ran the same 17-task `builtin` falsification audit through the
same Postgres queue (`4` Python workers x `3` concurrency = 12 slots,
`--parallel 4`). `reapi` ran `breakwater-exec` with 8 embedded workers, Linux
mount/IPC/UTS namespaces, private `/tmp` tmpfs, a shared empty network
namespace, and OverlayFS staging.

Single-trial microbenchmark (`reverse_string`, solve + verify, `n = 25`):

| executor | cache | p50 (ms) | p95 (ms) | speedup vs docker |
|---|---|---:|---:|---:|
| `docker` | none | 686.8 | 1,087.6 | 1.0x |
| `subprocess` (unsandboxed) | none | 99.2 | 170.9 | 6.9x |
| `reapi` (Linux ns + OverlayFS) | off (`BW_REAPI_CACHE_SOLVE=0`) | 40.2 | 45.2 | 17.1x |
| `reapi` (Linux ns + OverlayFS) | solve only (`BW_REAPI_CACHE_SOLVE=1`) | 26.3 | 32.2 | 26.1x |

Full 17-task falsification audit (772 trials: 258 full + 514 `verify_only`):

| run | wall (s) | exec p50 (ms) | exec p95 (ms) | exec p99 (ms) | planted flaws | missed | clean CRITICAL/HIGH |
|---|---:|---:|---:|---:|---:|---:|---:|
| `docker` baseline | 243.26 | 2,854.9 | 6,322.8 | 8,607.8 | 7 / 7 | 0 | 0 |
| `reapi` uncached (`CACHE_SOLVE=0`) | 23.81 | 37.4 | 94.9 | 134.2 | 7 / 7 | 0 | 0 |
| `reapi` cold (`CACHE_SOLVE=1`) | 21.42 | 35.2 | 84.1 | 117.9 | 7 / 7 | 0 | 0 |
| `reapi` warm repeat (`CACHE_SOLVE=1`) | 22.34 | 32.9 | 55.9 | 81.0 | 7 / 7 | 0 | 0 |

Separating engine gains from caching gains:

- Pure execution-engine speedup (caching disabled): **10.2x** end-to-end wall
  time (243.26 s to 23.81 s), **76.4x** lower median execution latency
  (2,854.9 ms to 37.4 ms), and **64.2x** lower p99 execution latency (8,607.8 ms
  to 134.2 ms).
- Solve-phase reuse: on a cold audit, 64 of 247 solve actions (25.9%) are
  eliminated via Action Cache hits (51) and in-flight singleflight coalescing
  (13). On a warm repeat, 240 of 240 solves hit AC while all 761 verification
  phases execute fresh (`do_not_cache=true`, `skip_cache_lookup=true`). The
  planted `flaky_timing` nondeterministic verifier is detected on every run.
- Queue polling floor: roughly 15 s of the 21-24 s REAPI audit wall time is
  spent in the untouched Python `ledger.wait()` and worker slot 0.4 s polling
  loops. Those loops were left unmodified so queue behavior stayed identical to
  the Docker baseline.
- `subprocess` isolation gap: running the full `builtin` audit under
  `BW_EXECUTOR=subprocess` stalls on `leaky_lookup` because `LEAK_PROBE` scans
  host `/tmp` when no mount namespace provides a private `/tmp`.

## 2. Linux input staging and `CLONE_NEWNET` contention

Source: [`staging-linux.json`](staging-linux.json).

### Merkle-aware incremental subtree OverlayFS

64 actions across 8 concurrent workers on a 5,000-file input tree (4,999 files
under `include/` + 1 source file), CAS and scratch on the same tmpfs filesystem
(`/dev/shm`), 3 runs each (medians reported):

| scenario | mode | wall median (ms) | stage p50 (ms) | total p50 (ms) | total p99 (ms) | direct file ops | files via overlay |
|---|---|---:|---:|---:|---:|---:|---:|
| warm tree | `copy` | 1,015.3 | 64.94 | 102.92 | 240.09 | 320,064 | 0 |
| warm tree | `hardlink` | 511.4 | 38.90 | 58.77 | 92.89 | 320,064 | 0 |
| warm tree | `overlay` | **69.8** | **0.13** | **7.82** | **14.12** | 64 | 320,000 |
| incremental 1-file edit | `copy` | 987.7 | 69.68 | 114.98 | 266.65 | 320,064 | 0 |
| incremental 1-file edit | `hardlink` | 664.1 | 53.89 | 64.67 | 169.55 | 320,064 | 0 |
| incremental 1-file edit | `overlay` | **74.2** | **2.01** | **7.76** | **19.02** | 64 | 320,000 |

On incremental edits where every action has a unique root directory digest,
walking the Merkle tree stops at unchanged subtrees above the threshold (default
32 entries) and mounts their cached lowerdir via OverlayFS. Across 64 concurrent
actions this cuts wall time **7.3x** (warm) and **9.0x** (incremental) vs
hardlinks, and **13.3-14.5x** vs copies, avoiding 320,000 per-action links.

### Network namespace teardown contention

Creating and destroying a fresh network namespace (`CLONE_NEWNET`) per short
action serializes workers in the Linux kernel on `net_mutex` / `cleanup_net()` /
`synchronize_rcu()`. Holding one persistent empty network namespace (loopback
DOWN, zero interfaces) and joining it via `setns(fd, CLONE_NEWNET)` removes the
contention with identical network isolation (80 actions, 8 concurrent workers):

| isolation path | wall (ms) | throughput (act/s) | p50 (ms) | p99 (ms) | speedup |
|---|---:|---:|---:|---:|---:|
| per-action `CLONE_NEWNET` | 198.54 | 402.9 | 16.68 | 40.19 | 1.0x |
| shared empty netns (`setns`) | **25.20** | **3,175.0** | **2.09** | **6.08** | **7.9x** |

## 3. Buck2 remote execution: ARM Cortex-M4 firmware + host simulation

Source: [`buck2-firmware.json`](buck2-firmware.json).

Workload: [`examples/buck2-firmware/`](../../examples/buck2-firmware/), 42
remote actions compiling 19 freestanding ARM Cortex-M4 C modules (`arm-none-eabi-gcc`),
linking `vehicle_ctrl.elf`/`.bin`, and building and running a host closed-loop
control simulation test (`//:sim_verify`), driven by `buck2 build --remote-only`.

All remote backends produced the exact same `vehicle_ctrl.bin` SHA-256 as the
local reference build (`b375e8166f00e30eb912fea79865c50954ca8fbeb1ef69526e36855eb8053666`)
and properly invalidated all 42 actions when `include/fw_ctrl.h` changed.

### Standard tree (42 actions)

Local reference cold build: 543 ms.

| backend | hash | cold (ms) | warm (ms) | 1-file incr (ms) | shared header inval (ms) | binary parity |
|---|---|---:|---:|---:|---:|---|
| `breakwater-exec` (overlay, Linux ns) | BLAKE3 | **440** | **48** | **53** | 263 | exact SHA-256 |
| `breakwater-exec` (overlay, Linux ns) | SHA256 | 474 | 81 | 101 | **250** | exact SHA-256 |
| NativeLink v1.10.0 (unsandboxed) | SHA256 | 860 | 304 | 267 | 1,054 | exact SHA-256 |

### 1,500-header HAL/SDK tree (42 actions, 63,000 header stagings, 8 workers on tmpfs)

| backend | hash | cold (ms) | warm (ms) | 1-file incr (ms) | shared header inval (ms) | server peak RSS |
|---|---|---:|---:|---:|---:|---:|
| `breakwater-exec` (overlay, Linux ns) | BLAKE3 | 2,373 | 205 | 155 | 332 | 32.2 MB |
| `breakwater-exec` (overlay, Linux ns) | SHA256 | **2,267** | 260 | 133 | **330** | **27.5 MB** |
| `breakwater-exec` (hardlink, Linux ns) | SHA256 | 2,384 | **180** | **127** | 390 | 28.2 MB |
| NativeLink v1.10.0 (8 local workers, unsandboxed) | SHA256 | 12,268 | 379 | 413 | 1,769 | 1,948.1 MB |

On the 1,500-header build with SHA256 and 8 workers on tmpfs, `breakwater-exec`
is **5.4x** faster on cold builds (2,267 ms vs 12,268 ms), **5.4x** faster on
shared-header invalidation (330 ms vs 1,769 ms), and **3.1x** faster on 1-file
incremental builds (133 ms vs 413 ms), at **27.5 MB** peak RSS vs **1,948 MB**
for NativeLink's 8-local-worker single-process deployment.

## 4. High concurrency and thundering herds (`breakwater-exec` vs NativeLink)

Source: [`concurrency-nativelink.json`](concurrency-nativelink.json).

All runs used 8 workers on tmpfs. NativeLink v1.10.0 runs bare unsandboxed host
processes in its `local` worker, so `breakwater-exec` is shown both with full
Linux namespace isolation (default) and with `--no-namespaces` for parity.
NativeLink was tested with both its `simple` scheduler and with `cache_lookup`
wrapping `simple` so `Execution.Execute` checks the Action Cache directly.

| workload | backend | wall (ms) | throughput (act/s) | p50 (ms) | p99 (ms) | saved | failures | peak RSS |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 1,200 uncached, 128 clients | `breakwater-exec` (Linux ns) | 1,052.9 | 1,139.7 | 106.6 | 151.2 | 0 | 0 | 42.5 MB |
| 1,200 uncached, 128 clients | `breakwater-exec` (`--no-namespaces`) | 865.8 | 1,386.1 | 90.4 | 112.4 | 0 | 0 | 15.8 MB |
| 1,200 uncached, 128 clients | NativeLink v1.10.0 (`simple`, unsandboxed) | **615.3** | **1,950.3** | **57.5** | **110.6** | 0 | 0 | 258.5 MB |
| 1,200 cold herd (60 unique), 128 clients | `breakwater-exec` (Linux ns) | **188.8** | **6,357.3** | **1.8** | 168.6 | 1,140 | **0** | 42.5 MB |
| 1,200 cold herd (60 unique), 128 clients | `breakwater-exec` (`--no-namespaces`) | 201.1 | 5,966.1 | 2.0 | 181.8 | 1,140 | **0** | 15.8 MB |
| 1,200 cold herd (60 unique), 128 clients | NativeLink v1.10.0 (`cache_lookup`) | 345.1 | 3,477.3 | 20.1 | 165.1 | 1,070 | 1 | 297.7 MB |
| 1,500 uncached, 1,500 live clients | `breakwater-exec` (Linux ns) | 2,031.8 | 738.3 | 1,053.5 | 2,000.6 | 0 | **0** | 42.5 MB |
| 2,000 cold herd (50 unique), 1,500 clients | `breakwater-exec` (Linux ns) | **186.0** | **10,754.6** | **121.4** | **182.4** | 1,950 | **0** | **29.2 MB** |
| 2,000 cold herd (50 unique), 1,500 clients | NativeLink v1.10.0 (`cache_lookup`) | 283.2 | 7,062.8 | 184.7 | 266.7 | 1,503 | 6 | 297.7 MB |
| 2,000 warm AC burst, 1,500 clients | `breakwater-exec` (Linux ns) | **45.1** | **44,315.8** | **26.5** | **42.6** | 2,000 | **0** | **29.2 MB** |
| 2,000 warm AC burst, 1,500 clients | NativeLink v1.10.0 (`cache_lookup`) | 195.7 | 10,220.8 | 111.9 | 147.7 | 2,000 | 0 | 297.7 MB |

Tradeoff summary: on empty-tree uncached `echo` actions where input staging is
zero, NativeLink's bare local worker spawns processes faster (1,950 vs 1,386
unsandboxed / 1,140 namespace-isolated act/s). On duplicate bursts, warm fan-out,
large multi-thousand-file Buck2 builds, and memory footprint, `breakwater-exec`
is 1.5-5.4x faster with 0 failures and 6-71x lower peak RSS while maintaining
Linux namespace isolation.

## 5. 100,000-action fault-injection campaign

Source: [`faults-100k-linux.json`](faults-100k-linux.json).

`breakwater-exec bench faults --actions 100000 --workers 64 --seed 42` exercises
the Rust scheduler, leasing/fencing protocol, and CAS/AC referential-integrity
layer under deterministic seeded faults:

| metric | value |
|---|---:|
| total actions | 100,000 |
| concurrent workers | 64 |
| wall time / throughput | 7.70 s (12,987 act/s) |
| total faults injected | 4,765 (1,255 crashes, 819 zombie stalls, 1,076 graceful releases, 1,565 double submits, 50 forced CAS evictions) |
| executions started (at least once) | 103,150 |
| duplicate submissions suppressed | 2,384 |
| stale (superseded epoch) submissions flagged | 819 |
| AC referential-integrity repairs | 50 / 50 |
| lost results / duplicates / double claims / epoch mismatches | **0 / 0 / 0 / 0** (`ok: true`) |

## Reproducing

```bash
# Build the Rust binary
cd rust && cargo build --release --bin breakwater-exec

# Staging benchmark (best run on Linux with /dev/shm tmpfs)
./target/release/breakwater-exec bench staging --files 5000 --actions 64 --concurrency 8

# 100,000-action fault-injection campaign
./target/release/breakwater-exec bench faults --actions 100000 --workers 64 --seed 42

# Concurrency benchmark against a local server
./target/release/breakwater-exec serve --listen 127.0.0.1:8980 --workers 8 &
./target/release/breakwater-exec bench concurrency --endpoint http://127.0.0.1:8980 --actions 2000 --unique 50 --clients 1500

# Breakwater audit comparison (requires Postgres via `breakwater up`)
breakwater audit -b builtin --executor docker
breakwater audit -b builtin --executor reapi
```

## Limitations

- Benchmarks ran on a single-host Linux 7.0 VM (Docker Desktop on macOS arm64)
  rather than a multi-node bare-metal Linux cluster. Distributed network latency
  between coordinator and remote `breakwater-exec worker` nodes was not swept in
  this study.
- `breakwater-exec` executes actions directly on the worker's Linux rootfs
  inside isolated mount/IPC/UTS/net namespaces and does not pull OCI container
  images. Benchmark adapters that require per-task OCI images (such as Harbor
  Terminal-Bench tasks) continue to use the Docker runtime.
- NativeLink's 1,948 MB peak RSS on the 1,500-header HAL build reflects running
  8 `local` workers inside one `nativelink` process with tmpfs-backed
  `fast_slow` stores; separating workers across processes or tuning store buffer
  limits would change its per-process RSS.
