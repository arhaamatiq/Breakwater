use crate::cas::TieredCas;
use crate::digest::{BlobKey, CasError, DigestAlgorithm, Result};
use bw_proto::reapi::{Directory, DirectoryNode, FileNode, SymlinkNode, Tree};
use bytes::Bytes;
use std::collections::{HashMap, HashSet, VecDeque};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;

const MAX_TREE_DEPTH: usize = 128;

/// BFS traversal of a REAPI Directory tree stored in CAS (used by GetTree RPC).
pub fn collect_tree(cas: &TieredCas, root: &BlobKey) -> Result<Vec<Directory>> {
    let mut visited = HashSet::new();
    let mut queue = VecDeque::new();
    let mut dirs = Vec::new();
    queue.push_back((root.clone(), 0usize));

    while let Some((key, depth)) = queue.pop_front() {
        if depth > MAX_TREE_DEPTH {
            return Err(CasError::InvalidDigest("directory tree exceeds max depth".into()));
        }
        if !visited.insert(key.clone()) {
            continue;
        }
        let Some(dir) = cas.get_proto::<Directory>(&key)? else {
            return Err(CasError::MissingBlob(key.to_string()));
        };
        for child in &dir.directories {
            if let Some(d) = &child.digest {
                let child_key = BlobKey::from_proto(key.algo, d)?;
                queue.push_back((child_key, depth + 1));
            }
        }
        dirs.push(dir);
    }
    Ok(dirs)
}

/// Count total files + symlinks in a Directory tree (memoized per walk).
pub fn count_tree_entries(
    cas: &TieredCas,
    root: &BlobKey,
    memo: &mut HashMap<BlobKey, usize>,
) -> Result<usize> {
    if let Some(&n) = memo.get(root) {
        return Ok(n);
    }
    let Some(dir) = cas.get_proto::<Directory>(root)? else {
        return Err(CasError::MissingBlob(root.to_string()));
    };
    let mut total = dir.files.len() + dir.symlinks.len();
    for child in &dir.directories {
        if let Some(d) = &child.digest {
            let ck = BlobKey::from_proto(root.algo, d)?;
            total += count_tree_entries(cas, &ck, memo)?;
        }
    }
    memo.insert(root.clone(), total);
    Ok(total)
}

/// Ingest a filesystem directory into CAS as deterministic REAPI Directory
/// messages + a Tree proto (for ActionResult.output_directories).
pub fn ingest_directory(
    cas: &TieredCas,
    algo: DigestAlgorithm,
    dir_path: &Path,
) -> Result<(BlobKey, BlobKey, Tree)> {
    let mut children = Vec::new();
    let mut seen_child_digests = HashSet::new();
    let (root_dir, root_digest) =
        ingest_dir_recursive(cas, algo, dir_path, 0, &mut children, &mut seen_child_digests)?;
    let tree = Tree {
        root: Some(root_dir),
        children,
    };
    let tree_digest = cas.put_proto(algo, &tree)?;
    Ok((tree_digest, root_digest, tree))
}

fn ingest_dir_recursive(
    cas: &TieredCas,
    algo: DigestAlgorithm,
    path: &Path,
    depth: usize,
    children: &mut Vec<Directory>,
    seen: &mut HashSet<BlobKey>,
) -> Result<(Directory, BlobKey)> {
    if depth > MAX_TREE_DEPTH {
        return Err(CasError::InvalidDigest("output directory exceeds max depth".into()));
    }
    let mut files = Vec::new();
    let mut directories = Vec::new();
    let mut symlinks = Vec::new();

    let mut entries: Vec<_> = fs::read_dir(path)?.collect::<std::io::Result<Vec<_>>>()?;
    entries.sort_by_key(|e| e.file_name());

    for entry in entries {
        let name = entry.file_name().to_string_lossy().into_owned();
        let meta = fs::symlink_metadata(entry.path())?;
        let ft = meta.file_type();
        if ft.is_symlink() {
            let target = fs::read_link(entry.path())?
                .to_string_lossy()
                .into_owned();
            symlinks.push(SymlinkNode {
                name,
                target,
                node_properties: None,
            });
        } else if ft.is_dir() {
            let (child_dir, child_key) =
                ingest_dir_recursive(cas, algo, &entry.path(), depth + 1, children, seen)?;
            if seen.insert(child_key.clone()) {
                children.push(child_dir);
            }
            directories.push(DirectoryNode {
                name,
                digest: Some(child_key.to_proto()),
            });
        } else if ft.is_file() {
            let raw = fs::read(entry.path())?;
            let blob_key = cas.put(algo, Bytes::from(raw))?;
            let is_executable = (meta.permissions().mode() & 0o111) != 0;
            files.push(FileNode {
                name,
                digest: Some(blob_key.to_proto()),
                is_executable,
                node_properties: None,
            });
        }
    }

    let dir = Directory {
        files,
        directories,
        symlinks,
        node_properties: None,
    };
    let digest = cas.put_proto(algo, &dir)?;
    Ok((dir, digest))
}
