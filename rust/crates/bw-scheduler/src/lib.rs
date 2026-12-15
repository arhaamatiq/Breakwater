use bw_cas::{ActionCache, ActionCacheKey, BlobKey, DigestAlgorithm, TieredCas};
use bw_proto::reapi::{execution_stage, ActionResult};
use bw_proto::rpc;
use bw_sandbox::now_timestamp;
use dashmap::DashMap;
use parking_lot::Mutex;
use prost_types::Timestamp;
use serde::Serialize;
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{watch, Notify};
use uuid::Uuid;

#[derive(Debug, Clone)]
pub struct SchedulerConfig {
    pub lease_ttl: Duration,
    pub reaper_interval: Duration,
    pub max_attempts: u32,
    pub enable_coalescing: bool,
    pub record_audit_events: bool,
}

impl Default for SchedulerConfig {
    fn default() -> Self {
        Self {
            lease_ttl: Duration::from_secs(30),
            reaper_interval: Duration::from_millis(250),
            max_attempts: 4,
            enable_coalescing: true,
            record_audit_events: true,
        }
    }
}

#[derive(Debug, Clone)]
pub struct ExecutionRequest {
    pub instance_name: String,
    pub algo: DigestAlgorithm,
    pub action_digest: BlobKey,
    pub skip_cache_lookup: bool,
    pub do_not_cache: bool,
    pub priority: i32,
    pub client_id: String,
}

#[derive(Debug, Clone)]
pub struct OperationSnapshot {
    pub operation_id: String,
    pub action_digest: BlobKey,
    pub stage: execution_stage::Value,
    pub done: bool,
    pub action_result: Option<ActionResult>,
    pub status: rpc::Status,
    pub cached_result: bool,
    pub coalesced: bool,
}

pub struct OperationHandle {
    pub operation_id: String,
    pub rx: watch::Receiver<OperationSnapshot>,
    pub coalesced: bool,
    pub cached_hit: bool,
}

#[derive(Debug, Clone)]
pub struct ClaimedLease {
    pub operation_id: String,
    pub req: ExecutionRequest,
    pub lease_epoch: u64,
    pub attempt: u32,
    pub lease_ttl: Duration,
    pub queued_ts: Timestamp,
}

#[derive(Debug, Clone, Copy)]
pub struct CompletionDecision {
    pub accepted: bool,
    pub stale: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum OpState {
    Queued,
    Running,
    Completed,
    Failed,
}

#[derive(Debug, Clone)]
struct WinningResult {
    worker_id: String,
    lease_epoch: u64,
}

struct OpRecord {
    operation_id: String,
    req: ExecutionRequest,
    cache_key: Option<ActionCacheKey>,
    state: OpState,
    attempts: u32,
    max_attempts: u32,
    lease_epoch: u64,
    worker_id: Option<String>,
    lease_expires_at: Option<Instant>,
    queued_ts: Timestamp,
    result: Option<WinningResult>,
    tx: watch::Sender<OperationSnapshot>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EventKind {
    Claimed,
    ResultAccepted,
    DuplicateSuppressed,
    StaleSubmission,
    Requeued,
    Released,
    Exhausted,
}

#[derive(Debug, Clone)]
pub struct AuditEvent {
    pub operation_id: String,
    pub worker_id: String,
    pub kind: EventKind,
    pub lease_epoch: u64,
    pub attempt: u32,
}

#[derive(Debug, Default)]
pub struct SchedulerMetrics {
    pub submitted: AtomicU64,
    pub cache_hits: AtomicU64,
    pub coalesced: AtomicU64,
    pub claimed: AtomicU64,
    pub completed: AtomicU64,
    pub failed: AtomicU64,
    pub requeued: AtomicU64,
    pub released: AtomicU64,
    pub duplicates_suppressed: AtomicU64,
    pub stale_submissions: AtomicU64,
    pub stale_accepted: AtomicU64,
    pub leases_lost: AtomicU64,
    pub in_flight_gauge: AtomicU64,
    pub queued_gauge: AtomicU64,
}

#[derive(Debug, Default, Serialize)]
pub struct InvariantReport {
    pub total_operations: usize,
    pub completed: usize,
    pub failed: usize,
    pub unfinished: usize,
    pub results_count: usize,
    pub executions_started: usize,
    pub accepted_events: usize,
    pub suppressed_events: usize,
    pub stale_events: usize,
    pub completed_without_result: usize,
    pub result_on_unfinished: usize,
    pub double_claims: usize,
    pub results_without_claim: usize,
    pub accepted_events_mismatch: usize,
    pub epoch_mismatch: usize,
    pub lost_results: usize,
    pub ok: bool,
}

struct QueueState {
    ops: HashMap<String, OpRecord>,
    /// Per-client queued FIFO queues.
    client_queues: HashMap<String, VecDeque<String>>,
    /// Per-client currently running counts (fair-share scheduling input).
    client_running: HashMap<String, usize>,
    /// Per-client last claimed logical clock (round-robin tiebreak).
    client_last_claimed: HashMap<String, u64>,
    claim_seq: u64,
    events: Vec<AuditEvent>,
}

impl QueueState {
    fn new() -> Self {
        Self {
            ops: HashMap::new(),
            client_queues: HashMap::new(),
            client_running: HashMap::new(),
            client_last_claimed: HashMap::new(),
            claim_seq: 0,
            events: Vec::new(),
        }
    }

