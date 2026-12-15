mod bench;

use anyhow::Result;
use bw_cas::{ActionCache, BlobKey, CasConfig, DigestAlgorithm, TieredCas};
use bw_proto::reapi::{
    content_addressable_storage_client::ContentAddressableStorageClient, Action, ActionResult,
    BatchReadBlobsRequest, BatchUpdateBlobsRequest, Command, FindMissingBlobsRequest,
    batch_update_blobs_request,
};
use bw_proto::rpc;
use bw_proto::worker_v1::{
    worker_coordinator_client::WorkerCoordinatorClient, ClaimWorkRequest, CompleteWorkRequest,
    HeartbeatRequest, RegisterWorkerRequest, ReleaseWorkRequest,
};
use bw_reapi::{serve_grpc, serve_metrics, LocalWorkerPool, ReapiService};
use bw_sandbox::{execute_action, SandboxConfig, StagingMode, TreeCache};
use bw_scheduler::{Scheduler, SchedulerConfig};
use bytes::Bytes;
use clap::{Parser, Subcommand};
use std::collections::HashMap;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tracing_subscriber::EnvFilter;

#[derive(Parser)]
#[command(name = "breakwater-exec", about = "Breakwater Rust/Tokio REAPI v2 execution engine")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Run the REAPI v2 server (CAS + ActionCache + Execution + optional embedded workers)
    Serve {
        #[arg(long, env = "BW_REAPI_LISTEN", default_value = "127.0.0.1:8980")]
        listen: SocketAddr,
        #[arg(long, env = "BW_REAPI_METRICS", default_value = "127.0.0.1:9102")]
        metrics_listen: String,
        #[arg(long, env = "BW_REAPI_CACHE_DIR")]
        cache_dir: Option<PathBuf>,
        #[arg(long, env = "BW_REAPI_SCRATCH_DIR")]
        scratch_dir: Option<PathBuf>,
        #[arg(long, env = "BW_REAPI_WORKERS", default_value_t = default_workers())]
        workers: usize,
        #[arg(long, env = "BW_REAPI_STAGING", default_value = default_staging())]
        staging: String,
        #[arg(long, default_value_t = 32)]
        subtree_threshold: usize,
        #[arg(long, default_value_t = 512)]
        max_ram_mb: usize,
        #[arg(long, default_value_t = 4096)]
        max_disk_mb: u64,
        #[arg(long, default_value_t = 30_000)]
        lease_ms: u64,
        #[arg(long, default_value_t = 250)]
        reaper_ms: u64,
        #[arg(long)]
        no_namespaces: bool,
        #[arg(long)]
        allow_network: bool,
        #[arg(long)]
        no_coalesce: bool,
    },
    /// Run a standalone remote worker connected to a breakwater-exec scheduler over gRPC
    Worker {
        #[arg(long, env = "BW_REAPI_ENDPOINT", default_value = "http://127.0.0.1:8980")]
        endpoint: String,
        #[arg(long)]
        id: Option<String>,
        #[arg(long, default_value_t = 4)]
        concurrency: usize,
        #[arg(long)]
        cache_dir: Option<PathBuf>,
        #[arg(long)]
        scratch_dir: Option<PathBuf>,
        #[arg(long, default_value = default_staging())]
        staging: String,
        #[arg(long)]
        no_namespaces: bool,
        #[arg(long)]
        allow_network: bool,
    },
    /// Reproducible benchmark suites (staging, concurrency, faults)
    Bench {
        #[command(subcommand)]
        suite: BenchSuite,
    },
}

#[derive(Subcommand)]
enum BenchSuite {
    /// Head-to-head Copy vs Hardlink vs Merkle OverlayFS input staging benchmark
    Staging {
        #[arg(long, default_value_t = 1000)]
        files: usize,
        #[arg(long, default_value_t = 64)]
        actions: usize,
        #[arg(long, default_value_t = 8)]
        concurrency: usize,
        #[arg(long, default_value_t = 512)]
        file_size: usize,
        #[arg(long)]
        scratch_dir: Option<PathBuf>,
        #[arg(long)]
        no_namespaces: bool,
    },
    /// High-concurrency REAPI v2 Execute benchmark (works against breakwater-exec or NativeLink)
    Concurrency {
        #[arg(long, default_value = "http://127.0.0.1:8980")]
        endpoint: String,
        #[arg(long, default_value_t = 1200)]
        actions: usize,
        #[arg(long, default_value_t = 200)]
        unique: usize,
        #[arg(long, default_value_t = 128)]
        clients: usize,
        #[arg(long)]
        skip_cache: bool,
        #[arg(long, default_value_t = 0)]
        sleep_ms: u64,
    },
    /// Large-scale seeded fault-injection campaign checking scheduler & cache invariants
    Faults {
        #[arg(long, default_value_t = 100_000)]
        actions: usize,
        #[arg(long, default_value_t = 64)]
        workers: usize,
        #[arg(long, default_value_t = 42)]
        seed: u64,
    },
}

