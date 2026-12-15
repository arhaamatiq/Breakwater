use bw_cas::{BlobKey, CasError, DigestAlgorithm, TieredCas};
use bw_proto::reapi::Directory;
use dashmap::DashMap;
use parking_lot::Mutex;
use std::collections::HashMap;
use std::fs::{self, Permissions};
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Instant;
use thiserror::Error;
use uuid::Uuid;

#[derive(Debug, Error)]
pub enum SandboxError {
    #[error("CAS error: {0}")]
    Cas(#[from] CasError),
    #[error("i/o error: {0}")]
    Io(#[from] std::io::Error),
    #[error("unsafe path in action: {0}")]
    UnsafePath(String),
    #[error("action timed out after {0} ms")]
    Timeout(u64),
    #[error("sandbox execution error: {0}")]
    Exec(String),
}

pub type Result<T> = std::result::Result<T, SandboxError>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StagingMode {
    /// Copy every input blob from CAS into a fresh action directory (baseline).
    Copy,
    /// Hardlink immutable read-only CAS blobs into the action directory.
    Hardlink,
    /// Merkle-aware OverlayFS staging on Linux: caches immutable Directory subtrees
    /// once by digest and mounts read-only lowers with per-action tmpfs upperdirs
    /// inside each action's private mount namespace. Falls back to Hardlink on non-Linux.
    Overlay,
}

impl StagingMode {
    pub fn from_str_name(s: &str) -> Option<Self> {
        match s.to_ascii_lowercase().as_str() {
            "copy" => Some(Self::Copy),
            "hardlink" => Some(Self::Hardlink),
            "overlay" | "overlayfs" => Some(Self::Overlay),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Copy => "copy",
            Self::Hardlink => "hardlink",
            Self::Overlay => "overlay",
        }
    }
}

#[derive(Debug, Default, Clone)]
pub struct StagingStats {
    pub mode: &'static str,
    pub stage_us: u64,
    pub cleanup_us: u64,
    pub tree_cache_hits: u64,
    pub tree_cache_misses: u64,
    pub overlay_mounts: u64,
    pub files_staged_directly: u64,
    pub files_via_overlay: u64,
}

#[derive(Debug, Default)]
pub struct TreeCacheMetrics {
    pub hits: AtomicU64,
    pub misses: AtomicU64,
    pub overlay_mounts: AtomicU64,
    pub files_avoided: AtomicU64,
    pub total_stage_us: AtomicU64,
    pub total_cleanup_us: AtomicU64,
}

/// Persistent read-only materialized directory tree cache keyed by REAPI Directory digest.
/// Uses per-digest mutexes (singleflight) so concurrent workers needing the same
/// immutable tree build it once from read-only CAS hardlinks.
pub struct TreeCache {
    root: PathBuf,
    exec_cas_root: PathBuf,
    locks: DashMap<BlobKey, Arc<Mutex<()>>>,
    entry_counts: DashMap<BlobKey, usize>,
    pub subtree_threshold: usize,
    pub metrics: TreeCacheMetrics,
}

impl TreeCache {
    pub fn open(base_root: &Path, subtree_threshold: usize) -> Result<Arc<Self>> {
        let root = base_root.join("trees");
        let exec_cas_root = base_root.join("cas-exec");
        fs::create_dir_all(&root)?;
        fs::create_dir_all(&exec_cas_root)?;
        Ok(Arc::new(Self {
            root,
            exec_cas_root,
            locks: DashMap::new(),
            entry_counts: DashMap::new(),
            subtree_threshold,
            metrics: TreeCacheMetrics::default(),
        }))
    }

    pub fn tree_dir(&self, key: &BlobKey) -> PathBuf {
        self.root
            .join(key.algo.dir_name())
            .join(&key.hash[..2])
            .join(&key.hash)
    }

    /// Ensure an executable (0555) immutable CAS hardlink target exists so
    /// non-executable CAS files remain 0444 while executable inputs can be
    /// hardlinked cleanly with +x bits preserved.
    pub fn cas_link_source(
        &self,
        cas: &TieredCas,
        key: &BlobKey,
        is_executable: bool,
    ) -> Result<PathBuf> {
        let Some(src) = cas.disk_path(key)? else {
            return Err(SandboxError::Cas(CasError::MissingBlob(key.to_string())));
        };
        if !is_executable {
            return Ok(src);
        }
        let exec_path = self
            .exec_cas_root
            .join(key.algo.dir_name())
            .join(&key.hash[..2])
            .join(&key.hash);
        if exec_path.exists() {
            return Ok(exec_path);
        }
        if let Some(parent) = exec_path.parent() {
            fs::create_dir_all(parent)?;
        }
        let tmp = self
            .exec_cas_root
            .join(format!(".x.{}.{}.tmp", &key.hash[..16], Uuid::new_v4().simple()));
        // Copy bytes into a separate 0555 inode so chmod does not alter the 0444 CAS blob.
        fs::copy(&src, &tmp)?;
        fs::set_permissions(&tmp, Permissions::from_mode(0o555))?;
        if let Err(e) = fs::rename(&tmp, &exec_path) {
            let _ = fs::remove_file(&tmp);
            if !exec_path.exists() {
                return Err(SandboxError::Io(e));
            }
        }
        Ok(exec_path)
    }

    pub fn count_entries(&self, cas: &TieredCas, root: &BlobKey) -> Result<usize> {
        if let Some(n) = self.entry_counts.get(root) {
            return Ok(*n);
        }
        let mut memo = HashMap::new();
        let n = bw_cas::count_tree_entries(cas, root, &mut memo)?;
        for (k, v) in memo {
            self.entry_counts.insert(k, v);
        }
        Ok(n)
    }

    /// Materialize an immutable Directory tree once, returning (tree_path, cache_hit, file_count).
    pub fn ensure_tree(&self, cas: &TieredCas, key: &BlobKey) -> Result<(PathBuf, bool, usize)> {
        let target = self.tree_dir(key);
        let ready_marker = target.with_extension("ready");
        let count = self.count_entries(cas, key)?;
        if ready_marker.exists() && target.is_dir() {
            self.metrics.hits.fetch_add(1, Ordering::Relaxed);
            return Ok((target, true, count));
        }

        let lock = self
            .locks
            .entry(key.clone())
            .or_insert_with(|| Arc::new(Mutex::new(())))
            .clone();
        let _guard = lock.lock();

        if ready_marker.exists() && target.is_dir() {
            self.metrics.hits.fetch_add(1, Ordering::Relaxed);
            return Ok((target, true, count));
        }

        self.metrics.misses.fetch_add(1, Ordering::Relaxed);
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent)?;
        }
        let tmp_dir = target.with_extension(format!("tmp.{}", Uuid::new_v4().simple()));
        fs::create_dir_all(&tmp_dir)?;
        if let Err(e) = self.populate_dir_hardlink(cas, key, &tmp_dir) {
            let _ = remove_tree_writable(&tmp_dir);
            return Err(e);
        }

        if target.exists() {
            let _ = remove_tree_writable(&tmp_dir);
        } else {
            fs::rename(&tmp_dir, &target)?;
        }
        fs::write(&ready_marker, b"1")?;
        Ok((target, false, count))
    }