    fn enqueue_op(&mut self, op_id: String, client_id: &str) {
        self.client_queues
            .entry(client_id.to_string())
            .or_default()
            .push_back(op_id);
    }

    /// Pick next operation using Breakwater's strict priority -> fewest running
    /// trials for that client -> least recently claimed client -> oldest queued.
    fn pop_fair(&mut self) -> Option<String> {
        let mut best_client: Option<String> = None;
        let mut best_rank: Option<(i32, usize, u64)> = None;

        for (client, q) in &self.client_queues {
            let Some(front_id) = q.front() else {
                continue;
            };
            let Some(op) = self.ops.get(front_id) else {
                continue;
            };
            let prio = op.req.priority;
            let running = *self.client_running.get(client).unwrap_or(&0);
            let last = *self.client_last_claimed.get(client).unwrap_or(&0);
            let better = match best_rank {
                None => true,
                Some((bp, br, bl)) => {
                    prio > bp || (prio == bp && (running < br || (running == br && last < bl)))
                }
            };
            if better {
                best_rank = Some((prio, running, last));
                best_client = Some(client.clone());
            }
        }

        let client = best_client?;
        let op_id = self.client_queues.get_mut(&client)?.pop_front()?;
        if self
            .client_queues
            .get(&client)
            .map(|q| q.is_empty())
            .unwrap_or(false)
        {
            self.client_queues.remove(&client);
        }
        self.claim_seq += 1;
        self.client_last_claimed.insert(client, self.claim_seq);
        Some(op_id)
    }
}

/// Async Tokio execution scheduler with:
/// - Priority + fair-share multi-tenant queuing (no starvation)
/// - In-flight singleflight action coalescing with strict nondeterminism bypass
/// - Monotonic lease-epoch fencing tokens, heartbeats, reaper, and exactly-once
///   completion arbitration.
pub struct Scheduler {
    cfg: SchedulerConfig,
    cas: Arc<TieredCas>,
    ac: Arc<ActionCache>,
    state: Mutex<QueueState>,
    /// In-flight coalescing index for cacheable actions only.
    inflight: DashMap<ActionCacheKey, String>,
    /// Operation lookup index for REAPI WaitExecution.
    watchers: DashMap<String, watch::Sender<OperationSnapshot>>,
    work_available: Notify,
    pub metrics: SchedulerMetrics,
}

impl Scheduler {
    pub fn new(
        cfg: SchedulerConfig,
        cas: Arc<TieredCas>,
        ac: Arc<ActionCache>,
    ) -> Arc<Self> {
        Arc::new(Self {
            cfg,
            cas,
            ac,
            state: Mutex::new(QueueState::new()),
            inflight: DashMap::new(),
            watchers: DashMap::new(),
            work_available: Notify::new(),
            metrics: SchedulerMetrics::default(),
        })
    }

    pub fn config(&self) -> &SchedulerConfig {
        &self.cfg
    }

    pub fn cas(&self) -> &Arc<TieredCas> {
        &self.cas
    }

    pub fn ac(&self) -> &Arc<ActionCache> {
        &self.ac
    }

