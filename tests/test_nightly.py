"""Nightly audit logic without network, Docker or Postgres.

The upstream is a throwaway local git repository (two commits); the artifact
store is a temp directory; the verifier diff engine is replaced by a canned result.
What is pinned here: which tasks are picked, that an unchanged upstream does
nothing, that a failed night never moves state.json, and what the report says.
"""
import datetime as dt
import hashlib
import json
import os
import subprocess
import types

import pytest

from breakwater import cli
from breakwater.audit import nightly
from breakwater.core import storage
from breakwater.audit.nightly import (AuditFailed, Config, Detection, NightlyError, StateConflict, TaskChange)
from breakwater.core.storage import FileStore

NOW = dt.datetime(2026, 11, 3, 3, 0, 5, tzinfo=dt.timezone.utc)
DIGEST = "sha256:" + hashlib.sha256(b"bundle bytes").hexdigest()
QUIET = lambda *_a, **_k: None     # noqa: E731


# ---------------------------------------------------------------- fixtures

def git(repo, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


def write(repo, rel, text):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def upstream(tmp_path):
    """tasks/{alpha,beta,gamma,delta,zeta} at commit 1; commit 2 edits alpha's tests, beta's
    instruction only, delta's task.toml, deletes gamma, adds epsilon, touches tasks/README.md."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "uploadpack.allowFilter", "true")
    git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    write(repo, "tasks/README.md", "tasks v1\n")
    for t in ("alpha", "beta", "gamma", "delta", "zeta"):
        write(repo, f"tasks/{t}/task.toml", 'version = "1.0"\n')
        write(repo, f"tasks/{t}/instruction.md", f"solve {t}\n")
        write(repo, f"tasks/{t}/tests/test.sh", "exit 0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "one")
    base = git(repo, "rev-parse", "HEAD")
    write(repo, "tasks/README.md", "tasks v2\n")
    write(repo, "tasks/alpha/tests/test.sh", "exit 1\n")
    write(repo, "tasks/beta/instruction.md", "solve beta, but better\n")
    write(repo, "tasks/delta/task.toml", 'version = "1.1"\n')
    git(repo, "rm", "-rqf", "tasks/gamma")
    write(repo, "tasks/epsilon/task.toml", 'version = "1.0"\n')
    write(repo, "tasks/epsilon/tests/test.sh", "exit 0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "two")
    head = git(repo, "rev-parse", "HEAD")
    return types.SimpleNamespace(path=str(repo), url=f"file://{repo}", base=base, head=head)


@pytest.fixture
def store(tmp_path):
    return FileStore(tmp_path / "artifacts")


@pytest.fixture
def cas_store(tmp_path):
    """Verifier diff evidence bundles are read from the content-addressed store."""
    storage.configure(f"file://{tmp_path / 'cas'}")
    assert storage.put_blob(b"bundle bytes") == DIGEST
    yield DIGEST
    storage.configure(None)


def cfg_for(upstream, tmp_path, **kw):
    return Config(repo=upstream.url, workdir=str(tmp_path / "work"), wait_docker=0, now=NOW, **kw)


def seed_state(store, sha, **extra):
    nightly._put_json(store, nightly.STATE_KEY, {"version": 1, "last_audited_sha": sha, **extra})


def state_bytes(store):
    return store.get(nightly.STATE_KEY) if store.exists(nightly.STATE_KEY) else None


def arm(state):
    p = {"PASS": 2, "FAIL": 0, "ERROR": 0, "MIXED": 1}[state]
    return {"state": state, "n": 2, "pass": p, "fail": 2 - p if state in ("FAIL", "MIXED") else 0,
            "error": 2 if state == "ERROR" else 0, "outcomes": [], "error_kinds": [], "rewards": []}


def bundle(kind, label, klass, sev, expect, b, h, digest=DIGEST):
    return {"label": label, "kind": kind, "expect": expect, "bundle": digest, "meta": {},
            "class": klass, "severity": sev, "fisher_p": 1.0, "fisher_outcome": None,
            "deterministic": None, "base": arm(b), "head": arm(h), "checks_moved": [],
            "metric_shifts": {}, "wall_ratio": None}


def task_result(name, bundles, notes=()):
    return {"task": name, "base": {"commit": "a" * 40, "verifier_digest": "x"},
            "head": {"commit": "b" * 40, "verifier_digest": "y"}, "notes": list(notes),
            "check_inventory": {"base": 1, "head": 1, "removed": [], "added": []},
            "bundles": bundles}


def canned(tasks, skipped=()):
    return {"run_id": "td-test", "generated_at": "now",
            "base": {"ref": "base", "commit": "a" * 40}, "head": {"ref": "head", "commit": "b" * 40},
            "config": {"repeats": 2, "max_repeats": 5, "solve_from": "base", "network": None},
            "tasks": tasks, "nightly": {"requested": [t["task"] for t in tasks],
                                        "skipped": list(skipped)}}


def clean_result():
    return canned([
        task_result("alpha", [bundle("reference", "reference", "unchanged", "NONE", "pass", "PASS", "PASS"),
                              bundle("noop", "noop", "unchanged", "NONE", "fail", "FAIL", "FAIL")]),
        task_result("delta", [bundle("reference", "reference", "unchanged", "NONE", "pass", "PASS", "PASS")]),
    ])


def alert_result():
    """alpha's no-op now passes: the worst class there is."""
    return canned([
        task_result("alpha", [bundle("reference", "reference", "unchanged", "NONE", "pass", "PASS", "PASS"),
                              bundle("noop", "noop", "false_pass_introduced", "CRITICAL", "fail",
                                     "FAIL", "PASS")]),
        task_result("delta", [bundle("reference", "reference", "unchanged", "NONE", "pass", "PASS", "PASS")]),
    ])


# ---------------------------------------------------------------- upstream head

def test_resolve_head_reads_ls_remote(upstream):
    assert nightly.resolve_head(upstream.url, "main") == upstream.head
    with pytest.raises(NightlyError, match="cannot resolve|failed"):
        nightly.resolve_head(upstream.url, "no-such-branch")


def test_redact_hides_url_credentials():
    assert nightly._redact("https://user:tok@github.com/x/y") == "https://***@github.com/x/y"


# ---------------------------------------------------------------- changed-task detection

def test_list_changes_between_two_commits(upstream):
    got = {c.task: c for c in nightly.list_changes(upstream.path, upstream.base, upstream.head)}
    assert sorted(got) == ["alpha", "beta", "delta", "epsilon", "gamma"]   # zeta and README: untouched
    assert (got["alpha"].status, got["alpha"].verifier_touched) == ("modified", True)
    assert (got["beta"].status, got["beta"].verifier_touched) == ("modified", False)
    assert (got["delta"].status, got["delta"].verifier_touched) == ("modified", True)  # task.toml
    assert got["epsilon"].status == "added"
    assert got["gamma"].status == "removed" and got["gamma"].files == 3


def test_partial_clone_has_trees_but_no_blobs(upstream, tmp_path):
    clone = nightly.ensure_clone(upstream.url, "main", str(tmp_path / "w"), QUIET)
    assert git(clone, "config", "remote.origin.partialclonefilter") == "blob:none"
    got = [c.task for c in nightly.list_changes(clone, upstream.base, upstream.head)]
    assert got == ["alpha", "beta", "delta", "epsilon", "gamma"]
    assert nightly.ensure_clone(upstream.url, "main", str(tmp_path / "w"), QUIET) == clone  # reused
    nightly.prefetch_blobs(clone, [upstream.base, upstream.head], ["alpha"], QUIET)         # no raise
    assert nightly.resolve_commit(clone, upstream.base[:10]) == upstream.base


def test_detect_selects_verifier_changes_first_and_records_why_not(upstream, store, tmp_path):
    seed_state(store, upstream.base)
    det = nightly.detect(cfg_for(upstream, tmp_path), store, str(tmp_path / "w"), QUIET)
    assert (det.mode, det.changed) == ("audit", True)
    assert (det.base_sha, det.head_sha, det.state_sha) == (upstream.base, upstream.head, upstream.base)
    assert det.tasks == ["alpha", "delta"]
    why = {c.task: c.selection for c in det.changes}
    assert why["alpha"] == why["delta"] == "audit"
    assert "untouched" in why["beta"] and "no base" in why["epsilon"] and "removed" in why["gamma"]
    assert det.run_key == f"2026-11-03-{upstream.head[:12]}"
    assert Detection.from_dict(json.loads(json.dumps(det.to_dict()))) == det    # survives the hand-off


def test_detect_all_changed_adds_non_verifier_tasks(upstream, store, tmp_path):
    seed_state(store, upstream.base)
    det = nightly.detect(cfg_for(upstream, tmp_path, all_changed=True), store, str(tmp_path / "w"), QUIET)
    assert det.tasks == ["alpha", "delta", "beta"]            # verifier edits first, then by name


def test_detect_base_override_wins_over_state(upstream, store, tmp_path):
    seed_state(store, upstream.head)                           # state says "up to date"
    det = nightly.detect(cfg_for(upstream, tmp_path, base_sha=upstream.base[:12]), store,
                         str(tmp_path / "w"), QUIET)
    assert det.mode == "audit" and det.base_sha == upstream.base and det.state_sha == upstream.head


# ---------------------------------------------------------------- max-tasks cap

def _changes(names, verifier=True):
    return [TaskChange(n, "modified", 1, verifier) for n in names]


@pytest.mark.parametrize("cap,expected", [(5, ["t1", "t2", "t3", "t4", "t5"]), (2, ["t1", "t2"]),
                                          (1, ["t1"]), (0, [f"t{i}" for i in range(1, 9)]),
                                          (50, [f"t{i}" for i in range(1, 9)])])
def test_max_tasks_cap_is_deterministic(cap, expected):
    names = [f"t{i}" for i in range(1, 9)]
    for order in (names, list(reversed(names)), names[3:] + names[:3]):
        changes = _changes(order)
        assert nightly.select_tasks(changes, cap) == expected
    over = [c for c in changes if c.selection != "audit"]
    assert all("cap" in c.selection for c in over) and len(over) == max(0, 8 - len(expected))


def test_cap_spends_the_budget_on_verifier_edits_first():
    changes = _changes(["a-docs", "b-docs"], verifier=False) + _changes(["z-tests", "y-tests"])
    assert nightly.select_tasks(changes, 3, all_changed=True) == ["y-tests", "z-tests", "a-docs"]
    assert nightly.select_tasks(_changes(["a-docs"], verifier=False), 3) == []


# ---------------------------------------------------------------- unchanged-SHA short circuit

def test_unchanged_sha_short_circuits_without_cloning(upstream, store, tmp_path, monkeypatch):
    seed_state(store, upstream.head, last_run="nightly/earlier/")
    monkeypatch.setattr(nightly, "ensure_clone",
                        lambda *a, **k: pytest.fail("cloned although upstream did not move"))
    monkeypatch.setattr(nightly, "run_trust_diff",
                        lambda *a, **k: pytest.fail("ran trials although upstream did not move"))
    cfg = cfg_for(upstream, tmp_path)
    det = nightly.detect(cfg, store, cfg.workdir, QUIET)
    assert (det.mode, det.changed, det.tasks) == ("no_change", False, [])

    assert nightly.run(cfg, store, cfg.workdir, QUIET) == 0
    md = store.get(nightly.LATEST_MD).decode()
    assert "No change" in md and upstream.head[:12] in md
    assert not store.exists(nightly.LATEST_AUDIT_MD)           # latest-audit.md keeps the last real audit
    st = json.loads(state_bytes(store))
    assert st["last_audited_sha"] == upstream.head and st["last_status"] == "no_change"
    assert st["last_run"] == "nightly/earlier/"                # comparison base is not clobbered
    assert "last_audited_at" not in st


# ---------------------------------------------------------------- first run

def test_first_run_records_a_baseline_and_audits_nothing(upstream, store, tmp_path, monkeypatch):
    monkeypatch.setattr(nightly, "run_trust_diff", lambda *a, **k: pytest.fail("audited a baseline"))
    cfg = cfg_for(upstream, tmp_path)
    assert nightly.run(cfg, store, cfg.workdir, QUIET) == 0
    assert json.loads(state_bytes(store))["last_audited_sha"] == upstream.head
    assert "Baseline recorded" in store.get(nightly.LATEST_MD).decode()


# ---------------------------------------------------------------- failure leaves state alone

def test_failed_audit_leaves_state_untouched(upstream, store, tmp_path, monkeypatch):
    seed_state(store, upstream.base, last_run="nightly/earlier/")
    before = state_bytes(store)

    def boom(*a, **k):
        raise RuntimeError("docker daemon went away")
    monkeypatch.setattr(nightly, "run_trust_diff", boom)
    cfg = cfg_for(upstream, tmp_path)
    with pytest.raises(RuntimeError, match="docker daemon"):
        nightly.run(cfg, store, cfg.workdir, QUIET)
    assert state_bytes(store) == before
    assert not store.exists(nightly.LATEST_MD)


def test_task_that_could_not_be_diffed_blocks_the_advance(upstream, store, tmp_path, monkeypatch):
    seed_state(store, upstream.base)
    before = state_bytes(store)
    bad = canned([task_result("alpha", [], notes=["diff failed: ImageBuildError: no space left"]),
                  task_result("delta", [bundle("reference", "reference", "unchanged", "NONE", "pass",
                                               "PASS", "PASS")])])
    monkeypatch.setattr(nightly, "run_trust_diff", lambda *a, **k: bad)
    cfg = cfg_for(upstream, tmp_path)
    with pytest.raises(AuditFailed, match="alpha"):
        nightly.run(cfg, store, cfg.workdir, QUIET)
    assert state_bytes(store) == before
    # the diagnostic output is kept for the operator, but no report is published
    assert store.exists(f"nightly/{nightly.Detection.from_dict(_detect_json(store)).run_key}/trustdiff/trustdiff.json")
    assert not store.exists(nightly.LATEST_MD)

    cfg = cfg_for(upstream, tmp_path, allow_task_failures=True)       # explicit opt-in
    assert nightly.run(cfg, store, cfg.workdir, QUIET) == 0
    assert json.loads(state_bytes(store))["last_audited_sha"] == upstream.head
    md = store.get(nightly.LATEST_MD).decode()
    assert "could not be audited" in md and "Incomplete: 1 task(s)" in md and "Clean:" not in md


def test_reference_solve_without_a_bundle_is_not_audited(upstream, store, tmp_path, monkeypatch):
    """A task whose reference solve produced no bundle compared nothing (on EKS the
    trials had been claimed by workers without a Docker daemon); it must block the
    advance like a diff failure, never read as clean."""
    seed_state(store, upstream.base)
    before = state_bytes(store)
    empty = canned([task_result("alpha", [], notes=["reference solve produced no bundle; corpus is empty"])])
    monkeypatch.setattr(nightly, "run_trust_diff", lambda *a, **k: empty)
    cfg = cfg_for(upstream, tmp_path)
    with pytest.raises(AuditFailed, match="alpha"):
        nightly.run(cfg, store, cfg.workdir, QUIET)
    assert state_bytes(store) == before and not store.exists(nightly.LATEST_MD)


def _detect_json(store):
    keys = [k for k in _all_keys(store) if k.endswith("/detect.json")]
    assert len(keys) == 1
    return json.loads(store.get(keys[0]))


def _all_keys(store):
    root = store.root
    return sorted(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
                  for d, _s, fs in os.walk(root) for f in fs)


def test_upload_failure_before_the_state_write_leaves_state_untouched(upstream, tmp_path, monkeypatch):
    class Flaky(FileStore):
        def put(self, key, data, content_type=None):
            if key == nightly.LATEST_MD:
                raise OSError("simulated S3 outage")
            return super().put(key, data, content_type)

    store = Flaky(tmp_path / "flaky")
    seed_state(store, upstream.base)
    before = state_bytes(store)
    monkeypatch.setattr(nightly, "run_trust_diff", lambda *a, **k: clean_result())
    cfg = cfg_for(upstream, tmp_path)
    with pytest.raises(OSError, match="outage"):
        nightly.run(cfg, store, cfg.workdir, QUIET)
    assert state_bytes(store) == before                       # next night retries the same range


def test_state_moved_by_another_run_is_not_overwritten(upstream, store, tmp_path, monkeypatch):
    seed_state(store, upstream.base)
    cfg = cfg_for(upstream, tmp_path, phase="detect")
    nightly.run(cfg, store, cfg.workdir, QUIET)
    det = nightly.Detection.from_dict(_detect_json(store))
    seed_state(store, "c" * 40)                                # someone else finished meanwhile
    before = state_bytes(store)
    with pytest.raises(StateConflict):
        nightly.publish(cfg, store, det, clean_result(), QUIET)
    assert state_bytes(store) == before and not store.exists(nightly.LATEST_MD)


def test_corrupt_or_foreign_state_is_an_error_not_a_reset(store):
    store.put(nightly.STATE_KEY, b"{not json")
    with pytest.raises(NightlyError, match="not valid JSON"):
        nightly.read_state(store)
    store.put(nightly.STATE_KEY, b'{"last_audited_sha": "main"}')
    with pytest.raises(NightlyError, match="last_audited_sha"):
        nightly.read_state(store)


# ---------------------------------------------------------------- the full night

def test_full_night_audits_compares_and_advances_state(upstream, store, tmp_path, monkeypatch,
                                                       cas_store):
    # last night's audit saw alpha's no-op fail and delta's reference pass
    prev = nightly.summarize_result(clean_result())
    prev.update({"head_sha": upstream.base, "base_sha": "9" * 40, "date": "2026-11-02"})
    nightly._put_json(store, "nightly/2026-11-02-abc/report.json", {"results": prev})
    seed_state(store, upstream.base, last_run="nightly/2026-11-02-abc/")

    seen = {}

    def fake(cfg, det, clone, log):
        seen["tasks"], seen["clone"] = det.tasks, clone
        assert os.path.isfile(os.path.join(clone, "HEAD"))           # a real partial clone exists
        return alert_result()
    monkeypatch.setattr(nightly, "run_trust_diff", fake)

    cfg = cfg_for(upstream, tmp_path)
    assert nightly.run(cfg, store, cfg.workdir, QUIET) == 0
    assert seen["tasks"] == ["alpha", "delta"]

    prefix = f"nightly/2026-11-03-{upstream.head[:12]}/"
    keys = _all_keys(store)
    for k in (prefix + "report.md", prefix + "report.json", prefix + "detect.json",
              prefix + "trustdiff/report.md", prefix + "trustdiff/trustdiff.json",
              nightly.LATEST_MD, nightly.LATEST_JSON, nightly.LATEST_AUDIT_MD, nightly.STATE_KEY):
        assert k in keys, k
    assert any(k.startswith(prefix + "trustdiff/receipts/") for k in keys)   # CRITICAL ships evidence
    assert store.get(nightly.LATEST_MD) == store.get(prefix + "report.md")

    doc = json.loads(store.get(prefix + "report.json"))
    assert doc["status"] == "alerts" and doc["mode"] == "audit"
    assert [a["class"] for a in doc["comparison"]["new_alerts"]] == ["false_pass_introduced"]
    assert doc["comparison"]["previous_head"] == upstream.base
    assert doc["tasks_audited"] == ["alpha", "delta"]
    st = json.loads(state_bytes(store))
    assert (st["last_audited_sha"], st["last_run"], st["last_status"]) == (upstream.head, prefix, "alerts")


def test_fail_on_high_exits_2_but_still_advances(upstream, store, tmp_path, monkeypatch, cas_store):
    seed_state(store, upstream.base)
    monkeypatch.setattr(nightly, "run_trust_diff", lambda *a, **k: alert_result())
    cfg = cfg_for(upstream, tmp_path, fail_on_high=True)
    assert nightly.run(cfg, store, cfg.workdir, QUIET) == 2
    assert json.loads(state_bytes(store))["last_audited_sha"] == upstream.head


def test_phases_hand_over_through_the_store(upstream, store, tmp_path, monkeypatch, cas_store):
    """detect, audit and report as three processes with separate scratch directories."""
    seed_state(store, upstream.base)
    monkeypatch.setattr(nightly, "run_trust_diff", lambda *a, **k: clean_result())

    out = tmp_path / "outputs"
    d = cfg_for(upstream, tmp_path, phase="detect", outputs_dir=str(out))
    d.workdir = str(tmp_path / "pod1")
    assert nightly.run(d, store, d.workdir, QUIET) == 0
    assert (out / "changed").read_text() == "true"
    assert (out / "tasks").read_text() == "alpha,delta"
    run_key = (out / "run-key").read_text()
    assert (out / "head-sha").read_text() == upstream.head and (out / "base-sha").read_text() == upstream.base
    assert state_bytes(store) and json.loads(state_bytes(store))["last_audited_sha"] == upstream.base

    wrong = cfg_for(upstream, tmp_path, phase="audit", run_key=run_key, expect_tasks="alpha")
    with pytest.raises(NightlyError, match="--expect-tasks"):
        nightly.run(wrong, store, str(tmp_path / "podx"), QUIET)

    a = cfg_for(upstream, tmp_path, phase="audit", run_key=run_key, expect_head=upstream.head,
                expect_base=upstream.base, expect_tasks="alpha,delta")
    assert nightly.run(a, store, str(tmp_path / "pod2"), QUIET) == 0
    assert json.loads(state_bytes(store))["last_audited_sha"] == upstream.base   # audit never advances state

    r = cfg_for(upstream, tmp_path, phase="report", run_key=run_key)
    assert nightly.run(r, store, str(tmp_path / "pod3"), QUIET) == 0
    assert json.loads(state_bytes(store))["last_audited_sha"] == upstream.head
    assert "Clean" in store.get(nightly.LATEST_MD).decode()


def test_unchanged_phase_outputs_say_false(upstream, store, tmp_path):
    seed_state(store, upstream.head)
    out = tmp_path / "o"
    cfg = cfg_for(upstream, tmp_path, phase="detect", outputs_dir=str(out))
    nightly.run(cfg, store, cfg.workdir, QUIET)
    assert (out / "changed").read_text() == "false" and (out / "tasks").read_text() == ""
    assert (out / "mode").read_text() == "no_change"
    # the report step still runs after a skipped audit and writes the "no change" report
    r = cfg_for(upstream, tmp_path, phase="report", run_key=(out / "run-key").read_text())
    assert nightly.run(r, store, str(tmp_path / "pod3"), QUIET) == 0
    assert "No change" in store.get(nightly.LATEST_MD).decode()


def test_report_phase_without_audit_output_fails_loudly(upstream, store, tmp_path):
    seed_state(store, upstream.base)
    cfg = cfg_for(upstream, tmp_path, phase="detect")
    nightly.run(cfg, store, cfg.workdir, QUIET)
    key = _detect_json(store)["run_key"]
    with pytest.raises(NightlyError, match="audit step has not produced"):
        nightly.run(cfg_for(upstream, tmp_path, phase="report", run_key=key), store,
                    str(tmp_path / "p"), QUIET)
    assert json.loads(state_bytes(store))["last_audited_sha"] == upstream.base


# ---------------------------------------------------------------- dry run

def test_dry_run_lists_the_plan_and_writes_nothing(upstream, store, tmp_path, capsys):
    seed_state(store, upstream.base)
    before = (_all_keys(store), state_bytes(store))
    cfg = cfg_for(upstream, tmp_path, dry_run=True, max_tasks=1)
    assert nightly.run(cfg, store, cfg.workdir, QUIET) == 0
    out = capsys.readouterr().out
    assert "AUDIT alpha" in out and "skip  delta" in out and "over the --max-tasks cap (1)" in out
    assert (_all_keys(store), state_bytes(store)) == before


def _args(upstream, tmp_path, *extra):
    ap = cli.argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    nightly.add_parser(sub)
    return ap.parse_args(["nightly", "--repo", upstream.url, "--artifacts",
                          f"file://{tmp_path / 'artifacts'}", "--workdir", str(tmp_path / "wd"),
                          *extra])


def test_cli_registers_nightly_and_dry_run_json(upstream, store, tmp_path, capsys):
    seed_state(store, upstream.base)
    with pytest.raises(SystemExit) as e:
        cli.main(["nightly", "--repo", upstream.url, "--artifacts", f"file://{store.root}",
                  "--workdir", str(tmp_path / "wd"), "--dry-run", "--json", "--max-tasks", "1"])
    assert e.value.code == 0
    d = json.loads(capsys.readouterr().out)
    assert d["tasks"] == ["alpha"] and d["changed"] is True and d["base_sha"] == upstream.base


def test_cli_flags_map_onto_config(upstream, tmp_path):
    a = _args(upstream, tmp_path, "--repeats", "3", "--max-tasks", "0", "--all-changed", "true",
              "--fail-on-high", "--corpus", "reference,noop", "--base-sha", "")
    c = Config.from_args(a)
    assert (c.repeats, c.max_repeats, c.max_tasks, c.all_changed, c.fail_on_high) == (3, 5, 0, True, True)
    assert c.corpus == ("reference", "noop") and c.base_sha is None and c.prune_images


def test_run_cli_turns_nightly_errors_into_exit_1(upstream, store, tmp_path):
    seed_state(store, "d" * 40)                                # a base upstream never had
    a = _args(upstream, tmp_path)
    before = state_bytes(store)
    assert nightly.run_cli(a, store, QUIET) == 1
    assert state_bytes(store) == before


# ---------------------------------------------------------------- comparison and report

def test_compare_finds_new_changed_and_resolved():
    def summ(**tasks):
        return {"tasks": {t: {"bundles": b, "notes": []} for t, b in tasks.items()}}

    def b(klass, base, head, sev="NONE"):
        return {"class": klass, "severity": sev, "expect": "fail", "base": base, "head": head,
                "base_pass": "0/2", "head_pass": "0/2"}
    prev = summ(alpha={"noop/noop": b("false_pass_both", "PASS", "PASS", "HIGH"),
                       "reference/reference": b("unchanged", "PASS", "PASS")},
                beta={"noop/noop": b("unchanged", "FAIL", "FAIL")},
                gone={"noop/noop": b("false_fail_both", "FAIL", "FAIL", "HIGH")})
    cur = summ(alpha={"noop/noop": b("unchanged", "PASS", "FAIL"),                # resolved + changed
                      "reference/reference": b("unchanged", "PASS", "PASS")},
               beta={"noop/noop": b("verifier_error_introduced", "FAIL", "ERROR", "HIGH")},  # new + changed
               newtask={"noop/noop": b("false_pass_introduced", "FAIL", "PASS", "CRITICAL")})
    prev["head_sha"] = "p" * 40
    c = nightly.compare(prev, cur)
    assert [(a["task"], a["class"], a["task_seen_before"]) for a in c["new_alerts"]] == [
        ("newtask", "false_pass_introduced", False), ("beta", "verifier_error_introduced", True)]
    assert {(v["task"]) for v in c["verdict_changes"]} == {"alpha", "beta"}
    assert c["resolved_alerts"] == [{"task": "alpha", "bundle": "noop/noop",
                                     "was": "false_pass_both", "now": "unchanged"}]
    assert c["previous_head"] == "p" * 40 and c["has_previous"]
    first = nightly.compare(None, cur)
    assert not first["has_previous"] and len(first["new_alerts"]) == 2 and not first["verdict_changes"]
    # a persisting alert is not "new" again
    assert nightly.compare(prev, prev)["new_alerts"] == []


def _det(mode="audit", **kw):
    base = dict(run_key="2026-11-03-aaaaaaaaaaaa", date="2026-11-03",
                repo="https://github.com/harbor-framework/terminal-bench", branch="main",
                head_sha="a" * 40, base_sha="b" * 40, state_sha="b" * 40, mode=mode,
                tasks=["alpha"], changes=[TaskChange("alpha", "modified", 2, True, "audit"),
                                          TaskChange("zed", "modified", 1, True, "over the --max-tasks cap (1)"),
                                          TaskChange("doc", "modified", 1, False, "verifier files untouched")],
                max_tasks=1)
    base.update(kw)
    return Detection(**base)


def test_render_report_for_an_audit_with_alerts(cas_store):
    prev = nightly.summarize_result(clean_result())
    prev["head_sha"] = "c" * 40
    doc = nightly.build_report(Config(repeats=2), _det(), alert_result(), prev,
                               "nightly/2026-11-03-aaaaaaaaaaaa/", NOW)
    md = nightly.render_markdown(doc)
    assert md.startswith("# Nightly benchmark audit 2026-11-03")
    assert "Attention: 1 new alert(s), 1 CRITICAL/HIGH." in md
    assert "| CRITICAL | alpha | `noop/noop` | false_pass_introduced | FAIL (0/2) -> PASS (2/2) |" in md
    assert "(`cccccccccccc`)" in md                            # previous head, short
    assert "https://github.com/harbor-framework/terminal-bench/compare/" + "b" * 40 + "..." + "a" * 40 in md
    assert "| zed | over the --max-tasks cap (1) |" in md and "| doc | verifier files untouched |" in md
    assert "--tasks zed" in md                                 # how to audit what the cap dropped
    assert "trustdiff/report.md" in md
    assert json.loads(json.dumps(doc))["results"]["tasks"]["alpha"]["bundles"]["noop/noop"]["head"] == "PASS"
    assert doc["status"] == "alerts" and doc["results"]["head_sha"] == "a" * 40


def test_render_report_clean_and_first_audit():
    doc = nightly.build_report(Config(), _det(), clean_result(), None, "nightly/k/", NOW)
    md = nightly.render_markdown(doc)
    assert doc["status"] == "clean" and "Clean: no new" in md
    assert "No previous nightly results to compare against" in md


@pytest.mark.parametrize("mode,needle", [
    ("no_change", "No change: upstream is still at `aaaaaaaaaaaa`"),
    ("baseline", "Baseline recorded at `aaaaaaaaaaaa`"),
    ("no_audit", "no task's verifier changed")])
def test_render_report_without_an_audit(mode, needle):
    det = _det(mode=mode, tasks=[], changes=[TaskChange("doc", "modified", 1, False, "verifier files untouched")]
               if mode == "no_audit" else [], notes=["a note"] if mode == "baseline" else [])
    doc = nightly.build_report(Config(), det, None, None, "nightly/k/", NOW)
    md = nightly.render_markdown(doc)
    assert needle in md and doc["status"] == mode and doc["comparison"] is None
    assert "## New alerts" not in md and doc["trustdiff_report"] is None
    assert md.endswith("\n") and "\n\n\n" not in md


def test_skipped_tasks_from_the_audit_are_listed():
    res = clean_result()
    res["nightly"]["skipped"] = [{"task": "delta", "reason": "verifier digest unchanged"}]
    doc = nightly.build_report(Config(), _det(), res, None, "nightly/k/", NOW)
    assert {"task": "delta", "reason": "verifier digest unchanged"} in doc["not_audited"]
