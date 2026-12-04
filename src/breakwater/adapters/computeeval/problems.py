"""Pinned ComputeEval inputs, problem loading, and trial construction.

Pins (recorded in every report):
  harness repo   github.com/NVIDIA/compute-eval @ UPSTREAM_SHA (tag 2026.2.1)
  dataset        huggingface.co/datasets/nvidia/compute-eval @ DATASET_REV,
                 data/problems.jsonl = release 2026-2 (591 problems)
  image          nvidia/cuda:13.1.0-devel-ubuntu24.04 (docker/Dockerfile.eval base)
                 + the Dockerfile.eval layers replayed by deploy/computeeval/pod_setup.sh
  GPU            recorded per trial from nvidia-smi (target: RTX 4090, sm_89)
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

UPSTREAM_REPO = "https://github.com/NVIDIA/compute-eval.git"
UPSTREAM_SHA = "0970b85c86b5415f9571b69e3b0c92a877b0436a"
UPSTREAM_TAG = "2026.2.1"
DATASET_REPO = "nvidia/compute-eval"
DATASET_REV = "60301f090273ee64967105ebb2eb5bad0aed3595"
RELEASE = "2026-2"
PROBLEMS_SHA256 = "323970eaecb8d0a4d934bae781641748b75592630c3abe2fe89cb6d415985fb6"
BASE_IMAGE = "nvidia/cuda:13.1.0-devel-ubuntu24.04"
BASE_IMAGE_DIGEST = "sha256:7f32ae6e575abb29f2dacf6c75fe94a262bb48dcc5196ac833ced59d9fde8107"
GPU_CC = (8, 9)          # RTX 4090
RUNTIME_TAG = f"ce1-{UPSTREAM_SHA[:7]}"   # in every trial id; bump on verdict-affecting change

DEFAULT_PROBLEMS = Path(os.environ.get(
    "BW_CE_PROBLEMS", Path(__file__).resolve().parents[4] / "external/compute-eval-data/data/problems.jsonl"))


def sha12(obj) -> str:
    data = obj if isinstance(obj, bytes) else json.dumps(obj, sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()[:12]


def load_problems(path: Path = DEFAULT_PROBLEMS, verify: bool = True) -> list[dict]:
    raw = Path(path).read_bytes()
    if verify and hashlib.sha256(raw).hexdigest() != PROBLEMS_SHA256:
        raise SystemExit(f"{path}: sha256 does not match the pinned release {RELEASE} "
                         f"({PROBLEMS_SHA256[:12]}...): refusing to audit an unpinned dataset")
    return [json.loads(line, strict=False) for line in raw.decode().splitlines() if line.strip()]


def why_not_runnable(p: dict, cc=GPU_CC) -> str | None:
    """None if this GPU/host can grade the problem; else the reason (mirrors
    upstream _validate_cc + what this pod installs)."""
    if p["type"] != "cuda_cpp":
        return "cuda_python (CUDA-Python venv not installed on the audit host)"
    req = p.get("compute_capability")
    if req is not None:
        maj, _, mnr = str(req).partition(".")
        if (int(maj), int(mnr or 0)) > cc:
            return f"needs compute capability {req} (GPU is {cc[0]}.{cc[1]})"
    if p.get("requires_datacenter_gpu"):
        return "requires a datacenter GPU"
    return None


def solution_files(p: dict) -> list[dict]:
    return [{"path": f["path"], "content": f["content"]} for f in p["baseline_solution"]["files"]]


def task_blob(problem: dict, problem_digest: str) -> dict:
    """Breakwater task dict (trial spec 'task_blob'): small; the problem itself
    travels as a content-addressed blob."""
    return {"runtime": "computeeval", "problem_blob": problem_digest,
            "ce_task_id": problem["task_id"], "group": problem["group"],
            "source": {"benchmark": "compute-eval", "release": RELEASE,
                       "dataset_rev": DATASET_REV, "upstream_sha": UPSTREAM_SHA,
                       "task_id": problem["task_id"]}}


def bw_task_id(ce_task_id: str) -> str:
    return "ce_" + ce_task_id.replace("/", "_")


def trial_id(kind: str, problem: dict, files: list[dict], sanitizer: str, rep: int,
             extra: str = "") -> str:
    """Content-addressed: same problem bytes + solution bytes + sanitizer + rep
    -> same trial id, so reruns reuse ledger rows instead of re-grading."""
    san = sanitizer.replace(",", "+") if sanitizer and sanitizer != "none" else "nosan"
    return (f"{RUNTIME_TAG}/{kind}/{problem['task_id'].replace('/', '_')}/p{sha12(problem)}/"
            f"s{sha12(files)}/{san}{('/' + extra) if extra else ''}/r{rep}")
