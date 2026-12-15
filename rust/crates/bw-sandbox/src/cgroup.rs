use std::fs;
use std::path::PathBuf;
#[cfg(target_os = "linux")]
use uuid::Uuid;

#[derive(Debug, Default, Clone)]
pub struct CgroupStats {
    pub memory_peak_bytes: Option<u64>,
    pub cpu_usage_usec: Option<u64>,
    pub enforced: bool,
}

/// Optional Linux cgroups v2 per-action resource controller.
/// Gracefully degrades to a no-op when cgroup2 is not mounted writable or on non-Linux.
pub struct ActionCgroup {
    path: Option<PathBuf>,
}

impl ActionCgroup {
    pub fn create(
        base: Option<&std::path::Path>,
        mem_limit_bytes: Option<u64>,
        max_pids: Option<u32>,
    ) -> Self {
        #[cfg(target_os = "linux")]
        {
            let root = base
                .map(|p| p.to_path_buf())
                .unwrap_or_else(|| PathBuf::from("/sys/fs/cgroup/breakwater"));
            if fs::create_dir_all(&root).is_ok() {
                let leaf = root.join(format!("act-{}", Uuid::new_v4().simple()));
                if fs::create_dir(&leaf).is_ok() {
                    if let Some(mem) = mem_limit_bytes {
                        let _ = fs::write(leaf.join("memory.max"), mem.to_string());
                    }
                    if let Some(pids) = max_pids {
                        let _ = fs::write(leaf.join("pids.max"), pids.to_string());
                    }
                    return Self { path: Some(leaf) };
                }
            }
        }
        let _ = (base, mem_limit_bytes, max_pids);
        Self { path: None }
    }

    pub fn attach_pid(&self, pid: u32) {
        if let Some(ref p) = self.path {
            let _ = fs::write(p.join("cgroup.procs"), pid.to_string());
        }
    }

    pub fn read_stats(&self) -> CgroupStats {
        let Some(ref p) = self.path else {
            return CgroupStats::default();
        };
        let memory_peak_bytes = fs::read_to_string(p.join("memory.peak"))
            .ok()
            .and_then(|s| s.trim().parse::<u64>().ok());
        let cpu_usage_usec = fs::read_to_string(p.join("cpu.stat"))
            .ok()
            .and_then(|s| {
                s.lines().find_map(|l| {
                    l.strip_prefix("usage_usec ")
                        .and_then(|v| v.trim().parse::<u64>().ok())
                })
            });
        CgroupStats {
            memory_peak_bytes,
            cpu_usage_usec,
            enforced: true,
        }
    }
}

impl Drop for ActionCgroup {
    fn drop(&mut self) {
        if let Some(ref p) = self.path {
            let _ = fs::remove_dir(p);
        }
    }
}