fn default_workers() -> usize {
    std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4)
}

fn default_staging() -> &'static str {
    if cfg!(target_os = "linux") {
        "overlay"
    } else {
        "hardlink"
    }
}

fn default_cache_dir() -> PathBuf {
    if let Ok(home) = std::env::var("BW_HOME") {
        return PathBuf::from(home).join("reapi-cache");
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home).join(".breakwater").join("reapi-cache");
    }
    std::env::temp_dir().join("breakwater-reapi-cache")
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_writer(std::io::stderr)
        .init();

    let cli = Cli::parse();
    match cli.cmd {
        Cmd::Serve {
            listen,
            metrics_listen,
            cache_dir,
            scratch_dir,
            workers,
            staging,
            subtree_threshold,
            max_ram_mb,
            max_disk_mb,
            lease_ms,
            reaper_ms,
            no_namespaces,
            allow_network,
            no_coalesce,
        } => {
            let cache_root = cache_dir.unwrap_or_else(default_cache_dir);
            let staging_mode = StagingMode::from_str_name(&staging)
                .ok_or_else(|| anyhow::anyhow!("unknown staging mode: {staging}"))?;

            let cas = TieredCas::open(CasConfig {
                root: cache_root.clone(),
                max_ram_bytes: max_ram_mb * 1024 * 1024,
                max_disk_bytes: max_disk_mb * 1024 * 1024,
                ..Default::default()
            })?;
            let ac = ActionCache::open(cache_root.clone())?;
            let tree_cache = TreeCache::open(&cache_root, subtree_threshold)?;

            let scheduler = Scheduler::new(
                SchedulerConfig {
                    lease_ttl: Duration::from_millis(lease_ms),
                    reaper_interval: Duration::from_millis(reaper_ms),
                    max_attempts: 4,
                    enable_coalescing: !no_coalesce,
                    record_audit_events: true,
                },
                Arc::clone(&cas),
                Arc::clone(&ac),
            );
            let reaper_handle = scheduler.spawn_reaper();

            let mut effective_ns = !no_namespaces && cfg!(target_os = "linux");
            let mut effective_staging = staging_mode;
            if effective_ns && !bw_sandbox::linux_namespaces_supported() {
                tracing::warn!(
                    "Linux namespaces unavailable in this environment; falling back to unsandboxed hardlink staging"
                );
                effective_ns = false;
                if matches!(effective_staging, StagingMode::Overlay) {
                    effective_staging = StagingMode::Hardlink;
                }
            }

            let mut sandbox_cfg = SandboxConfig {
                staging_mode: effective_staging,
                isolate_namespaces: effective_ns,
                isolate_network_default: !allow_network && effective_ns,
                ..Default::default()
            };
            if let Some(sc) = scratch_dir {
                sandbox_cfg.scratch_dir = sc;
            }

            let pool = if workers > 0 {
                Some(LocalWorkerPool::spawn(
                    "local".into(),
                    workers,
                    Arc::clone(&scheduler),
                    Arc::clone(&cas),
                    Arc::clone(&tree_cache),
                    sandbox_cfg,
                ))
            } else {
                None
            };

            let metrics_handle = if !metrics_listen.is_empty() && metrics_listen != "none" {
                let addr: SocketAddr = metrics_listen.parse()?;
                let cas_m = Arc::clone(&cas);
                let ac_m = Arc::clone(&ac);
                let sc_m = Arc::clone(&scheduler);
                let tc_m = Arc::clone(&tree_cache);
                Some(tokio::spawn(async move {
                    if let Err(e) = serve_metrics(addr, cas_m, ac_m, sc_m, tc_m).await {
                        tracing::warn!(error = %e, "metrics server exited");
                    }
                }))
            } else {
                None
            };

            tracing::info!(
                %listen,
                workers,
                staging = staging_mode.as_str(),
                cache = %cache_root.display(),
                coalescing = !no_coalesce,
                "breakwater-exec REAPI v2 server ready"
            );

            let state = ReapiService {
                cas: Arc::clone(&cas),
                ac: Arc::clone(&ac),
                scheduler: Arc::clone(&scheduler),
            };

            let shutdown = async {
                let _ = tokio::signal::ctrl_c().await;
                tracing::info!("shutdown signal received");
            };

            serve_grpc(listen, state, shutdown).await?;

            if let Some(p) = pool {
                p.shutdown(&scheduler).await;
            }
            reaper_handle.abort();
            if let Some(mh) = metrics_handle {
                mh.abort();
            }
            Ok(())
        }
        Cmd::Worker {
            endpoint,
            id,
            concurrency,
            cache_dir,
            scratch_dir,
            staging,
            no_namespaces,
            allow_network,
        } => {
            let mut effective_ns = !no_namespaces && cfg!(target_os = "linux");
            let mut effective_staging = StagingMode::from_str_name(&staging)
                .ok_or_else(|| anyhow::anyhow!("unknown staging mode: {staging}"))?;
            if effective_ns && !bw_sandbox::linux_namespaces_supported() {
                tracing::warn!(
                    "Linux namespaces unavailable in this environment; falling back to unsandboxed hardlink staging"
                );
                effective_ns = false;
                if matches!(effective_staging, StagingMode::Overlay) {
                    effective_staging = StagingMode::Hardlink;
                }
            }
            run_remote_worker(
                endpoint,
                id.unwrap_or_else(|| format!("worker-{}", uuid::Uuid::new_v4().simple())),
                concurrency,
                cache_dir.unwrap_or_else(|| default_cache_dir().join("worker")),
                scratch_dir,
                effective_staging,
                effective_ns,
                !allow_network && effective_ns,
            )
            .await
        }
        Cmd::Bench { suite } => match suite {
            BenchSuite::Staging {
                files,
                actions,
                concurrency,
                file_size,
                scratch_dir,
                no_namespaces,
            } => {
                let sc = scratch_dir.unwrap_or_else(|| SandboxConfig::default().scratch_dir);
                let rows = bench::run_staging_bench(
                    files,
                    actions,
                    concurrency,
                    file_size,
                    sc,
                    !no_namespaces && cfg!(target_os = "linux"),
                )
                .await?;
                println!("{}", serde_json::to_string_pretty(&rows)?);
                Ok(())
            }
            BenchSuite::Concurrency {
                endpoint,
                actions,
                unique,
                clients,
                skip_cache,
                sleep_ms,
            } => {
                let rep = bench::run_reapi_concurrency_bench(
                    endpoint, actions, unique, clients, skip_cache, sleep_ms,
                )
                .await?;
                println!("{}", serde_json::to_string_pretty(&rep)?);
                Ok(())
            }
            BenchSuite::Faults {
                actions,
                workers,
                seed,
            } => {
                let rep = bench::run_fault_campaign(actions, workers, seed).await?;
                println!("{}", serde_json::to_string_pretty(&rep)?);
                if !rep.invariants.ok {
                    anyhow::bail!("fault campaign reported invariant violations");
                }
                Ok(())
            }
        },
    }
}