    fn populate_dir_hardlink(&self, cas: &TieredCas, dir_key: &BlobKey, dst: &Path) -> Result<()> {
        let Some(dir) = cas.get_proto::<Directory>(dir_key)? else {
            return Err(SandboxError::Cas(CasError::MissingBlob(
                dir_key.to_string(),
            )));
        };
        for file in &dir.files {
            validate_rel_component(&file.name)?;
            let Some(d) = &file.digest else { continue };
            let fkey = BlobKey::from_proto(dir_key.algo, d)?;
            let src = self.cas_link_source(cas, &fkey, file.is_executable)?;
            let dest = dst.join(&file.name);
            if fs::hard_link(&src, &dest).is_err() {
                fs::copy(&src, &dest)?;
                fs::set_permissions(
                    &dest,
                    Permissions::from_mode(if file.is_executable { 0o555 } else { 0o444 }),
                )?;
            }
        }
        for sym in &dir.symlinks {
            validate_rel_component(&sym.name)?;
            symlink(&sym.target, dst.join(&sym.name))?;
        }
        for sub in &dir.directories {
            validate_rel_component(&sub.name)?;
            let Some(d) = &sub.digest else { continue };
            let skey = BlobKey::from_proto(dir_key.algo, d)?;
            let sub_dst = dst.join(&sub.name);
            fs::create_dir_all(&sub_dst)?;
            self.populate_dir_hardlink(cas, &skey, &sub_dst)?;
        }
        Ok(())
    }
}

