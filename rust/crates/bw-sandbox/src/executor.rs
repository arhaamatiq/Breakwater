use crate::cgroup::{ActionCgroup, CgroupStats};
use crate::staging::{
    sanitize_rel_path, Result, SandboxError, StagedWorkspace, StagingMode, StagingStats, TreeCache,
};
use bw_cas::{ingest_directory, BlobKey, DigestAlgorithm, TieredCas};
use bw_proto::reapi::{
    Action, ActionResult, Command as ReCommand, ExecutedActionMetadata, OutputDirectory,
    OutputFile, OutputSymlink,
};
use bytes::Bytes;
use prost_types::Timestamp;
use std::collections::BTreeSet;
#[cfg(target_os = "linux")]
use std::ffi::CString;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::process::Command;

#[derive(Debug, Clone)]
pub struct SandboxConfig {
    pub staging_mode: StagingMode,
    pub scratch_dir: PathBuf,
    pub isolate_namespaces: bool,
    pub isolate_network_default: bool,
    pub default_timeout: Duration,
    pub default_mem_limit_bytes: Option<u64>,
    pub default_max_pids: Option<u32>,
    pub inline_limit_bytes: usize,
    pub cgroup_root: Option<PathBuf>,
    pub worker_name: String,
}

impl Default for SandboxConfig {
    fn default() -> Self {
        Self {
            staging_mode: if cfg!(target_os = "linux") {
                StagingMode::Overlay
            } else {
                StagingMode::Hardlink
            },
            scratch_dir: default_scratch_dir(),
            isolate_namespaces: cfg!(target_os = "linux"),
            isolate_network_default: cfg!(target_os = "linux"),
            default_timeout: Duration::from_secs(60),
            default_mem_limit_bytes: None,
            default_max_pids: Some(256),
            inline_limit_bytes: 64 * 1024,
            cgroup_root: None,
            worker_name: "breakwater-rust-worker".into(),
        }
    }
}

fn default_scratch_dir() -> PathBuf {
    #[cfg(target_os = "linux")]
    {
        // Prefer tmpfs on /dev/shm when available so OverlayFS upperdirs work
        // even inside Docker containers whose rootfs is itself overlayfs.
        let shm = Path::new("/dev/shm");
        if shm.is_dir() {
            return shm.join("breakwater-scratch");
        }
    }
    std::env::temp_dir().join("breakwater-scratch")
}

#[derive(Debug, Clone)]
pub struct ExecutionOutcome {
    pub action_result: ActionResult,
    pub staging_stats: StagingStats,
    pub cgroup_stats: CgroupStats,
    pub exec_us: u64,
    pub upload_us: u64,
    pub namespaces_isolated: bool,
}

/// Pre-allocated async-signal-safe setup payload executed in child `pre_exec` after `fork`.
#[cfg(target_os = "linux")]
struct LinuxPreExecPlan {
    isolate_namespaces: bool,
    isolate_network: bool,
    shared_netns_fd: libc::c_int,
    mount_work: bool,
    overlays: Vec<(CString, CString)>, // (target, options)
    work_root_c: CString,
    chdir_c: CString,
    uid_map: [u8; 64],
    uid_map_len: usize,
    gid_map: [u8; 64],
    gid_map_len: usize,
    cpu_limit_secs: Option<u64>,
    mem_limit_bytes: Option<u64>,
}

/// Probe whether Linux mount/user namespaces are usable in this process.
/// Returns false on non-Linux hosts or unprivileged Linux hosts where AppArmor
/// or kernel policy restricts `unshare(CLONE_NEWUSER | CLONE_NEWNS)`.
pub fn linux_namespaces_supported() -> bool {
    #[cfg(not(target_os = "linux"))]
    {
        false
    }
    #[cfg(target_os = "linux")]
    {
        use std::sync::OnceLock;
        static SUPPORTED: OnceLock<bool> = OnceLock::new();
        *SUPPORTED.get_or_init(|| {
            let (tx, rx) = std::sync::mpsc::channel();
            let _ = std::thread::Builder::new()
                .name("bw-ns-probe".into())
                .spawn(move || {
                    let ok = unsafe {
                        libc::unshare(libc::CLONE_NEWNS) == 0
                            || libc::unshare(libc::CLONE_NEWUSER | libc::CLONE_NEWNS) == 0
                    };
                    let _ = tx.send(ok);
                });
            rx.recv().unwrap_or(false)
        })
    }
}

