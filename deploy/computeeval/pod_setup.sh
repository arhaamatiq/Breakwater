#!/usr/bin/env bash
# Turn a GPU container started from ComputeEval's base image
#   nvidia/cuda:13.1.0-devel-ubuntu24.04  (docker/Dockerfile.eval: FROM ... AS eval)
# into ComputeEval's evaluation image, by replaying the RUN steps of
# docker/Dockerfile.eval @ the pinned compute-eval commit, then add the grader
# venv (Dockerfile.eval `grader` target) and a Breakwater worker venv.
#
# Why replay instead of `docker build`: the GPU host is a container itself
# (Runpod pod) with no nested container runtime. Pinned versions are the
# Dockerfile's (cuDNN 9.20.0.48-1, cudnn-frontend v1.23.0, CUTLASS e05f953a,
# uv 0.9.5); the CUDA-Python venv (/opt/cuda-python-venv: torch, cupy, CuTe DSL)
# is not installed - the audit grades cuda_cpp problems only.
#
# Idempotent: re-running skips finished steps (markers in /opt/bw-setup/).
# Expects: /opt/compute-eval-src (pinned checkout) and /opt/bw (Breakwater) rsynced.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
CUDA_VERSION=13.1.0
CUDNN_VERSION=9.20.0.48-1
UV_VERSION=0.9.5
UV_SHA256=""        # filled from the release's .sha256 file and checked
CUTLASS_GIT_SHA=e05f953a5b3d38adc240df2ff928e0421c2abba3
M=/opt/bw-setup; mkdir -p $M
step() { [ -f "$M/$1" ] && { echo "== $1 (done)"; return 1; }; echo "== $1"; return 0; }
done_() { touch "$M/$1"; }

if step apt; then
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends git python3 python3-dev python3-venv curl \
      build-essential ca-certificates >/dev/null
  ln -sf /usr/bin/python3 /usr/bin/python
  done_ apt
fi

if step cudnn; then
  CUDA_MAJOR=$(echo ${CUDA_VERSION} | cut -d. -f1)
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends \
      libcudnn9-headers-cuda-${CUDA_MAJOR}=${CUDNN_VERSION} \
      libcudnn9-cuda-${CUDA_MAJOR}=${CUDNN_VERSION} \
      libcudnn9-dev-cuda-${CUDA_MAJOR}=${CUDNN_VERSION} >/dev/null
  done_ cudnn
fi