#[derive(Debug, Clone)]
pub struct OverlayMountSpec {
    /// Relative path inside the workspace (empty for full-root overlay).
    pub rel_path: PathBuf,
    pub lowerdir: PathBuf,
    pub upperdir: PathBuf,
    pub workdir: PathBuf,
    pub target: PathBuf,
}

/// Prepared per-action workspace ready for execution, with clean O(1) teardown.
pub struct StagedWorkspace {
    pub scratch_root: PathBuf,
    pub work_root: PathBuf,
    pub overlay_mounts: Vec<OverlayMountSpec>,
    pub stats: StagingStats,
    tree_cache: Arc<TreeCache>,
}

impl StagedWorkspace {
    /// Stage an action's input root according to `mode`, pre-creating output parent directories.
    pub fn stage(
        cas: &TieredCas,
        tree_cache: &Arc<TreeCache>,
        scratch_base: &Path,
        input_root: &BlobKey,
        output_paths: &[String],
        mode: StagingMode,
    ) -> Result<Self> {
        let t0 = Instant::now();
        fs::create_dir_all(scratch_base)?;
        let scratch_root = scratch_base.join(format!("act-{}", Uuid::new_v4().simple()));
        let work_root = scratch_root.join("merged");
        fs::create_dir_all(&work_root)?;

        let effective_mode = if mode == StagingMode::Overlay && !cfg!(target_os = "linux") {
            StagingMode::Hardlink
        } else {
            mode
        };

        let mut stats = StagingStats {
            mode: effective_mode.as_str(),
            ..Default::default()
        };
        let mut overlay_mounts = Vec::new();

        match effective_mode {
            StagingMode::Copy => {
                stage_copy_recursive(cas, input_root, &work_root, &mut stats)?;
                precreate_output_parents(&work_root, output_paths)?;
            }
            StagingMode::Hardlink => {
                stage_hardlink_recursive(cas, tree_cache, input_root, &work_root, &mut stats)?;
                precreate_output_parents(&work_root, output_paths)?;
            }
            StagingMode::Overlay => {
                stage_merkle_overlay(
                    cas,
                    tree_cache,
                    &scratch_root,
                    &work_root,
                    input_root,
                    output_paths,
                    &mut overlay_mounts,
                    &mut stats,
                )?;
            }
        }

        stats.stage_us = t0.elapsed().as_micros() as u64;
        tree_cache
            .metrics
            .total_stage_us
            .fetch_add(stats.stage_us, Ordering::Relaxed);
        tree_cache
            .metrics
            .overlay_mounts
            .fetch_add(stats.overlay_mounts, Ordering::Relaxed);
        tree_cache
            .metrics
            .files_avoided
            .fetch_add(stats.files_via_overlay, Ordering::Relaxed);

        Ok(Self {
            scratch_root,
            work_root,
            overlay_mounts,
            stats,
            tree_cache: Arc::clone(tree_cache),
        })
    }

    /// Resolve a relative output path on the host filesystem AFTER the child
    /// (and its private mount namespace) has exited.
    ///
    /// Because OverlayFS mounts live strictly inside the child's mount namespace,
    /// writes land in host-visible `upperdir`s and unmodified lower files live in `lowerdir`s.
    pub fn resolve_host_output(&self, rel: &str) -> Result<Option<PathBuf>> {
        let rel_path = sanitize_rel_path(rel)?;
        // Check most specific overlay mount first (full-root overlay has empty rel_path).
        let mut best_match: Option<&OverlayMountSpec> = None;
        for m in &self.overlay_mounts {
            if m.rel_path.as_os_str().is_empty() || rel_path.starts_with(&m.rel_path) {
                if best_match
                    .map(|b| m.rel_path.components().count() >= b.rel_path.components().count())
                    .unwrap_or(true)
                {
                    best_match = Some(m);
                }
            }
        }
        if let Some(m) = best_match {
            let tail = if m.rel_path.as_os_str().is_empty() {
                rel_path.as_path()
            } else {
                rel_path.strip_prefix(&m.rel_path).unwrap_or(rel_path.as_path())
            };
            let upper_candidate = m.upperdir.join(tail);
            if fs::symlink_metadata(&upper_candidate).is_ok() {
                return Ok(Some(upper_candidate));
            }
            let lower_candidate = m.lowerdir.join(tail);
            if fs::symlink_metadata(&lower_candidate).is_ok() {
                return Ok(Some(lower_candidate));
            }
            return Ok(None);
        }

        let direct = self.work_root.join(&rel_path);
        if fs::symlink_metadata(&direct).is_ok() {
            return Ok(Some(direct));
        }
        Ok(None)
    }

