use bw_cas::{ActionCache, BlobKey, CasConfig, DigestAlgorithm, TieredCas};
use bw_proto::bytestream::{
    byte_stream_client::ByteStreamClient, ReadRequest, WriteRequest,
};
use bw_proto::reapi::{
    action_cache_client::ActionCacheClient,
    capabilities_client::CapabilitiesClient,
    content_addressable_storage_client::ContentAddressableStorageClient,
    execution_client::ExecutionClient,
    Action, BatchUpdateBlobsRequest, Command, Directory, ExecuteRequest, ExecuteResponse,
    FindMissingBlobsRequest, GetActionResultRequest, GetCapabilitiesRequest,
    batch_update_blobs_request, digest_function,
};
use bw_reapi::{serve_grpc, LocalWorkerPool, ReapiService};
use bw_sandbox::{SandboxConfig, StagingMode, TreeCache};
use bw_scheduler::{Scheduler, SchedulerConfig};
use prost::Message;
use std::sync::Arc;
use std::time::Duration;
use tokio::net::TcpListener;
use tokio::sync::oneshot;
use tokio_stream::StreamExt;

async fn start_test_server() -> (String, Arc<TieredCas>, Arc<ActionCache>, Arc<Scheduler>, oneshot::Sender<()>, tempfile::TempDir) {
    let tmp = tempfile::tempdir().unwrap();
    let root = tmp.path().join("cache");
    let cas = TieredCas::open(CasConfig {
        root: root.clone(),
        ..Default::default()
    })
    .unwrap();
    let ac = ActionCache::open(root.clone()).unwrap();
    let tc = TreeCache::open(&root, 16).unwrap();
    let sched = Scheduler::new(
        SchedulerConfig {
            lease_ttl: Duration::from_secs(10),
            reaper_interval: Duration::from_millis(50),
            max_attempts: 3,
            enable_coalescing: true,
            record_audit_events: true,
        },
        Arc::clone(&cas),
        Arc::clone(&ac),
    );
    let _pool = LocalWorkerPool::spawn(
        "test-w".into(),
        4,
        Arc::clone(&sched),
        Arc::clone(&cas),
        Arc::clone(&tc),
        SandboxConfig {
            staging_mode: StagingMode::Hardlink,
            scratch_dir: tmp.path().join("scratch"),
            isolate_namespaces: false,
            isolate_network_default: false,
            ..Default::default()
        },
    );

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    drop(listener);

    let state = ReapiService {
        cas: Arc::clone(&cas),
        ac: Arc::clone(&ac),
        scheduler: Arc::clone(&sched),
    };
    let (tx, rx) = oneshot::channel();
    tokio::spawn(async move {
        let _ = serve_grpc(addr, state, async {
            let _ = rx.await;
        })
        .await;
    });
    tokio::time::sleep(Duration::from_millis(80)).await;
    (format!("http://{addr}"), cas, ac, sched, tx, tmp)
}