/// Lazily allocate ONE isolated empty network namespace (loopback DOWN, zero
/// routes/interfaces) for the worker process and pin it via an O_CLOEXEC fd.
/// Joining via `setns(fd, CLONE_NEWNET)` in each child avoids per-action
/// `struct net` allocation and Linux `cleanup_net()` `net_mutex`/`synchronize_rcu()`
/// serialization under concurrent short-lived actions.
#[cfg(target_os = "linux")]
fn shared_empty_netns_fd() -> libc::c_int {
    use std::sync::OnceLock;
    static NETNS_FD: OnceLock<libc::c_int> = OnceLock::new();
    *NETNS_FD.get_or_init(|| {
        let (tx, rx) = std::sync::mpsc::channel();
        let _ = std::thread::Builder::new()
            .name("bw-netns-init".into())
            .spawn(move || {
                let fd = unsafe {
                    if libc::unshare(libc::CLONE_NEWNET) == 0 {
                        let path = b"/proc/thread-self/ns/net\0".as_ptr() as *const libc::c_char;
                        libc::open(path, libc::O_RDONLY | libc::O_CLOEXEC)
                    } else {
                        -1
                    }
                };
                let _ = tx.send(fd);
            });
        rx.recv().unwrap_or(-1)
    })
}

#[cfg(target_os = "linux")]
fn build_linux_plan(
    ws: &StagedWorkspace,
    rel_workdir: &Path,
    isolate_namespaces: bool,
    isolate_network: bool,
    mount_work: bool,
    cpu_limit_secs: Option<u64>,
    mem_limit_bytes: Option<u64>,
) -> Result<LinuxPreExecPlan> {
    let mut overlays = Vec::with_capacity(ws.overlay_mounts.len());
    for m in &ws.overlay_mounts {
        let opts = format!(
            "lowerdir={},upperdir={},workdir={}",
            m.lowerdir.display(),
            m.upperdir.display(),
            m.workdir.display()
        );
        overlays.push((
            path_to_cstring(&m.target)?,
            CString::new(opts).map_err(|e| SandboxError::Exec(e.to_string()))?,
        ));
    }

    let chdir_path = if mount_work {
        if rel_workdir.as_os_str().is_empty() {
            PathBuf::from("/work")
        } else {
            Path::new("/work").join(rel_workdir)
        }
    } else if rel_workdir.as_os_str().is_empty() {
        ws.work_root.clone()
    } else {
        ws.work_root.join(rel_workdir)
    };

    let uid = unsafe { libc::geteuid() };
    let gid = unsafe { libc::getegid() };
    let uid_str = format!("0 {uid} 1\n");
    let gid_str = format!("0 {gid} 1\n");
    let mut uid_map = [0u8; 64];
    let mut gid_map = [0u8; 64];
    uid_map[..uid_str.len()].copy_from_slice(uid_str.as_bytes());
    gid_map[..gid_str.len()].copy_from_slice(gid_str.as_bytes());

    let shared_netns_fd = if isolate_namespaces && isolate_network {
        shared_empty_netns_fd()
    } else {
        -1
    };

    Ok(LinuxPreExecPlan {
        isolate_namespaces,
        isolate_network,
        shared_netns_fd,
        mount_work,
        overlays,
        work_root_c: path_to_cstring(&ws.work_root)?,
        chdir_c: path_to_cstring(&chdir_path)?,
        uid_map,
        uid_map_len: uid_str.len(),
        gid_map,
        gid_map_len: gid_str.len(),
        cpu_limit_secs,
        mem_limit_bytes,
    })
}

#[cfg(target_os = "linux")]
fn path_to_cstring(p: &Path) -> Result<CString> {
    use std::os::unix::ffi::OsStrExt;
    CString::new(p.as_os_str().as_bytes()).map_err(|e| SandboxError::Exec(e.to_string()))
}