    /// Spawn the background lease-expiry reaper task.
    pub fn spawn_reaper(self: &Arc<Self>) -> tokio::task::JoinHandle<()> {
        let sched = Arc::clone(self);
        let interval = self.cfg.reaper_interval;
        tokio::spawn(async move {
            let mut ticker = tokio::time::interval(interval);
            loop {
                ticker.tick().await;
                let reaped = sched.reap_expired();
                if reaped > 0 {
                    tracing::debug!(reaped, "reaped expired action leases");
                }
            }
        })
    }

    /// Submit an action for execution.
    ///
    /// Determinism guard: if `skip_cache_lookup` or `do_not_cache` is true, the
    /// action bypasses BOTH the Action Cache AND in-flight coalescing so repeated
    /// verification probes never conceal nondeterminism.
    pub fn submit(&self, req: ExecutionRequest) -> OperationHandle {
        self.metrics.submitted.fetch_add(1, Ordering::Relaxed);
        let cacheable = !req.skip_cache_lookup && !req.do_not_cache;
        let ac_key = ActionCacheKey {
            instance_name: req.instance_name.clone(),
            algo: req.algo,
            action_digest: req.action_digest.clone(),
        };

        if cacheable {
            // 1. Check Action Cache with CAS referential-integrity verification.
            if let Ok(Some(cached)) = self.ac.get_verified(&ac_key, &self.cas) {
                self.metrics.cache_hits.fetch_add(1, Ordering::Relaxed);
                let op_id = format!("cached-{}", Uuid::new_v4().simple());
                let snap = OperationSnapshot {
                    operation_id: op_id.clone(),
                    action_digest: req.action_digest,
                    stage: execution_stage::Value::Completed,
                    done: true,
                    action_result: Some(cached),
                    status: rpc::Status {
                        code: 0,
                        message: String::new(),
                        details: Vec::new(),
                    },
                    cached_result: true,
                    coalesced: false,
                };
                let (tx, rx) = watch::channel(snap);
                self.watchers.insert(op_id.clone(), tx);
                return OperationHandle {
                    operation_id: op_id,
                    rx,
                    coalesced: false,
                    cached_hit: true,
                };
            }

            // 2. Singleflight in-flight deduplication for concurrent identical cacheable actions.
            if self.cfg.enable_coalescing {
                if let Some(existing_id) = self.inflight.get(&ac_key) {
                    if let Some(tx) = self.watchers.get(existing_id.value()) {
                        self.metrics.coalesced.fetch_add(1, Ordering::Relaxed);
                        return OperationHandle {
                            operation_id: existing_id.value().clone(),
                            rx: tx.subscribe(),
                            coalesced: true,
                            cached_hit: false,
                        };
                    }
                }
            }
        }

        // 3. Enqueue a fresh operation. Hold state lock briefly to prevent race
        // between two simultaneous submitters of the same cacheable action.
        let mut st = self.state.lock();
        if cacheable && self.cfg.enable_coalescing {
            if let Some(existing_id) = self.inflight.get(&ac_key) {
                if let Some(tx) = self.watchers.get(existing_id.value()) {
                    self.metrics.coalesced.fetch_add(1, Ordering::Relaxed);
                    return OperationHandle {
                        operation_id: existing_id.value().clone(),
                        rx: tx.subscribe(),
                        coalesced: true,
                        cached_hit: false,
                    };
                }
            }
        }

        let op_id = format!("op-{}", Uuid::new_v4().simple());
        let initial = OperationSnapshot {
            operation_id: op_id.clone(),
            action_digest: req.action_digest.clone(),
            stage: execution_stage::Value::Queued,
            done: false,
            action_result: None,
            status: rpc::Status::default(),
            cached_result: false,
            coalesced: false,
        };
        let (tx, rx) = watch::channel(initial);
        self.watchers.insert(op_id.clone(), tx.clone());

        let tracked_key = if cacheable && self.cfg.enable_coalescing {
            self.inflight.insert(ac_key.clone(), op_id.clone());
            Some(ac_key)
        } else {
            None
        };

        let client_id = req.client_id.clone();
        st.ops.insert(
            op_id.clone(),
            OpRecord {
                operation_id: op_id.clone(),
                req,
                cache_key: tracked_key,
                state: OpState::Queued,
                attempts: 0,
                max_attempts: self.cfg.max_attempts,
                lease_epoch: 0,
                worker_id: None,
                lease_expires_at: None,
                queued_ts: now_timestamp(),
                result: None,
                tx,
            },
        );
        st.enqueue_op(op_id.clone(), &client_id);
        drop(st);

        self.metrics.queued_gauge.fetch_add(1, Ordering::Relaxed);
        self.work_available.notify_one();

        OperationHandle {
            operation_id: op_id,
            rx,
            coalesced: false,
            cached_hit: false,
        }
    }

