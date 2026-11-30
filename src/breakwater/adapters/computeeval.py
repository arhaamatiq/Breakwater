"""ComputeEval runtime: grade one CUDA solution with the upstream grader.

The worker that runs this is inside the GPU container (the evaluation image,
NVIDIA container runtime, one RTX 4090). Each trial runs the pinned upstream
grader in its own process (computeeval/grade.py under the grader venv), so a
crashing or hanging solution cannot take the worker down, and a worker
SIGTERM kills it (runner._track).

Trial spec (all optional except task_blob):
  solution_files  [{path, content}]  default: the problem's reference solution
  problem_blob    digest of a modified problem (perturbed hidden test); default
                  the task's own problem
  sanitizer       "none" (default, = upstream default) | tool list | "all"
  d2h_dump        true: oracle build that records every device->host copy
  label           free text echoed into the result (mutant id, variant id)
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import tempfile
import time
import zlib
from pathlib import Path

from .. import runner, storage, tracing
from . import base

GRADER_PY = os.environ.get("BW_CE_GRADER_PYTHON", "/opt/grader-venv/bin/python")
_HERE = Path(__file__).resolve().parent.parent / "computeeval"
GRADE_SCRIPT = _HERE / "grade.py"
D2H_HEADER = _HERE / "bw_d2h_dump.h"
_problem_cache: dict[str, dict] = {}
D2H_FULL_BYTES = 256 << 10      # copies up to this size are kept whole; larger ones sampled


def pack_d2h(raw: bytes) -> bytes:
    """Transcript -> manifest line (len + sha256 of every copy, sampling stride)
    + framed data. Copies over D2H_FULL_BYTES keep every stride-th 4-byte word,
    so a 40 MB read-back costs ~256 KB, and equality is still exact via the sha."""
    man, parts, i = [], [], 0
    while i + 8 <= len(raw):
        n = int.from_bytes(raw[i:i + 8], "little")
        r = raw[i + 8:i + 8 + n]
        i += 8 + n
        stride = 1
        if len(r) > D2H_FULL_BYTES:
            stride = -(-(len(r) // 4) // (D2H_FULL_BYTES // 4))
            mv = memoryview(r)
            r_s = b"".join(mv[j:j + 4] for j in range(0, len(r) - 3, 4 * stride))
        else:
            r_s = r
        man.append({"len": n, "sha": hashlib.sha256(raw[i - n:i]).hexdigest()[:20], "stride": stride})
        parts.append(len(r_s).to_bytes(8, "little") + r_s)
    return json.dumps(man).encode() + b"\n" + b"".join(parts)


def _problem(digest: str) -> dict:
    if digest not in _problem_cache:
        _problem_cache[digest] = json.loads(storage.get_blob(digest))
    return _problem_cache[digest]


def _grader_timeout(problem: dict, sanitizer: str) -> float:
    t = float(problem.get("timeout_seconds") or 60.0)
    n_tools = 0 if sanitizer in ("", "none") else (4 if sanitizer == "all" else len(sanitizer.split(",")))
    return 2 * t + n_tools * max(t, 300.0) + (t if n_tools else 0) + 180.0


def _tail(s: str | None, n: int = 3000) -> str | None:
    return None if s is None else s[-n:]


class ComputeEvalRuntime:
    def run_trial(self, trial: dict, task: dict) -> dict:
        spec = trial.get("spec") or {}
        problem = _problem(spec.get("problem_blob") or task["problem_blob"])
        files = spec.get("solution_files") or [
            {"path": f["path"], "content": f["content"]} for f in problem["baseline_solution"]["files"]]
        sanitizer = spec.get("sanitizer") or "none"
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="bw-ce-") as d:
            inp = {"problem": problem, "solution_files": files, "sanitizer_mode": sanitizer,
                   "check_source_references": True}
            if spec.get("d2h_dump"):
                inp["d2h_dump"] = {"header": str(D2H_HEADER), "path": os.path.join(d, "d2h.bin")}
            ip, op = os.path.join(d, "in.json"), os.path.join(d, "out.json")
            Path(ip).write_text(json.dumps(inp))
            try:
                proc = subprocess.Popen([GRADER_PY, "-I", str(GRADE_SCRIPT), ip, op],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, start_new_session=True)
            except OSError as e:
                raise runner.TrialExecutionError(f"computeeval: cannot start grader: {e}") from e
            runner._track(proc)
            try:
                log, _ = proc.communicate(timeout=_grader_timeout(problem, sanitizer))
            except subprocess.TimeoutExpired as e:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
                raise runner.TrialExecutionError("computeeval: grader process timed out") from e
            finally:
                runner._untrack(proc)
            if proc.returncode != 0 or not os.path.exists(op):
                raise runner.TrialExecutionError(
                    f"computeeval: grader exit={proc.returncode}: {log[-800:]!r}")
            out = json.loads(Path(op).read_text())
            d2h = None
            if spec.get("d2h_dump"):
                dp = inp["d2h_dump"]["path"]
                raw = Path(dp).read_bytes() if os.path.exists(dp) else b""
                d2h = {"bytes": len(raw), "records": out.get("d2h_records"),
                       "blob": storage.put_blob(zlib.compress(pack_d2h(raw), 1)) if raw else None}
        exec_ms = (time.monotonic() - t0) * 1000.0

        prefix = (f"{trial['experiment_id']}/{trial['trial_id'].replace('/', '_')}"
                  f"/attempt-{trial.get('attempts', 0)}")
        uploads = {"graded.json": json.dumps(out).encode(), "grader.log": log or b""}
        with tracing.span("artifacts.store", {"bw.trial_id": trial["trial_id"]}):
            artifacts = [storage.put_bytes(f"{prefix}/{k}", v) for k, v in uploads.items()]
        san = out.get("sanitizer")
        detail = {
            "passed": out["passed"], "skipped": out["skipped"], "phase": out["phase"],
            "commands": out["commands"], "env": out["env"], "wall_s": out["wall_s"],
            "build_tail": _tail(out.get("build_output")), "test_tail": _tail(out.get("test_output")),
            "sanitizer": None if san is None else {
                "status": san.get("status"), "reason": san.get("reason"),
                "tools": [{"tool": t["tool"], "status": t["status"], "reason": t.get("reason"),
                           "return_code": t["return_code"], "timed_out": t["timed_out"],
                           "wall_seconds": t["wall_seconds"],
                           "log_tail": (t.get("raw_log") or "")[-2500:]}
                          for t in san.get("tool_results", [])]},
            "d2h": d2h, "label": spec.get("label"),
            "cases": [{"case": 0, "ok": bool(out["passed"]), "detail": out["phase"]}],
        }
        return {"outcome": "pass" if out["passed"] else "fail", "detail": detail,
                "exec_ms": exec_ms, "artifacts": artifacts}


base.register_runtime("computeeval", ComputeEvalRuntime())
