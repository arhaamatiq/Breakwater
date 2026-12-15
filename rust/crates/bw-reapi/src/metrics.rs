use bw_cas::{ActionCache, TieredCas};
use bw_sandbox::TreeCache;
use bw_scheduler::Scheduler;
use std::net::SocketAddr;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

/// Lightweight Prometheus `/metrics` and `/healthz` HTTP responder.
/// Uses the same `bw_*` metric naming conventions as `deploy/contract.md`.
pub async fn serve_metrics(
    addr: SocketAddr,
    cas: Arc<TieredCas>,
    ac: Arc<ActionCache>,
    scheduler: Arc<Scheduler>,
    tree_cache: Arc<TreeCache>,
) -> std::io::Result<()> {
    let listener = TcpListener::bind(addr).await?;
    tracing::info!(%addr, "metrics server listening");
    loop {
        let (mut stream, _) = listener.accept().await?;
        let cas = Arc::clone(&cas);
        let ac = Arc::clone(&ac);
        let sched = Arc::clone(&scheduler);
        let tc = Arc::clone(&tree_cache);

        tokio::spawn(async move {
            let mut req_buf = [0u8; 1024];
            let n = match stream.read(&mut req_buf).await {
                Ok(n) if n > 0 => n,
                _ => return,
            };
            let req_line = String::from_utf8_lossy(&req_buf[..n]);
            let path = req_line
                .lines()
                .next()
                .and_then(|l| l.split_whitespace().nth(1))
                .unwrap_or("/");

            let (status, ctype, body) = match path {
                "/healthz" => ("200 OK", "text/plain; charset=utf-8", "ok\n".to_string()),
                "/metrics" => (
                    "200 OK",
                    "text/plain; version=0.0.4; charset=utf-8",
                    render_prometheus(&cas, &ac, &sched, &tc),
                ),
                _ => ("404 Not Found", "text/plain; charset=utf-8", "not found\n".to_string()),
            };

            let resp = format!(
                "HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(resp.as_bytes()).await;
        });
    }
}

pub fn render_prometheus(
    cas: &TieredCas,
    ac: &ActionCache,
    sched: &Scheduler,
    tc: &TreeCache,
) -> String {
    let r = Ordering::Relaxed;
    format!(
        "\
# TYPE bw_re_actions_submitted_total counter
bw_re_actions_submitted_total {}
# TYPE bw_re_actions_cache_hits_total counter
bw_re_actions_cache_hits_total {}
# TYPE bw_re_actions_coalesced_total counter
bw_re_actions_coalesced_total {}
# TYPE bw_re_actions_claimed_total counter
bw_re_actions_claimed_total {}
# TYPE bw_re_actions_completed_total counter
bw_re_actions_completed_total {}
# TYPE bw_re_actions_failed_total counter
bw_re_actions_failed_total {}
# TYPE bw_re_actions_requeued_total counter
bw_re_actions_requeued_total {}
# TYPE bw_re_actions_duplicates_suppressed_total counter
bw_re_actions_duplicates_suppressed_total {}
# TYPE bw_re_actions_stale_submissions_total counter
bw_re_actions_stale_submissions_total {}
# TYPE bw_re_actions_queued gauge
bw_re_actions_queued {}
# TYPE bw_re_actions_in_flight gauge
bw_re_actions_in_flight {}
# TYPE bw_re_cas_ram_hits_total counter
bw_re_cas_ram_hits_total {}
# TYPE bw_re_cas_disk_hits_total counter
bw_re_cas_disk_hits_total {}
# TYPE bw_re_cas_misses_total counter
bw_re_cas_misses_total {}
# TYPE bw_re_cas_ram_bytes gauge
bw_re_cas_ram_bytes {}
# TYPE bw_re_cas_disk_bytes gauge
bw_re_cas_disk_bytes {}
# TYPE bw_re_ac_hits_total counter
bw_re_ac_hits_total {}
# TYPE bw_re_ac_misses_total counter
bw_re_ac_misses_total {}
# TYPE bw_re_ac_integrity_repairs_total counter
bw_re_ac_integrity_repairs_total {}
# TYPE bw_re_treecache_hits_total counter
bw_re_treecache_hits_total {}
# TYPE bw_re_treecache_misses_total counter
bw_re_treecache_misses_total {}
# TYPE bw_re_overlay_mounts_total counter
bw_re_overlay_mounts_total {}
# TYPE bw_re_overlay_files_avoided_total counter
bw_re_overlay_files_avoided_total {}
",
        sched.metrics.submitted.load(r),
        sched.metrics.cache_hits.load(r),
        sched.metrics.coalesced.load(r),
        sched.metrics.claimed.load(r),
        sched.metrics.completed.load(r),
        sched.metrics.failed.load(r),
        sched.metrics.requeued.load(r),
        sched.metrics.duplicates_suppressed.load(r),
        sched.metrics.stale_submissions.load(r),
        sched.metrics.queued_gauge.load(r),
        sched.metrics.in_flight_gauge.load(r),
        cas.metrics.ram_hits.load(r),
        cas.metrics.disk_hits.load(r),
        cas.metrics.misses.load(r),
        cas.metrics.ram_bytes.load(r),
        cas.metrics.disk_bytes.load(r),
        ac.metrics.hits.load(r),
        ac.metrics.misses.load(r),
        ac.metrics.integrity_repairs.load(r),
        tc.metrics.hits.load(r),
        tc.metrics.misses.load(r),
        tc.metrics.overlay_mounts.load(r),
        tc.metrics.files_avoided.load(r),
    )
}
