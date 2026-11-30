"""Modal side of the missing-barrier check (`python -m breakwater.computeeval barriers`).

One image: the audit's pinned base `nvidia/cuda:13.1.0-devel-ubuntu24.04` plus the same
Dockerfile.eval layers pod_setup.sh replays (cuDNN 9.20.0.48-1, cudnn-frontend v1.23.0,
CUTLASS e05f953a), so every header a solution includes resolves as it did in the audit; plus
clang/LLVM from apt.llvm.org and the barrier-race pass plugin built against it.

  analyze   CPU only: per solution .cu file, clang --cuda-device-only -emit-llvm, then
            opt -passes=barrier-race; wall and CPU seconds of both, the pass's JSON records
  sanitize  one L4: build with the problem's own build_command, run compute-sanitizer
            racecheck and synccheck with upstream's command line, and run `analyze` on the
            same job in the same container, so both are timed on one machine
  probe     tool versions (and, with gpu=True, the GPU and driver)

This file is loaded by src/breakwater/computeeval/barriers.py and never imports Breakwater.
"""
from __future__ import annotations

import hashlib
import os
import re
import resource
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

import modal

HERE = Path(__file__).resolve().parent
BASE_IMAGE = ("nvidia/cuda:13.1.0-devel-ubuntu24.04"
              "@sha256:7f32ae6e575abb29f2dacf6c75fe94a262bb48dcc5196ac833ced59d9fde8107")
CUDNN_VERSION = "9.20.0.48-1"
CUDNN_FRONTEND_TAG = "v1.23.0"
CUTLASS_GIT_SHA = "e05f953a5b3d38adc240df2ff928e0421c2abba3"
LLVM_MAJOR = "23"
LLVM = f"/usr/lib/llvm-{LLVM_MAJOR}"
PLUGIN = "/opt/barrier_pass/build/BarrierRace.so"
PIPELINE = "function(infer-address-spaces),barrier-race"
NVCC_DEFAULT_ARCH = "75"      # CUDA 13's default target when a build names none
# CUDA 13 keeps CCCL (cub, thrust, libcu++ <cuda/std/...>) under include/cccl, which nvcc
# searches implicitly (nvcc.profile); clang only adds include/. CCCL 3.1 (CUDA 13.1) also
# declares four basic_string_view deduction guides __host__-only, which clang 23 rejects
# ("deduction guides may only be annotated with __host__ __device__"); /opt/cccl-clang holds
# that one header with those four guides marked __host__ __device__ (CCCL_OVERLAY_PATCH) and
# comes first. Device code is unchanged: deduction guides generate no code.
CCCL = "/usr/local/cuda/include/cccl"
CCCL_OVERLAY = "/opt/cccl-clang"
NVCC_IMPLICIT_INCLUDES = (["-isystem", CCCL_OVERLAY, "-isystem", CCCL] if Path(CCCL).is_dir() else [])
SANITIZER_TIMEOUT_S = 300.0   # compute_eval DEFAULT_SANITIZER_TIMEOUT_SECONDS
CLANG_TIMEOUT_S = 600.0
OPT_TIMEOUT_S = 600.0
# published Modal rates, $/s (functions): CPU per physical core, memory per GiB, L4
RATE = {"cpu_core": 0.0000131, "mem_gib": 0.00000222, "l4": 0.000222}