    pub fn watch_operation(&self, op_id: &str) -> Option<watch::Receiver<OperationSnapshot>> {
        self.watchers.get(op_id).map(|tx| tx.subscribe())
    }

    /// Claim the next fair-share action immediately, returning None if queue is empty.
    pub fn try_claim(&self, worker_id: &str) -> Option<ClaimedLease> {
        let mut st = self.state.lock();
        while let Some(op_id) = st.pop_fair() {
            let Some(op) = st.ops.get_mut(&op_id) else {
                continue;
            };
            if op.state != OpState::Queued {
                continue;
            }
            op.state = OpState::Running;
            op.attempts += 1;
            op.lease_epoch += 1;
            op.worker_id = Some(worker_id.to_string());
            op.lease_expires_at = Some(Instant::now() + self.cfg.lease_ttl);

            let epoch = op.lease_epoch;
            let attempt = op.attempts;
            let client_id = op.req.client_id.clone();
            let lease = ClaimedLease {
                operation_id: op_id.clone(),
                req: op.req.clone(),
                lease_epoch: epoch,
                attempt,
                lease_ttl: self.cfg.lease_ttl,
                queued_ts: op.queued_ts,
            };
            let _ = op.tx.send_modify(|s| {
                s.stage = execution_stage::Value::Executing;
            });

            *st.client_running.entry(client_id).or_insert(0) += 1;
            if self.cfg.record_audit_events {
                st.events.push(AuditEvent {
                    operation_id: op_id,
                    worker_id: worker_id.to_string(),
                    kind: EventKind::Claimed,
                    lease_epoch: epoch,
                    attempt,
                });
            }
            drop(st);

            self.metrics.claimed.fetch_add(1, Ordering::Relaxed);
            self.metrics.queued_gauge.fetch_sub(1, Ordering::Relaxed);
            self.metrics.in_flight_gauge.fetch_add(1, Ordering::Relaxed);
            return Some(lease);
        }
        None
    }

    /// Wait up to `timeout` for a claimable action without polling sleeps.
    pub async fn claim_wait(&self, worker_id: &str, timeout: Duration) -> Option<ClaimedLease> {
        let deadline = Instant::now() + timeout;
        loop {
            let notified = self.work_available.notified();
            if let Some(lease) = self.try_claim(worker_id) {
                return Some(lease);
            }
            let rem = deadline.saturating_duration_since(Instant::now());
            if rem.is_zero() {
                return None;
            }
            if tokio::time::timeout(rem, notified).await.is_err() {
                return self.try_claim(worker_id);
            }
        }
    }

    /// Fenced lease heartbeat: only extends if `(worker_id, lease_epoch)` is still current.
    pub fn heartbeat(&self, op_id: &str, worker_id: &str, lease_epoch: u64) -> bool {
        let mut st = self.state.lock();
        let Some(op) = st.ops.get_mut(op_id) else {
            return false;
        };
        if op.state == OpState::Running
            && op.lease_epoch == lease_epoch
            && op.worker_id.as_deref() == Some(worker_id)
        {
            op.lease_expires_at = Some(Instant::now() + self.cfg.lease_ttl);
            true
        } else {
            drop(st);
            self.metrics.leases_lost.fetch_add(1, Ordering::Relaxed);
            false
        }
    }