#[allow(clippy::too_many_arguments)]
async fn run_remote_worker(
    endpoint: String,
    worker_id: String,
    concurrency: usize,
    cache_dir: PathBuf,
    scratch_dir: Option<PathBuf>,
    staging: StagingMode,
    isolate_namespaces: bool,
    isolate_network: bool,
) -> Result<()> {
    let channel = tonic::transport::Endpoint::from_shared(endpoint.clone())?
        .tcp_nodelay(true)
        .connect()
        .await?;

    let mut coord = WorkerCoordinatorClient::new(channel.clone());
    let reg = coord
        .register_worker(RegisterWorkerRequest {
            worker_id: worker_id.clone(),
            node_name: std::env::var("NODE_NAME").unwrap_or_default(),
            concurrency: concurrency as u32,
            properties: HashMap::new(),
        })
        .await?
        .into_inner();
    let hb_ms = reg.heartbeat_interval_ms.max(250);

    let cas = TieredCas::open(CasConfig {
        root: cache_dir.clone(),
        ..Default::default()
    })?;
    let tree_cache = TreeCache::open(&cache_dir, 32)?;
    let mut base_cfg = SandboxConfig {
        staging_mode: staging,
        isolate_namespaces,
        isolate_network_default: isolate_network,
        worker_name: worker_id.clone(),
        ..Default::default()
    };
    if let Some(sc) = scratch_dir {
        base_cfg.scratch_dir = sc;
    }

    let stop = Arc::new(AtomicBool::new(false));
    let stop_sig = Arc::clone(&stop);
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        stop_sig.store(true, Ordering::SeqCst);
    });

    tracing::info!(%worker_id, %endpoint, concurrency, "remote worker started");
    let mut handles = Vec::with_capacity(concurrency);
    for slot in 0..concurrency {
        let slot_id = format!("{worker_id}-s{slot}");
        let ch = channel.clone();
        let cas = Arc::clone(&cas);
        let tc = Arc::clone(&tree_cache);
        let mut cfg = base_cfg.clone();
        cfg.worker_name = slot_id.clone();
        let stop = Arc::clone(&stop);

        handles.push(tokio::spawn(async move {
            let mut coord = WorkerCoordinatorClient::new(ch.clone());
            let mut remote_cas = ContentAddressableStorageClient::new(ch.clone());
            while !stop.load(Ordering::Relaxed) {
                let resp = match coord
                    .claim_work(ClaimWorkRequest {
                        worker_id: slot_id.clone(),
                        wait_timeout_ms: 1000,
                        properties: HashMap::new(),
                    })
                    .await
                {
                    Ok(r) => r.into_inner(),
                    Err(e) => {
                        tracing::warn!(error = %e, "claim_work failed");
                        tokio::time::sleep(Duration::from_millis(500)).await;
                        continue;
                    }
                };
                let Some(work) = resp.assignment else {
                    continue;
                };
                if stop.load(Ordering::Relaxed) {
                    let _ = coord
                        .release_work(ReleaseWorkRequest {
                            worker_id: slot_id.clone(),
                            operation_id: work.operation_id,
                            lease_epoch: work.lease_epoch,
                            reason: "worker shutdown".into(),
                        })
                        .await;
                    break;
                }

                // Heartbeat loop fenced by lease_epoch.
                let mut hb_client = WorkerCoordinatorClient::new(ch.clone());
                let hb_op = work.operation_id.clone();
                let hb_wid = slot_id.clone();
                let hb_epoch = work.lease_epoch;
                let hb_task = tokio::spawn(async move {
                    let mut ticker = tokio::time::interval(Duration::from_millis(hb_ms));
                    ticker.tick().await;
                    loop {
                        ticker.tick().await;
                        match hb_client
                            .heartbeat(HeartbeatRequest {
                                worker_id: hb_wid.clone(),
                                operation_id: hb_op.clone(),
                                lease_epoch: hb_epoch,
                            })
                            .await
                        {
                            Ok(r) if !r.get_ref().lease_valid => break,
                            Err(_) => break,
                            _ => {}
                        }
                    }
                });

                let exec_res = execute_remote_work(&mut remote_cas, &cas, &tc, &cfg, &work).await;
                hb_task.abort();

                match exec_res {
                    Ok(action_result) => {
                        let _ = coord
                            .complete_work(CompleteWorkRequest {
                                worker_id: slot_id.clone(),
                                operation_id: work.operation_id,
                                lease_epoch: work.lease_epoch,
                                attempt: work.attempt,
                                action_result: Some(action_result),
                                status: Some(rpc::Status::default()),
                                cached_result: false,
                            })
                            .await;
                    }
                    Err(e) => {
                        let _ = coord
                            .release_work(ReleaseWorkRequest {
                                worker_id: slot_id.clone(),
                                operation_id: work.operation_id,
                                lease_epoch: work.lease_epoch,
                                reason: e.to_string(),
                            })
                            .await;
                    }
                }
            }
        }));
    }

    for h in handles {
        let _ = h.await;
    }
    Ok(())
}

