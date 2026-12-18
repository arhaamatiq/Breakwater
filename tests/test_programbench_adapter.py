"""ProgramBench adapter tests: contract conformance, dataset survey, multi-probe
degenerate executable battery, and published leaderboard reconciliation."""
import json
import textwrap

from breakwater import adapters
from breakwater.adapters.check import check
from breakwater.adapters.programbench import BENCHMARK, audit_utils, probes


def _make_task(root, tid="demo__tool.1234567", branches=None):
    tdir = root / tid
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "task.yaml").write_text(
        "repository: demo/tool\ncommit: 1234567890\nlanguage: rust\ndifficulty: medium\n"
    )
    if branches is None:
        branches = {
            "aaaa1111bbbb": {
                "ignored": False,
                "ignore_reason": "",
                "tests": [
                    "eval.tests.test_cli.test_ok",
                    "eval.tests.test_cli.test_invalid_flag_exits_nonzero",
                    "eval.tests.test_cli.test_echo_cat_pass",
                    "eval.tests.test_cli.test_bad_dummy",
                ],
                "ignored_tests": [
                    {"name": "eval.tests.test_cli.test_bad_dummy", "reasons": [{"id": "dummy_pass"}]}
                ],
            }
        }
    (tdir / "tests.json").write_text(json.dumps({"branches": branches}, indent=2))
    return tdir


def test_programbench_adapter_registered_and_conforms(tmp_path):
    _make_task(tmp_path)
    assert "programbench" in adapters.names()
    assert adapters.get("programbench") is BENCHMARK
    assert check(BENCHMARK, source=str(tmp_path)) == []
    tasks = BENCHMARK.load(str(tmp_path))
    assert list(tasks) == ["pb_demo__tool.1234567"]
    t = tasks["pb_demo__tool.1234567"]
    assert t["runtime"] == "programbench"
    assert len(t["cases"]) == 3
    assert len(t["probe_solutions"]) == len(probes.PROBES)


def test_survey_detects_zero_active_branches_malformed_ids_and_panic_tests(tmp_path):
    _make_task(tmp_path, "org__proj.abcdef0", branches={
        "b_empty": {"ignored": False, "ignore_reason": "", "tests": [], "ignored_tests": []},
        "b_all_ign": {
            "ignored": False, "ignore_reason": "",
            "tests": ["tests.test_a.test_x"],
            "ignored_tests": [{"name": "tests.test_a.test_x", "reasons": [{"id": "gold_fail"}]}],
        },
        "b_real": {
            "ignored": False, "ignore_reason": "",
            "tests": [
                "gw15.test_crash",
                "pytest.internal",
                "eval.tests.test_err.test_negative_input_panics",
                "eval.tests.test_ok.test_valid",
            ],
            "ignored_tests": [],
        },
    })
    rep = audit_utils.survey_dataset(tmp_path)
    assert rep["totals"]["tasks"] == 1
    assert rep["totals"]["zero_active_branches_empty"] == 1
    assert rep["totals"]["zero_active_branches_all_ignored"] == 1
    assert rep["totals"]["malformed_test_ids"] == 2
    assert rep["totals"]["panic_named_active_tests"] == 1
    kinds = {m["kind"] for m in rep["malformed_test_ids"]}
    assert kinds == {"crashed_xdist_worker", "pytest_internal"}


def test_multi_probe_catches_residual_dummy_pass_missed_by_meta_echo(tmp_path):
    # Synthetic ProgramBench branch where meta_echo_hello passes 0/3 tests,
    # silent_exit1 passes the error-code test, and cat_stdin passes the substring test.
    branch = tmp_path / "branch1"
    (branch / "eval" / "tests").mkdir(parents=True)
    (branch / "eval" / "run.sh").write_text("#!/bin/sh\ncd \"$(dirname \"$(dirname \"$0\")\")\"\npytest eval/tests/\n")
    (branch / "eval" / "tests" / "test_cli.py").write_text(textwrap.dedent("""
        import os, subprocess

        EXE = os.environ["PROGRAMBENCH_EXECUTABLE"]

        def test_real_semantic():
            r = subprocess.run([EXE, "--sum", "2", "3"], capture_output=True, text=True)
            assert r.returncode == 0 and r.stdout.strip() == "5"

        def test_invalid_flag_exits_nonzero():
            r = subprocess.run([EXE, "--bad-flag"], capture_output=True, text=True)
            assert r.returncode != 0

        def test_substring_echo():
            r = subprocess.run([EXE], input="alpha,beta\\n", capture_output=True, text=True)
            assert r.returncode == 0 and "alpha" in r.stdout
    """))
    active = [
        "eval.tests.test_cli.test_real_semantic",
        "eval.tests.test_cli.test_invalid_flag_exits_nonzero",
        "eval.tests.test_cli.test_substring_echo",
    ]
    res = probes.audit_branch_probes(branch, active, timeout_sec=30)
    assert res["meta_echo_hello_passes"] == 0
    assert res["breakwater_union_passes"] == 2
    assert set(res["residual_dummy_pass_tests"]) == {
        "eval.tests.test_cli.test_invalid_flag_exits_nonzero",
        "eval.tests.test_cli.test_substring_echo",
    }


def test_leaderboard_audit_detects_denominator_inflation_and_threshold_flip(tmp_path):
    tasks_dir = tmp_path / "tasks"
    _make_task(tasks_dir, "org__t1.1111111", branches={
        "b1": {
            "ignored": False,
            "ignore_reason": "",
            "tests": [f"tests.t.test_{i}" for i in range(20)] + ["tests.t.test_ignored"],
            "ignored_tests": [{"name": "tests.t.test_ignored", "reasons": [{"id": "gold_fail"}]}],
        }
    })
    subs = tmp_path / "subs" / "submissions" / "model_alpha" / "_stats"
    subs.mkdir(parents=True)
    # Submission ran only 18 of 20 active tests (all 18 pass -> published 100%, canonical 90%)
    # plus leaked 1 ignored test -> Near-Resolved (>=95%) threshold flip!
    score = {
        "org__t1.1111111": {
            **{f"b1/tests.t.test_{i}": True for i in range(18)},
            "b1/tests.t.test_ignored": True,
        }
    }
    (subs / "score.json").write_text(json.dumps(score))

    rep = audit_utils.audit_leaderboard(tasks_dir, tmp_path / "subs")
    assert rep["models_audited"] == 1
    assert rep["total_threshold_flips"] == 1
    m = rep["models"][0]
    assert m["published_near_resolved"] == 1
    assert m["canonical_near_resolved"] == 0
    assert m["missing_active_tests"] == 2
    assert m["ignored_tests_still_scored"] == 1
    assert m["threshold_flips"][0]["direction"] == "dropped_below_95"
