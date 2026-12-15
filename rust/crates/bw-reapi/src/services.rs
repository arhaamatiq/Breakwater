use crate::resource::{parse_resource_name, Compression};
use bw_cas::{collect_tree, ActionCache, ActionCacheKey, BlobKey, DigestAlgorithm, TieredCas};
use bw_proto::bytestream::{
    byte_stream_server::ByteStream, QueryWriteStatusRequest, QueryWriteStatusResponse,
    ReadRequest, ReadResponse, WriteRequest, WriteResponse,
};
use bw_proto::longrunning::Operation;
use bw_proto::reapi::{
    action_cache_server::ActionCache as ActionCacheRpc,
    capabilities_server::Capabilities,
    content_addressable_storage_server::ContentAddressableStorage,
    execution_server::Execution,
    priority_capabilities::PriorityRange,
    symlink_absolute_path_strategy, Action, ActionCacheUpdateCapabilities, ActionResult,
    BatchReadBlobsRequest, BatchReadBlobsResponse, BatchUpdateBlobsRequest,
    BatchUpdateBlobsResponse, CacheCapabilities, ExecuteOperationMetadata, ExecuteRequest,
    ExecuteResponse, ExecutionCapabilities, FindMissingBlobsRequest, FindMissingBlobsResponse,
    GetActionResultRequest, GetCapabilitiesRequest, GetTreeRequest, GetTreeResponse,
    PriorityCapabilities, ServerCapabilities, UpdateActionResultRequest, WaitExecutionRequest,
    batch_read_blobs_response, batch_update_blobs_response, compressor, digest_function,
};
use bw_proto::rpc;
use bw_proto::semver::SemVer;
use bw_proto::worker_v1::{
    worker_coordinator_server::WorkerCoordinator, ClaimWorkRequest, ClaimWorkResponse,
    CompleteWorkRequest, CompleteWorkResponse, HeartbeatRequest, HeartbeatResponse,
    RegisterWorkerRequest, RegisterWorkerResponse, ReleaseWorkRequest, ReleaseWorkResponse,
    WorkAssignment,
};
use bw_scheduler::{ExecutionRequest, OperationSnapshot, Scheduler};
use bytes::Bytes;
use futures::Stream;
use prost::Message;
use prost_types::Any;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use tokio_stream::StreamExt;
use tonic::{Request, Response, Status, Streaming};

const MAX_BATCH_TOTAL_BYTES: i64 = 4 * 1024 * 1024;
const BYTESTREAM_CHUNK_BYTES: usize = 256 * 1024;
const TYPE_EXEC_METADATA: &str =
    "type.googleapis.com/build.bazel.remote.execution.v2.ExecuteOperationMetadata";
const TYPE_EXEC_RESPONSE: &str =
    "type.googleapis.com/build.bazel.remote.execution.v2.ExecuteResponse";

#[derive(Clone)]
pub struct ReapiState {
    pub cas: Arc<TieredCas>,
    pub ac: Arc<ActionCache>,
    pub scheduler: Arc<Scheduler>,
}

fn ok_status() -> rpc::Status {
    rpc::Status {
        code: 0,
        message: String::new(),
        details: Vec::new(),
    }
}

fn err_status(code: i32, msg: impl Into<String>) -> rpc::Status {
    rpc::Status {
        code,
        message: msg.into(),
        details: Vec::new(),
    }
}

fn pack_any<M: Message>(type_url: &str, msg: &M) -> Any {
    let mut value = Vec::with_capacity(msg.encoded_len());
    msg.encode(&mut value).expect("vec encode cannot fail");
    Any {
        type_url: type_url.to_string(),
        value,
    }
}

fn snapshot_to_operation(snap: &OperationSnapshot) -> Operation {
    let meta = ExecuteOperationMetadata {
        stage: snap.stage as i32,
        action_digest: Some(snap.action_digest.to_proto()),
        stdout_stream_name: String::new(),
        stderr_stream_name: String::new(),
        partial_execution_metadata: None,
        digest_function: snap.action_digest.algo.to_proto(),
    };

    let result = if snap.done {
        let resp = ExecuteResponse {
            result: snap.action_result.clone(),
            cached_result: snap.cached_result,
            status: Some(snap.status.clone()),
            server_logs: Default::default(),
            message: if snap.coalesced {
                "coalesced with in-flight execution".into()
            } else {
                String::new()
            },
        };
        Some(bw_proto::longrunning::operation::Result::Response(pack_any(
            TYPE_EXEC_RESPONSE,
            &resp,
        )))
    } else {
        None
    };

    Operation {
        name: snap.operation_id.clone(),
        metadata: Some(pack_any(TYPE_EXEC_METADATA, &meta)),
        done: snap.done,
        result,
    }
}