    pub fn cleanup(mut self) -> u64 {
        let t0 = Instant::now();
        let _ = remove_tree_writable(&self.scratch_root);
        let us = t0.elapsed().as_micros() as u64;
        self.stats.cleanup_us = us;
        self.tree_cache
            .metrics
            .total_cleanup_us
            .fetch_add(us, Ordering::Relaxed);
        us
    }
}

impl Drop for StagedWorkspace {
    fn drop(&mut self) {
        if self.scratch_root.exists() {
            let _ = remove_tree_writable(&self.scratch_root);
        }
    }
}

/// Merkle-aware incremental OverlayFS staging:
/// - If the root directory is already cached in TreeCache (exact hit), mount the
///   whole root in a single O(1) OverlayFS mount.
/// - Otherwise, if any child directory has >= subtree_threshold entries (e.g.
///   `include/`, `sysroot/`, `third_party/`), cache and mount each large subtree
///   as its own O(1) OverlayFS mount and stage only the small delta files directly.
/// - If the whole tree is small (< threshold) and not cached, fall back to
///   lightweight hardlinks to avoid unnecessary mount syscall overhead.
#[allow(clippy::too_many_arguments)]
fn stage_merkle_overlay(
    cas: &TieredCas,
    tree_cache: &Arc<TreeCache>,
    scratch_root: &Path,
    work_root: &Path,
    input_root: &BlobKey,
    output_paths: &[String],
    overlay_mounts: &mut Vec<OverlayMountSpec>,
    stats: &mut StagingStats,
) -> Result<()> {
    let total = tree_cache.count_entries(cas, input_root)?;
    let root_ready = tree_cache.tree_dir(input_root).with_extension("ready").exists();

    if root_ready || (total >= tree_cache.subtree_threshold && !has_large_cached_child(cas, tree_cache, input_root)?) {
        // Full-root OverlayFS mount: single syscall for the entire tree.
        let (lowerdir, hit, count) = tree_cache.ensure_tree(cas, input_root)?;
        if hit {
            stats.tree_cache_hits += 1;
            stats.files_via_overlay += count as u64;
        } else {
            stats.tree_cache_misses += 1;
            stats.files_staged_directly += count as u64;
        }
        let upperdir = scratch_root.join("upper");
        let workdir = scratch_root.join("work");
        fs::create_dir_all(&upperdir)?;
        fs::create_dir_all(&workdir)?;
        precreate_output_parents(&upperdir, output_paths)?;
        overlay_mounts.push(OverlayMountSpec {
            rel_path: PathBuf::new(),
            lowerdir,
            upperdir,
            workdir,
            target: work_root.to_path_buf(),
        });
        stats.overlay_mounts += 1;
        return Ok(());
    }

    // Incremental Merkle walk: mount large immutable subtrees via O(1) OverlayFS,
    // stage small/modified paths directly with hardlinks.
    let mut mount_idx = 0usize;
    stage_incremental_dir(
        cas,
        tree_cache,
        scratch_root,
        work_root,
        Path::new(""),
        input_root,
        &mut mount_idx,
        overlay_mounts,
        stats,
    )?;

    // Pre-create output parent dirs: if inside an overlaid subtree, create in that subtree's upperdir.
    for out in output_paths {
        let rel = sanitize_rel_path(out)?;
        let Some(parent) = rel.parent() else { continue };
        if parent.as_os_str().is_empty() {
            continue;
        }
        let mut handled = false;
        for m in overlay_mounts.iter() {
            if !m.rel_path.as_os_str().is_empty() && parent.starts_with(&m.rel_path) {
                let tail = parent.strip_prefix(&m.rel_path).unwrap_or(Path::new(""));
                fs::create_dir_all(m.upperdir.join(tail))?;
                handled = true;
                break;
            }
        }
        if !handled {
            fs::create_dir_all(work_root.join(parent))?;
        }
    }
    Ok(())
}