    /// Fenced graceful release (worker shutdown or retryable infra error).
    pub fn release(&self, op_id: &str, worker_id: &str, lease_epoch: u64, reason: &str) -> bool {
        let mut st = self.state.lock();
        let (requeued, client_id, op_state, attempt, ac_key, action_digest) = {
            let Some(op) = st.ops.get_mut(op_id) else {
                return false;
            };
            if op.state != OpState::Running
                || op.lease_epoch != lease_epoch
                || op.worker_id.as_deref() != Some(worker_id)
            {
                return false;
            }
            op.worker_id = None;
            op.lease_expires_at = None;
            let exhausted = op.attempts >= op.max_attempts;
            if exhausted {
                op.state = OpState::Failed;
                let _ = op.tx.send(OperationSnapshot {
                    operation_id: op.operation_id.clone(),
                    action_digest: op.req.action_digest.clone(),
                    stage: execution_stage::Value::Completed,
                    done: true,
                    action_result: None,
                    status: rpc::Status {
                        code: 13, // INTERNAL
                        message: format!("max attempts exhausted: {reason}"),
                        details: Vec::new(),
                    },
                    cached_result: false,
                    coalesced: false,
                });
            } else {
                op.state = OpState::Queued;
                let _ = op.tx.send_modify(|s| {
                    s.stage = execution_stage::Value::Queued;
                });
            }
            (
                !exhausted,
                op.req.client_id.clone(),
                op.state,
                op.attempts,
                op.cache_key.clone(),
                op.req.action_digest.clone(),
            )
        };

        let _ = action_digest;
        if let Some(c) = st.client_running.get_mut(&client_id) {
            *c = c.saturating_sub(1);
        }
        if requeued {
            st.enqueue_op(op_id.to_string(), &client_id);
        } else if let Some(k) = ac_key {
            self.inflight.remove(&k);
        }
        if self.cfg.record_audit_events {
            st.events.push(AuditEvent {
                operation_id: op_id.to_string(),
                worker_id: worker_id.to_string(),
                kind: if op_state == OpState::Queued {
                    EventKind::Released
                } else {
                    EventKind::Exhausted
                },
                lease_epoch,
                attempt,
            });
        }
        drop(st);

        self.metrics.in_flight_gauge.fetch_sub(1, Ordering::Relaxed);
        self.metrics.released.fetch_add(1, Ordering::Relaxed);
        if requeued {
            self.metrics.queued_gauge.fetch_add(1, Ordering::Relaxed);
            self.work_available.notify_one();
        } else {
            self.metrics.failed.fetch_add(1, Ordering::Relaxed);
        }
        true
    }

    /// Exactly-once completion arbitration: first result wins regardless of epoch;
    /// duplicate submissions from resumed zombies are suppressed and counted.
    pub fn complete(
        &self,
        op_id: &str,
        worker_id: &str,
        lease_epoch: u64,
        attempt: u32,
        action_result: ActionResult,
        status: rpc::Status,
    ) -> CompletionDecision {
        let mut st = self.state.lock();
        let Some(op) = st.ops.get_mut(op_id) else {
            return CompletionDecision {
                accepted: false,
                stale: true,
            };
        };

        let stale = lease_epoch != op.lease_epoch
            || matches!(op.state, OpState::Queued | OpState::Failed);
        let won = op.result.is_none();

        let (cache_write, client_to_dec, ac_key_to_remove) = if won {
            let was_running = op.state == OpState::Running;
            op.state = OpState::Completed;
            op.worker_id = Some(worker_id.to_string());
            op.lease_expires_at = None;
            op.result = Some(WinningResult {
                worker_id: worker_id.to_string(),
                lease_epoch,
            });

            let snap = OperationSnapshot {
                operation_id: op.operation_id.clone(),
                action_digest: op.req.action_digest.clone(),
                stage: execution_stage::Value::Completed,
                done: true,
                action_result: Some(action_result.clone()),
                status: status.clone(),
                cached_result: false,
                coalesced: false,
            };
            let _ = op.tx.send(snap);

            let cache_entry = if !op.req.do_not_cache
                && status.code == 0
                && action_result.exit_code == 0
            {
                Some((
                    ActionCacheKey {
                        instance_name: op.req.instance_name.clone(),
                        algo: op.req.algo,
                        action_digest: op.req.action_digest.clone(),
                    },
                    action_result,
                ))
            } else {
                None
            };
            let dec_client = if was_running {
                Some(op.req.client_id.clone())
            } else {
                None
            };
            let rm_key = op.cache_key.clone();
            (cache_entry, dec_client, rm_key)
        } else {
            (None, None, None)
        };

        if let Some(ref c) = client_to_dec {
            if let Some(cnt) = st.client_running.get_mut(c) {
                *cnt = cnt.saturating_sub(1);
            }
        }
        if self.cfg.record_audit_events {
            st.events.push(AuditEvent {
                operation_id: op_id.to_string(),
                worker_id: worker_id.to_string(),
                kind: if won {
                    EventKind::ResultAccepted
                } else {
                    EventKind::DuplicateSuppressed
                },
                lease_epoch,
                attempt,
            });
            if stale {
                st.events.push(AuditEvent {
                    operation_id: op_id.to_string(),
                    worker_id: worker_id.to_string(),
                    kind: EventKind::StaleSubmission,
                    lease_epoch,
                    attempt,
                });
            }
        }
        drop(st);

        // Update Action Cache and singleflight index outside the scheduler lock.
        if let Some((ac_key, res)) = cache_write {
            let _ = self.ac.put(ac_key, res, &self.cas);
        }
        if let Some(k) = ac_key_to_remove {
            self.inflight.remove(&k);
        }

        if won {
            self.metrics.completed.fetch_add(1, Ordering::Relaxed);
            if client_to_dec.is_some() {
                self.metrics.in_flight_gauge.fetch_sub(1, Ordering::Relaxed);
            }
            if stale {
                self.metrics.stale_accepted.fetch_add(1, Ordering::Relaxed);
            }
        } else {
            self.metrics
                .duplicates_suppressed
                .fetch_add(1, Ordering::Relaxed);
        }
        if stale {
            self.metrics
                .stale_submissions
                .fetch_add(1, Ordering::Relaxed);
        }

        CompletionDecision {
            accepted: won,
            stale,
        }
    }