// ------------------------------------------------------------------ Capabilities

#[tonic::async_trait]
impl Capabilities for ReapiState {
    async fn get_capabilities(
        &self,
        _request: Request<GetCapabilitiesRequest>,
    ) -> Result<Response<ServerCapabilities>, Status> {
        let digest_fns = vec![
            digest_function::Value::Sha256 as i32,
            digest_function::Value::Blake3 as i32,
        ];
        let compressors = vec![
            compressor::Value::Identity as i32,
            compressor::Value::Zstd as i32,
        ];
        let prio = PriorityCapabilities {
            priorities: vec![PriorityRange {
                min_priority: -100,
                max_priority: 100,
            }],
        };

        let caps = ServerCapabilities {
            cache_capabilities: Some(CacheCapabilities {
                digest_functions: digest_fns.clone(),
                action_cache_update_capabilities: Some(ActionCacheUpdateCapabilities {
                    update_enabled: true,
                }),
                cache_priority_capabilities: Some(prio.clone()),
                max_batch_total_size_bytes: MAX_BATCH_TOTAL_BYTES,
                symlink_absolute_path_strategy: symlink_absolute_path_strategy::Value::Allowed
                    as i32,
                supported_compressors: compressors.clone(),
                supported_batch_update_compressors: compressors,
                ..Default::default()
            }),
            execution_capabilities: Some(ExecutionCapabilities {
                digest_function: digest_function::Value::Sha256 as i32,
                digest_functions: digest_fns,
                exec_enabled: true,
                execution_priority_capabilities: Some(prio),
                supported_node_properties: Vec::new(),
            }),
            deprecated_api_version: None,
            low_api_version: Some(SemVer {
                major: 2,
                minor: 0,
                patch: 0,
                prerelease: String::new(),
            }),
            high_api_version: Some(SemVer {
                major: 2,
                minor: 3,
                patch: 0,
                prerelease: String::new(),
            }),
        };
        Ok(Response::new(caps))
    }
}

// ------------------------------------------------------------------ CAS

#[tonic::async_trait]
impl ContentAddressableStorage for ReapiState {
    async fn find_missing_blobs(
        &self,
        request: Request<FindMissingBlobsRequest>,
    ) -> Result<Response<FindMissingBlobsResponse>, Status> {
        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let mut missing = Vec::new();
        for d in &req.blob_digests {
            let key = BlobKey::from_proto(algo, d)
                .map_err(|e| Status::invalid_argument(e.to_string()))?;
            if !self.cas.contains(&key) {
                missing.push(d.clone());
            }
        }
        Ok(Response::new(FindMissingBlobsResponse {
            missing_blob_digests: missing,
        }))
    }

    async fn batch_update_blobs(
        &self,
        request: Request<BatchUpdateBlobsRequest>,
    ) -> Result<Response<BatchUpdateBlobsResponse>, Status> {
        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let mut responses = Vec::with_capacity(req.requests.len());
        for item in req.requests {
            let Some(digest) = item.digest else {
                responses.push(batch_update_blobs_response::Response {
                    digest: None,
                    status: Some(err_status(3, "missing digest")),
                });
                continue;
            };
            let status = (|| -> Result<rpc::Status, Status> {
                let comp = Compression::from_proto(item.compressor)?;
                let raw = comp.decode(&item.data)?;
                let key = BlobKey::from_proto(algo, &digest)
                    .map_err(|e| Status::invalid_argument(e.to_string()))?;
                self.cas
                    .put_verified(&key, Bytes::from(raw))
                    .map_err(|e| Status::invalid_argument(e.to_string()))?;
                Ok(ok_status())
            })();

            let rpc_st = match status {
                Ok(s) => s,
                Err(st) => err_status(st.code() as i32, st.message()),
            };
            responses.push(batch_update_blobs_response::Response {
                digest: Some(digest),
                status: Some(rpc_st),
            });
        }
        Ok(Response::new(BatchUpdateBlobsResponse { responses }))
    }

