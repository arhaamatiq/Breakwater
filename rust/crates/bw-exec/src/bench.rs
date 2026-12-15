use anyhow::Result;
use bw_cas::{ActionCache, BlobKey, CasConfig, DigestAlgorithm, TieredCas};
use bw_proto::reapi::{
    action_cache_client::ActionCacheClient,
    content_addressable_storage_client::ContentAddressableStorageClient,
    execution_client::ExecutionClient, Action, ActionResult, BatchUpdateBlobsRequest, Command,
    Directory, ExecuteRequest, ExecuteResponse, FileNode, DirectoryNode,
    batch_update_blobs_request,
};
use bw_proto::rpc;
use bw_sandbox::{execute_action, SandboxConfig, StagedWorkspace, StagingMode, TreeCache};
use bw_scheduler::{ExecutionRequest, Scheduler, SchedulerConfig};
use bytes::Bytes;
use prost::Message;
use serde::Serialize;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::Semaphore;
use tokio_stream::StreamExt;

#[derive(Debug, Serialize)]
pub struct LatencySummary {
    pub count: usize,
    pub min_ms: f64,
    pub p50_ms: f64,
    pub p95_ms: f64,
    pub p99_ms: f64,
    pub max_ms: f64,
    pub mean_ms: f64,
}

pub fn summarize_us(mut samples_us: Vec<u64>) -> LatencySummary {
    if samples_us.is_empty() {
        return LatencySummary {
            count: 0,
            min_ms: 0.0,
            p50_ms: 0.0,
            p95_ms: 0.0,
            p99_ms: 0.0,
            max_ms: 0.0,
            mean_ms: 0.0,
        };
    }
    samples_us.sort_unstable();
    let n = samples_us.len();
    let pct = |p: f64| -> f64 {
        let idx = ((n - 1) as f64 * p).round() as usize;
        samples_us[idx.min(n - 1)] as f64 / 1000.0
    };
    let sum: u128 = samples_us.iter().map(|&v| v as u128).sum();
    LatencySummary {
        count: n,
        min_ms: samples_us[0] as f64 / 1000.0,
        p50_ms: pct(0.50),
        p95_ms: pct(0.95),
        p99_ms: pct(0.99),
        max_ms: samples_us[n - 1] as f64 / 1000.0,
        mean_ms: (sum as f64 / n as f64) / 1000.0,
    }
}

/// Build a realistic multi-directory C/C++ firmware-like tree in CAS:
/// - `include/` with `n_headers` immutable header files (grouped into subdirectories)
/// - `src/` with a mutable source file `main.c` whose content varies by `edit_version`
fn build_synthetic_tree(
    cas: &TieredCas,
    algo: DigestAlgorithm,
    n_headers: usize,
    file_size: usize,
    edit_version: usize,
) -> Result<BlobKey> {
    let chunk_size = 100usize;
    let mut include_subdirs = Vec::new();
    let mut created = 0usize;
    let mut bucket = 0usize;

    while created < n_headers {
        let count = (n_headers - created).min(chunk_size);
        let mut files = Vec::with_capacity(count);
        for i in 0..count {
            let idx = created + i;
            let mut body = format!("/* header {idx} */\n#pragma once\n#define HDR_{idx} {idx}\n")
                .into_bytes();
            if body.len() < file_size {
                body.resize(file_size, b' ');
            }
            let fk = cas.put(algo, Bytes::from(body))?;
            files.push(FileNode {
                name: format!("h_{idx:05}.h"),
                digest: Some(fk.to_proto()),
                is_executable: false,
                node_properties: None,
            });
        }
        files.sort_by(|a, b| a.name.cmp(&b.name));
        let sub_dir = Directory {
            files,
            ..Default::default()
        };
        let sub_key = cas.put_proto(algo, &sub_dir)?;
        include_subdirs.push(DirectoryNode {
            name: format!("pkg_{bucket:03}"),
            digest: Some(sub_key.to_proto()),
        });
        created += count;
        bucket += 1;
    }
    include_subdirs.sort_by(|a, b| a.name.cmp(&b.name));
    let include_dir = Directory {
        directories: include_subdirs,
        ..Default::default()
    };
    let include_key = cas.put_proto(algo, &include_dir)?;

    let src_body = format!("int main(void) {{ return {}; }}\n", edit_version);
    let src_key = cas.put(algo, Bytes::from(src_body))?;
    let src_dir = Directory {
        files: vec![FileNode {
            name: "main.c".into(),
            digest: Some(src_key.to_proto()),
            is_executable: false,
            node_properties: None,
        }],
        ..Default::default()
    };
    let src_dir_key = cas.put_proto(algo, &src_dir)?;

    let root = Directory {
        directories: vec![
            DirectoryNode {
                name: "include".into(),
                digest: Some(include_key.to_proto()),
            },
            DirectoryNode {
                name: "src".into(),
                digest: Some(src_dir_key.to_proto()),
            },
        ],
        ..Default::default()
    };
    Ok(cas.put_proto(algo, &root)?)
}