    /// Requeue (or exhaust) all running operations whose lease has expired.
    pub fn reap_expired(&self) -> usize {
        let now = Instant::now();
        let mut st = self.state.lock();
        let expired: Vec<String> = st
            .ops
            .iter()
            .filter_map(|(id, op)| {
                if op.state == OpState::Running
                    && op.lease_expires_at.map(|t| t <= now).unwrap_or(false)
                {
                    Some(id.clone())
                } else {
                    None
                }
            })
            .collect();

        if expired.is_empty() {
            return 0;
        }

        let mut requeued_count = 0usize;
        let mut failed_count = 0usize;
        for op_id in &expired {
            let Some(op) = st.ops.get_mut(op_id) else {
                continue;
            };
            let lost_worker = op.worker_id.take().unwrap_or_default();
            op.lease_expires_at = None;
            let epoch = op.lease_epoch;
            let attempt = op.attempts;
            let client_id = op.req.client_id.clone();
            let exhausted = op.attempts >= op.max_attempts;

            if exhausted {
                op.state = OpState::Failed;
                let _ = op.tx.send(OperationSnapshot {
                    operation_id: op.operation_id.clone(),
                    action_digest: op.req.action_digest.clone(),
                    stage: execution_stage::Value::Completed,
                    done: true,
                    action_result: None,
                    status: rpc::Status {
                        code: 4, // DEADLINE_EXCEEDED
                        message: format!("lease expired after {attempt} attempts (worker {lost_worker})"),
                        details: Vec::new(),
                    },
                    cached_result: false,
                    coalesced: false,
                });
                if let Some(ref k) = op.cache_key {
                    self.inflight.remove(k);
                }
                failed_count += 1;
            } else {
                op.state = OpState::Queued;
                let _ = op.tx.send_modify(|s| {
                    s.stage = execution_stage::Value::Queued;
                });
                requeued_count += 1;
            }

            if let Some(cnt) = st.client_running.get_mut(&client_id) {
                *cnt = cnt.saturating_sub(1);
            }
            if !exhausted {
                st.enqueue_op(op_id.clone(), &client_id);
            }
            if self.cfg.record_audit_events {
                st.events.push(AuditEvent {
                    operation_id: op_id.clone(),
                    worker_id: lost_worker,
                    kind: if exhausted {
                        EventKind::Exhausted
                    } else {
                        EventKind::Requeued
                    },
                    lease_epoch: epoch,
                    attempt,
                });
            }
        }
        drop(st);

        let total = expired.len();
        self.metrics
            .in_flight_gauge
            .fetch_sub(total as u64, Ordering::Relaxed);
        if requeued_count > 0 {
            self.metrics
                .requeued
                .fetch_add(requeued_count as u64, Ordering::Relaxed);
            self.metrics
                .queued_gauge
                .fetch_add(requeued_count as u64, Ordering::Relaxed);
            for _ in 0..requeued_count {
                self.work_available.notify_one();
            }
        }
        if failed_count > 0 {
            self.metrics
                .failed
                .fetch_add(failed_count as u64, Ordering::Relaxed);
        }
        total
    }

