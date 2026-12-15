use crate::cas::TieredCas;
use crate::digest::{BlobKey, CasError, DigestAlgorithm, Result};
use bw_proto::reapi::{ActionResult, Tree};
use dashmap::DashMap;
use prost::Message;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use uuid::Uuid;

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct ActionCacheKey {
    pub instance_name: String,
    pub algo: DigestAlgorithm,
    pub action_digest: BlobKey,
}

#[derive(Debug, Default)]
pub struct ActionCacheMetrics {
    pub hits: AtomicU64,
    pub misses: AtomicU64,
    pub puts: AtomicU64,
    pub integrity_repairs: AtomicU64,
}

/// Referential-integrity Action Cache: every AC lookup verifies that all
/// referenced output blobs/trees still exist in CAS, repairing stale entries
/// instead of letting deferred-materialization clients (e.g. Buck2 BwB) fail
/// mid-build on evicted CAS objects.
pub struct ActionCache {
    root: PathBuf,
    entries: DashMap<ActionCacheKey, ActionResult>,
    pub metrics: ActionCacheMetrics,
}

impl ActionCache {
    pub fn open(root: PathBuf) -> Result<Arc<Self>> {
        fs::create_dir_all(root.join("ac"))?;
        fs::create_dir_all(root.join("tmp"))?;
        Ok(Arc::new(Self {
            root,
            entries: DashMap::new(),
            metrics: ActionCacheMetrics::default(),
        }))
    }

    fn disk_path(&self, key: &ActionCacheKey) -> PathBuf {
        let inst_hash = DigestAlgorithm::Sha256.hash_hex(key.instance_name.as_bytes());
        self.root
            .join("ac")
            .join(key.algo.dir_name())
            .join(&inst_hash[..12])
            .join(&key.action_digest.hash[..2])
            .join(&key.action_digest.hash)
    }

    /// Collect all CAS digests referenced by an ActionResult (output files,
    /// output directory trees and their nested file blobs, stdout/stderr digests).
    pub fn referenced_blobs(
        algo: DigestAlgorithm,
        res: &ActionResult,
        cas: &TieredCas,
    ) -> Result<Vec<BlobKey>> {
        let mut blobs = Vec::new();
        for f in &res.output_files {
            if let Some(d) = &f.digest {
                blobs.push(BlobKey::from_proto(algo, d)?);
            }
        }
        if let Some(d) = &res.stdout_digest {
            if !d.hash.is_empty() {
                blobs.push(BlobKey::from_proto(algo, d)?);
            }
        }
        if let Some(d) = &res.stderr_digest {
            if !d.hash.is_empty() {
                blobs.push(BlobKey::from_proto(algo, d)?);
            }
        }
        for dir in &res.output_directories {
            if let Some(td) = &dir.tree_digest {
                if !td.hash.is_empty() {
                    let tkey = BlobKey::from_proto(algo, td)?;
                    blobs.push(tkey.clone());
                    // Also check all file blobs referenced inside the Tree message.
                    if let Some(tree) = cas.get_proto::<Tree>(&tkey)? {
                        if let Some(root_d) = &tree.root {
                            for f in &root_d.files {
                                if let Some(d) = &f.digest {
                                    blobs.push(BlobKey::from_proto(algo, d)?);
                                }
                            }
                        }
                        for child in &tree.children {
                            for f in &child.files {
                                if let Some(d) = &f.digest {
                                    blobs.push(BlobKey::from_proto(algo, d)?);
                                }
                            }
                        }
                    }
                }
            }
            if let Some(rd) = &dir.root_directory_digest {
                if !rd.hash.is_empty() {
                    blobs.push(BlobKey::from_proto(algo, rd)?);
                }
            }
        }
        Ok(blobs)
    }

    /// Look up an ActionResult and verify all referenced CAS outputs still exist.
    /// If any referenced blob is missing (AC/CAS skew), evict the broken entry
    /// and return Ok(None).
    pub fn get_verified(
        &self,
        key: &ActionCacheKey,
        cas: &TieredCas,
    ) -> Result<Option<ActionResult>> {
        let maybe = if let Some(v) = self.entries.get(key) {
            Some(v.clone())
        } else {
            let path = self.disk_path(key);
            match fs::read(&path) {
                Ok(raw) => {
                    let res = ActionResult::decode(raw.as_slice())?;
                    self.entries.insert(key.clone(), res.clone());
                    Some(res)
                }
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
                Err(e) => return Err(CasError::Io(e)),
            }
        };

        let Some(res) = maybe else {
            self.metrics.misses.fetch_add(1, Ordering::Relaxed);
            return Ok(None);
        };

        let referenced = Self::referenced_blobs(key.algo, &res, cas)?;
        if referenced.iter().any(|b| !cas.contains(b)) {
            self.invalidate(key);
            self.metrics
                .integrity_repairs
                .fetch_add(1, Ordering::Relaxed);
            self.metrics.misses.fetch_add(1, Ordering::Relaxed);
            return Ok(None);
        }

        self.metrics.hits.fetch_add(1, Ordering::Relaxed);
        Ok(Some(res))
    }

    pub fn put(
        &self,
        key: ActionCacheKey,
        result: ActionResult,
        cas: &TieredCas,
    ) -> Result<()> {
        let referenced = Self::referenced_blobs(key.algo, &result, cas)?;
        for b in &referenced {
            if !cas.contains(b) {
                return Err(CasError::MissingBlob(b.to_string()));
            }
        }

        let path = self.disk_path(&key);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut buf = Vec::with_capacity(result.encoded_len());
        result.encode(&mut buf).expect("vec encode cannot fail");
        let tmp = self
            .root
            .join("tmp")
            .join(format!(".ac.{}.tmp", Uuid::new_v4().simple()));
        fs::write(&tmp, &buf)?;
        if let Err(e) = fs::rename(&tmp, &path) {
            let _ = fs::remove_file(&tmp);
            return Err(CasError::Io(e));
        }

        self.entries.insert(key, result);
        self.metrics.puts.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }

    pub fn invalidate(&self, key: &ActionCacheKey) {
        self.entries.remove(key);
        let _ = fs::remove_file(self.disk_path(key));
    }

    pub fn clear(&self) {
        self.entries.clear();
        let _ = fs::remove_dir_all(self.root.join("ac"));
        let _ = fs::create_dir_all(self.root.join("ac"));
    }
}
