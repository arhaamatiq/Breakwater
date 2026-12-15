use bw_cas::{BlobKey, TieredCas};
use bw_proto::reapi::{Action, ActionResult, Command};
use bw_proto::rpc;
use bw_sandbox::{execute_action, SandboxConfig, TreeCache};
use bw_scheduler::{ClaimedLease, Scheduler};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::task::JoinHandle;

/// Embedded async Tokio worker pool that claims leases from `Scheduler`,
/// heartbeats with monotonic `lease_epoch`, executes actions in `bw-sandbox`,
/// and submits results through the exactly-once arbitration path.
pub struct LocalWorkerPool {
    handles: Vec<JoinHandle<()>>,
    stop: Arc<AtomicBool>,
}

impl LocalWorkerPool {
    pub fn spawn(
        worker_prefix: String,
        concurrency: usize,
        scheduler: Arc<Scheduler>,
        cas: Arc<TieredCas>,
        tree_cache: Arc<TreeCache>,
        sandbox_cfg: SandboxConfig,
    ) -> Self {
        let stop = Arc::new(AtomicBool::new(false));
        let mut handles = Vec::with_capacity(concurrency);
        for slot in 0..concurrency {
            let worker_id = format!("{worker_prefix}-{slot}");
            let sched = Arc::clone(&scheduler);
            let cas = Arc::clone(&cas);
            let tc = Arc::clone(&tree_cache);
            let mut cfg = sandbox_cfg.clone();
            cfg.worker_name = worker_id.clone();
            let stop_flag = Arc::clone(&stop);

            handles.push(tokio::spawn(async move {
                worker_loop(worker_id, sched, cas, tc, cfg, stop_flag).await;
            }));
        }
        Self { handles, stop }
    }

    pub async fn shutdown(self, scheduler: &Scheduler) {
        self.stop.store(true, Ordering::SeqCst);
        scheduler.wake_all();
        for h in self.handles {
            let _ = h.await;
        }
    }
}

async fn worker_loop(
    worker_id: String,
    scheduler: Arc<Scheduler>,
    cas: Arc<TieredCas>,
    tree_cache: Arc<TreeCache>,
    sandbox_cfg: SandboxConfig,
    stop: Arc<AtomicBool>,
) {
    while !stop.load(Ordering::Relaxed) {
        let Some(lease) = scheduler
            .claim_wait(&worker_id, Duration::from_millis(250))
            .await
        else {
            continue;
        };
        if stop.load(Ordering::Relaxed) {
            scheduler.release(
                &lease.operation_id,
                &worker_id,
                lease.lease_epoch,
                "worker shutdown",
            );
            break;
        }

        execute_leased(&worker_id, &scheduler, &cas, &tree_cache, &sandbox_cfg, lease).await;
    }
}

async fn execute_leased(
    worker_id: &str,
    scheduler: &Arc<Scheduler>,
    cas: &Arc<TieredCas>,
    tree_cache: &Arc<TreeCache>,
    sandbox_cfg: &SandboxConfig,
    lease: ClaimedLease,
) {
    let hb_interval = (lease.lease_ttl / 3).max(Duration::from_millis(200));
    let hb_sched = Arc::clone(scheduler);
    let hb_op = lease.operation_id.clone();
    let hb_worker = worker_id.to_string();
    let hb_epoch = lease.lease_epoch;
    let hb = tokio::spawn(async move {
        let mut t = tokio::time::interval(hb_interval);
        t.tick().await;
        loop {
            t.tick().await;
            if !hb_sched.heartbeat(&hb_op, &hb_worker, hb_epoch) {
                break;
            }
        }
    });

    let res = run_action_inner(cas, tree_cache, sandbox_cfg, &lease).await;
    hb.abort();

    match res {
        Ok(action_result) => {
            scheduler.complete(
                &lease.operation_id,
                worker_id,
                lease.lease_epoch,
                lease.attempt,
                action_result,
                rpc::Status {
                    code: 0,
                    message: String::new(),
                    details: Vec::new(),
                },
            );
        }
        Err((retryable, code, msg)) => {
            if retryable {
                scheduler.release(&lease.operation_id, worker_id, lease.lease_epoch, &msg);
            } else {
                scheduler.complete(
                    &lease.operation_id,
                    worker_id,
                    lease.lease_epoch,
                    lease.attempt,
                    ActionResult {
                        exit_code: -1,
                        ..Default::default()
                    },
                    rpc::Status {
                        code,
                        message: msg,
                        details: Vec::new(),
                    },
                );
            }
        }
    }
}

async fn run_action_inner(
    cas: &Arc<TieredCas>,
    tree_cache: &Arc<TreeCache>,
    sandbox_cfg: &SandboxConfig,
    lease: &ClaimedLease,
) -> Result<ActionResult, (bool, i32, String)> {
    let algo = lease.req.algo;
    let action_key = &lease.req.action_digest;
    let _pin_action = cas.pin(action_key.clone());

    let action = cas
        .get_proto::<Action>(action_key)
        .map_err(|e| (false, 3, format!("decode action failed: {e}")))?
        .ok_or_else(|| (false, 9, format!("missing action blob {action_key}")))?;

    let cmd_digest = action
        .command_digest
        .as_ref()
        .ok_or_else(|| (false, 3, "action missing command_digest".into()))?;
    let cmd_key = BlobKey::from_proto(algo, cmd_digest)
        .map_err(|e| (false, 3, format!("invalid command_digest: {e}")))?;
    let _pin_cmd = cas.pin(cmd_key.clone());

    let cmd = cas
        .get_proto::<Command>(&cmd_key)
        .map_err(|e| (false, 3, format!("decode command failed: {e}")))?
        .ok_or_else(|| (false, 9, format!("missing command blob {cmd_key}")))?;

    let outcome = execute_action(
        cas,
        tree_cache,
        sandbox_cfg,
        algo,
        &action,
        &cmd,
        Some(lease.queued_ts),
    )
    .await
    .map_err(|e| match e {
        bw_sandbox::SandboxError::Timeout(ms) => {
            (false, 4, format!("action timed out after {ms} ms"))
        }
        bw_sandbox::SandboxError::Cas(bw_cas::CasError::MissingBlob(b)) => {
            (false, 9, format!("missing input blob {b}"))
        }
        other => (true, 13, other.to_string()),
    })?;

    Ok(outcome.action_result)
}
