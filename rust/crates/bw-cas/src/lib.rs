pub mod ac;
pub mod cas;
pub mod digest;
pub mod merkle;

pub use ac::{ActionCache, ActionCacheKey, ActionCacheMetrics};
pub use cas::{CasConfig, CasMetrics, PinGuard, TieredCas};
pub use digest::{BlobKey, CasError, DigestAlgorithm, Result};
pub use merkle::{collect_tree, count_tree_entries, ingest_directory};

#[cfg(test)]
mod tests {
    use super::*;
    use bw_proto::reapi::{ActionResult, OutputFile};
    use bytes::Bytes;
    use std::sync::atomic::Ordering;

    #[test]
    fn cas_roundtrip_sha256_and_blake3() {
        let tmp = tempfile::tempdir().unwrap();
        let cas = TieredCas::open(CasConfig {
            root: tmp.path().to_path_buf(),
            ..Default::default()
        })
        .unwrap();

        for algo in [DigestAlgorithm::Sha256, DigestAlgorithm::Blake3] {
            let payload = Bytes::from_static(b"hello breakwater cas");
            let key = cas.put(algo, payload.clone()).unwrap();
            assert!(cas.contains(&key));
            assert_eq!(cas.get(&key).unwrap().unwrap(), payload);

            // Corrupt digest verification fails
            let bad = BlobKey::new(algo, "0".repeat(64), payload.len() as i64).unwrap();
            assert!(cas.put_verified(&bad, payload).is_err());
        }
    }

    #[test]
    fn ac_referential_integrity_repairs_on_evicted_blob() {
        let tmp = tempfile::tempdir().unwrap();
        let cas = TieredCas::open(CasConfig {
            root: tmp.path().to_path_buf(),
            ..Default::default()
        })
        .unwrap();
        let ac = ActionCache::open(tmp.path().to_path_buf()).unwrap();

        let out_key = cas
            .put(DigestAlgorithm::Blake3, Bytes::from_static(b"firmware.elf"))
            .unwrap();
        let action_key = ActionCacheKey {
            instance_name: "default".into(),
            algo: DigestAlgorithm::Blake3,
            action_digest: BlobKey::from_bytes(DigestAlgorithm::Blake3, b"action-1"),
        };

        let res = ActionResult {
            output_files: vec![OutputFile {
                path: "out/firmware.elf".into(),
                digest: Some(out_key.to_proto()),
                is_executable: true,
                ..Default::default()
            }],
            exit_code: 0,
            ..Default::default()
        };
        ac.put(action_key.clone(), res, &cas).unwrap();
        assert!(ac.get_verified(&action_key, &cas).unwrap().is_some());

        // Simulate aggressive CAS eviction deleting the output blob
        cas.delete_for_test(&out_key);
        assert!(ac.get_verified(&action_key, &cas).unwrap().is_none());
        assert_eq!(ac.metrics.integrity_repairs.load(Ordering::Relaxed), 1);
    }

    #[test]
    fn pinned_blobs_survive_eviction() {
        let tmp = tempfile::tempdir().unwrap();
        let cas = TieredCas::open(CasConfig {
            root: tmp.path().to_path_buf(),
            max_disk_bytes: 1024,
            ..Default::default()
        })
        .unwrap();

        let pinned_key = cas.put(DigestAlgorithm::Sha256, Bytes::from(vec![1u8; 400])).unwrap();
        let _guard = cas.pin(pinned_key.clone());
        let unpinned_key = cas.put(DigestAlgorithm::Sha256, Bytes::from(vec![2u8; 400])).unwrap();

        cas.evict_disk_until(100);
        assert!(cas.contains(&pinned_key));
        assert!(!cas.contains(&unpinned_key));
        assert!(cas.metrics.pin_protected_skips.load(Ordering::Relaxed) >= 1);
    }
}