    /// Reconcile operations, results, and the append-only event log.
    /// Mirrors `breakwater.core.invariants.verify_invariants`.
    pub fn verify_invariants(&self) -> InvariantReport {
        let st = self.state.lock();
        let mut r = InvariantReport {
            total_operations: st.ops.len(),
            ..Default::default()
        };

        let mut claimed_pairs: HashSet<(String, u64)> = HashSet::new();
        let mut claimed_with_worker: HashSet<(String, String, u64)> = HashSet::new();
        let mut max_claimed_epoch: HashMap<String, u64> = HashMap::new();

        for ev in &st.events {
            match ev.kind {
                EventKind::Claimed => {
                    r.executions_started += 1;
                    if !claimed_pairs.insert((ev.operation_id.clone(), ev.lease_epoch)) {
                        r.double_claims += 1;
                    }
                    claimed_with_worker.insert((
                        ev.operation_id.clone(),
                        ev.worker_id.clone(),
                        ev.lease_epoch,
                    ));
                    max_claimed_epoch
                        .entry(ev.operation_id.clone())
                        .and_modify(|e| *e = (*e).max(ev.lease_epoch))
                        .or_insert(ev.lease_epoch);
                }
                EventKind::ResultAccepted => r.accepted_events += 1,
                EventKind::DuplicateSuppressed => r.suppressed_events += 1,
                EventKind::StaleSubmission => r.stale_events += 1,
                _ => {}
            }
        }

        for (op_id, op) in &st.ops {
            match op.state {
                OpState::Completed => r.completed += 1,
                OpState::Failed => r.failed += 1,
                OpState::Queued | OpState::Running => r.unfinished += 1,
            }
            match &op.result {
                Some(res) => {
                    r.results_count += 1;
                    if op.state != OpState::Completed {
                        r.result_on_unfinished += 1;
                    }
                    if self.cfg.record_audit_events
                        && !claimed_with_worker.contains(&(
                            op_id.clone(),
                            res.worker_id.clone(),
                            res.lease_epoch,
                        ))
                    {
                        r.results_without_claim += 1;
                    }
                }
                None => {
                    if op.state == OpState::Completed {
                        r.completed_without_result += 1;
                    }
                    if op.state != OpState::Failed {
                        r.lost_results += 1;
                    }
                }
            }
            if self.cfg.record_audit_events && op.lease_epoch > 0 {
                let max_e = max_claimed_epoch.get(op_id).copied().unwrap_or(0);
                if max_e != op.lease_epoch {
                    r.epoch_mismatch += 1;
                }
            }
        }

        if self.cfg.record_audit_events {
            r.accepted_events_mismatch = r.accepted_events.abs_diff(r.results_count);
        }

        r.ok = r.unfinished == 0
            && r.lost_results == 0
            && r.completed_without_result == 0
            && r.result_on_unfinished == 0
            && r.double_claims == 0
            && r.results_without_claim == 0
            && r.accepted_events_mismatch == 0
            && r.epoch_mismatch == 0;
        r
    }

