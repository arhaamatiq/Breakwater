use std::path::PathBuf;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let manifest_dir = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR")?);
    let proto_root = manifest_dir.join("../../proto");

    let protos = [
        proto_root.join("build/bazel/semver/semver.proto"),
        proto_root.join("build/bazel/remote/execution/v2/remote_execution.proto"),
        proto_root.join("google/bytestream/bytestream.proto"),
        proto_root.join("google/longrunning/operations.proto"),
        proto_root.join("google/rpc/status.proto"),
        proto_root.join("google/rpc/code.proto"),
        proto_root.join("breakwater/worker/v1/worker.proto"),
    ];

    for p in &protos {
        println!("cargo:rerun-if-changed={}", p.display());
    }

    tonic_build::configure()
        .build_server(true)
        .build_client(true)
        .compile_protos(&protos, &[proto_root])?;

    Ok(())
}