pub fn now_timestamp() -> Timestamp {
    let d = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    Timestamp {
        seconds: d.as_secs() as i64,
        nanos: d.subsec_nanos() as i32,
    }
}

/// Execute a REAPI Action inside an isolated sandbox and upload declared outputs to CAS.
#[allow(deprecated)]
pub async fn execute_action(
    cas: &Arc<TieredCas>,
    tree_cache: &Arc<TreeCache>,
    cfg: &SandboxConfig,
    algo: DigestAlgorithm,
    action: &Action,
    cmd: &ReCommand,
    queued_ts: Option<Timestamp>,
) -> Result<ExecutionOutcome> {
    let worker_start_ts = now_timestamp();

    let input_root = match &action.input_root_digest {
        Some(d) if !d.hash.is_empty() => BlobKey::from_proto(algo, d)?,
        _ => crate::staging::empty_dir_digest(cas, algo)?,
    };

    // Collect all output paths from REAPI v2.0 (output_files + output_directories)
    // and REAPI v2.1+ (output_paths, used by Buck2).
    let mut output_paths_set = BTreeSet::new();
    for p in &cmd.output_files {
        output_paths_set.insert(p.clone());
    }
    for p in &cmd.output_directories {
        output_paths_set.insert(p.clone());
    }
    for p in &cmd.output_paths {
        output_paths_set.insert(p.clone());
    }
    let rel_workdir = sanitize_rel_path(&cmd.working_directory)?;
    let full_output_paths: Vec<String> = output_paths_set
        .iter()
        .map(|p| {
            if rel_workdir.as_os_str().is_empty() {
                p.clone()
            } else {
                rel_workdir.join(p).to_string_lossy().into_owned()
            }
        })
        .collect();

    // Parse platform properties (network policy, Breakwater /work mount, memory cap).
    let mut allow_network = !cfg.isolate_network_default;
    let mut mount_work = false;
    let mut mem_limit = cfg.default_mem_limit_bytes;
    let mut staging_override = cfg.staging_mode;
    for platform in [action.platform.as_ref(), cmd.platform.as_ref()].into_iter().flatten() {
        for prop in &platform.properties {
            match prop.name.as_str() {
                "network" => allow_network = prop.value == "on" || prop.value == "true",
                "breakwater.mount_work" => mount_work = prop.value == "true" || prop.value == "1",
                "breakwater.mem_mb" => {
                    if let Ok(mb) = prop.value.parse::<u64>() {
                        mem_limit = if mb > 0 { Some(mb * 1024 * 1024) } else { None };
                    }
                }
                "breakwater.staging" => {
                    if let Some(m) = StagingMode::from_str_name(&prop.value) {
                        staging_override = m;
                    }
                }
                _ => {}
            }
        }
    }

    let timeout = action
        .timeout
        .as_ref()
        .and_then(|d| {
            if d.seconds > 0 || d.nanos > 0 {
                Some(Duration::new(
                    d.seconds.max(0) as u64,
                    d.nanos.max(0) as u32,
                ))
            } else {
                None
            }
        })
        .unwrap_or(cfg.default_timeout);

    // Stage input tree in a blocking pool thread so Tokio reactor stays unblocked.
    let input_fetch_start = now_timestamp();
    let cas_c = Arc::clone(cas);
    let tc_c = Arc::clone(tree_cache);
    let scratch_c = cfg.scratch_dir.clone();
    let out_paths_c = full_output_paths.clone();
    let ws = tokio::task::spawn_blocking(move || {
        StagedWorkspace::stage(
            &cas_c,
            &tc_c,
            &scratch_c,
            &input_root,
            &out_paths_c,
            staging_override,
        )
    })
    .await
    .map_err(|e| SandboxError::Exec(format!("staging join error: {e}")))??;
    let input_fetch_completed = now_timestamp();

    // Ensure working_directory itself exists inside staged root/upper.
    if !rel_workdir.as_os_str().is_empty() {
        if let Some(full_ov) = ws
            .overlay_mounts
            .iter()
            .find(|m| m.rel_path.as_os_str().is_empty())
        {
            fs::create_dir_all(full_ov.upperdir.join(&rel_workdir))?;
        } else {
            fs::create_dir_all(ws.work_root.join(&rel_workdir))?;
        }
    }

    if cmd.arguments.is_empty() {
        return Err(SandboxError::Exec("command arguments cannot be empty".into()));
    }

    let execution_start = now_timestamp();
    let exec_t0 = std::time::Instant::now();

    let cgroup = ActionCgroup::create(
        cfg.cgroup_root.as_deref(),
        mem_limit,
        cfg.default_max_pids,
    );

    let mut prog = cmd.arguments[0].clone();
    // On non-Linux (macOS dev) or unprivileged Linux hosts where `/work` cannot be created,
    // rewrite `/work` prefixes inside harness scripts and argv to the staged directory.
    let work_dir_ready = if mount_work && cfg!(target_os = "linux") && cfg.isolate_namespaces {
        Path::new("/work").is_dir() || fs::create_dir("/work").is_ok()
    } else {
        false
    };
    let effective_mount_work = mount_work && work_dir_ready;
    let mut args: Vec<String> = cmd.arguments[1..].to_vec();
    if mount_work && !effective_mount_work {
        let wr_str = ws.work_root.to_string_lossy().into_owned();
        prog = prog.replace("/work", &wr_str);
        args = args.into_iter().map(|a| a.replace("/work", &wr_str)).collect();
        rewrite_harness_work_paths(&ws.work_root, &wr_str)?;
    }

    let mut command = Command::new(&prog);
    command
        .args(&args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env_clear();

    // Minimal deterministic base environment, overridden by Command.environment_variables.
    let default_path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin";
    command.env("PATH", default_path);
    command.env(
        "HOME",
        if effective_mount_work {
            "/work".to_string()
        } else {
            ws.work_root.to_string_lossy().into_owned()
        },
    );
    command.env("LANG", "C.UTF-8");
    for ev in &cmd.environment_variables {
        command.env(&ev.name, &ev.value);
    }

    let cpu_limit = Some(timeout.as_secs().saturating_add(1).max(1));
    #[cfg(target_os = "linux")]
    let namespaces_isolated = cfg.isolate_namespaces;
    #[cfg(not(target_os = "linux"))]
    let namespaces_isolated = false;

    #[cfg(target_os = "linux")]
    {
        let isolate_ns = cfg.isolate_namespaces;
        let isolate_net = !allow_network && isolate_ns;
        let plan = build_linux_plan(
            &ws,
            &rel_workdir,
            isolate_ns,
            isolate_net,
            effective_mount_work,
            cpu_limit,
            mem_limit,
        )?;

        // Ensure `/work` mountpoint exists on the container root if mount_work requested.
        if effective_mount_work {
            let _ = fs::create_dir_all("/work");
        }

        // SAFETY: Every pointer used inside `pre_exec` comes from `plan` which is
        // completely allocated before fork; only async-signal-safe libc syscalls are called.
        unsafe {
            command.pre_exec(move || linux_child_setup(&plan));
        }
    }

    #[cfg(not(target_os = "linux"))]
    {
        let _ = allow_network;
        let cwd = if rel_workdir.as_os_str().is_empty() {
            ws.work_root.clone()
        } else {
            ws.work_root.join(&rel_workdir)
        };
        command.current_dir(&cwd);
        unsafe {
            command.pre_exec(move || {
                libc::setsid();
                set_rlimit(libc::RLIMIT_CORE, 0, 0);
                if let Some(secs) = cpu_limit {
                    set_rlimit(libc::RLIMIT_CPU, secs, secs + 1);
                }
                Ok(())
            });
        }
    }

    let child = command
        .spawn()
        .map_err(|e| SandboxError::Exec(format!("spawn {prog:?} failed: {e}")))?;
    let pid = child.id();
    if let Some(p) = pid {
        cgroup.attach_pid(p);
    }

    let output = match tokio::time::timeout(timeout, child.wait_with_output()).await {
        Ok(Ok(out)) => out,
        Ok(Err(e)) => {
            if let Some(p) = pid {
                kill_process_group(p);
            }
            return Err(SandboxError::Io(e));
        }
        Err(_) => {
            if let Some(p) = pid {
                kill_process_group(p);
            }
            return Err(SandboxError::Timeout(timeout.as_millis() as u64));
        }
    };

    let exec_us = exec_t0.elapsed().as_micros() as u64;
    let execution_completed = now_timestamp();
    let cgroup_stats = cgroup.read_stats();

    let mut stdout_raw = output.stdout;
    let mut stderr_raw = output.stderr;
    if mount_work && !effective_mount_work {
        let wr_bytes = ws.work_root.to_string_lossy().as_bytes().to_vec();
        stdout_raw = replace_bytes(&stdout_raw, &wr_bytes, b"/work");
        stderr_raw = replace_bytes(&stderr_raw, &wr_bytes, b"/work");
    }

    // Upload stdout, stderr, and all declared outputs to CAS.
    let upload_start = now_timestamp();
    let upload_t0 = std::time::Instant::now();

    let stdout_digest = if !stdout_raw.is_empty() {
        Some(cas.put(algo, Bytes::from(stdout_raw.clone()))?.to_proto())
    } else {
        None
    };
    let stderr_digest = if !stderr_raw.is_empty() {
        Some(cas.put(algo, Bytes::from(stderr_raw.clone()))?.to_proto())
    } else {
        None
    };

    let mut output_files = Vec::new();
    let mut output_directories = Vec::new();
    let mut output_symlinks = Vec::new();

    for declared in &output_paths_set {
        let full_rel = if rel_workdir.as_os_str().is_empty() {
            declared.clone()
        } else {
            rel_workdir.join(declared).to_string_lossy().into_owned()
        };
        let Some(host_path) = ws.resolve_host_output(&full_rel)? else {
            continue;
        };
        let meta = fs::symlink_metadata(&host_path)?;
        let ft = meta.file_type();
        if ft.is_symlink() {
            let target = fs::read_link(&host_path)?.to_string_lossy().into_owned();
            output_symlinks.push(OutputSymlink {
                path: declared.clone(),
                target,
                node_properties: None,
            });
        } else if ft.is_dir() {
            let (tree_key, root_key, _) = ingest_directory(cas, algo, &host_path)?;
            output_directories.push(OutputDirectory {
                path: declared.clone(),
                tree_digest: Some(tree_key.to_proto()),
                is_topologically_sorted: false,
                root_directory_digest: Some(root_key.to_proto()),
            });
        } else if ft.is_file() {
            let mut raw = fs::read(&host_path)?;
            if mount_work && !effective_mount_work {
                let wr_bytes = ws.work_root.to_string_lossy().as_bytes().to_vec();
                raw = replace_bytes(&raw, &wr_bytes, b"/work");
            }
            let blob_key = cas.put(algo, Bytes::from(raw))?;
            let is_executable = (meta.permissions().mode() & 0o111) != 0;
            output_files.push(OutputFile {
                path: declared.clone(),
                digest: Some(blob_key.to_proto()),
                is_executable,
                contents: Vec::new(),
                node_properties: None,
            });
        }
    }

    let upload_us = upload_t0.elapsed().as_micros() as u64;
    let upload_completed = now_timestamp();

    let mut staging_stats = ws.stats.clone();
    let cleanup_us = ws.cleanup();
    staging_stats.cleanup_us = cleanup_us;

    let exit_code = output.status.code().unwrap_or(137);
    let inline_stdout = if stdout_raw.len() <= cfg.inline_limit_bytes {
        stdout_raw
    } else {
        Vec::new()
    };
    let inline_stderr = if stderr_raw.len() <= cfg.inline_limit_bytes {
        stderr_raw
    } else {
        Vec::new()
    };

    let metadata = ExecutedActionMetadata {
        worker: cfg.worker_name.clone(),
        queued_timestamp: queued_ts,
        worker_start_timestamp: Some(worker_start_ts),
        worker_completed_timestamp: Some(now_timestamp()),
        input_fetch_start_timestamp: Some(input_fetch_start),
        input_fetch_completed_timestamp: Some(input_fetch_completed),
        execution_start_timestamp: Some(execution_start),
        execution_completed_timestamp: Some(execution_completed),
        output_upload_start_timestamp: Some(upload_start),
        output_upload_completed_timestamp: Some(upload_completed),
        virtual_execution_duration: None,
        auxiliary_metadata: Vec::new(),
    };

    let action_result = ActionResult {
        output_files,
        output_file_symlinks: output_symlinks.clone(),
        output_symlinks,
        output_directories,
        output_directory_symlinks: Vec::new(),
        exit_code,
        stdout_raw: inline_stdout,
        stdout_digest,
        stderr_raw: inline_stderr,
        stderr_digest,
        execution_metadata: Some(metadata),
    };

    Ok(ExecutionOutcome {
        action_result,
        staging_stats,
        cgroup_stats,
        exec_us,
        upload_us,
        namespaces_isolated,
    })
}

fn rewrite_harness_work_paths(work_root: &Path, wr_str: &str) -> Result<()> {
    for name in ["solve_harness.py", "verify_harness.py", "harness.py"] {
        let p = work_root.join(name);
        if p.exists() {
            let content = fs::read_to_string(&p)?;
            if content.contains("'/work") {
                let updated = content.replace("'/work", &format!("'{wr_str}"));
                let _ = fs::remove_file(&p);
                fs::write(&p, updated)?;
            }
        }
    }
    Ok(())
}

fn replace_bytes(haystack: &[u8], needle: &[u8], replacement: &[u8]) -> Vec<u8> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return haystack.to_vec();
    }
    let mut out = Vec::with_capacity(haystack.len());
    let mut i = 0;
    while i <= haystack.len() - needle.len() {
        if &haystack[i..i + needle.len()] == needle {
            out.extend_from_slice(replacement);
            i += needle.len();
        } else {
            out.push(haystack[i]);
            i += 1;
        }
    }
    out.extend_from_slice(&haystack[i..]);
    out
}