#[tokio::test]
async fn reapi_e2e_capabilities_bytestream_execute_and_cache_semantics() {
    let (endpoint, cas, ac, sched, shutdown_tx, _tmp) = start_test_server().await;
    let ch = tonic::transport::Endpoint::from_shared(endpoint)
        .unwrap()
        .connect()
        .await
        .unwrap();

    // 1. Capabilities advertise both SHA256 and BLAKE3.
    let mut caps_cli = CapabilitiesClient::new(ch.clone());
    let caps = caps_cli
        .get_capabilities(GetCapabilitiesRequest {
            instance_name: "main".into(),
        })
        .await
        .unwrap()
        .into_inner();
    let ec = caps.execution_capabilities.unwrap();
    assert!(ec.exec_enabled);
    assert!(ec.digest_functions.contains(&(digest_function::Value::Sha256 as i32)));
    assert!(ec.digest_functions.contains(&(digest_function::Value::Blake3 as i32)));

    // 2. ByteStream compressed BLAKE3 upload + uncompressed read.
    let mut bs = ByteStreamClient::new(ch.clone());
    let payload = b"breakwater-reapi-zstd-payload-".repeat(64);
    let b3_key = BlobKey::from_bytes(DigestAlgorithm::Blake3, &payload);
    let compressed = zstd::stream::encode_all(payload.as_slice(), 3).unwrap();
    let wr_req = tokio_stream::iter(vec![WriteRequest {
        resource_name: format!(
            "main/uploads/u1/compressed-blobs/zstd/blake3/{}/{}",
            b3_key.hash, b3_key.size
        ),
        write_offset: 0,
        finish_write: true,
        data: compressed,
    }]);
    bs.write(wr_req).await.unwrap();

    let mut rd = bs
        .read(ReadRequest {
            resource_name: format!("main/blobs/blake3/{}/{}", b3_key.hash, b3_key.size),
            read_offset: 0,
            read_limit: 0,
        })
        .await
        .unwrap()
        .into_inner();
    let mut got = Vec::new();
    while let Some(chunk) = rd.next().await {
        got.extend_from_slice(&chunk.unwrap().data);
    }
    assert_eq!(got, payload);

    // 3. Execute a cacheable action, verify second call hits ActionCache.
    let mut cas_cli = ContentAddressableStorageClient::new(ch.clone());
    let empty_dir = Directory::default().encode_to_vec();
    let empty_key = BlobKey::from_bytes(DigestAlgorithm::Sha256, &empty_dir);
    let cmd = Command {
        arguments: vec!["/bin/sh".into(), "-c".into(), "echo ok > out.txt".into()],
        output_paths: vec!["out.txt".into()],
        ..Default::default()
    };
    let cmd_bytes = cmd.encode_to_vec();
    let cmd_key = BlobKey::from_bytes(DigestAlgorithm::Sha256, &cmd_bytes);
    let act = Action {
        command_digest: Some(cmd_key.to_proto()),
        input_root_digest: Some(empty_key.to_proto()),
        do_not_cache: false,
        ..Default::default()
    };
    let act_bytes = act.encode_to_vec();
    let act_key = BlobKey::from_bytes(DigestAlgorithm::Sha256, &act_bytes);

    let missing = cas_cli
        .find_missing_blobs(FindMissingBlobsRequest {
            instance_name: "main".into(),
            blob_digests: vec![cmd_key.to_proto(), act_key.to_proto()],
            digest_function: digest_function::Value::Sha256 as i32,
        })
        .await
        .unwrap()
        .into_inner();
    assert_eq!(missing.missing_blob_digests.len(), 2);

    cas_cli
        .batch_update_blobs(BatchUpdateBlobsRequest {
            instance_name: "main".into(),
            requests: vec![
                batch_update_blobs_request::Request {
                    digest: Some(empty_key.to_proto()),
                    data: empty_dir,
                    compressor: 0,
                },
                batch_update_blobs_request::Request {
                    digest: Some(cmd_key.to_proto()),
                    data: cmd_bytes,
                    compressor: 0,
                },
                batch_update_blobs_request::Request {
                    digest: Some(act_key.to_proto()),
                    data: act_bytes,
                    compressor: 0,
                },
            ],
            digest_function: digest_function::Value::Sha256 as i32,
        })
        .await
        .unwrap();

    let exec_cli = ExecutionClient::new(ch.clone());
    let run_once = |skip_cache: bool| {
        let mut cli = exec_cli.clone();
        let digest = act_key.to_proto();
        async move {
            let mut st = cli
                .execute(ExecuteRequest {
                    instance_name: "main".into(),
                    skip_cache_lookup: skip_cache,
                    action_digest: Some(digest),
                    digest_function: digest_function::Value::Sha256 as i32,
                    ..Default::default()
                })
                .await
                .unwrap()
                .into_inner();
            let mut final_resp = None;
            while let Some(op) = st.next().await {
                let op = op.unwrap();
                if op.done {
                    if let Some(bw_proto::longrunning::operation::Result::Response(any)) = op.result
                    {
                        final_resp = Some(ExecuteResponse::decode(any.value.as_slice()).unwrap());
                    }
                }
            }
            final_resp.unwrap()
        }
    };

    let r1 = run_once(false).await;
    assert!(!r1.cached_result);
    assert_eq!(r1.result.as_ref().unwrap().exit_code, 0);
    let out_digest = r1.result.as_ref().unwrap().output_files[0].digest.clone().unwrap();

    let r2 = run_once(false).await;
    assert!(r2.cached_result);

    // 4. skip_cache_lookup=true MUST re-execute (preserves nondeterminism detection).
    let r3 = run_once(true).await;
    assert!(!r3.cached_result);

    // 5. Evict output blob from CAS -> GetActionResult MUST detect skew and return NOT_FOUND!
    let out_key = BlobKey::from_proto(DigestAlgorithm::Sha256, &out_digest).unwrap();
    cas.delete_for_test(&out_key);
    let mut ac_cli = ActionCacheClient::new(ch.clone());
    let ac_err = ac_cli
        .get_action_result(GetActionResultRequest {
            instance_name: "main".into(),
            action_digest: Some(act_key.to_proto()),
            digest_function: digest_function::Value::Sha256 as i32,
            ..Default::default()
        })
        .await
        .unwrap_err();
    assert_eq!(ac_err.code(), tonic::Code::NotFound);
    assert_eq!(
        ac.metrics
            .integrity_repairs
            .load(std::sync::atomic::Ordering::Relaxed),
        1
    );

    assert!(sched.verify_invariants().ok);
    let _ = shutdown_tx.send(());
}
