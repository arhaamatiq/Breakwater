#!/usr/bin/env python3
"""Grade one ComputeEval solution with the upstream grader, in the GPU container.

Runs under the grader venv (upstream compute-eval installed from a pinned
commit), never under Breakwater's own interpreter, and imports nothing from
Breakwater. Usage:

    grade.py IN.json OUT.json

IN.json:  {"problem": <Problem JSON, as in problems.jsonl>,
           "solution_files": [{"path", "content"}, ...],
           "sanitizer_mode": "none" | "all" | "memcheck,racecheck,..." ,
           "check_source_references": true}
OUT.json: {"passed", "skipped", "phase", "build_output", "test_output",
           "sanitizer": {...} | null, "commands": [...], "env": {...}, "wall_s"}

What is upstream and what is not. The verdict comes from upstream's own
`SolutionEvaluator.evaluate_solutions` (validation, source-reference check,
workspace layout, build -> test, exit-code-or-timeout = failure, the opt-in
sanitizer gate, `passed`). Only the command runtime is ours, because this
process already is the container: upstream's PodmanEvaluator starts one
`podman run` per command and runs `podman exec <id> bash -c <command>` in a
/workspace bind mount; InImageEvaluator runs the same `bash -c <command>` in
the workspace directory, with the same timeout semantics (kill on expiry,
exit -1, "[TIMEOUT EXPIRED after N seconds]", timed_out=True) and the same
output shape (stdout + "\\n" + stderr, decoded strictly as UTF-8; a decode
error is "[EXEC ERROR: ...]" with exit -1). No profiler is configured, so as in
upstream Podman mode no GPU lock is taken and benchmarks are not run (no
problem in release 2026-2 uses custom timing, so none would run anyway).
"""
import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from compute_eval.data.data_model import FileSolution
from compute_eval.data.data_pack import ProblemDatapack
from compute_eval.evaluation.evaluators.base import SolutionEvaluator
from compute_eval.evaluation.sanitizer import parse_sanitizer_mode
from compute_eval.utils.eval_utils import parse_gpu_info, parse_semver

_CTK_VERSION = os.getenv("CTK_VERSION", "13.1.0")   # same default and meaning as upstream


def _become_subreaper() -> None:
    """Orphans of anything we start (compute-sanitizer's TreeLauncherSubreaper
    puts the target in its own process group) re-parent to us, not to init, so
    _kill_tree can find them. Linux only; harmless elsewhere."""
    with contextlib.suppress(Exception):
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)   # PR_SET_CHILD_SUBREAPER


def _descendants(root: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for d in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(d))
    out, todo = [], [root]
    while todo:
        for c in kids.get(todo.pop(), []):
            out.append(c)
            todo.append(c)
    return out


def _kill_tree(proc) -> None:
    """Everything this command started, whatever process group it moved to:
    the in-image equivalent of upstream's `podman kill <container>`."""
    with contextlib.suppress(Exception):
        os.killpg(proc.pid, signal.SIGKILL)
    for pid in _descendants(os.getpid()):
        with contextlib.suppress(Exception):
            os.kill(pid, signal.SIGKILL)


def _exec_with_timeout(command: str, workdir: Path, timeout_seconds: float | None):
    """podman_evaluator._exec_with_timeout, minus podman: (exit, output, timed_out)."""
    holder: dict = {}
    proc_box: dict = {}

    def run():
        try:
            proc = subprocess.Popen(["bash", "-c", command], cwd=workdir,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
            proc_box["p"] = proc
            stdout, stderr = proc.communicate()
            holder["exit_code"] = proc.returncode
            holder["output"] = stdout.decode("utf-8") + "\n" + stderr.decode("utf-8")
        except Exception as exc:   # includes UnicodeDecodeError, as upstream
            holder["exit_code"] = -1
            holder["output"] = f"[EXEC ERROR: {exc}]"

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout=timeout_seconds)
    if t.is_alive():
        p = proc_box.get("p")
        if p is not None:            # upstream: `podman kill <container>`
            _kill_tree(p)
        t.join(timeout=5)
        return -1, f"[TIMEOUT EXPIRED after {timeout_seconds} seconds]", True
    return holder.get("exit_code", -1), holder.get("output", "[no output]"), False


_SMI_RAW = {"line": None}
_GPU_CACHE = Path(os.environ.get("BW_CE_GPU_INFO_CACHE", "/opt/bw-gpu-info.txt"))


