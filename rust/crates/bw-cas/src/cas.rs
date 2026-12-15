use crate::digest::{BlobKey, CasError, DigestAlgorithm, Result};
use bytes::Bytes;
use dashmap::DashMap;
use prost::Message;
use std::fs::{self, File, Permissions};
use std::io::Write;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use uuid::Uuid;

#[derive(Debug, Clone)]
pub struct CasConfig {
    pub root: PathBuf,
    pub max_ram_bytes: usize,
    pub max_ram_blob_bytes: usize,
    pub max_disk_bytes: u64,
    pub fsync: bool,
    pub verify_reads: bool,
}

impl Default for CasConfig {
    fn default() -> Self {
        Self {
            root: std::env::temp_dir().join("breakwater-cas"),
            max_ram_bytes: 512 * 1024 * 1024,
            max_ram_blob_bytes: 8 * 1024 * 1024,
            max_disk_bytes: 4 * 1024 * 1024 * 1024,
            fsync: false,
            verify_reads: false,
        }
    }
}

#[derive(Debug, Default)]
pub struct CasMetrics {
    pub ram_hits: AtomicU64,
    pub disk_hits: AtomicU64,
    pub misses: AtomicU64,
    pub puts: AtomicU64,
    pub dedup_puts: AtomicU64,
    pub ram_evictions: AtomicU64,
    pub disk_evictions: AtomicU64,
    pub pin_protected_skips: AtomicU64,
    pub ram_bytes: AtomicUsize,
    pub disk_bytes: AtomicU64,
}

struct RamEntry {
    data: Bytes,
    last_access: AtomicU64,
}

struct DiskEntry {
    size: u64,
    last_access: AtomicU64,
}

/// PinGuard holds a reference count preventing CAS eviction of a blob while in use.
pub struct PinGuard {
    cas: Arc<TieredCas>,
    keys: Vec<BlobKey>,
}

impl Drop for PinGuard {
    fn drop(&mut self) {
        for key in &self.keys {
            self.cas.unpin_key(key);
        }
    }
}

/// Dual-tier (RAM + immutable read-only disk) Content-Addressable Storage
/// supporting SHA-256 and BLAKE3 with pin-protected eviction.
pub struct TieredCas {
    cfg: CasConfig,
    ram: DashMap<BlobKey, RamEntry>,
    disk: DashMap<BlobKey, DiskEntry>,
    pins: DashMap<BlobKey, AtomicUsize>,
    clock: AtomicU64,
    pub metrics: CasMetrics,
}

impl TieredCas {
    pub fn open(cfg: CasConfig) -> Result<Arc<Self>> {
        fs::create_dir_all(cfg.root.join("cas").join("sha256"))?;
        fs::create_dir_all(cfg.root.join("cas").join("blake3"))?;
        fs::create_dir_all(cfg.root.join("tmp"))?;

        let cas = Arc::new(Self {
            cfg,
            ram: DashMap::new(),
            disk: DashMap::new(),
            pins: DashMap::new(),
            clock: AtomicU64::new(1),
            metrics: CasMetrics::default(),
        });
        cas.scan_disk_index()?;
        // Pre-populate empty blobs for both hash functions (Buck2 frequently references empty files/dirs).
        let _ = cas.put(DigestAlgorithm::Sha256, Bytes::new())?;
        let _ = cas.put(DigestAlgorithm::Blake3, Bytes::new())?;
        Ok(cas)
    }

    pub fn root(&self) -> &Path {
        &self.cfg.root
    }

    fn tick(&self) -> u64 {
        self.clock.fetch_add(1, Ordering::Relaxed)
    }

    fn scan_disk_index(&self) -> Result<()> {
        for algo in [DigestAlgorithm::Sha256, DigestAlgorithm::Blake3] {
            let base = self.cfg.root.join("cas").join(algo.dir_name());
            if !base.exists() {
                continue;
            }
            for prefix_entry in fs::read_dir(&base)? {
                let prefix_entry = prefix_entry?;
                if !prefix_entry.file_type()?.is_dir() {
                    continue;
                }
                for blob_entry in fs::read_dir(prefix_entry.path())? {
                    let blob_entry = blob_entry?;
                    if !blob_entry.file_type()?.is_file() {
                        continue;
                    }
                    let name = blob_entry.file_name();
                    let Some(hash) = name.to_str() else { continue };
                    let meta = blob_entry.metadata()?;
                    let size = meta.len();
                    if let Ok(key) = BlobKey::new(algo, hash.to_string(), size as i64) {
                        self.disk.insert(
                            key,
                            DiskEntry {
                                size,
                                last_access: AtomicU64::new(self.tick()),
                            },
                        );
                        self.metrics.disk_bytes.fetch_add(size, Ordering::Relaxed);
                    }
                }
            }
        }
        Ok(())
    }

    pub fn blob_path_for(&self, key: &BlobKey) -> PathBuf {
        self.cfg
            .root
            .join("cas")
            .join(key.algo.dir_name())
            .join(&key.hash[..2])
            .join(&key.hash)
    }

