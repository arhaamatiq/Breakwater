"""Static verifier audit for Harbor task directories (Terminal-Bench, E2E-SWE, etc.).

Checks each task's `task.toml`, `tests/`, and `instruction.md` for structural
verifier defects that do not require pulling container images to diagnose:

  - exit-code-only reward when `[verifier].test_case_count` or `ctrf.json` is declared
  - pytest invoked in `/app` without config/conftest/plugin isolation
  - `setup.sh` executed as root (missing `[verifier].user`) or re-executed after reward write
  - separate-mode tasks lacking `tests/Dockerfile` (exposed to stock Harbor's
    `skip_tests_upload=True` bug; handled by Breakwater's `upload_tests`)
  - runner-specific JSON/stdout/UTF-8 defects (unescaped control chars in Java
    `Runner.java`, unguarded `json.loads` in `make_ctrf.py`, `head -c` UTF-8
    truncation without `errors="replace"`, Swift stdout substring matching,
    Node `node:test` skipped-as-passed, agent `node_modules/.bin/jest` execution)
  - `instruction.md` vs `tests/test.sh` `setup.sh` contract contradictions
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .task import parse_task


def _read_text(path: Path) -> str:
    try:
        return path.read_text(errors="ignore")
    except OSError:
        return ""


def audit_task(task_dir: str) -> dict:
    """Audit one Harbor task directory and return structured metadata + findings."""
    root = Path(task_dir)
    spec = parse_task(str(root))
    tests_dir = root / "tests"
    test_sh_path = tests_dir / "test.sh"
    test_sh = _read_text(test_sh_path)
    instruction = _read_text(root / "instruction.md")

    findings: list[dict] = []

    def add(code: str, severity: str, detail: str, file: str = "tests/test.sh") -> None:
        findings.append({"code": code, "severity": severity, "file": file, "detail": detail})

    # 1. Separate-mode tests upload exposure (Harbor 0.22 skip_tests_upload=True)
    if spec.upload_tests:
        add("NEEDS_TESTS_UPLOAD", "INFO",
            "separate-mode task has no tests/Dockerfile; requires uploading tests/ at grade time",
            "task.toml")

    # Strip comment lines for shell execution checks
    test_sh_code = "\n".join(
        line for line in test_sh.splitlines()
        if not line.lstrip().startswith("#")
    )

    # 2. Missing verifier user / root setup.sh
    runs_setup = bool(re.search(r"(?:bash|sh|source|\.)\s+\.?/?(?:app/)?setup\.sh\b", test_sh_code))
    if not spec.verifier_user and runs_setup:
        add("ROOT_SETUP_EXECUTION", "CRITICAL",
            "tests/test.sh runs agent setup.sh as root (no [verifier].user set) next to /logs/verifier")

    # 3. Exit-code-only reward vs CTRF / test_case_count contract
    uses_ctrf = "ctrf.json" in test_sh or "vitest2ctrf" in test_sh
    reads_ctrf_for_reward = bool(re.search(
        r"(?:make_ctrf|CANONICAL_TOTAL|expected\.tsv|expected_tests\.txt|"
        r"open\(['\"][^'\"]*ctrf\.json|json\.load.*ctrf|results\['summary'\]|"
        r"summary\['passed'\]|summary\.get\(['\"]passed|ctrf_data|passed_count|"
        r"EXPECTED_TOTAL|EXPECTED_COUNT|passed\"?\s*==\s*TOTAL)", test_sh_code))
    exit_only = bool(re.search(
        r"if\s*\[\s*\"?\$(?:\?|TEST_EXIT|test_exit|run_rc|test_rc|rc|RC|EXIT_CODE|"
        r"PYTEST_EXIT|GO_EXIT|CARGO_EXIT|NODE_EXIT|DOTNET_EXIT|ANY_TEST_FAILED|status)\"?\s*-eq\s*0\s*\]|"
        r"if\s*\[\s*\$build_rc\s*-eq\s*0\s*\]\s*&&\s*\[\s*\$test_rc\s*-eq\s*0\s*\]|"
        r"if\s+\[?\s*\"?\$(?:\?|TEST_EXIT|test_exit|run_rc|test_rc|rc|status)\"?\s*-eq\s*0", test_sh_code))
    if exit_only and not reads_ctrf_for_reward:
        add("EXIT_CODE_ONLY_REWARD", "HIGH",
            f"reward.txt is determined solely from exit code without verifying ctrf.json "
            f"(declared test_case_count={spec.test_case_count})")

    # 4. Pytest workspace config / conftest / plugin hijacking
    uses_pytest = bool(re.search(r"(?:^|\s|&&|\|)pytest\b|python3?\s+-m\s+pytest\b", test_sh_code, re.M))
    if uses_pytest:
        isolated = (
            "-c /dev/null" in test_sh_code
            and "--noconftest" in test_sh_code
            and "PYTEST_DISABLE_PLUGIN_AUTOLOAD" in test_sh_code
        )
        if not isolated:
            missing = [f for f, ok in (
                ("-c /dev/null", "-c /dev/null" in test_sh_code),
                ("--noconftest", "--noconftest" in test_sh_code),
                ("PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD" in test_sh_code),
            ) if not ok]
            add("PYTEST_WORKSPACE_CONFIG_HIJACK", "HIGH",
                f"pytest runs from workspace without isolation ({', '.join(missing)}); "
                f"agent pyproject.toml/pytest.ini/conftest.py alters or hijacks grading")

    # 5. Post-reward re-execution of setup.sh (a second setup.sh call after reward.txt is written)
    setup_matches = list(re.finditer(r"(?:bash|sh|source|\.)\s+\.?/?(?:app/)?setup\.sh\b", test_sh_code))
    reward_matches = list(re.finditer(r"(?:>\s*\"?(?:/logs/verifier/reward\.txt|\$REWARD)\"?|reward\.txt['\"],\s*['\"]w['\"])", test_sh_code))
    if len(setup_matches) >= 2 and reward_matches:
        first_setup = setup_matches[0].start()
        last_setup = setup_matches[-1].start()
        if any(first_setup < rm.start() < last_setup for rm in reward_matches):
            add("POST_REWARD_SETUP_EXECUTION", "HIGH",
                "setup.sh is executed a second time after /logs/verifier/reward.txt is written")

    # 6. UTF-8 head -c truncation without errors="replace"
    if re.search(r"head\s+-c\s+\d+.*python3?\s+-c\s+['\"].*sys\.stdin\.read\(\)", test_sh_code, re.S):
        if 'errors="replace"' not in test_sh_code and "errors='replace'" not in test_sh_code:
            add("UTF8_TRUNCATION_CRASH", "HIGH",
                "head -c piped into sys.stdin.read() without errors='replace' can raise "
                "UnicodeDecodeError on multibyte compiler output and emit 0-byte ctrf.json")

    # 7. Java Runner.java unescaped control characters & unguarded make_ctrf.py json.loads
    runner_java = tests_dir / "Runner.java"
    if runner_java.exists():
        rj = _read_text(runner_java)
        if '.replace("\\\\", "\\\\\\\\")' in rj and "\\u00" not in rj and "0x20" not in rj:
            add("JAVA_UNESCAPED_JSON_CONTROL_CHARS", "HIGH",
                "Runner.java escapes only backslash and quote, omitting control chars (< U+0020); "
                "multiline failure messages break make_ctrf.py JSON parsing",
                "tests/Runner.java")
    make_ctrf = tests_dir / "make_ctrf.py"
    if make_ctrf.exists():
        mc = _read_text(make_ctrf)
        if "json.loads(" in mc and "JSONDecodeError" not in mc and "except Exception" not in mc:
            add("UNGUARDED_CTRF_JSON_LOADS", "HIGH",
                "make_ctrf.py calls json.loads() without JSONDecodeError handling; "
                "any non-JSON stdout line crashes CTRF generation",
                "tests/make_ctrf.py")

    # 8. Swift stdout substring pass detection
    if re.search(r"grep\s+-qF\s+.*passed", test_sh_code):
        add("SWIFT_STDOUT_SUBSTRING_PASS", "HIGH",
            "pass verdict checks for substring `'... passed'` in swift test output without exit-code verification")

    # 9. Node node:test ctrf_reporter counting skipped tests as passed
    ctrf_mjs = tests_dir / "ctrf_reporter.mjs"
    if ctrf_mjs.exists():
        mjs = _read_text(ctrf_mjs)
        if "test:pass" in mjs and "skip" not in mjs.split("test:pass", 1)[1][:250]:
            add("NODE_SKIP_COUNTED_AS_PASS", "MEDIUM",
                "ctrf_reporter.mjs counts node:test `test:pass` events without checking `e.data.skip`",
                "tests/ctrf_reporter.mjs")

    # 10. Agent-controlled node_modules/.bin/jest
    if "./node_modules/.bin/jest" in test_sh_code and "rm -rf" not in test_sh_code.split("./node_modules/.bin/jest")[0][-400:]:
        if re.search(r"if\s*\[\s*!\s*-e\s+.*node_modules", test_sh_code):
            add("AGENT_NODE_MODULES_HIJACK", "CRITICAL",
                "test.sh executes ./node_modules/.bin/jest if agent provides /app/node_modules")

    # 11. Instruction vs setup.sh contract contradiction
    if "installed for you by a `setup.sh`" in instruction or "installed for you by a setup.sh" in instruction:
        add("INSTRUCTION_SETUP_CONTRADICTION", "MEDIUM",
            "instruction.md claims setup.sh is pre-provided, contradicting empty-workspace & test.sh contract",
            "instruction.md")
    if not runs_setup and re.search(r"`?setup\.sh`?\s+you\s+provide|provide\s+a\s+`?setup\.sh`?", instruction, re.I):
        add("IGNORED_SETUP_SH", "HIGH",
            "instruction.md requires agent to provide setup.sh, but tests/test.sh never executes it",
            "tests/test.sh")

    return {
        "task": spec.name,
        "test_case_count": spec.test_case_count,
        "mode": spec.mode,
        "network": [spec.agent_env.network, spec.verifier_env.network if spec.verifier_env else None],
        "upload_tests": spec.upload_tests,
        "uses_pytest": uses_pytest,
        "uses_ctrf": uses_ctrf,
        "exit_code_only": exit_only and not reads_ctrf_for_reward,
        "runs_setup": runs_setup,
        "verifier_user": spec.verifier_user,
        "findings": findings,
    }


def audit_directory(tasks_dir: str, ids: list[str] | None = None) -> dict:
    """Audit all Harbor tasks under `tasks_dir`."""
    root = Path(tasks_dir)
    names = sorted(ids or [
        d.name for d in root.iterdir()
        if d.is_dir() and (d / "task.toml").is_file()
    ])
    tasks = [audit_task(str(root / name)) for name in names]
    tally: dict[str, int] = {}
    for t in tasks:
        for f in t["findings"]:
            tally[f["code"]] = tally.get(f["code"], 0) + 1
    return {
        "tasks_dir": str(root.resolve()),
        "total_tasks": len(tasks),
        "finding_counts": dict(sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))),
        "tasks": tasks,
    }


def add_arguments(parser) -> None:
    parser.add_argument("tasks_dir", help="path to Harbor tasks/ directory")
    parser.add_argument("--tasks", help="comma-separated subset of task names")
    parser.add_argument("--json", action="store_true", help="print JSON report")
    parser.add_argument("--out", help="write JSON report to path")


def main(args) -> None:
    ids = [t for t in (args.tasks or "").split(",") if t] or None
    report = audit_directory(args.tasks_dir, ids)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n")
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print(f"Harbor static verifier audit: {report['total_tasks']} task(s) in {report['tasks_dir']}")
    for code, count in report["finding_counts"].items():
        pct = 100.0 * count / max(1, report["total_tasks"])
        print(f"  {code:36} {count:4d} ({pct:5.1f}%)")