toolchain = (
    modal.Image.from_registry(BASE_IMAGE, add_python="3.12")
    .apt_install("git", "curl", "wget", "ca-certificates", "gnupg", "lsb-release",
                 "software-properties-common", "build-essential", "cmake", "ninja-build")
    .run_commands(
        "apt-get update -qq && apt-get install -y -qq --no-install-recommends "
        f"libcudnn9-headers-cuda-13={CUDNN_VERSION} libcudnn9-cuda-13={CUDNN_VERSION} "
        f"libcudnn9-dev-cuda-13={CUDNN_VERSION}",
        f"git clone -q --depth 1 --branch {CUDNN_FRONTEND_TAG} https://github.com/NVIDIA/cudnn-frontend.git "
        "/tmp/cfe && cp -r /tmp/cfe/include/* /usr/local/include/ && rm -rf /tmp/cfe",
        "git init -q /opt/cutlass && git -C /opt/cutlass remote add origin https://github.com/NVIDIA/cutlass.git"
        f" && git -C /opt/cutlass fetch -q --depth 1 origin {CUTLASS_GIT_SHA}"
        " && git -C /opt/cutlass checkout -q --detach FETCH_HEAD"
        f" && test \"$(git -C /opt/cutlass rev-parse HEAD)\" = {CUTLASS_GIT_SHA}",
    )
    .run_commands(
        "wget -qO /tmp/llvm.sh https://apt.llvm.org/llvm.sh && chmod +x /tmp/llvm.sh"
        f" && /tmp/llvm.sh {LLVM_MAJOR} && apt-get install -y -qq llvm-{LLVM_MAJOR}-dev"
        f" && {LLVM}/bin/clang --version && {LLVM}/bin/opt --version | head -3",
    )
    .run_commands(
        f"mkdir -p {CCCL_OVERLAY}/cuda/std && sed 's/^_CCCL_HOST basic_string_view(/_CCCL_HOST_DEVICE "
        f"basic_string_view(/' {CCCL}/cuda/std/string_view > {CCCL_OVERLAY}/cuda/std/string_view"
        f" && (diff {CCCL}/cuda/std/string_view {CCCL_OVERLAY}/cuda/std/string_view > {CCCL_OVERLAY}/PATCH.diff"
        f" || true) && test \"$(grep -c '^>' {CCCL_OVERLAY}/PATCH.diff)\" = 4 && cat {CCCL_OVERLAY}/PATCH.diff",
    )
    .env({"CUDA_HOME": "/usr/local/cuda", "CUTLASS_PATH": "/opt/cutlass",
          "PATH": "/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
          "LD_LIBRARY_PATH": "/usr/local/cuda/lib64:/usr/local/nvidia/lib:/usr/local/nvidia/lib64"})
)
image = (
    toolchain.add_local_dir(HERE / "barrier_pass", "/opt/barrier_pass", copy=True, ignore=["build", "selfcheck"])
    .run_commands(
        f"cmake -S /opt/barrier_pass -B /opt/barrier_pass/build -G Ninja -DCMAKE_BUILD_TYPE=Release "
        f"-DLLVM_DIR={LLVM}/lib/cmake/llvm && cmake --build /opt/barrier_pass/build",
        f"sha256sum /opt/barrier_pass/BarrierRace.cpp {PLUGIN}",
    )
)
app = modal.App("bw-ce-barriers", image=image)


# ------------------------------------------------------------------ helpers (run in the container)

def _sh(cmd: str) -> str:
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=120).stdout.strip()
    except Exception as e:  # noqa: BLE001 - provenance only
        return f"ERR {e}"