    pub fn contains(&self, key: &BlobKey) -> bool {
        if let Some(entry) = self.ram.get(key) {
            entry.last_access.store(self.tick(), Ordering::Relaxed);
            return true;
        }
        if let Some(entry) = self.disk.get(key) {
            entry.last_access.store(self.tick(), Ordering::Relaxed);
            return true;
        }
        // Fallback stat in case another process populated the same disk root.
        let path = self.blob_path_for(key);
        if let Ok(meta) = fs::metadata(&path) {
            if meta.len() as i64 == key.size {
                self.disk.insert(
                    key.clone(),
                    DiskEntry {
                        size: meta.len(),
                        last_access: AtomicU64::new(self.tick()),
                    },
                );
                self.metrics
                    .disk_bytes
                    .fetch_add(meta.len(), Ordering::Relaxed);
                return true;
            }
        }
        false
    }

    pub fn find_missing(&self, keys: &[BlobKey]) -> Vec<BlobKey> {
        keys.iter()
            .filter(|k| !self.contains(k))
            .cloned()
            .collect()
    }

    pub fn put(&self, algo: DigestAlgorithm, data: Bytes) -> Result<BlobKey> {
        let key = BlobKey::from_bytes(algo, &data);
        self.store_verified(key.clone(), data)?;
        Ok(key)
    }

    pub fn put_verified(&self, key: &BlobKey, data: Bytes) -> Result<()> {
        key.verify(&data)?;
        self.store_verified(key.clone(), data)
    }

