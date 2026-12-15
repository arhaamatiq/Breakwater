pub mod metrics;
pub mod resource;
pub mod services;
pub mod worker_pool;

use bw_proto::bytestream::byte_stream_server::ByteStreamServer;
use bw_proto::reapi::{
    action_cache_server::ActionCacheServer, capabilities_server::CapabilitiesServer,
    content_addressable_storage_server::ContentAddressableStorageServer,
    execution_server::ExecutionServer,
};
use bw_proto::worker_v1::worker_coordinator_server::WorkerCoordinatorServer;
use services::ReapiState;
use std::net::SocketAddr;
use tonic::transport::Server;

pub use metrics::{render_prometheus, serve_metrics};
pub use resource::{parse_resource_name, Compression};
pub use services::ReapiState as ReapiService;
pub use worker_pool::LocalWorkerPool;

const MAX_GRPC_MSG_BYTES: usize = 64 * 1024 * 1024;

pub async fn serve_grpc(
    addr: SocketAddr,
    state: ReapiState,
    shutdown: impl std::future::Future<Output = ()> + Send + 'static,
) -> Result<(), tonic::transport::Error> {
    Server::builder()
        .tcp_nodelay(true)
        .http2_adaptive_window(Some(true))
        .max_concurrent_streams(Some(4096))
        .add_service(
            CapabilitiesServer::new(state.clone())
                .max_decoding_message_size(MAX_GRPC_MSG_BYTES)
                .max_encoding_message_size(MAX_GRPC_MSG_BYTES),
        )
        .add_service(
            ContentAddressableStorageServer::new(state.clone())
                .max_decoding_message_size(MAX_GRPC_MSG_BYTES)
                .max_encoding_message_size(MAX_GRPC_MSG_BYTES),
        )
        .add_service(
            ByteStreamServer::new(state.clone())
                .max_decoding_message_size(MAX_GRPC_MSG_BYTES)
                .max_encoding_message_size(MAX_GRPC_MSG_BYTES),
        )
        .add_service(
            ActionCacheServer::new(state.clone())
                .max_decoding_message_size(MAX_GRPC_MSG_BYTES)
                .max_encoding_message_size(MAX_GRPC_MSG_BYTES),
        )
        .add_service(
            ExecutionServer::new(state.clone())
                .max_decoding_message_size(MAX_GRPC_MSG_BYTES)
                .max_encoding_message_size(MAX_GRPC_MSG_BYTES),
        )
        .add_service(
            WorkerCoordinatorServer::new(state)
                .max_decoding_message_size(MAX_GRPC_MSG_BYTES)
                .max_encoding_message_size(MAX_GRPC_MSG_BYTES),
        )
        .serve_with_shutdown(addr, shutdown)
        .await
}
