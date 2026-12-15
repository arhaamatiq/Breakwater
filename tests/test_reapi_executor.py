"""End-to-end tests for Breakwater's Rust/Tokio REAPI v2 execution backend."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time

import pytest

from breakwater.core import reapi, runner, storage


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def reapi_server(tmp_path, monkeypatch):
    binary = reapi.find_binary()
    if binary is None:
        pytest.skip("breakwater-exec binary not built")
    port = _free_port()
    endpoint = f"127.0.0.1:{port}"
    proc = subprocess.Popen(
        [
            binary,
            "serve",
            "--listen",
            endpoint,
            "--metrics-listen",
            "none",
            "--cache-dir",
            str(tmp_path / "cache"),
            "--scratch-dir",
            str(tmp_path / "scratch"),
            "--workers",
            "4",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.time() + 10.0
    cli = reapi.ReapiClient(endpoint, "test")
    while time.time() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise RuntimeError(f"breakwater-exec exited early: {err.decode()}")
        try:
            caps = cli.get_capabilities(timeout=1.0)
            if caps["exec_enabled"]:
                break
        except Exception:
            time.sleep(0.05)
    else:
        proc.terminate()
        raise RuntimeError("breakwater-exec did not become ready")

    import dataclasses
    new_cfg = dataclasses.replace(
        runner.CFG, reapi_endpoint=endpoint, reapi_instance="test", reapi_cache_solve=True
    )
    monkeypatch.setattr(runner, "CFG", new_cfg)
    monkeypatch.setattr(reapi, "CFG", new_cfg)
    storage.configure(f"file://{tmp_path / 'artifacts'}")
    reapi.reset_stats()
    try:
        yield endpoint
    finally:
        cli.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        storage.configure(None)


def test_reapi_output_parity_and_solve_caching(reapi_server):
    trial = {
        "trial_id": "parity/reverse/0",
        "experiment_id": "reapi-test",
        "task_id": "reverse_string",
        "attempts": 1,
        "spec": {"solution": "oracle", "mode": "full"},
    }
    sub_res = runner.run_trial(trial, executor="subprocess")
    re1 = runner.run_trial(trial, executor="reapi")
    re2 = runner.run_trial({**trial, "trial_id": "parity/reverse/1"}, executor="reapi")

    assert re1["outcome"] == sub_res["outcome"] == "pass"
    assert re1["detail"] == sub_res["detail"]
    assert re2["detail"] == sub_res["detail"]

    # First run solves + verifies (0 cache hits); second run reuses cached solve
    # while still executing verify fresh (exactly 1 cache hit).
    meta1 = json.loads(storage.get_bytes("reapi-test/parity_reverse_0/attempt-1/meta.json"))
    meta2 = json.loads(storage.get_bytes("reapi-test/parity_reverse_1/attempt-1/meta.json"))
    assert meta1["solve_cached"] is False
    assert meta2["solve_cached"] is True
    assert reapi.stats()["cache_hits"] == 1


def test_reapi_never_hides_verifier_nondeterminism(reapi_server):
    """flaky_timing rejects ~35% of identical reference outputs at random.
    Verify phases MUST bypass the Action Cache so flakiness is always observed."""
    outcomes = set()
    for i in range(25):
        r = runner.run_trial(
            {
                "trial_id": f"flaky/{i}",
                "experiment_id": "reapi-flaky",
                "task_id": "flaky_timing",
                "attempts": 1,
                "spec": {"solution": "oracle", "mode": "full"},
            },
            executor="reapi",
        )
        outcomes.add(r["outcome"])
        if len(outcomes) > 1:
            break
    assert outcomes == {"pass", "fail"}, f"expected mixed outcomes on flaky_timing, got {outcomes}"


def test_reapi_cache_invalidation_on_env_change(reapi_server):
    """Changing environment variables must change the Command digest and never serve stale outputs."""
    task = {
        "cases": [{"input": 1, "expected": "alpha"}],
        "oracle": "import os\ndef solve(inp):\n    return os.environ.get('TAG', 'unset')\n",
        "verifier": "def check(inp, out, expected):\n    return out == expected, str(out)\n",
    }
    r1 = runner.run_trial(
        {
            "trial_id": "env/1",
            "experiment_id": "reapi-env",
            "task_id": "env_task",
            "attempts": 1,
            "spec": {"solution": "oracle", "env": {"TAG": "alpha"}, "task_blob": task},
        },
        executor="reapi",
    )
    r2 = runner.run_trial(
        {
            "trial_id": "env/2",
            "experiment_id": "reapi-env",
            "task_id": "env_task",
            "attempts": 1,
            "spec": {"solution": "oracle", "env": {"TAG": "beta"}, "task_blob": task},
        },
        executor="reapi",
    )
    assert r1["outcome"] == "pass"
    assert r2["outcome"] == "fail"
    assert r1["detail"]["outputs"][0]["output"] == "alpha"
    assert r2["detail"]["outputs"][0]["output"] == "beta"