fn has_large_cached_child(
    cas: &TieredCas,
    tree_cache: &TreeCache,
    dir_key: &BlobKey,
) -> Result<bool> {
    let Some(dir) = cas.get_proto::<Directory>(dir_key)? else {
        return Ok(false);
    };
    for sub in &dir.directories {
        if let Some(d) = &sub.digest {
            let skey = BlobKey::from_proto(dir_key.algo, d)?;
            let count = tree_cache.count_entries(cas, &skey)?;
            if count >= tree_cache.subtree_threshold {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

#[allow(clippy::too_many_arguments)]
fn stage_incremental_dir(
    cas: &TieredCas,
    tree_cache: &Arc<TreeCache>,
    scratch_root: &Path,
    dst: &Path,
    rel: &Path,
    dir_key: &BlobKey,
    mount_idx: &mut usize,
    overlay_mounts: &mut Vec<OverlayMountSpec>,
    stats: &mut StagingStats,
) -> Result<()> {
    let Some(dir) = cas.get_proto::<Directory>(dir_key)? else {
        return Err(SandboxError::Cas(CasError::MissingBlob(
            dir_key.to_string(),
        )));
    };
    for file in &dir.files {
        validate_rel_component(&file.name)?;
        let Some(d) = &file.digest else { continue };
        let fkey = BlobKey::from_proto(dir_key.algo, d)?;
        let src = tree_cache.cas_link_source(cas, &fkey, file.is_executable)?;
        let dest = dst.join(&file.name);
        if fs::hard_link(&src, &dest).is_err() {
            fs::copy(&src, &dest)?;
            fs::set_permissions(
                &dest,
                Permissions::from_mode(if file.is_executable { 0o555 } else { 0o444 }),
            )?;
        }
        stats.files_staged_directly += 1;
    }
    for sym in &dir.symlinks {
        validate_rel_component(&sym.name)?;
        symlink(&sym.target, dst.join(&sym.name))?;
        stats.files_staged_directly += 1;
    }
    for sub in &dir.directories {
        validate_rel_component(&sub.name)?;
        let Some(d) = &sub.digest else { continue };
        let skey = BlobKey::from_proto(dir_key.algo, d)?;
        let sub_dst = dst.join(&sub.name);
        let sub_rel = rel.join(&sub.name);
        fs::create_dir_all(&sub_dst)?;
        let count = tree_cache.count_entries(cas, &skey)?;
        if count >= tree_cache.subtree_threshold {
            let (lowerdir, hit, cnt) = tree_cache.ensure_tree(cas, &skey)?;
            if hit {
                stats.tree_cache_hits += 1;
                stats.files_via_overlay += cnt as u64;
            } else {
                stats.tree_cache_misses += 1;
                stats.files_staged_directly += cnt as u64;
            }
            let idx = *mount_idx;
            *mount_idx += 1;
            let upperdir = scratch_root.join(format!("sub_{idx}_upper"));
            let workdir = scratch_root.join(format!("sub_{idx}_work"));
            fs::create_dir_all(&upperdir)?;
            fs::create_dir_all(&workdir)?;
            overlay_mounts.push(OverlayMountSpec {
                rel_path: sub_rel,
                lowerdir,
                upperdir,
                workdir,
                target: sub_dst,
            });
            stats.overlay_mounts += 1;
        } else {
            stage_incremental_dir(
                cas,
                tree_cache,
                scratch_root,
                &sub_dst,
                &sub_rel,
                &skey,
                mount_idx,
                overlay_mounts,
                stats,
            )?;
        }
    }
    Ok(())
}

fn stage_copy_recursive(
    cas: &TieredCas,
    dir_key: &BlobKey,
    dst: &Path,
    stats: &mut StagingStats,
) -> Result<()> {
    let Some(dir) = cas.get_proto::<Directory>(dir_key)? else {
        return Err(SandboxError::Cas(CasError::MissingBlob(
            dir_key.to_string(),
        )));
    };
    for file in &dir.files {
        validate_rel_component(&file.name)?;
        let Some(d) = &file.digest else { continue };
        let fkey = BlobKey::from_proto(dir_key.algo, d)?;
        let Some(bytes) = cas.get(&fkey)? else {
            return Err(SandboxError::Cas(CasError::MissingBlob(fkey.to_string())));
        };
        let dest = dst.join(&file.name);
        fs::write(&dest, &bytes)?;
        fs::set_permissions(
            &dest,
            Permissions::from_mode(if file.is_executable { 0o755 } else { 0o644 }),
        )?;
        stats.files_staged_directly += 1;
    }
    for sym in &dir.symlinks {
        validate_rel_component(&sym.name)?;
        symlink(&sym.target, dst.join(&sym.name))?;
        stats.files_staged_directly += 1;
    }
    for sub in &dir.directories {
        validate_rel_component(&sub.name)?;
        let Some(d) = &sub.digest else { continue };
        let skey = BlobKey::from_proto(dir_key.algo, d)?;
        let sub_dst = dst.join(&sub.name);
        fs::create_dir_all(&sub_dst)?;
        stage_copy_recursive(cas, &skey, &sub_dst, stats)?;
    }
    Ok(())
}

fn stage_hardlink_recursive(
    cas: &TieredCas,
    tree_cache: &TreeCache,
    dir_key: &BlobKey,
    dst: &Path,
    stats: &mut StagingStats,
) -> Result<()> {
    let Some(dir) = cas.get_proto::<Directory>(dir_key)? else {
        return Err(SandboxError::Cas(CasError::MissingBlob(
            dir_key.to_string(),
        )));
    };
    for file in &dir.files {
        validate_rel_component(&file.name)?;
        let Some(d) = &file.digest else { continue };
        let fkey = BlobKey::from_proto(dir_key.algo, d)?;
        let src = tree_cache.cas_link_source(cas, &fkey, file.is_executable)?;
        let dest = dst.join(&file.name);
        if fs::hard_link(&src, &dest).is_err() {
            fs::copy(&src, &dest)?;
            fs::set_permissions(
                &dest,
                Permissions::from_mode(if file.is_executable { 0o555 } else { 0o444 }),
            )?;
        }
        stats.files_staged_directly += 1;
    }
    for sym in &dir.symlinks {
        validate_rel_component(&sym.name)?;
        symlink(&sym.target, dst.join(&sym.name))?;
        stats.files_staged_directly += 1;
    }
    for sub in &dir.directories {
        validate_rel_component(&sub.name)?;
        let Some(d) = &sub.digest else { continue };
        let skey = BlobKey::from_proto(dir_key.algo, d)?;
        let sub_dst = dst.join(&sub.name);
        fs::create_dir_all(&sub_dst)?;
        stage_hardlink_recursive(cas, tree_cache, &skey, &sub_dst, stats)?;
    }
    Ok(())
}

pub fn precreate_output_parents(root: &Path, output_paths: &[String]) -> Result<()> {
    for p in output_paths {
        let rel = sanitize_rel_path(p)?;
        if let Some(parent) = rel.parent() {
            if !parent.as_os_str().is_empty() {
                fs::create_dir_all(root.join(parent))?;
            }
        }
    }
    Ok(())
}

pub fn validate_rel_component(name: &str) -> Result<()> {
    if name.is_empty() || name == "." || name == ".." || name.contains('/') || name.contains('\0') {
        return Err(SandboxError::UnsafePath(name.to_string()));
    }
    Ok(())
}

pub fn sanitize_rel_path(p: &str) -> Result<PathBuf> {
    let trimmed = p.trim_start_matches('/');
    let mut out = PathBuf::new();
    for comp in Path::new(trimmed).components() {
        match comp {
            Component::Normal(c) => out.push(c),
            Component::CurDir => {}
            _ => return Err(SandboxError::UnsafePath(p.to_string())),
        }
    }
    Ok(out)
}

pub fn remove_tree_writable(path: &Path) -> std::io::Result<()> {
    if !path.exists() && fs::symlink_metadata(path).is_err() {
        return Ok(());
    }
    if fs::remove_dir_all(path).is_ok() {
        return Ok(());
    }
    make_writable_recursive(path);
    fs::remove_dir_all(path)
}

fn make_writable_recursive(path: &Path) {
    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_dir() {
            let _ = fs::set_permissions(path, Permissions::from_mode(0o755));
            if let Ok(entries) = fs::read_dir(path) {
                for entry in entries.flatten() {
                    make_writable_recursive(&entry.path());
                }
            }
        }
    }
}

/// Build an empty Directory blob in CAS (convenience helper for tests and empty-input actions).
pub fn empty_dir_digest(cas: &TieredCas, algo: DigestAlgorithm) -> Result<BlobKey> {
    Ok(cas.put_proto(algo, &Directory::default())?)
}
