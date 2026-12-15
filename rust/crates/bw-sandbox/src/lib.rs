pub mod cgroup;
pub mod executor;
pub mod staging;

pub use cgroup::{ActionCgroup, CgroupStats};
pub use executor::{
    execute_action, linux_namespaces_supported, now_timestamp, ExecutionOutcome, SandboxConfig,
};
pub use staging::{
    empty_dir_digest, remove_tree_writable, OverlayMountSpec, SandboxError, StagedWorkspace,
    StagingMode, StagingStats, TreeCache, TreeCacheMetrics,
};

#[cfg(test)]
mod tests {
    use super::*;
    use bw_cas::{CasConfig, DigestAlgorithm, TieredCas};
    use bw_proto::reapi::{Action, Command, Directory, FileNode};
    use bytes::Bytes;

    #[tokio::test]
    async fn execute_simple_command_and_capture_outputs() {
        let tmp = tempfile::tempdir().unwrap();
        let cas = TieredCas::open(CasConfig {
            root: tmp.path().join("cas"),
            ..Default::default()
        })
        .unwrap();
        let tc = TreeCache::open(&tmp.path().join("cas"), 16).unwrap();

        let input_blob = cas
            .put(DigestAlgorithm::Sha256, Bytes::from_static(b"hello world\n"))
            .unwrap();
        let root_dir = Directory {
            files: vec![FileNode {
                name: "in.txt".into(),
                digest: Some(input_blob.to_proto()),
                is_executable: false,
                node_properties: None,
            }],
            ..Default::default()
        };
        let root_digest = cas.put_proto(DigestAlgorithm::Sha256, &root_dir).unwrap();

        let cmd = Command {
            arguments: vec![
                "/bin/sh".into(),
                "-c".into(),
                "cat in.txt > out/result.txt && echo done".into(),
            ],
            output_paths: vec!["out/result.txt".into()],
            ..Default::default()
        };
        let cmd_digest = cas.put_proto(DigestAlgorithm::Sha256, &cmd).unwrap();
        let action = Action {
            command_digest: Some(cmd_digest.to_proto()),
            input_root_digest: Some(root_digest.to_proto()),
            ..Default::default()
        };

        let cfg = SandboxConfig {
            staging_mode: StagingMode::Hardlink,
            scratch_dir: tmp.path().join("scratch"),
            isolate_namespaces: false,
            isolate_network_default: false,
            ..Default::default()
        };
        let out = execute_action(&cas, &tc, &cfg, DigestAlgorithm::Sha256, &action, &cmd, None)
            .await
            .unwrap();
        assert_eq!(out.action_result.exit_code, 0);
        assert_eq!(out.action_result.stdout_raw, b"done\n");
        assert_eq!(out.action_result.output_files.len(), 1);
        let d = out.action_result.output_files[0].digest.as_ref().unwrap();
        let out_key = bw_cas::BlobKey::from_proto(DigestAlgorithm::Sha256, d).unwrap();
        assert_eq!(cas.get(&out_key).unwrap().unwrap(), Bytes::from_static(b"hello world\n"));
    }

    #[cfg(target_os = "linux")]
    #[tokio::test]
    async fn linux_namespace_overlay_isolates_tmp_and_mounts_work() {
        use bw_proto::reapi::{platform, Platform};
        if unsafe { libc::geteuid() != 0 } && std::env::var("BW_REQUIRE_LINUX_NS").is_err() {
            eprintln!("skipping privileged Linux namespace/OverlayFS test (not root)");
            return;
        }
        let tmp = tempfile::tempdir().unwrap();
        // Sentinel on host /tmp that must NOT be visible inside the isolated action.
        let host_sentinel = std::path::PathBuf::from("/tmp/bw-host-secret-sentinel.txt");
        std::fs::write(&host_sentinel, b"secret").unwrap();

        let cas = TieredCas::open(CasConfig {
            root: tmp.path().join("cas"),
            ..Default::default()
        })
        .unwrap();
        let tc = TreeCache::open(&tmp.path().join("cas"), 1).unwrap();

        let blob = cas
            .put(DigestAlgorithm::Blake3, Bytes::from_static(b"payload-42"))
            .unwrap();
        let root_dir = Directory {
            files: vec![FileNode {
                name: "in.txt".into(),
                digest: Some(blob.to_proto()),
                is_executable: false,
                node_properties: None,
            }],
            ..Default::default()
        };
        let root_digest = cas.put_proto(DigestAlgorithm::Blake3, &root_dir).unwrap();

        let cmd = Command {
            arguments: vec![
                "/bin/sh".into(),
                "-c".into(),
                "test ! -e /tmp/bw-host-secret-sentinel.txt && ! grep -q eth0 /proc/net/dev && cat /work/in.txt > /work/out.txt".into(),
            ],
            output_paths: vec!["out.txt".into()],
            ..Default::default()
        };
        let cmd_digest = cas.put_proto(DigestAlgorithm::Blake3, &cmd).unwrap();
        let action = Action {
            command_digest: Some(cmd_digest.to_proto()),
            input_root_digest: Some(root_digest.to_proto()),
            platform: Some(Platform {
                properties: vec![platform::Property {
                    name: "breakwater.mount_work".into(),
                    value: "true".into(),
                }],
            }),
            ..Default::default()
        };

        let cfg = SandboxConfig {
            staging_mode: StagingMode::Overlay,
            scratch_dir: std::path::PathBuf::from("/dev/shm/bw-unit-test-scratch"),
            isolate_namespaces: true,
            isolate_network_default: true,
            ..Default::default()
        };
        let out = execute_action(&cas, &tc, &cfg, DigestAlgorithm::Blake3, &action, &cmd, None)
            .await
            .unwrap();
        let _ = std::fs::remove_file(&host_sentinel);

        assert!(out.namespaces_isolated);
        assert_eq!(out.action_result.exit_code, 0);
        assert_eq!(out.staging_stats.overlay_mounts, 1);
        assert_eq!(out.action_result.output_files.len(), 1);
        let d = out.action_result.output_files[0].digest.as_ref().unwrap();
        let out_key = bw_cas::BlobKey::from_proto(DigestAlgorithm::Blake3, d).unwrap();
        assert_eq!(cas.get(&out_key).unwrap().unwrap(), Bytes::from_static(b"payload-42"));
    }
}