    async fn batch_read_blobs(
        &self,
        request: Request<BatchReadBlobsRequest>,
    ) -> Result<Response<BatchReadBlobsResponse>, Status> {
        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let prefer_zstd = req
            .acceptable_compressors
            .contains(&(compressor::Value::Zstd as i32));

        let mut responses = Vec::with_capacity(req.digests.len());
        for digest in req.digests {
            let key = match BlobKey::from_proto(algo, &digest) {
                Ok(k) => k,
                Err(e) => {
                    responses.push(batch_read_blobs_response::Response {
                        digest: Some(digest),
                        data: Vec::new(),
                        compressor: compressor::Value::Identity as i32,
                        status: Some(err_status(3, e.to_string())),
                    });
                    continue;
                }
            };
            match self.cas.get(&key) {
                Ok(Some(bytes)) => {
                    let (data, comp) = if prefer_zstd && bytes.len() > 2048 {
                        match Compression::Zstd.encode(&bytes) {
                            Ok(z) if z.len() < bytes.len() => (z, compressor::Value::Zstd as i32),
                            _ => (bytes.to_vec(), compressor::Value::Identity as i32),
                        }
                    } else {
                        (bytes.to_vec(), compressor::Value::Identity as i32)
                    };
                    responses.push(batch_read_blobs_response::Response {
                        digest: Some(digest),
                        data,
                        compressor: comp,
                        status: Some(ok_status()),
                    });
                }
                Ok(None) => {
                    responses.push(batch_read_blobs_response::Response {
                        digest: Some(digest),
                        data: Vec::new(),
                        compressor: compressor::Value::Identity as i32,
                        status: Some(err_status(5, "blob not found")), // NOT_FOUND
                    });
                }
                Err(e) => {
                    responses.push(batch_read_blobs_response::Response {
                        digest: Some(digest),
                        data: Vec::new(),
                        compressor: compressor::Value::Identity as i32,
                        status: Some(err_status(13, e.to_string())),
                    });
                }
            }
        }
        Ok(Response::new(BatchReadBlobsResponse { responses }))
    }

    type GetTreeStream = Pin<Box<dyn Stream<Item = Result<GetTreeResponse, Status>> + Send>>;

    async fn get_tree(
        &self,
        request: Request<GetTreeRequest>,
    ) -> Result<Response<Self::GetTreeStream>, Status> {
        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;
        let root = req
            .root_digest
            .ok_or_else(|| Status::invalid_argument("missing root_digest"))?;
        let key = BlobKey::from_proto(algo, &root)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let dirs = collect_tree(&self.cas, &key).map_err(|e| match e {
            bw_cas::CasError::MissingBlob(m) => Status::not_found(m),
            other => Status::internal(other.to_string()),
        })?;

        let page_size = if req.page_size > 0 {
            req.page_size as usize
        } else {
            256
        };
        let (tx, rx) = mpsc::channel(8);
        tokio::spawn(async move {
            for chunk in dirs.chunks(page_size) {
                let resp = GetTreeResponse {
                    directories: chunk.to_vec(),
                    next_page_token: String::new(),
                };
                if tx.send(Ok(resp)).await.is_err() {
                    break;
                }
            }
        });
        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }

    async fn split_blob(
        &self,
        _request: Request<bw_proto::reapi::SplitBlobRequest>,
    ) -> Result<Response<bw_proto::reapi::SplitBlobResponse>, Status> {
        Err(Status::unimplemented("SplitBlob is not enabled"))
    }

    async fn splice_blob(
        &self,
        _request: Request<bw_proto::reapi::SpliceBlobRequest>,
    ) -> Result<Response<bw_proto::reapi::SpliceBlobResponse>, Status> {
        Err(Status::unimplemented("SpliceBlob is not enabled"))
    }

    type GetChunkMappingStream =
        Pin<Box<dyn Stream<Item = Result<bw_proto::reapi::GetChunkMappingResponse, Status>> + Send>>;

    async fn get_chunk_mapping(
        &self,
        _request: Request<bw_proto::reapi::GetChunkMappingRequest>,
    ) -> Result<Response<Self::GetChunkMappingStream>, Status> {
        Err(Status::unimplemented("GetChunkMapping is not enabled"))
    }

