# Rust REAPI v2 execution backend

Breakwater includes an optional Rust/Tokio execution engine (`rust/`, binary
`breakwater-exec`) implementing the Bazel/Buck2 Remote Execution API v2. It can
serve as a drop-in execution backend for Breakwater audits (`--executor reapi`)
or as a standalone remote execution and caching cluster for Buck2 and other
REAPI v2 clients.

The existing Python `docker` and `subprocess` executors, Postgres queue,
benchmark adapters, receipts, and replay behavior are unchanged.

## Crate layout

```
rust/
  proto/                 vendored REAPI v2, ByteStream, LongRunning, WorkerCoordinator protos
  crates/
    bw-proto/            tonic-build gRPC codegen
    bw-cas/              dual-tier RAM + immutable disk CAS (SHA-256 and BLAKE3),
                         pin-protected eviction, referential-integrity Action Cache
    bw-sandbox/          input staging (copy, hardlink, Merkle-aware subtree OverlayFS),
                         Linux namespace isolation (mount/IPC/UTS, private /tmp, shared
                         empty netns via setns), rlimits, optional cgroups v2
    bw-scheduler/        priority + fair-share scheduler, lease_epoch fencing, reaper,
                         singleflight action coalescing with determinism guard
    bw-reapi/            tonic gRPC server (Capabilities, CAS, ByteStream with ZSTD,
                         ActionCache, Execution, WorkerCoordinator), embedded worker pool,
                         Prometheus /metrics and /healthz
    bw-exec/             breakwater-exec CLI (serve, worker, bench)
```

## Key mechanisms

### Merkle-aware incremental subtree OverlayFS

Materializing large input trees by copying or hardlinking scales linearly with
the number of files per action. `bw-sandbox` keeps a singleflight `TreeCache` of
immutable materialized `Directory` digests on disk:

- If an action's entire root digest is cached, it mounts the cached tree as an
  OverlayFS lowerdir with a per-action tmpfs upperdir in O(1) time.
- If a single source file changed (giving the action a new root digest), the
  stager walks the root `Directory` and checks each child subtree. Unchanged
  subtrees with at least `--subtree-threshold` entries (default 32, e.g. a
  large `include/` or SDK directory) are mounted directly via OverlayFS into the
  action root, while only the modified top-level entries are hardlinked.

On macOS or Linux hosts without OverlayFS privileges, `--staging auto` falls
back cleanly to hardlinks and then copies. Note that full mount-namespace
isolation (private `/tmp` tmpfs and `/work` bind-mount) is Linux-only; running
Breakwater's `LEAK_PROBE` or untrusted code on macOS requires pointing
`BW_REAPI_ENDPOINT` at a Linux `breakwater-exec` server or using `--executor docker`.

### Shared empty network namespace (`setns`)

Calling `unshare(CLONE_NEWNET)` per short-lived action serializes workers inside
the Linux kernel on `net_mutex` / `cleanup_net()` / `synchronize_rcu()`. On
startup, `bw-sandbox` creates a single empty network namespace (loopback DOWN,
no routes or interfaces) and keeps its `/proc/<pid>/ns/net` file descriptor
open. Each action joins that namespace via `setns(fd, CLONE_NEWNET)` inside
`pre_exec` alongside fresh `CLONE_NEWNS | CLONE_NEWIPC | CLONE_NEWUTS`
namespaces and a private `/tmp` tmpfs mount. On Linux 7.0 this cuts 8-way
concurrent namespace spawn overhead by 7.9x with identical network isolation.

### Action Cache referential integrity and pin-protected CAS eviction

When CAS evicts cold blobs while an Action Cache entry still references them,
clients using deferred materialization (such as Buck2) fail later when reading
an advertised output digest.

- `bw-cas` pins input and in-flight output digests with RAII `PinGuard`s so the
  evictor never deletes blobs referenced by an active execution.
- `ActionCache::get_verified` checks that every output file, output directory
  tree, stdout, and stderr digest referenced by an AC entry still exists in CAS
  before returning a hit. Missing blobs trigger automatic AC entry eviction and
  a clean cache miss rather than a broken remote fetch.

### Nondeterminism guard for Breakwater audits

Caching must never conceal verifier flakiness or nondeterminism. Two layers
enforce this:

1. In `src/breakwater/core/reapi.py`, Breakwater splits each trial into its
   `solve` and `verify` phases. Deterministic `solve` phases are cacheable
   (`BW_REAPI_CACHE_SOLVE=1`, default). Every `verify` phase and every
   `leaky_lookup` probe always sets `do_not_cache=True` and
   `skip_cache_lookup=True`.
2. In `bw-scheduler`, any `ExecuteRequest` with `skip_cache_lookup=true` or
   `action.do_not_cache=true` bypasses **both** the Action Cache lookup and
   in-flight singleflight coalescing, guaranteeing every verifier replicate runs
   independently.

## Using REAPI with Breakwater

Build the binary once:

```bash
cd rust && cargo build --release --bin breakwater-exec
```

Run Breakwater with `--executor reapi` (or `BW_EXECUTOR=reapi`):

```bash
breakwater doctor
breakwater audit -b builtin --executor reapi
```

If `BW_REAPI_ENDPOINT` is not already listening, `AuditSession` starts a local
`breakwater-exec serve` process for the duration of the run and shuts it down
on exit. You can also manage the server explicitly:

```bash
breakwater exec serve --listen 127.0.0.1:8980 --workers 8 --staging overlay
breakwater exec worker --coordinator http://127.0.0.1:8980 --concurrency 8
```

Environment variables:

| variable | default | meaning |
|---|---|---|
| `BW_EXECUTOR` | `docker` | `docker`, `subprocess`, or `reapi` |
| `BW_REAPI_ENDPOINT` | `127.0.0.1:8980` | gRPC endpoint of `breakwater-exec` |
| `BW_REAPI_BIN` | auto-discovered | explicit path to `breakwater-exec` binary |
| `BW_REAPI_CACHE_SOLVE` | `1` | cache deterministic `solve` phases in REAPI AC (`0` disables) |
| `BW_REAPI_STAGING` | `overlay` | `auto`, `overlay`, `hardlink`, or `copy` |
| `BW_REAPI_WORKERS` | `8` | embedded worker slots when running `serve` |

## Using with Buck2

`breakwater-exec` implements the REAPI v2 surfaces Buck2 uses: `Capabilities`,
`ContentAddressableStorage` (`FindMissingBlobs`, `BatchUpdateBlobs`,
`BatchReadBlobs`, `GetTree`), `ByteStream` (`Read`/`Write` for both
uncompressed and ZSTD `compressed-blobs` resources, SHA-256 and BLAKE3),
`ActionCache`, and `Execution` (`Execute`/`WaitExecution`).

Point `.buckconfig` at a running server:

```ini
[buck2_re_client]
engine_address = grpc://127.0.0.1:8980
action_cache_address = grpc://127.0.0.1:8980
cas_address = grpc://127.0.0.1:8980
instance_name = main
tls = false

[buck2]
digest_algorithms = BLAKE3
```

See [`examples/buck2-firmware/README.md`](../examples/buck2-firmware/README.md)
for a complete ARM Cortex-M4 firmware and host simulation example, and
[`studies/reapi/README.md`](../studies/reapi/README.md) for measured results.