async fn execute_remote_work(
    remote_cas: &mut ContentAddressableStorageClient<tonic::transport::Channel>,
    local_cas: &Arc<TieredCas>,
    tc: &Arc<TreeCache>,
    cfg: &SandboxConfig,
    work: &bw_proto::worker_v1::WorkAssignment,
) -> Result<ActionResult> {
    let algo = DigestAlgorithm::from_proto(work.digest_function)?;
    let act_d = work
        .action_digest
        .as_ref()
        .ok_or_else(|| anyhow::anyhow!("missing action digest"))?;
    let act_key = BlobKey::from_proto(algo, act_d)?;

    sync_blobs_down(remote_cas, local_cas, &work.instance_name, algo, &[act_key.clone()]).await?;
    let action = local_cas
        .get_proto::<Action>(&act_key)?
        .ok_or_else(|| anyhow::anyhow!("action missing after sync"))?;

    let cmd_d = action
        .command_digest
        .as_ref()
        .ok_or_else(|| anyhow::anyhow!("missing command digest"))?;
    let cmd_key = BlobKey::from_proto(algo, cmd_d)?;
    sync_blobs_down(remote_cas, local_cas, &work.instance_name, algo, &[cmd_key.clone()]).await?;
    let cmd = local_cas
        .get_proto::<Command>(&cmd_key)?
        .ok_or_else(|| anyhow::anyhow!("command missing after sync"))?;

    if let Some(root_d) = &action.input_root_digest {
        if !root_d.hash.is_empty() {
            let root_key = BlobKey::from_proto(algo, root_d)?;
            sync_tree_down(remote_cas, local_cas, &work.instance_name, algo, &root_key).await?;
        }
    }

    let outcome = execute_action(local_cas, tc, cfg, algo, &action, &cmd, None).await?;
    let res = outcome.action_result;

    // Push any output blobs missing from the remote CAS back up before CompleteWork.
    let mut to_push = Vec::new();
    for f in &res.output_files {
        if let Some(d) = &f.digest {
            to_push.push(BlobKey::from_proto(algo, d)?);
        }
    }
    if let Some(d) = &res.stdout_digest {
        if !d.hash.is_empty() {
            to_push.push(BlobKey::from_proto(algo, d)?);
        }
    }
    if let Some(d) = &res.stderr_digest {
        if !d.hash.is_empty() {
            to_push.push(BlobKey::from_proto(algo, d)?);
        }
    }
    if !to_push.is_empty() {
        let missing = remote_cas
            .find_missing_blobs(FindMissingBlobsRequest {
                instance_name: work.instance_name.clone(),
                blob_digests: to_push.iter().map(|k| k.to_proto()).collect(),
                digest_function: algo.to_proto(),
            })
            .await?
            .into_inner()
            .missing_blob_digests;
        let mut reqs = Vec::new();
        for d in missing {
            let k = BlobKey::from_proto(algo, &d)?;
            if let Some(b) = local_cas.get(&k)? {
                reqs.push(batch_update_blobs_request::Request {
                    digest: Some(d),
                    data: b.to_vec(),
                    compressor: 0,
                });
            }
        }
        if !reqs.is_empty() {
            remote_cas
                .batch_update_blobs(BatchUpdateBlobsRequest {
                    instance_name: work.instance_name.clone(),
                    requests: reqs,
                    digest_function: algo.to_proto(),
                })
                .await?;
        }
    }
    Ok(res)
}