#[derive(Debug, Serialize)]
pub struct StagingBenchRow {
    pub mode: String,
    pub scenario: String,
    pub files: usize,
    pub actions: usize,
    pub concurrency: usize,
    pub wall_ms: f64,
    pub actions_per_sec: f64,
    pub stage_latency: LatencySummary,
    pub total_latency: LatencySummary,
    pub cleanup_latency: LatencySummary,
    pub files_staged_directly: u64,
    pub files_via_overlay: u64,
    pub overlay_mounts: u64,
    pub tree_cache_hits: u64,
}

/// Benchmark Copy vs Hardlink vs Merkle-OverlayFS input staging + real isolated
/// command execution under concurrency, for both warm-tree and incremental 1-file edit scenarios.
pub async fn run_staging_bench(
    files: usize,
    actions: usize,
    concurrency: usize,
    file_size: usize,
    scratch_dir: PathBuf,
    isolate_namespaces: bool,
) -> Result<Vec<StagingBenchRow>> {
    let mut rows = Vec::new();
    let modes = if cfg!(target_os = "linux") {
        vec![StagingMode::Copy, StagingMode::Hardlink, StagingMode::Overlay]
    } else {
        vec![StagingMode::Copy, StagingMode::Hardlink]
    };

    for scenario in ["warm_tree", "incremental_1file_edit"] {
        for &mode in &modes {
            // Keep CAS and scratch on the same filesystem so Hardlink executes
            // true zero-copy link(2) syscalls instead of hitting EXDEV fallback.
            std::fs::create_dir_all(&scratch_dir)?;
            let run_root = scratch_dir.join(format!(
                "bench-{}-{scenario}-{}",
                mode.as_str(),
                uuid::Uuid::new_v4().simple()
            ));
            let cas_root = run_root.join("cas");
            let cas = TieredCas::open(CasConfig {
                root: cas_root.clone(),
                max_ram_bytes: 512 * 1024 * 1024,
                ..Default::default()
            })?;
            let tc = TreeCache::open(&cas_root, 32)?;
            let algo = DigestAlgorithm::Blake3;

            // Pre-populate input trees in CAS (measures worker staging + sandbox, not upload).
            let base_root = build_synthetic_tree(&cas, algo, files, file_size, 0)?;
            let mut roots = Vec::with_capacity(actions);
            if scenario == "warm_tree" {
                for _ in 0..actions {
                    roots.push(base_root.clone());
                }
            } else {
                for i in 1..=actions {
                    roots.push(build_synthetic_tree(&cas, algo, files, file_size, i)?);
                }
            }

            let cmd = Command {
                arguments: vec![
                    "/bin/sh".into(),
                    "-c".into(),
                    "cat src/main.c include/pkg_000/h_00000.h > out/artifact.txt".into(),
                ],
                output_paths: vec!["out/artifact.txt".into()],
                ..Default::default()
            };
            let cmd_key = cas.put_proto(algo, &cmd)?;

            let cfg = SandboxConfig {
                staging_mode: mode,
                scratch_dir: run_root.join("scratch"),
                isolate_namespaces,
                isolate_network_default: isolate_namespaces,
                ..Default::default()
            };

            // Warmup 1 action so TreeCache reflects steady-state warm/incremental execution.
            let warm_act = Action {
                command_digest: Some(cmd_key.to_proto()),
                input_root_digest: Some(base_root.to_proto()),
                ..Default::default()
            };
            let warm_out = execute_action(&cas, &tc, &cfg, algo, &warm_act, &cmd, None).await?;
            assert_eq!(warm_out.action_result.exit_code, 0, "warmup action failed");

            let sem = Arc::new(Semaphore::new(concurrency));
            let t0 = Instant::now();
            let mut join_set = tokio::task::JoinSet::new();

            for root_key in roots {
                let permit = sem.clone().acquire_owned().await?;
                let cas_c = Arc::clone(&cas);
                let tc_c = Arc::clone(&tc);
                let cfg_c = cfg.clone();
                let cmd_c = cmd.clone();
                let cmd_k = cmd_key.clone();
                join_set.spawn(async move {
                    let _p = permit;
                    let act = Action {
                        command_digest: Some(cmd_k.to_proto()),
                        input_root_digest: Some(root_key.to_proto()),
                        ..Default::default()
                    };
                    let at0 = Instant::now();
                    let res = execute_action(&cas_c, &tc_c, &cfg_c, algo, &act, &cmd_c, None).await?;
                    let total_us = at0.elapsed().as_micros() as u64;
                    assert_eq!(res.action_result.exit_code, 0);
                    assert_eq!(res.action_result.output_files.len(), 1);
                    Ok::<_, anyhow::Error>((total_us, res.staging_stats))
                });
            }

            let mut stage_us = Vec::with_capacity(actions);
            let mut total_us = Vec::with_capacity(actions);
            let mut cleanup_us = Vec::with_capacity(actions);
            let mut direct_files = 0u64;
            let mut overlay_files = 0u64;
            let mut overlay_mounts = 0u64;
            let mut tree_hits = 0u64;

            while let Some(item) = join_set.join_next().await {
                let (tot, st) = item??;
                stage_us.push(st.stage_us);
                total_us.push(tot);
                cleanup_us.push(st.cleanup_us);
                direct_files += st.files_staged_directly;
                overlay_files += st.files_via_overlay;
                overlay_mounts += st.overlay_mounts;
                tree_hits += st.tree_cache_hits;
            }
            let wall_ms = t0.elapsed().as_secs_f64() * 1000.0;
            let _ = bw_sandbox::remove_tree_writable(&run_root);
            let _ = StagedWorkspace::cleanup; // keep import clean

            rows.push(StagingBenchRow {
                mode: mode.as_str().into(),
                scenario: scenario.into(),
                files,
                actions,
                concurrency,
                wall_ms,
                actions_per_sec: actions as f64 / (wall_ms / 1000.0),
                stage_latency: summarize_us(stage_us),
                total_latency: summarize_us(total_us),
                cleanup_latency: summarize_us(cleanup_us),
                files_staged_directly: direct_files,
                files_via_overlay: overlay_files,
                overlay_mounts,
                tree_cache_hits: tree_hits,
            });
        }
    }
    Ok(rows)
}