fn kill_process_group(pid: u32) {
    unsafe {
        libc::kill(-(pid as libc::pid_t), libc::SIGKILL);
        libc::kill(pid as libc::pid_t, libc::SIGKILL);
    }
}

#[cfg(target_os = "linux")]
type RlimitResource = libc::__rlimit_resource_t;
#[cfg(not(target_os = "linux"))]
type RlimitResource = libc::c_int;

unsafe fn set_rlimit(resource: RlimitResource, soft: u64, hard: u64) {
    let mut cur = libc::rlimit {
        rlim_cur: 0,
        rlim_max: 0,
    };
    if libc::getrlimit(resource as _, &mut cur) == 0 {
        let mut s = soft as libc::rlim_t;
        let mut h = hard as libc::rlim_t;
        if cur.rlim_max != libc::RLIM_INFINITY {
            s = s.min(cur.rlim_max);
            h = h.min(cur.rlim_max);
        }
        let lim = libc::rlimit {
            rlim_cur: s,
            rlim_max: h,
        };
        libc::setrlimit(resource as _, &lim);
    }
}

#[cfg(target_os = "linux")]
unsafe fn linux_child_setup(plan: &LinuxPreExecPlan) -> std::io::Result<()> {
    // Die immediately if the worker thread dies (no orphaned child processes).
    libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL, 0, 0, 0);
    libc::setsid();

    if plan.isolate_namespaces {
        let mut flags = libc::CLONE_NEWNS | libc::CLONE_NEWIPC | libc::CLONE_NEWUTS;
        let use_shared_netns = plan.isolate_network && plan.shared_netns_fd >= 0;
        if plan.isolate_network && !use_shared_netns {
            flags |= libc::CLONE_NEWNET;
        }
        if libc::unshare(flags) != 0 {
            // Fall back to unprivileged user+mount namespace when non-root.
            let mut unpriv_flags = libc::CLONE_NEWUSER | libc::CLONE_NEWNS;
            if plan.isolate_network && !use_shared_netns {
                unpriv_flags |= libc::CLONE_NEWNET;
            }
            if libc::unshare(unpriv_flags) != 0 {
                return Err(std::io::Error::last_os_error());
            }
            write_proc_file(b"/proc/self/setgroups\0", b"deny\n");
            write_proc_file(b"/proc/self/uid_map\0", &plan.uid_map[..plan.uid_map_len]);
            write_proc_file(b"/proc/self/gid_map\0", &plan.gid_map[..plan.gid_map_len]);
        }
        if use_shared_netns && libc::setns(plan.shared_netns_fd, libc::CLONE_NEWNET) != 0 {
            // Fallback if setns fails (e.g. restricted seccomp).
            let _ = libc::unshare(libc::CLONE_NEWNET);
        }

        // Prevent mounts inside this action from propagating back to the host.
        let slash = b"/\0".as_ptr() as *const libc::c_char;
        if libc::mount(
            std::ptr::null(),
            slash,
            std::ptr::null(),
            libc::MS_REC | libc::MS_PRIVATE,
            std::ptr::null(),
        ) != 0
        {
            return Err(std::io::Error::last_os_error());
        }

        // 1. Apply OverlayFS mounts (root or incremental subtrees) FIRST, before
        // shadowing /tmp, so lowerdirs located anywhere (including test temp dirs
        // under /tmp) resolve cleanly into kernel dentry references.
        let ov_fs = b"overlay\0".as_ptr() as *const libc::c_char;
        for (target, opts) in &plan.overlays {
            if libc::mount(
                ov_fs,
                target.as_ptr(),
                ov_fs,
                0,
                opts.as_ptr() as *const libc::c_void,
            ) != 0
            {
                return Err(std::io::Error::last_os_error());
            }
        }

        // 2. Bind-mount staged workspace onto /work when requested.
        if plan.mount_work {
            let work_c = b"/work\0".as_ptr() as *const libc::c_char;
            if libc::mount(
                plan.work_root_c.as_ptr(),
                work_c,
                std::ptr::null(),
                libc::MS_BIND | libc::MS_REC,
                std::ptr::null(),
            ) != 0
            {
                return Err(std::io::Error::last_os_error());
            }
        }

        // 3. Enter working directory before shadowing /tmp so even a scratch dir
        // under /tmp stays pinned by the process cwd dentry.
        if libc::chdir(plan.chdir_c.as_ptr()) != 0 {
            return Err(std::io::Error::last_os_error());
        }

        // 4. Shadow host /tmp with a fresh private tmpfs so concurrent actions
        // cannot observe each other's temp files or traverse host /tmp.
        let tmp_c = b"/tmp\0".as_ptr() as *const libc::c_char;
        let tmpfs_c = b"tmpfs\0".as_ptr() as *const libc::c_char;
        let tmpfs_opts = b"size=256m,mode=1777\0".as_ptr() as *const libc::c_void;
        let _ = libc::mount(tmpfs_c, tmp_c, tmpfs_c, 0, tmpfs_opts);
    } else if libc::chdir(plan.chdir_c.as_ptr()) != 0 {
        return Err(std::io::Error::last_os_error());
    }

    set_rlimit(libc::RLIMIT_CORE, 0, 0);
    if let Some(secs) = plan.cpu_limit_secs {
        set_rlimit(libc::RLIMIT_CPU, secs, secs + 1);
    }
    if let Some(mem) = plan.mem_limit_bytes {
        set_rlimit(libc::RLIMIT_AS, mem, mem);
    }
    Ok(())
}

#[cfg(target_os = "linux")]
unsafe fn write_proc_file(path_nul: &[u8], data: &[u8]) {
    let fd = libc::open(path_nul.as_ptr() as *const libc::c_char, libc::O_WRONLY);
    if fd >= 0 {
        let _ = libc::write(fd, data.as_ptr() as *const libc::c_void, data.len());
        libc::close(fd);
    }
}

// Re-export OverlayMountSpec for callers inspecting staging plans.
pub use crate::staging::OverlayMountSpec as MountSpec;