    pub fn wake_all(&self) {
        self.work_available.notify_waiters();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bw_cas::CasConfig;

    fn test_sched(lease_ttl: Duration) -> Arc<Scheduler> {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.keep();
        let cas = TieredCas::open(CasConfig {
            root: root.clone(),
            ..Default::default()
        })
        .unwrap();
        let ac = ActionCache::open(root).unwrap();
        Scheduler::new(
            SchedulerConfig {
                lease_ttl,
                reaper_interval: Duration::from_millis(20),
                max_attempts: 4,
                enable_coalescing: true,
                record_audit_events: true,
            },
            cas,
            ac,
        )
    }

    fn req(name: &str, client: &str, prio: i32, do_not_cache: bool) -> ExecutionRequest {
        ExecutionRequest {
            instance_name: "default".into(),
            algo: DigestAlgorithm::Sha256,
            action_digest: BlobKey::from_bytes(DigestAlgorithm::Sha256, name.as_bytes()),
            skip_cache_lookup: do_not_cache,
            do_not_cache,
            priority: prio,
            client_id: client.into(),
        }
    }

    #[test]
    fn coalescing_deduplicates_cacheable_but_never_nondeterminism_probes() {
        let s = test_sched(Duration::from_secs(5));

        // 10 identical cacheable submissions collapse into 1 queued execution.
        let mut handles = Vec::new();
        for _ in 0..10 {
            handles.push(s.submit(req("compile-foo", "ci", 0, false)));
        }
        assert_eq!(s.metrics.coalesced.load(Ordering::Relaxed), 9);
        let first = s.try_claim("w1").unwrap();
        assert!(s.try_claim("w2").is_none());

        s.complete(
            &first.operation_id,
            "w1",
            first.lease_epoch,
            first.attempt,
            ActionResult {
                exit_code: 0,
                ..Default::default()
            },
            rpc::Status::default(),
        );
        for h in &handles {
            assert!(h.rx.borrow().done);
        }

        // 5 identical do_not_cache verify probes MUST NOT coalesce and MUST run 5 times.
        for _ in 0..5 {
            let h = s.submit(req("verify-flaky", "audit", 0, true));
            assert!(!h.coalesced);
            assert!(!h.cached_hit);
        }
        for i in 0..5 {
            let l = s.try_claim(&format!("w{i}")).expect("must claim independent probe");
            s.complete(
                &l.operation_id,
                &format!("w{i}"),
                l.lease_epoch,
                l.attempt,
                ActionResult {
                    exit_code: if i % 2 == 0 { 0 } else { 1 },
                    ..Default::default()
                },
                rpc::Status::default(),
            );
        }
        assert!(s.verify_invariants().ok);
    }

    #[test]
    fn fencing_epoch_and_zombie_suppression() {
        let s = test_sched(Duration::from_millis(30));
        let _h = s.submit(req("act-zombie", "c1", 0, false));
        let l1 = s.try_claim("w1").unwrap();
        assert_eq!(l1.lease_epoch, 1);

        // Stall w1 past lease TTL -> reaper requeues -> w1 restarts with SAME id and re-claims.
        std::thread::sleep(Duration::from_millis(45));
        assert_eq!(s.reap_expired(), 1);
        let l2 = s.try_claim("w1").unwrap();
        assert_eq!(l2.lease_epoch, 2);

        // Old incarnation with same worker_id but epoch 1 is fenced!
        assert!(!s.heartbeat(&l1.operation_id, "w1", l1.lease_epoch));
        assert!(s.heartbeat(&l2.operation_id, "w1", l2.lease_epoch));

        // New incarnation completes and wins.
        let d2 = s.complete(
            &l2.operation_id,
            "w1",
            l2.lease_epoch,
            l2.attempt,
            ActionResult::default(),
            rpc::Status::default(),
        );
        assert!(d2.accepted && !d2.stale);

        // Resumed zombie tries to submit -> suppressed and flagged stale.
        let d1 = s.complete(
            &l1.operation_id,
            "w1",
            l1.lease_epoch,
            l1.attempt,
            ActionResult::default(),
            rpc::Status::default(),
        );
        assert!(!d1.accepted && d1.stale);
        assert!(s.verify_invariants().ok);
    }

    #[test]
    fn fair_share_prevents_starvation() {
        let s = test_sched(Duration::from_secs(10));
        for i in 0..50 {
            s.submit(req(&format!("bulk-{i}"), "bulk-client", 0, true));
        }
        s.submit(req("small-0", "small-client", 0, true));

        let c1 = s.try_claim("w1").unwrap();
        let c2 = s.try_claim("w2").unwrap();
        let clients: HashSet<&str> = [c1.req.client_id.as_str(), c2.req.client_id.as_str()]
            .into_iter()
            .collect();
        assert!(clients.contains("small-client"), "small client must not starve behind 50-op bulk client");
    }
}