#[derive(Debug, Serialize)]
pub struct ConcurrencyBenchReport {
    pub target: String,
    pub total_actions: usize,
    pub unique_actions: usize,
    pub concurrent_clients: usize,
    pub skip_cache: bool,
    pub wall_ms: f64,
    pub throughput_actions_per_sec: f64,
    pub cache_hits: u64,
    pub coalesced_or_cached: u64,
    pub failures: u64,
    pub latency: LatencySummary,
}

/// Drive high-concurrency REAPI v2 gRPC Execute traffic against any REAPI server
/// (breakwater-exec OR NativeLink!) to compare apples-to-apples throughput & tail latency.
pub async fn run_reapi_concurrency_bench(
    endpoint: String,
    total_actions: usize,
    unique_actions: usize,
    concurrent_clients: usize,
    skip_cache: bool,
    command_sleep_ms: u64,
) -> Result<ConcurrencyBenchReport> {
    // Open a small pool of HTTP/2 connections when concurrency is high so a single
    // client-side h2 flow-control window doesn't bottleneck 1,000+ concurrent streams.
    let pool_size = (concurrent_clients / 128).clamp(1, 16);
    let mut channels = Vec::with_capacity(pool_size);
    for _ in 0..pool_size {
        let ch = tonic::transport::Endpoint::from_shared(endpoint.clone())?
            .tcp_nodelay(true)
            .http2_adaptive_window(true)
            .connect()
            .await?;
        channels.push(ch);
    }
    let channel = channels[0].clone();

    let mut cas_client = ContentAddressableStorageClient::new(channel.clone());
    let mut _ac_client = ActionCacheClient::new(channel.clone());
    let algo = DigestAlgorithm::Sha256;

    // Upload empty input root + unique Command/Action pairs once.
    let empty_dir = Directory::default();
    let empty_bytes = Bytes::from(empty_dir.encode_to_vec());
    let empty_key = BlobKey::from_bytes(algo, &empty_bytes);

    let mut upload_reqs = vec![batch_update_blobs_request::Request {
        digest: Some(empty_key.to_proto()),
        data: empty_bytes.to_vec(),
        compressor: 0,
    }];

    let mut action_digests = Vec::with_capacity(unique_actions);
    for i in 0..unique_actions {
        let script = if command_sleep_ms > 0 {
            format!("sleep 0.{:03}; echo action-{i} > out.txt", command_sleep_ms)
        } else {
            format!("echo action-{i} > out.txt")
        };
        let cmd = Command {
            arguments: vec!["/bin/sh".into(), "-c".into(), script],
            output_paths: vec!["out.txt".into()],
            ..Default::default()
        };
        let cmd_bytes = cmd.encode_to_vec();
        let cmd_key = BlobKey::from_bytes(algo, &cmd_bytes);

        let act = Action {
            command_digest: Some(cmd_key.to_proto()),
            input_root_digest: Some(empty_key.to_proto()),
            do_not_cache: skip_cache,
            ..Default::default()
        };
        let act_bytes = act.encode_to_vec();
        let act_key = BlobKey::from_bytes(algo, &act_bytes);
        action_digests.push(act_key.clone());

        upload_reqs.push(batch_update_blobs_request::Request {
            digest: Some(cmd_key.to_proto()),
            data: cmd_bytes,
            compressor: 0,
        });
        upload_reqs.push(batch_update_blobs_request::Request {
            digest: Some(act_key.to_proto()),
            data: act_bytes,
            compressor: 0,
        });
    }

    for chunk in upload_reqs.chunks(200) {
        cas_client
            .batch_update_blobs(BatchUpdateBlobsRequest {
                instance_name: "main".into(),
                requests: chunk.to_vec(),
                digest_function: algo.to_proto(),
            })
            .await?;
    }

    let sem = Arc::new(Semaphore::new(concurrent_clients));
    let cache_hits = Arc::new(AtomicU64::new(0));
    let coalesced = Arc::new(AtomicU64::new(0));
    let failures = Arc::new(AtomicU64::new(0));

    let t0 = Instant::now();
    let mut join_set = tokio::task::JoinSet::new();

    for i in 0..total_actions {
        let permit = sem.clone().acquire_owned().await?;
        let mut exec_client = ExecutionClient::new(channels[i % channels.len()].clone());
        let act_digest = action_digests[i % unique_actions].clone();
        let hits = Arc::clone(&cache_hits);
        let coal = Arc::clone(&coalesced);
        let fails = Arc::clone(&failures);

        join_set.spawn(async move {
            let _p = permit;
            let at0 = Instant::now();
            let stream_res = exec_client
                .execute(ExecuteRequest {
                    instance_name: "main".into(),
                    skip_cache_lookup: skip_cache,
                    action_digest: Some(act_digest.to_proto()),
                    digest_function: algo.to_proto(),
                    ..Default::default()
                })
                .await;

            let mut ok = false;
            if let Ok(resp) = stream_res {
                let mut stream = resp.into_inner();
                while let Some(item) = stream.next().await {
                    if let Ok(op) = item {
                        if op.done {
                            if let Some(bw_proto::longrunning::operation::Result::Response(any)) =
                                op.result
                            {
                                if let Ok(er) = ExecuteResponse::decode(any.value.as_slice()) {
                                    let status_ok =
                                        er.status.as_ref().map(|s| s.code == 0).unwrap_or(true);
                                    let exit_ok =
                                        er.result.as_ref().map(|r| r.exit_code == 0).unwrap_or(false);
                                    if status_ok && exit_ok {
                                        ok = true;
                                        if er.cached_result {
                                            hits.fetch_add(1, Ordering::Relaxed);
                                        }
                                        if er.cached_result || er.message.contains("coalesced") {
                                            coal.fetch_add(1, Ordering::Relaxed);
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            if !ok {
                fails.fetch_add(1, Ordering::Relaxed);
            }
            at0.elapsed().as_micros() as u64
        });
    }

    let mut samples = Vec::with_capacity(total_actions);
    while let Some(res) = join_set.join_next().await {
        samples.push(res?);
    }
    let wall_ms = t0.elapsed().as_secs_f64() * 1000.0;

    Ok(ConcurrencyBenchReport {
        target: endpoint,
        total_actions,
        unique_actions,
        concurrent_clients,
        skip_cache,
        wall_ms,
        throughput_actions_per_sec: total_actions as f64 / (wall_ms / 1000.0),
        cache_hits: cache_hits.load(Ordering::Relaxed),
        coalesced_or_cached: coalesced.load(Ordering::Relaxed),
        failures: failures.load(Ordering::Relaxed),
        latency: summarize_us(samples),
    })
}

#[derive(Debug, Serialize)]
pub struct FaultCampaignReport {
    pub total_actions: usize,
    pub workers: usize,
    pub seed: u64,
    pub wall_ms: f64,
    pub throughput_actions_per_sec: f64,
    pub faults_injected: FaultCounts,
    pub invariants: bw_scheduler::InvariantReport,
    pub ac_integrity_repairs: u64,
    pub pin_protected_skips: u64,
}

#[derive(Debug, Default, Serialize)]
pub struct FaultCounts {
    pub worker_crashes: u64,
    pub worker_stalls_zombie: u64,
    pub graceful_releases: u64,
    pub double_submits: u64,
    pub cas_evictions_repaired: u64,
}

/// Deterministic seeded fault-injection campaign over N (e.g., 100,000+) actions:
/// injects worker crashes (silent lease expiry), zombie stalls past lease TTL +
/// late stale submission, double submissions, graceful SIGTERM releases, and
/// AC/CAS referential integrity corruption repairs, checking EVERY safety and
/// liveness invariant at the end.
pub async fn run_fault_campaign(
    total_actions: usize,
    workers: usize,
    seed: u64,
) -> Result<FaultCampaignReport> {
    let tmp = tempfile::tempdir()?;
    let cas = TieredCas::open(CasConfig {
        root: tmp.path().join("cas"),
        ..Default::default()
    })?;
    let ac = ActionCache::open(tmp.path().join("cas"))?;
    let sched = Scheduler::new(
        SchedulerConfig {
            lease_ttl: Duration::from_millis(25),
            reaper_interval: Duration::from_millis(5),
            max_attempts: 6,
            enable_coalescing: true,
            record_audit_events: true,
        },
        Arc::clone(&cas),
        Arc::clone(&ac),
    );
    let reaper = sched.spawn_reaper();

    let t0 = Instant::now();
    // Submit all actions across 8 logical clients with mixed priorities & cacheability.
    let mut handles = Vec::with_capacity(total_actions);
    for i in 0..total_actions {
        let do_not_cache = i % 3 == 0;
        let digest = BlobKey::from_bytes(DigestAlgorithm::Sha256, format!("fault-act-{i}").as_bytes());
        let h = sched.submit(ExecutionRequest {
            instance_name: "fault".into(),
            algo: DigestAlgorithm::Sha256,
            action_digest: digest,
            skip_cache_lookup: do_not_cache,
            do_not_cache,
            priority: (i % 5) as i32,
            client_id: format!("client-{}", i % 8),
        });
        handles.push(h);
    }

    let crashes = Arc::new(AtomicU64::new(0));
    let stalls = Arc::new(AtomicU64::new(0));
    let releases = Arc::new(AtomicU64::new(0));
    let doubles = Arc::new(AtomicU64::new(0));
    let done_flag = Arc::new(std::sync::atomic::AtomicBool::new(false));

    let mut worker_tasks = Vec::with_capacity(workers);
    for w in 0..workers {
        let s = Arc::clone(&sched);
        let c = Arc::clone(&crashes);
        let st = Arc::clone(&stalls);
        let rl = Arc::clone(&releases);
        let db = Arc::clone(&doubles);
        let df = Arc::clone(&done_flag);
        worker_tasks.push(tokio::spawn(async move {
            let mut rng = seed.wrapping_add((w as u64 + 1).wrapping_mul(0x9E3779B97F4A7C15));
            let wid = format!("fault-w{w}");
            let mut next_rand = move || -> u64 {
                rng ^= rng << 13;
                rng ^= rng >> 7;
                rng ^= rng << 17;
                rng
            };

            while !df.load(Ordering::Relaxed) {
                let Some(lease) = s.claim_wait(&wid, Duration::from_millis(20)).await else {
                    if s.metrics.completed.load(Ordering::Relaxed)
                        + s.metrics.failed.load(Ordering::Relaxed)
                        >= total_actions as u64
                    {
                        break;
                    }
                    continue;
                };

                let roll = next_rand() % 1000;
                // Only inject destructive faults on attempt 1-2 so max_attempts=6 always recovers.
                if lease.attempt <= 2 && roll < 12 {
                    // Crash: drop lease silently -> reaper must expire & requeue.
                    c.fetch_add(1, Ordering::Relaxed);
                    continue;
                } else if lease.attempt <= 2 && roll < 22 {
                    // Graceful SIGTERM release -> immediate requeue.
                    if s.release(&lease.operation_id, &wid, lease.lease_epoch, "injected sigterm") {
                        rl.fetch_add(1, Ordering::Relaxed);
                    }
                    continue;
                } else if lease.attempt <= 2 && roll < 30 {
                    // Stall past lease TTL then resume as zombie and submit stale result.
                    st.fetch_add(1, Ordering::Relaxed);
                    let s2 = Arc::clone(&s);
                    let wid2 = wid.clone();
                    tokio::spawn(async move {
                        tokio::time::sleep(Duration::from_millis(40)).await;
                        // Heartbeat must be fenced once reaped/reclaimed.
                        let _ = s2.heartbeat(&lease.operation_id, &wid2, lease.lease_epoch);
                        s2.complete(
                            &lease.operation_id,
                            &wid2,
                            lease.lease_epoch,
                            lease.attempt,
                            ActionResult {
                                exit_code: 0,
                                ..Default::default()
                            },
                            rpc::Status::default(),
                        );
                    });
                    continue;
                }

                // Normal completion (with occasional duplicate submit race).
                let res = ActionResult {
                    exit_code: 0,
                    ..Default::default()
                };
                s.complete(
                    &lease.operation_id,
                    &wid,
                    lease.lease_epoch,
                    lease.attempt,
                    res.clone(),
                    rpc::Status::default(),
                );
                if roll >= 985 {
                    db.fetch_add(1, Ordering::Relaxed);
                    s.complete(
                        &lease.operation_id,
                        &wid,
                        lease.lease_epoch,
                        lease.attempt,
                        res,
                        rpc::Status::default(),
                    );
                }
            }
        }));
    }

    // Wait for every submitted handle to finish.
    for mut h in handles {
        while !h.rx.borrow_and_update().done {
            let _ = h.rx.changed().await;
        }
    }
    // Allow delayed zombie tasks a brief window to fire stale submissions for verification.
    tokio::time::sleep(Duration::from_millis(80)).await;
    done_flag.store(true, Ordering::SeqCst);
    sched.wake_all();
    for t in worker_tasks {
        let _ = t.await;
    }
    reaper.abort();

    // Also fault-test AC/CAS referential integrity under forced eviction (50 entries).
    let mut cas_evict_repaired = 0u64;
    for i in 0..50usize {
        let out_b = cas.put(DigestAlgorithm::Blake3, Bytes::from(format!("artifact-{i}")))?;
        let ak = bw_cas::ActionCacheKey {
            instance_name: "fault".into(),
            algo: DigestAlgorithm::Blake3,
            action_digest: BlobKey::from_bytes(DigestAlgorithm::Blake3, format!("ac-{i}").as_bytes()),
        };
        ac.put(
            ak.clone(),
            ActionResult {
                output_files: vec![bw_proto::reapi::OutputFile {
                    path: "out.bin".into(),
                    digest: Some(out_b.to_proto()),
                    ..Default::default()
                }],
                exit_code: 0,
                ..Default::default()
            },
            &cas,
        )?;
        cas.delete_for_test(&out_b);
        assert!(ac.get_verified(&ak, &cas)?.is_none());
        cas_evict_repaired += 1;
    }

    let wall_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let invariants = sched.verify_invariants();

    Ok(FaultCampaignReport {
        total_actions,
        workers,
        seed,
        wall_ms,
        throughput_actions_per_sec: total_actions as f64 / (wall_ms / 1000.0),
        faults_injected: FaultCounts {
            worker_crashes: crashes.load(Ordering::Relaxed),
            worker_stalls_zombie: stalls.load(Ordering::Relaxed),
            graceful_releases: releases.load(Ordering::Relaxed),
            double_submits: doubles.load(Ordering::Relaxed),
            cas_evictions_repaired: cas_evict_repaired,
        },
        invariants,
        ac_integrity_repairs: ac.metrics.integrity_repairs.load(Ordering::Relaxed),
        pin_protected_skips: cas.metrics.pin_protected_skips.load(Ordering::Relaxed),
    })
}