    async fn register_chunk_mapping(
        &self,
        _request: Request<Streaming<bw_proto::reapi::RegisterChunkMappingRequest>>,
    ) -> Result<Response<bw_proto::reapi::RegisterChunkMappingResponse>, Status> {
        Err(Status::unimplemented("RegisterChunkMapping is not enabled"))
    }
}

// ------------------------------------------------------------------ ByteStream

#[tonic::async_trait]
impl ByteStream for ReapiState {
    type ReadStream = Pin<Box<dyn Stream<Item = Result<ReadResponse, Status>> + Send>>;

    async fn read(
        &self,
        request: Request<ReadRequest>,
    ) -> Result<Response<Self::ReadStream>, Status> {
        let req = request.into_inner();
        let parsed = parse_resource_name(&req.resource_name)?;
        let Some(raw) = self
            .cas
            .get(&parsed.key)
            .map_err(|e| Status::internal(e.to_string()))?
        else {
            return Err(Status::not_found(format!(
                "blob not found: {}",
                parsed.key
            )));
        };

        let payload = parsed.compression.encode(&raw)?;
        let offset = req.read_offset.max(0) as usize;
        if offset > payload.len() {
            return Err(Status::out_of_range("read_offset exceeds blob length"));
        }
        let end = if req.read_limit > 0 {
            (offset + req.read_limit as usize).min(payload.len())
        } else {
            payload.len()
        };
        let slice = payload[offset..end].to_vec();

        let (tx, rx) = mpsc::channel(8);
        tokio::spawn(async move {
            if slice.is_empty() {
                let _ = tx.send(Ok(ReadResponse { data: Vec::new() })).await;
                return;
            }
            for chunk in slice.chunks(BYTESTREAM_CHUNK_BYTES) {
                if tx
                    .send(Ok(ReadResponse {
                        data: chunk.to_vec(),
                    }))
                    .await
                    .is_err()
                {
                    break;
                }
            }
        });

        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }

    async fn write(
        &self,
        request: Request<Streaming<WriteRequest>>,
    ) -> Result<Response<WriteResponse>, Status> {
        let mut stream = request.into_inner();
        let mut resource_name = String::new();
        let mut buf = Vec::new();
        let mut finished = false;

        while let Some(chunk) = stream.next().await {
            let chunk = chunk?;
            if !chunk.resource_name.is_empty() && resource_name.is_empty() {
                resource_name = chunk.resource_name;
            }
            if !chunk.data.is_empty() {
                buf.extend_from_slice(&chunk.data);
            }
            if chunk.finish_write {
                finished = true;
                break;
            }
        }

        if resource_name.is_empty() {
            return Err(Status::invalid_argument("missing resource_name in Write"));
        }
        let parsed = parse_resource_name(&resource_name)?;

        if !finished {
            return Err(Status::invalid_argument(
                "client closed stream before finish_write",
            ));
        }

        if self.cas.contains(&parsed.key) {
            let committed = match parsed.compression {
                Compression::Identity => parsed.key.size,
                Compression::Zstd => -1,
            };
            return Ok(Response::new(WriteResponse {
                committed_size: committed,
            }));
        }

        let wire_len = buf.len() as i64;
        let uncompressed = parsed.compression.decode(&buf)?;
        self.cas
            .put_verified(&parsed.key, Bytes::from(uncompressed))
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let committed_size = match parsed.compression {
            Compression::Identity => parsed.key.size,
            Compression::Zstd => wire_len,
        };
        Ok(Response::new(WriteResponse { committed_size }))
    }

    async fn query_write_status(
        &self,
        request: Request<QueryWriteStatusRequest>,
    ) -> Result<Response<QueryWriteStatusResponse>, Status> {
        let req = request.into_inner();
        let parsed = parse_resource_name(&req.resource_name)?;
        if self.cas.contains(&parsed.key) {
            let committed = match parsed.compression {
                Compression::Identity => parsed.key.size,
                Compression::Zstd => -1,
            };
            Ok(Response::new(QueryWriteStatusResponse {
                committed_size: committed,
                complete: true,
            }))
        } else {
            Ok(Response::new(QueryWriteStatusResponse {
                committed_size: 0,
                complete: false,
            }))
        }
    }
}

// ------------------------------------------------------------------ ActionCache

