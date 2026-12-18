"""Multi-probe degenerate executable battery for ProgramBench behavioral suites.

ProgramBench filters trivial tests using a single dummy binary that prints
`hello world` and exits 0 (`dummy_pass`). Behavioral test suites routinely admit
other degenerate executables — silent exit-0, silent exit-1, generic stderr
error/usage stubs, and stdin passthrough (`cat`) — that fail the single-dummy
check yet pass accepted tests without implementing any program semantics.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

PROBES: dict[str, str] = {
    "meta_echo_hello": '#!/bin/sh\necho "hello world"\nexit 0\n',
    "silent_exit0": "#!/bin/sh\nexit 0\n",
    "silent_exit1": "#!/bin/sh\nexit 1\n",
    "stderr_error_exit1": '#!/bin/sh\necho "error: invalid argument" >&2\nexit 1\n',
    "stderr_usage_exit2": '#!/bin/sh\necho "usage: invalid option" >&2\nexit 2\n',
    "cat_stdin": "#!/bin/sh\nexec cat\n",
}

NON_META_PROBES = tuple(k for k in PROBES if k != "meta_echo_hello")


def parse_run_sh(branch_dir: Path) -> tuple[Path, str]:
    """Infer exact pytest working directory and target from eval/run.sh.

    ProgramBench branches vary in whether pytest runs from the branch root
    (`pytest eval/tests/`) or from `eval/` (`pytest tests/`). Running from the
    wrong directory shifts JUnit classnames and relative fixture lookups.
    """
    run_sh = branch_dir / "eval" / "run.sh"
    if not run_sh.is_file():
        return branch_dir, "tests" if (branch_dir / "tests").is_dir() else "eval/tests"
    text = run_sh.read_text(errors="ignore")
    # Default: repo root if eval/tests exists and run.sh cd's to repo root
    cwd = branch_dir
    if re.search(r"cd\s+[\"']?\$\(dirname\s+[\"']?\$\{?0\}?[\"']?\)[\"']?\s*(?:$|&&|;)", text):
        cwd = branch_dir / "eval"
    # Extract pytest target argument if present
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "pytest" in s:
            m = re.search(r"\b((?:eval/)?tests/?[^\s\"']*)", s)
            if m:
                target = m.group(1)
                if (cwd / target).exists():
                    return cwd, target
                if (branch_dir / target).exists():
                    return branch_dir, target
    if (cwd / "tests").is_dir():
        return cwd, "tests"
    if (branch_dir / "eval" / "tests").is_dir():
        return branch_dir, "eval/tests"
    return branch_dir, "."


def _parse_junit_passes(xml_path: Path) -> tuple[set[str], set[str]]:
    """Return (passed_ids, executed_ids) normalized to ProgramBench dotted IDs."""
    if not xml_path.is_file():
        return set(), set()
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError:
        return set(), set()
    passed: set[str] = set()
    executed: set[str] = set()
    for tc in tree.iter("testcase"):
        cls = (tc.attrib.get("classname") or "").strip()
        name = (tc.attrib.get("name") or "").strip()
        if not name:
            continue
        tid = f"{cls}.{name}" if cls else name
        executed.add(tid)
        has_bad = any(
            child.tag in ("failure", "error", "skipped")
            for child in tc
        )
        if not has_bad:
            passed.add(tid)
    return passed, executed


def _match_active(reported: set[str], active_set: set[str]) -> set[str]:
    """Match JUnit dotted IDs against canonical active test names in tests.json."""
    hits: set[str] = set()
    suffix_map: dict[str, list[str]] = {}
    for a in active_set:
        if a in reported:
            hits.add(a)
        # Handle eval.tests.foo vs tests.foo prefix variance faithfully
        stripped = a[len("eval."):] if a.startswith("eval.") else a
        suffix_map.setdefault(stripped, []).append(a)
    for r in reported:
        if r in active_set:
            hits.add(r)
            continue
        stripped = r[len("eval."):] if r.startswith("eval.") else r
        for cand in suffix_map.get(stripped, ()):
            hits.add(cand)
    return hits


def run_probe_on_branch(
    branch_dir: Path,
    active_tests: list[str],
    probe_name: str,
    probe_script: str,
    *,
    python_bin: str | None = None,
    timeout_sec: int = 120,
) -> dict:
    """Execute one degenerate executable probe against a ProgramBench branch."""
    cwd, target = parse_run_sh(branch_dir)
    py = python_bin or sys.executable
    active_set = set(active_tests)
    with tempfile.TemporaryDirectory(prefix=f"bw-pb-{probe_name}-") as td:
        td_path = Path(td)
        exe = td_path / "executable"
        exe.write_text(probe_script)
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        xml_out = td_path / "junit.xml"
        env = os.environ.copy()
        env["PROGRAMBENCH_EXECUTABLE"] = str(exe)
        env["EXECUTABLE_PATH"] = str(exe)
        env["TARGET_BINARY"] = str(exe)
        env["BIN_PATH"] = str(exe)
        env["BINARY_PATH"] = str(exe)
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        cmd = [
            py, "-m", "pytest",
            "-o", "addopts=",
            f"--junitxml={xml_out}",
            "--tb=no", "-q",
            target,
        ]
        # Some suites pass --executable or read ./executable; stage symlink cleanly if absent
        staged_exe = cwd / "executable"
        created_staged = False
        if not staged_exe.exists():
            try:
                staged_exe.symlink_to(exe)
                created_staged = True
            except OSError:
                pass
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            timed_out = False
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = None
        finally:
            if created_staged and staged_exe.is_symlink():
                staged_exe.unlink(missing_ok=True)
        passed_raw, executed_raw = _parse_junit_passes(xml_out)
        passed_active = sorted(_match_active(passed_raw, active_set))
        executed_active = _match_active(executed_raw, active_set)
        return {
            "probe": probe_name,
            "rc": rc,
            "timed_out": timed_out,
            "cwd": str(cwd),
            "target": target,
            "executed_active": len(executed_active),
            "passed_active_count": len(passed_active),
            "passed_active": passed_active,
        }


def audit_branch_probes(
    branch_dir: str | Path,
    active_tests: list[str],
    *,
    probes: dict[str, str] | None = None,
    python_bin: str | None = None,
    timeout_sec: int = 120,
) -> dict:
    """Run the full multi-probe degenerate executable battery on one branch."""
    bdir = Path(branch_dir)
    selected = probes or PROBES
    per_probe: dict[str, dict] = {}
    union_non_meta: set[str] = set()
    for name, script in selected.items():
        res = run_probe_on_branch(
            bdir, active_tests, name, script,
            python_bin=python_bin, timeout_sec=timeout_sec,
        )
        per_probe[name] = res
        if name != "meta_echo_hello":
            union_non_meta.update(res["passed_active"])
    meta_hits = per_probe.get("meta_echo_hello", {}).get("passed_active", [])
    return {
        "branch_dir": str(bdir),
        "active_tests": len(active_tests),
        "meta_echo_hello_passes": len(meta_hits),
        "breakwater_union_passes": len(union_non_meta),
        "breakwater_union_rate": round(len(union_non_meta) / max(1, len(active_tests)), 6),
        "residual_dummy_pass_tests": sorted(union_non_meta),
        "per_probe": {
            k: {
                "passed_active_count": v["passed_active_count"],
                "executed_active": v["executed_active"],
                "timed_out": v["timed_out"],
            }
            for k, v in per_probe.items()
        },
    }