def _timed(argv: list[str] | str, cwd: str, timeout: float, shell: bool = False, env=None) -> dict:
    """Run one command; wall seconds and the CPU seconds (user+sys) of its process tree."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.perf_counter()
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           shell=shell, env=env, errors="replace")
        code, out, err, timed_out = p.returncode, p.stdout, p.stderr, False
    except subprocess.TimeoutExpired as e:
        code, timed_out = None, True
        out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
    wall = time.perf_counter() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    return {"exit": code, "timed_out": timed_out, "wall_s": round(wall, 4), "cpu_s": round(cpu, 4),
            "stdout": out, "stderr": err}


def clang_flags(build_command: str) -> tuple[list[str], str]:
    """The problem's own nvcc flags that change device code, as clang flags; and the GPU arch
    nvcc compiled device code for (first -gencode/-arch, else nvcc's default)."""
    first = build_command.split("&&")[0]
    toks = shlex.split(first)
    out: list[str] = []
    std, arch, rdc = "-std=c++17", None, False
    i = 1
    while i < len(toks):
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        if t in ("-I", "-isystem", "-D", "-U", "-include"):
            out += [t, os.path.expandvars(nxt)]
            i += 2
            continue
        if t[:2] in ("-I", "-D", "-U") and len(t) > 2:
            out.append(os.path.expandvars(t))
        elif t.startswith("-std="):
            std = t
        elif t in ("-rdc=true", "--relocatable-device-code=true", "-dc"):
            rdc = True
        elif t in ("-rdc", "--relocatable-device-code") and nxt == "true":
            rdc = True
            i += 1
        elif t in ("-gencode", "--generate-code"):
            m = re.search(r"arch=compute_(\d+)", nxt)
            arch = arch or (m.group(1) if m else None)
            i += 2
            continue
        elif t.startswith(("-gencode=", "--generate-code=")):
            m = re.search(r"arch=compute_(\d+)", t)
            arch = arch or (m.group(1) if m else None)
        elif t in ("-arch", "--gpu-architecture"):
            m = re.search(r"(\d+)", nxt)
            arch = arch or (m.group(1) if m else None)
            i += 2
            continue
        elif t.startswith(("-arch=", "--gpu-architecture=")):
            m = re.search(r"(\d+)", t)
            arch = arch or (m.group(1) if m else None)
        i += 1
    arch = re.sub(r"[a-z]$", "", arch or NVCC_DEFAULT_ARCH)
    flags = [std] + out + (["-fgpu-rdc"] if rdc else [])
    return flags, f"sm_{arch}"


def _write(root: Path, files: list[dict]) -> None:
    for f in files:
        p = root / f["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f["content"])


def _parse_records(text: str) -> list[dict]:
    import json
    recs = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                recs.append(json.loads(line))
            except ValueError:
                pass
    return recs


def analyze_job(job: dict, workdir: Path | None = None) -> dict:
    """Device IR + barrier-race for every solution file of one job."""
    own = workdir is None
    tmp = tempfile.TemporaryDirectory(prefix="bw-bar-") if own else None
    root = Path(tmp.name) if own else workdir
    try:
        if own:
            _write(root, job["context_files"] + job["solution_files"])
        flags, arch = clang_flags(job["build_command"])
        units = []
        for f in job["solution_files"]:
            path = f["path"]
            u = {"path": path, "arch": arch}
            if not path.endswith(".cu"):
                u["status"] = "no_device_code"
                u["why"] = "not a .cu file: nvcc compiles it as host C++"
                units.append(u)
                continue
            ll = root / (path.replace("/", "_") + ".ll")
            argv = [f"{LLVM}/bin/clang++", "-x", "cuda", "--cuda-device-only", f"--cuda-gpu-arch={arch}",
                    "--cuda-path=/usr/local/cuda", "-O3", "-gline-tables-only", "-emit-llvm", "-S",
                    "-Wno-unknown-cuda-version", "-w", "-fgpu-defer-diag", *NVCC_IMPLICIT_INCLUDES, *flags, "-o", str(ll), path]
            c = _timed(argv, str(root), CLANG_TIMEOUT_S)
            u["clang"] = {k: c[k] for k in ("exit", "timed_out", "wall_s", "cpu_s")}
            u["clang"]["argv"] = argv[1:]
            if c["exit"] != 0 or not ll.exists():
                u["status"] = "compile_error"
                u["clang"]["stderr_tail"] = c["stderr"][-3000:]
                units.append(u)
                continue
            ir = ll.read_bytes()
            u["ir_sha256"] = hashlib.sha256(ir).hexdigest()
            u["ir_bytes"] = len(ir)
            o = _timed([f"{LLVM}/bin/opt", f"-load-pass-plugin={PLUGIN}", f"-passes={PIPELINE}",
                        *(["-barrier-race-debug"] if job.get("debug") else []),
                        "-disable-output", str(ll)], str(root), OPT_TIMEOUT_S)
            u["opt"] = {k: o[k] for k in ("exit", "timed_out", "wall_s", "cpu_s")}
            if o["exit"] != 0:
                u["status"] = "opt_error"
                u["opt"]["stderr_tail"] = o["stderr"][-3000:]
                units.append(u)
                continue
            u["status"] = "ok"
            u["records"] = _parse_records(o["stdout"])
            units.append(u)
        return {"id": job["id"], "units": units}
    finally:
        if tmp:
            tmp.cleanup()


_RACE_RE = re.compile(r"RACECHECK SUMMARY:.*?\((\d+) errors?,\s*(\d+) warnings?\)", re.I)
_ERR_RE = re.compile(r"^=+\s*ERROR SUMMARY:\s*(\d+) errors?\s*$", re.I | re.M)


def _sanitizer(tool: str, root: Path, test_command: str) -> dict:
    """compute_eval.evaluation.sanitizer._sanitizer_command, then its verdict rules."""
    import secrets
    art = root / ".compute-eval-sanitizer"
    for old in art.glob(f"{tool}.*.log") if art.exists() else []:
        old.unlink()
    token = secrets.token_hex(16)
    cmd = (f"mkdir -p .compute-eval-sanitizer && "
           f"COMPUTE_EVAL_SANITIZER_REPORT=.compute-eval-sanitizer/coverage-{tool}-{secrets.token_hex(8)}.json "
           f"COMPUTE_EVAL_SANITIZER_TOKEN={token} compute-sanitizer --tool {tool} --error-exitcode 99 "
           f"--target-processes all --log-file .compute-eval-sanitizer/{tool}.%p.log -- bash -c "
           f"{shlex.quote(test_command)}")
    r = _timed(cmd, str(root), SANITIZER_TIMEOUT_S, shell=True)
    logs = sorted(art.glob(f"{tool}.*.log")) if art.exists() else []
    raw = "\n".join(p.read_text(errors="replace") for p in logs)
    if tool == "racecheck":
        found = _RACE_RE.findall(raw)
        count = sum(int(a) + int(b) for a, b in found) if found else None
    else:
        found = _ERR_RE.findall(raw)
        count = sum(int(a) for a in found) if found else None
    if r["timed_out"]:
        status, reason = "invalid", "sanitizer run timed out"
    elif not logs:
        status, reason = "invalid", "sanitizer did not produce a raw log"
    elif count:
        status, reason = "failed", f"sanitizer reported {count} error(s) or warning(s)"
    elif r["exit"] == 0 and count == 0:
        status, reason = "passed", "clean"
    else:
        status, reason = "invalid", f"exit {r['exit']} without findings"
    return {"tool": tool, "status": status, "reason": reason, "count": count, "exit": r["exit"],
            "wall_s": r["wall_s"], "cpu_s": r["cpu_s"], "timed_out": r["timed_out"],
            "log_sha256": hashlib.sha256(raw.encode()).hexdigest(), "log_tail": raw[-2000:]}


def _provenance(gpu: bool) -> dict:
    p = {"clang": _sh(f"{LLVM}/bin/clang --version | head -1"),
         "opt": _sh(f"{LLVM}/bin/opt --version | sed -n 2p"),
         "llvm_apt": _sh(f"dpkg-query -W -f='${{Version}}' llvm-{LLVM_MAJOR}"),
         "nvcc": _sh("nvcc --version | tail -2 | head -1"),
         "cudnn": _sh("dpkg-query -W -f='${Package}=${Version}\\n' 'libcudnn9*'"),
         "cutlass": _sh("git -C /opt/cutlass rev-parse HEAD"),
         "cccl_overlay_patch": _sh(f"cat {CCCL_OVERLAY}/PATCH.diff"),
         "plugin_sha256": _sh(f"sha256sum {PLUGIN} | cut -d' ' -f1"),
         "pass_source_sha256": _sh("sha256sum /opt/barrier_pass/BarrierRace.cpp | cut -d' ' -f1"),
         "os": _sh(". /etc/os-release; echo $PRETTY_NAME"),
         "cpu": _sh("nproc") + " vCPU, " + (_sh("grep -m1 'model name' /proc/cpuinfo | cut -d: -f2").strip()
                                             or _sh("lscpu | grep -m1 'Model name' | cut -d: -f2").strip()),
         "mem": _sh("free -g | awk '/Mem:/{print $2\" GiB\"}'")}
    if gpu:
        p["nvidia_smi"] = _sh("nvidia-smi --query-gpu=name,compute_cap,driver_version,memory.total "
                              "--format=csv,noheader")
        p["cuda_driver_version"] = _sh("nvidia-smi | grep -o 'CUDA Version: [0-9.]*'")
        p["compute_sanitizer"] = _sh("compute-sanitizer --version | tail -1")
    return p


# ------------------------------------------------------------------ Modal functions

@app.function(cpu=1.0, memory=4096, timeout=3600)
def analyze(jobs: list[dict]) -> dict:
    """Jobs one after another in this container (so per-job wall time is uncontended)."""
    t0 = time.time()
    res = [analyze_job(j) for j in jobs]
    secs = time.time() - t0
    return {"results": res, "container_s": round(secs, 2), "provenance": _provenance(False),
            "est_usd": round(secs * (RATE["cpu_core"] * 1.0 + RATE["mem_gib"] * 4), 5)}


@app.function(gpu="L4", cpu=2.0, memory=8192, timeout=3 * 3600)
def sanitize(jobs: list[dict], budget_s: float) -> dict:
    """Build, racecheck, synccheck and the pass, per job, until the time budget is spent."""
    t0 = time.time()
    out, skipped = [], []
    for j in jobs:
        if time.time() - t0 > budget_s:
            skipped.append(j["id"])
            continue
        with tempfile.TemporaryDirectory(prefix="bw-san-") as tmp:
            root = Path(tmp)
            _write(root, j["context_files"] + j["test_files"] + j["solution_files"])
            rec = {"id": j["id"]}
            b = _timed(j["build_command"], tmp, j.get("timeout_seconds") or 60.0, shell=True)
            rec["build"] = {k: b[k] for k in ("exit", "timed_out", "wall_s", "cpu_s")}
            if b["exit"] != 0:
                rec["build"]["stderr_tail"] = b["stderr"][-2000:]
            else:
                rec["sanitizer"] = [_sanitizer(t, root, j["test_command"]) for t in ("racecheck", "synccheck")]
            rec["pass"] = analyze_job(j, workdir=root)
            out.append(rec)
    secs = time.time() - t0
    return {"results": out, "skipped": skipped, "container_s": round(secs, 2),
            "provenance": _provenance(True),
            "est_usd": round(secs * (RATE["l4"] + RATE["cpu_core"] * 2 + RATE["mem_gib"] * 8), 4)}


@app.function(cpu=1.0, memory=2048, timeout=600)
def probe() -> dict:
    return _provenance(False)


@app.function(gpu="L4", cpu=1.0, memory=4096, timeout=600)
def probe_gpu() -> dict:
    """GPU and driver, and whether a default-arch nvcc 13.1 binary runs here (PTX JIT)."""
    p = _provenance(True)
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "t.cu").write_text(
            "#include <cstdio>\n__global__ void k(int *x){ __shared__ int s[32]; s[threadIdx.x]=threadIdx.x;"
            " __syncthreads(); x[threadIdx.x]=s[31-threadIdx.x]; }\n"
            "int main(){ int *d, h[32]; cudaMalloc(&d,128); k<<<1,32>>>(d); cudaError_t e=cudaMemcpy(h,d,128,"
            "cudaMemcpyDeviceToHost); printf(\"%s %d\\n\", cudaGetErrorString(e), h[0]); return e!=0; }\n")
        b = _timed("nvcc -o t t.cu", tmp, 120, shell=True)
        r = _timed("./t", tmp, 60, shell=True)
        p["jit_test"] = {"build_exit": b["exit"], "run_exit": r["exit"], "stdout": r["stdout"][-300:],
                         "stderr": (b["stderr"] + r["stderr"])[-600:]}
    return p