def _gpu_info():
    """Same query and parser as upstream's _get_gpu_info. Upstream asks once per
    evaluation run (module-level cache); this script runs once per trial, so the
    answer is cached on disk instead: dozens of concurrent `nvidia-smi` calls
    stall past their timeout on a busy GPU."""
    try:
        out = _GPU_CACHE.read_text()
    except OSError:
        r = subprocess.run(["nvidia-smi", "--query-gpu=compute_cap,name", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return None
        out = r.stdout
        with contextlib.suppress(OSError):
            tmp = _GPU_CACHE.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(out)
            os.replace(tmp, _GPU_CACHE)
    _SMI_RAW["line"] = out.strip()
    return parse_gpu_info(out)


class InImageEvaluator(SolutionEvaluator):
    """Upstream evaluator logic; commands run as PodmanEvaluator runs them."""

    def __init__(self, gpu_info):
        major, minor, _ = parse_semver(_CTK_VERSION) or (0, 0, 0)
        super().__init__(ctk_major=major, ctk_minor=minor, gpu_info=gpu_info,
                         base_dir=None, profiler=None)
        self.commands: list[dict] = []

    @classmethod
    def from_config(cls, problem, profiler):
        return cls(_gpu_info())

    def evaluator_runtime(self, workdir: Path):
        def _exec_fn(cmd: str, to_seconds: float, tag: str | None):
            t0 = time.monotonic()
            ec, out, timed_out = _exec_with_timeout(cmd, workdir, to_seconds)
            self.commands.append({"tag": tag, "command": cmd, "exit": ec, "timed_out": timed_out,
                                  "timeout_s": to_seconds,
                                  "seconds": round(time.monotonic() - t0, 3)})
            return ec, timed_out, out
        return _exec_fn

    def teardown(self) -> None:
        pass


def _phase(graded, commands) -> str:
    """Where the verdict was decided."""
    if graded.skipped:
        return "skipped"
    if not commands:
        out = (graded.build_output or "") + (graded.test_output or "")
        return "source_refs" if "required API" in out else "validation"
    last = commands[-1]
    tags = [c["tag"] for c in commands]
    if graded.passed:
        if graded.sanitizer_result is not None and graded.sanitizer_result.status.value == "invalid":
            return "sanitizer_invalid_passed"
        return "passed"
    if "test" not in tags:
        return "build"
    if graded.sanitizer_result is not None:
        return "sanitizer"
    return "test"


def _sanitizer_summary(sr):
    if sr is None:
        return None
    d = sr.model_dump(mode="json")
    for t in d.get("tool_results", []):
        t["target_output"] = (t.get("target_output") or "")[-4000:]
        t["raw_log"] = (t.get("raw_log") or "")[-20000:]
    d["post_test_output"] = (d.get("post_test_output") or "")[-4000:]
    return d


def _d2h_problem(pj: dict, d2h: dict) -> dict:
    """ORACLE builds only: force-include the device->host recorder and point it
    at a file. Never used for a graded verdict."""
    pj = dict(pj)
    hdr = shlex.quote(d2h["header"])
    pj["build_command"] = re.sub(r"\bnvcc\b", f"nvcc -include {hdr}", pj["build_command"] or "")
    pj["test_command"] = f"export BW_D2H_DUMP={shlex.quote(d2h['path'])}; " + pj["test_command"]
    return pj


def _d2h_records(path: str) -> int | None:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    n, i = 0, 0
    while i + 8 <= len(raw):
        i += 8 + int.from_bytes(raw[i:i + 8], "little")
        n += 1
    return n


def main(argv):
    _become_subreaper()
    inp = json.loads(Path(argv[1]).read_text())
    t0 = time.monotonic()
    d2h = inp.get("d2h_dump")
    # the same parser upstream applies to every problems.jsonl row
    problem = ProblemDatapack._adapter.validate_python(
        _d2h_problem(inp["problem"], d2h) if d2h else inp["problem"])
    solution = FileSolution(task_id=problem.task_id,
                            files=[{"path": f["path"], "content": f["content"]}
                                   for f in inp["solution_files"]])
    tools = parse_sanitizer_mode(inp.get("sanitizer_mode") or "none")
    ev = InImageEvaluator.from_config(problem, None)
    graded = ev.evaluate_solutions(problem, [solution],
                                   check_source_references=inp.get("check_source_references", True),
                                   sanitizer_tools=tools)[0]
    gi = ev._gpu_info
    out = {
        "passed": graded.passed, "skipped": graded.skipped,
        "phase": _phase(graded, ev.commands),
        "build_output": graded.build_output, "test_output": graded.test_output,
        "sanitizer": _sanitizer_summary(graded.sanitizer_result),
        "sanitizer_tools": [t.value for t in tools],
        "commands": ev.commands,
        "env": {"ctk_version": _CTK_VERSION, "nvidia_smi": _SMI_RAW["line"],
                "compute_capability": list(getattr(gi, "compute_capability", None) or ()),
                "is_datacenter_gpu": getattr(gi, "is_datacenter_gpu", None)},
        "wall_s": round(time.monotonic() - t0, 3),
        "d2h_records": _d2h_records(d2h["path"]) if d2h else None,
    }
    Path(argv[2]).write_text(json.dumps(out))
    for pid in _descendants(os.getpid()):       # nothing outlives the grading
        with contextlib.suppress(Exception):
            os.kill(pid, signal.SIGKILL)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