if step cudnn-frontend; then
  rm -rf /tmp/cudnn-frontend
  git clone -q --depth 1 --branch v1.23.0 https://github.com/NVIDIA/cudnn-frontend.git /tmp/cudnn-frontend
  cp -r /tmp/cudnn-frontend/include/* /usr/local/include/
  git -C /tmp/cudnn-frontend rev-parse HEAD > $M/cudnn-frontend.sha
  rm -rf /tmp/cudnn-frontend
  done_ cudnn-frontend
fi

if step cutlass; then
  rm -rf /opt/cutlass
  git init -q /opt/cutlass
  git -C /opt/cutlass remote add origin https://github.com/NVIDIA/cutlass.git
  git -C /opt/cutlass fetch -q --depth 1 origin ${CUTLASS_GIT_SHA}
  git -C /opt/cutlass checkout -q --detach FETCH_HEAD
  test "$(git -C /opt/cutlass rev-parse HEAD)" = "${CUTLASS_GIT_SHA}"
  done_ cutlass
fi

if step uv; then
  T=uv-x86_64-unknown-linux-gnu.tar.gz
  cd /tmp
  curl -fsSLO https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/$T
  curl -fsSLO https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/$T.sha256
  sha256sum -c $T.sha256
  tar -xzf $T && install -m 0755 uv-x86_64-unknown-linux-gnu/uv /usr/local/bin/uv
  rm -rf $T $T.sha256 uv-x86_64-unknown-linux-gnu
  cd /
  done_ uv
fi

if step cupti-profiler; then
  mkdir -p /opt/cuda_tools
  cp /opt/compute-eval-src/compute_eval/cuda_tools/*.h /opt/compute-eval-src/compute_eval/cuda_tools/*.cpp \
     /opt/compute-eval-src/compute_eval/cuda_tools/Makefile /opt/cuda_tools/
  (cd /opt/cuda_tools && make -s >/dev/null)
  done_ cupti-profiler
fi

# Dockerfile.eval ENV (the CUDA-Python venv path stays first on PATH, as in the image,
# even though that venv is not installed here)
cat > /etc/bw-ce-env.sh <<'ENV'
# the container's own env (NVIDIA_*, RUNPOD_*), saved by the pod start command
[ -f /etc/bw-pod-env.sh ] && . /etc/bw-pod-env.sh
export CUDA_HOME=/usr/local/cuda
export CUTLASS_PATH=/opt/cutlass
export PATH="/opt/cuda-python-venv/bin:/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export LD_LIBRARY_PATH="/opt/cuda_tools:/usr/local/cuda/lib64:${LD_LIBRARY_PATH:-/usr/local/nvidia/lib:/usr/local/nvidia/lib64}"
export CUPTI_LIB=/usr/local/cuda/lib64
export CUPTI_PROFILER_LIB=/opt/cuda_tools/libcuda_profile.so
export UV_CONCURRENT_BUILDS=1 UV_CONCURRENT_INSTALLS=1 RAYON_NUM_THREADS=2
export OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4 NUMEXPR_NUM_THREADS=4 OMP_NUM_THREADS=4
export TREE_SITTER_LANGUAGE_PACK_CACHE_DIR=/opt/tree-sitter-language-pack-cache
export CTK_VERSION=13.1.0
ENV
. /etc/bw-ce-env.sh

if step grader-venv; then
  # Dockerfile.eval `grader` target: compute-eval's eval extra in /opt/grader-venv,
  # tree-sitter grammars fetched ahead of time so grading needs no network.
  uv venv -q --python /usr/bin/python3 /opt/grader-venv
  uv pip install -q --no-cache --python /opt/grader-venv/bin/python "/opt/compute-eval-src[eval]"
  (cd /tmp && /opt/grader-venv/bin/python -c \
    "from compute_eval.utils.parsing import ALL_LANGUAGES; [l.get_parser() for l in ALL_LANGUAGES]")
  chmod -R a+rX /opt/tree-sitter-language-pack-cache
  done_ grader-venv
fi

if step bw-venv; then
  uv venv -q --python /usr/bin/python3 /opt/bw-venv
  uv pip install -q --python /opt/bw-venv/bin/python /opt/bw
  done_ bw-venv
else
  # Breakwater source changes between runs: reinstall (fast, deps cached)
  uv pip install -q --reinstall-package breakwater --python /opt/bw-venv/bin/python /opt/bw
fi

# drop dead SSH clients within ~60 s, so a reconnecting tunnel can re-bind its ports
grep -q "^ClientAliveInterval" /etc/ssh/sshd_config || printf "ClientAliveInterval 15\nClientAliveCountMax 4\n" >> /etc/ssh/sshd_config
pkill -HUP -f "sshd: /usr/sbin/sshd \[listener\]" || true

# GPU identity for the grader (upstream queries it once per run; grade.py runs per trial)
nvidia-smi --query-gpu=compute_cap,name --format=csv,noheader > /opt/bw-gpu-info.txt

# provenance: what this container actually is
/opt/grader-venv/bin/python - <<'PY' > /opt/bw-ce-provenance.json
import json, subprocess, os
def sh(c):
    try: return subprocess.run(c, shell=True, capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception as e: return f"ERR {e}"
print(json.dumps({
  "nvidia_smi": sh("nvidia-smi --query-gpu=name,compute_cap,driver_version,memory.total,pci.bus_id --format=csv,noheader"),
  "cuda_driver_version": sh("nvidia-smi | grep -o 'CUDA Version: [0-9.]*'"),
  "nvcc": sh("nvcc --version | tail -2"),
  "cudnn": sh("dpkg-query -W -f='${Package}=${Version}\\n' 'libcudnn9*'"),
  "cudnn_frontend": sh("cat /opt/bw-setup/cudnn-frontend.sha"),
  "cutlass": sh("git -C /opt/cutlass rev-parse HEAD"),
  "uv": sh("uv --version"),
  "compute_eval_sha": sh("cat /opt/compute-eval-src/.bw-pinned-sha"),
  "grader_venv": sh("uv pip freeze --python /opt/grader-venv/bin/python"),
  "python": sh("/opt/grader-venv/bin/python --version"),
  "os": sh(". /etc/os-release; echo $PRETTY_NAME"),
  "kernel": sh("uname -r"),
  "cpu": sh("nproc") + " vCPU, " + sh("grep -m1 'model name' /proc/cpuinfo | cut -d: -f2"),
  "mem": sh("free -g | awk '/Mem:/{print $2\" GiB\"}'"),
  "image_hint": os.environ.get("NV_CUDA_LIB_VERSION", "") + " " + os.environ.get("NVIDIA_REQUIRE_CUDA", ""),
}, indent=1))
PY
cat /opt/bw-ce-provenance.json | head -12
echo "== setup complete"