#[tonic::async_trait]
impl ActionCacheRpc for ReapiState {
    async fn get_action_result(
        &self,
        request: Request<GetActionResultRequest>,
    ) -> Result<Response<ActionResult>, Status> {
        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;
        let digest = req
            .action_digest
            .ok_or_else(|| Status::invalid_argument("missing action_digest"))?;
        let action_digest = BlobKey::from_proto(algo, &digest)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        let key = ActionCacheKey {
            instance_name: req.instance_name,
            algo,
            action_digest,
        };
        let Some(mut res) = self
            .ac
            .get_verified(&key, &self.cas)
            .map_err(|e| Status::internal(e.to_string()))?
        else {
            return Err(Status::not_found("action result not in cache"));
        };

        if req.inline_stdout && res.stdout_raw.is_empty() {
            if let Some(d) = &res.stdout_digest {
                if let Ok(bk) = BlobKey::from_proto(algo, d) {
                    if let Ok(Some(b)) = self.cas.get(&bk) {
                        res.stdout_raw = b.to_vec();
                    }
                }
            }
        }
        if req.inline_stderr && res.stderr_raw.is_empty() {
            if let Some(d) = &res.stderr_digest {
                if let Ok(bk) = BlobKey::from_proto(algo, d) {
                    if let Ok(Some(b)) = self.cas.get(&bk) {
                        res.stderr_raw = b.to_vec();
                    }
                }
            }
        }
        if !req.inline_output_files.is_empty() {
            for of in &mut res.output_files {
                if req.inline_output_files.contains(&of.path) && of.contents.is_empty() {
                    if let Some(d) = &of.digest {
                        if let Ok(bk) = BlobKey::from_proto(algo, d) {
                            if let Ok(Some(b)) = self.cas.get(&bk) {
                                of.contents = b.to_vec();
                            }
                        }
                    }
                }
            }
        }

        Ok(Response::new(res))
    }

    async fn update_action_result(
        &self,
        request: Request<UpdateActionResultRequest>,
    ) -> Result<Response<ActionResult>, Status> {
        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;
        let digest = req
            .action_digest
            .ok_or_else(|| Status::invalid_argument("missing action_digest"))?;
        let action_digest = BlobKey::from_proto(algo, &digest)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;
        let res = req
            .action_result
            .ok_or_else(|| Status::invalid_argument("missing action_result"))?;

        let key = ActionCacheKey {
            instance_name: req.instance_name,
            algo,
            action_digest,
        };
        self.ac
            .put(key, res.clone(), &self.cas)
            .map_err(|e| Status::failed_precondition(e.to_string()))?;
        Ok(Response::new(res))
    }
}

// ------------------------------------------------------------------ Execution

#[tonic::async_trait]
impl Execution for ReapiState {
    type ExecuteStream = Pin<Box<dyn Stream<Item = Result<Operation, Status>> + Send>>;
    type WaitExecutionStream = Pin<Box<dyn Stream<Item = Result<Operation, Status>> + Send>>;

    async fn execute(
        &self,
        request: Request<ExecuteRequest>,
    ) -> Result<Response<Self::ExecuteStream>, Status> {
        // Extract client identity from optional REAPI request metadata header for fair-share queuing.
        let client_id = request
            .metadata()
            .get("x-breakwater-client")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("default")
            .to_string();

        let req = request.into_inner();
        let algo = DigestAlgorithm::from_proto(req.digest_function)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;
        let digest = req
            .action_digest
            .ok_or_else(|| Status::invalid_argument("missing action_digest"))?;
        let action_digest = BlobKey::from_proto(algo, &digest)
            .map_err(|e| Status::invalid_argument(e.to_string()))?;

        // Read Action proto from CAS to honor Action.do_not_cache strictly.
        let Some(action) = self
            .cas
            .get_proto::<Action>(&action_digest)
            .map_err(|e| Status::invalid_argument(e.to_string()))?
        else {
            return Err(Status::failed_precondition(format!(
                "action blob missing from CAS: {action_digest}"
            )));
        };

        let priority = req
            .execution_policy
            .map(|p| p.priority)
            .unwrap_or(0);

        let handle = self.scheduler.submit(ExecutionRequest {
            instance_name: req.instance_name,
            algo,
            action_digest,
            skip_cache_lookup: req.skip_cache_lookup,
            do_not_cache: action.do_not_cache,
            priority,
            client_id,
        });

        Ok(Response::new(stream_watch(handle.rx, handle.coalesced)))
    }