    fn store_verified(&self, key: BlobKey, data: Bytes) -> Result<()> {
        if self.contains(&key) {
            self.metrics.dedup_puts.fetch_add(1, Ordering::Relaxed);
            return Ok(());
        }

        // Write immutable 0444 file on disk via atomic rename so hardlinks can never
        // mutate shared CAS state.
        let path = self.blob_path_for(&key);
        if !path.exists() {
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent)?;
            }
            let tmp = self
                .cfg
                .root
                .join("tmp")
                .join(format!(".{}.{}.tmp", &key.hash[..16], Uuid::new_v4().simple()));
            {
                let mut f = File::create(&tmp)?;
                f.write_all(&data)?;
                if self.cfg.fsync {
                    f.sync_all()?;
                }
            }
            // Read-only blob protects shared CAS against accidental write through hardlinks.
            fs::set_permissions(&tmp, Permissions::from_mode(0o444))?;
            if let Err(e) = fs::rename(&tmp, &path) {
                let _ = fs::remove_file(&tmp);
                if !path.exists() {
                    return Err(CasError::Io(e));
                }
            }
        }

        let size = data.len() as u64;
        if self
            .disk
            .insert(
                key.clone(),
                DiskEntry {
                    size,
                    last_access: AtomicU64::new(self.tick()),
                },
            )
            .is_none()
        {
            self.metrics.disk_bytes.fetch_add(size, Ordering::Relaxed);
        }

        self.insert_ram(key, data);
        self.metrics.puts.fetch_add(1, Ordering::Relaxed);

        if self.metrics.disk_bytes.load(Ordering::Relaxed) > self.cfg.max_disk_bytes {
            let _ = self.evict_disk_to_budget();
        }
        Ok(())
    }

    fn insert_ram(&self, key: BlobKey, data: Bytes) {
        let len = data.len();
        if len > self.cfg.max_ram_blob_bytes || len > self.cfg.max_ram_bytes {
            return;
        }
        if self.ram.contains_key(&key) {
            return;
        }
        self.ram.insert(
            key,
            RamEntry {
                data,
                last_access: AtomicU64::new(self.tick()),
            },
        );
        let cur = self.metrics.ram_bytes.fetch_add(len, Ordering::Relaxed) + len;
        if cur > self.cfg.max_ram_bytes {
            self.evict_ram_to_budget();
        }
    }

    pub fn get(&self, key: &BlobKey) -> Result<Option<Bytes>> {
        if let Some(entry) = self.ram.get(key) {
            entry.last_access.store(self.tick(), Ordering::Relaxed);
            self.metrics.ram_hits.fetch_add(1, Ordering::Relaxed);
            return Ok(Some(entry.data.clone()));
        }

        let path = self.blob_path_for(key);
        let raw = match fs::read(&path) {
            Ok(b) => b,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                self.disk.remove(key);
                self.metrics.misses.fetch_add(1, Ordering::Relaxed);
                return Ok(None);
            }
            Err(e) => return Err(CasError::Io(e)),
        };

        if self.cfg.verify_reads {
            key.verify(&raw)?;
        }
        let bytes = Bytes::from(raw);
        if let Some(d) = self.disk.get(key) {
            d.last_access.store(self.tick(), Ordering::Relaxed);
        }
        self.metrics.disk_hits.fetch_add(1, Ordering::Relaxed);
        self.insert_ram(key.clone(), bytes.clone());
        Ok(Some(bytes))
    }

    /// Return on-disk path of an existing immutable 0444 blob (for zero-copy hardlinking).
    pub fn disk_path(&self, key: &BlobKey) -> Result<Option<PathBuf>> {
        let path = self.blob_path_for(key);
        if path.exists() {
            if let Some(d) = self.disk.get(key) {
                d.last_access.store(self.tick(), Ordering::Relaxed);
            }
            return Ok(Some(path));
        }
        if let Some(entry) = self.ram.get(key) {
            let data = entry.data.clone();
            drop(entry);
            self.store_verified(key.clone(), data)?;
            return Ok(Some(path));
        }
        Ok(None)
    }

    pub fn get_proto<M: Message + Default>(&self, key: &BlobKey) -> Result<Option<M>> {
        let Some(bytes) = self.get(key)? else {
            return Ok(None);
        };
        Ok(Some(M::decode(bytes)?))
    }

    pub fn put_proto<M: Message>(&self, algo: DigestAlgorithm, msg: &M) -> Result<BlobKey> {
        let mut buf = Vec::with_capacity(msg.encoded_len());
        msg.encode(&mut buf).expect("vec encode cannot fail");
        self.put(algo, Bytes::from(buf))
    }

    pub fn pin(self: &Arc<Self>, key: BlobKey) -> PinGuard {
        self.pin_many(vec![key])
    }

    pub fn pin_many(self: &Arc<Self>, keys: Vec<BlobKey>) -> PinGuard {
        for key in &keys {
            self.pins
                .entry(key.clone())
                .and_modify(|c| {
                    c.fetch_add(1, Ordering::Relaxed);
                })
                .or_insert_with(|| AtomicUsize::new(1));
        }
        PinGuard {
            cas: Arc::clone(self),
            keys,
        }
    }

    fn unpin_key(&self, key: &BlobKey) {
        let remove = if let Some(entry) = self.pins.get(key) {
            entry.fetch_sub(1, Ordering::Relaxed) <= 1
        } else {
            false
        };
        if remove {
            self.pins.remove_if(key, |_, v| v.load(Ordering::Relaxed) == 0);
        }
    }

    pub fn is_pinned(&self, key: &BlobKey) -> bool {
        self.pins
            .get(key)
            .map(|c| c.load(Ordering::Relaxed) > 0)
            .unwrap_or(false)
    }

    fn evict_ram_to_budget(&self) {
        let target = (self.cfg.max_ram_bytes * 8) / 10;
        let mut candidates: Vec<(u64, BlobKey)> = self
            .ram
            .iter()
            .map(|e| (e.last_access.load(Ordering::Relaxed), e.key().clone()))
            .collect();
        candidates.sort_unstable_by_key(|(ts, _)| *ts);

        for (_, key) in candidates {
            if self.metrics.ram_bytes.load(Ordering::Relaxed) <= target {
                break;
            }
            if let Some((_, entry)) = self.ram.remove(&key) {
                self.metrics
                    .ram_bytes
                    .fetch_sub(entry.data.len(), Ordering::Relaxed);
                self.metrics.ram_evictions.fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    /// Evict oldest unpinned blobs from disk until within budget. Never deletes pinned blobs.
    pub fn evict_disk_to_budget(&self) -> usize {
        let target = (self.cfg.max_disk_bytes * 8) / 10;
        self.evict_disk_until(target)
    }

    pub fn evict_disk_until(&self, target_bytes: u64) -> usize {
        let mut candidates: Vec<(u64, BlobKey, u64)> = self
            .disk
            .iter()
            .map(|e| (e.last_access.load(Ordering::Relaxed), e.key().clone(), e.size))
            .collect();
        candidates.sort_unstable_by_key(|(ts, _, _)| *ts);

        let mut evicted = 0;
        for (_, key, size) in candidates {
            if self.metrics.disk_bytes.load(Ordering::Relaxed) <= target_bytes {
                break;
            }
            if key.size == 0 || self.is_pinned(&key) {
                self.metrics
                    .pin_protected_skips
                    .fetch_add(1, Ordering::Relaxed);
                continue;
            }
            if self.disk.remove(&key).is_some() {
                if let Some((_, ram_entry)) = self.ram.remove(&key) {
                    self.metrics
                        .ram_bytes
                        .fetch_sub(ram_entry.data.len(), Ordering::Relaxed);
                }
                let path = self.blob_path_for(&key);
                let _ = fs::set_permissions(&path, Permissions::from_mode(0o644));
                let _ = fs::remove_file(&path);
                self.metrics.disk_bytes.fetch_sub(size, Ordering::Relaxed);
                self.metrics.disk_evictions.fetch_add(1, Ordering::Relaxed);
                evicted += 1;
            }
        }
        evicted
    }

    /// Force-delete a blob from both tiers (used in fault/corruption tests to verify AC repair).
    pub fn delete_for_test(&self, key: &BlobKey) {
        if let Some((_, ram_entry)) = self.ram.remove(key) {
            self.metrics
                .ram_bytes
                .fetch_sub(ram_entry.data.len(), Ordering::Relaxed);
        }
        if let Some((_, d)) = self.disk.remove(key) {
            self.metrics.disk_bytes.fetch_sub(d.size, Ordering::Relaxed);
        }
        let path = self.blob_path_for(key);
        let _ = fs::set_permissions(&path, Permissions::from_mode(0o644));
        let _ = fs::remove_file(&path);
    }
}