async fn sync_blobs_down(
    remote_cas: &mut ContentAddressableStorageClient<tonic::transport::Channel>,
    local_cas: &TieredCas,
    instance_name: &str,
    algo: DigestAlgorithm,
    keys: &[BlobKey],
) -> Result<()> {
    let missing: Vec<_> = keys
        .iter()
        .filter(|k| !local_cas.contains(k))
        .map(|k| k.to_proto())
        .collect();
    if missing.is_empty() {
        return Ok(());
    }
    for chunk in missing.chunks(100) {
        let resp = remote_cas
            .batch_read_blobs(BatchReadBlobsRequest {
                instance_name: instance_name.to_string(),
                digests: chunk.to_vec(),
                acceptable_compressors: vec![0],
                digest_function: algo.to_proto(),
            })
            .await?
            .into_inner();
        for item in resp.responses {
            if let Some(d) = item.digest {
                let k = BlobKey::from_proto(algo, &d)?;
                local_cas.put_verified(&k, Bytes::from(item.data))?;
            }
        }
    }
    Ok(())
}

async fn sync_tree_down(
    remote_cas: &mut ContentAddressableStorageClient<tonic::transport::Channel>,
    local_cas: &TieredCas,
    instance_name: &str,
    algo: DigestAlgorithm,
    root: &BlobKey,
) -> Result<()> {
    let mut stack = vec![root.clone()];
    let mut file_keys = Vec::new();
    while let Some(dir_key) = stack.pop() {
        sync_blobs_down(remote_cas, local_cas, instance_name, algo, &[dir_key.clone()]).await?;
        if let Some(dir) = local_cas.get_proto::<bw_proto::reapi::Directory>(&dir_key)? {
            for f in &dir.files {
                if let Some(d) = &f.digest {
                    file_keys.push(BlobKey::from_proto(algo, d)?);
                }
            }
            for sub in &dir.directories {
                if let Some(d) = &sub.digest {
                    stack.push(BlobKey::from_proto(algo, d)?);
                }
            }
        }
    }
    sync_blobs_down(remote_cas, local_cas, instance_name, algo, &file_keys).await?;
    Ok(())
}