    async fn wait_execution(
        &self,
        request: Request<WaitExecutionRequest>,
    ) -> Result<Response<Self::WaitExecutionStream>, Status> {
        let name = request.into_inner().name;
        let Some(rx) = self.scheduler.watch_operation(&name) else {
            return Err(Status::not_found(format!("unknown operation: {name}")));
        };
        Ok(Response::new(stream_watch(rx, false)))
    }
}

fn stream_watch(
    mut rx: tokio::sync::watch::Receiver<OperationSnapshot>,
    coalesced: bool,
) -> Pin<Box<dyn Stream<Item = Result<Operation, Status>> + Send>> {
    let (tx, out_rx) = mpsc::channel(8);
    tokio::spawn(async move {
        loop {
            let mut snap = rx.borrow_and_update().clone();
            if coalesced {
                snap.coalesced = true;
            }
            let done = snap.done;
            if tx.send(Ok(snapshot_to_operation(&snap))).await.is_err() {
                break;
            }
            if done {
                break;
            }
            if rx.changed().await.is_err() {
                break;
            }
        }
    });
    Box::pin(ReceiverStream::new(out_rx))
}

// ------------------------------------------------------------------ Internal WorkerCoordinator

#[tonic::async_trait]
impl WorkerCoordinator for ReapiState {
    async fn register_worker(
        &self,
        request: Request<RegisterWorkerRequest>,
    ) -> Result<Response<RegisterWorkerResponse>, Status> {
        let req = request.into_inner();
        tracing::info!(
            worker_id = %req.worker_id,
            node = %req.node_name,
            concurrency = req.concurrency,
            "remote worker registered"
        );
        let ttl = self.scheduler.config().lease_ttl.as_millis() as u64;
        Ok(Response::new(RegisterWorkerResponse {
            ok: true,
            lease_ttl_ms: ttl,
            heartbeat_interval_ms: (ttl / 3).max(500),
        }))
    }

    async fn claim_work(
        &self,
        request: Request<ClaimWorkRequest>,
    ) -> Result<Response<ClaimWorkResponse>, Status> {
        let req = request.into_inner();
        let wait = Duration::from_millis(req.wait_timeout_ms.clamp(10, 30_000));
        let assignment = self
            .scheduler
            .claim_wait(&req.worker_id, wait)
            .await
            .map(|l| WorkAssignment {
                operation_id: l.operation_id,
                instance_name: l.req.instance_name,
                action_digest: Some(l.req.action_digest.to_proto()),
                digest_function: l.req.algo.to_proto(),
                lease_epoch: l.lease_epoch,
                attempt: l.attempt,
                lease_ttl_ms: l.lease_ttl.as_millis() as u64,
                do_not_cache: l.req.do_not_cache,
                skip_cache_lookup: l.req.skip_cache_lookup,
                priority: l.req.priority,
                client_id: l.req.client_id,
            });
        Ok(Response::new(ClaimWorkResponse { assignment }))
    }

    async fn heartbeat(
        &self,
        request: Request<HeartbeatRequest>,
    ) -> Result<Response<HeartbeatResponse>, Status> {
        let req = request.into_inner();
        let valid = self
            .scheduler
            .heartbeat(&req.operation_id, &req.worker_id, req.lease_epoch);
        Ok(Response::new(HeartbeatResponse {
            lease_valid: valid,
            lease_ttl_ms: self.scheduler.config().lease_ttl.as_millis() as u64,
        }))
    }

    async fn complete_work(
        &self,
        request: Request<CompleteWorkRequest>,
    ) -> Result<Response<CompleteWorkResponse>, Status> {
        let req = request.into_inner();
        let dec = self.scheduler.complete(
            &req.operation_id,
            &req.worker_id,
            req.lease_epoch,
            req.attempt,
            req.action_result.unwrap_or_default(),
            req.status.unwrap_or_else(ok_status),
        );
        Ok(Response::new(CompleteWorkResponse {
            accepted: dec.accepted,
            stale: dec.stale,
        }))
    }

    async fn release_work(
        &self,
        request: Request<ReleaseWorkRequest>,
    ) -> Result<Response<ReleaseWorkResponse>, Status> {
        let req = request.into_inner();
        let released = self.scheduler.release(
            &req.operation_id,
            &req.worker_id,
            req.lease_epoch,
            &req.reason,
        );
        Ok(Response::new(ReleaseWorkResponse { released }))
    }
}
