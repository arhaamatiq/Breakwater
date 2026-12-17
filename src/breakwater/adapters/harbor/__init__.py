"""Harbor tasks (Terminal-Bench 4.x): task.toml, a solve container, and a
separate verifier container that sees only the declared artifacts.

  runtime.py   runs tasks the way harbor 0.25 does
  task.py      task.toml semantics, content digests, what this runtime supports
  format.py    the diff format: lets `breakwater diff` compare verifier versions
  trials.py    recorded Harbor trials as bundles, and back
  conform.py   `breakwater harbor conform`
"""
import os

from ...core import cas
from ...core.bundle import Bundle
from ..base import Benchmark
from . import conform, runtime, static_audit
from .format import FORMAT


class Harbor(Benchmark):
    name = "harbor"
    title = "Harbor tasks (Terminal-Bench 4.x): task.toml, separate verifier container"
    source_help = "tasks directory, or REPO@REF for a git ref"
    default_workers = 3
    worker_concurrency = 1
    versions = FORMAT

    def load(self, source, ids=None):
        if not source:
            raise SystemExit("harbor: pass --source DIR (the benchmark's tasks/ directory)")
        return runtime.load(source, ids)

    def skipped(self):
        return {name: f"{cat}: {detail}"
                for cat, items in (runtime.LAST_LOAD_REPORT.get("skipped") or {}).items()
                for name, detail in items}

    def replay(self, receipt, path, *, n=None, repo=None, log=print):
        if receipt.get("kind") != "trustdiff":
            return super().replay(receipt, path, n=n, repo=repo, log=log)
        return replay_diff(receipt, path, n=n, repo=repo, log=log)

    def commands(self):
        return {
            "conform": ("re-verify recorded Harbor trials and compare rewards",
                        conform.add_arguments, conform.main),
            "audit-static": ("audit Harbor task verifiers statically for reward, isolation, and runner defects",
                             static_audit.add_arguments, static_audit.main),
        }


def replay_diff(rec: dict, path: str, *, n=None, repo=None, log=print) -> bool:
    """Re-run both verifier versions on the bundle a diff receipt points at."""
    from ...audit.diff.versions import Source
    run_dir = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    with open(os.path.join(run_dir, rec["bundle"]["file"]), "rb") as f:
        raw = f.read()
    if cas.put(raw) != rec["bundle"]["digest"]:
        raise SystemExit("bundle file does not match the receipt digest")
    log(f"receipt: {rec['task']} [{rec['class']}] {rec['label']}: {rec['claim']}")
    n = n or rec["replay"]["n"]
    ok_all = True
    for label in ("base", "head"):
        v = rec["versions"][label]
        task_dir = os.path.expanduser(v.get("path") or "")
        if not (task_dir and os.path.isfile(os.path.join(task_dir, FORMAT.marker))):
            if not repo:
                raise SystemExit(f"task version {label}@{v['commit']} is not cached; "
                                 f"pass --repo <clone of {v['repo']}>")
            task_dir = Source(label, fmt=FORMAT, repo=repo, ref=v["commit"]).version(rec["task"]).path
        spec = FORMAT.parse(task_dir)
        if spec.digests["verifier"] != v["verifier_digest"]:
            raise SystemExit(f"{label}: verifier digest mismatch, not the version in the receipt")
        bundle = Bundle.from_tar(raw, FORMAT.artifact_paths(spec))
        outs = [FORMAT.verify(spec, bundle)["outcome"] for _ in range(n)]
        want = rec["replay"]["expect"][label]
        state = ("PASS" if all(o == "pass" for o in outs) else "FAIL" if all(o == "fail" for o in outs)
                 else "ERROR" if all(o == "error" for o in outs) else "MIXED")
        ok = state == want or (want == "MIXED" and len(set(outs)) > 1)
        ok_all &= ok
        log(f"  {label:4} @{(v.get('commit') or '')[:10]} {outs} -> {state} "
            f"(recorded {want}) {'reproduced' if ok else 'did not reproduce'}")
    log(f"  => {'confirmed' if ok_all else 'not confirmed'}")
    return ok_all


BENCHMARK = Harbor()
