"""Harbor tasks as a diff format (see audit/diff/format.py)."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import subprocess
import tempfile

from ...core.bundle import Bundle
from . import runtime, task, trials


class HarborFormat:
    name = "harbor"
    marker = "task.toml"
    tasks_subdir = "tasks"

    def parse(self, task_dir: str):
        return task.parse_task(task_dir)

    def unsupported(self, spec):
        return task.unsupported_reason(spec)

    def task_dict(self, spec) -> dict:
        return runtime.task_dict(spec)

    def task_id(self, spec) -> str:
        return f"hb_{spec.short_id}"

    def runtime_tag(self, spec) -> str:
        return runtime.runtime_tag(spec)

    def artifact_paths(self, spec) -> list[str]:
        return task.artifact_paths(spec)

    def image_tags(self, spec) -> list[str]:
        tags = []
        for env in (spec.agent_env, spec.verifier_env):
            if env and not env.docker_image:
                kind = "env" if env is spec.agent_env else "verifier"
                tags.append(runtime._image_tag(kind, spec.name, env.digest))
        return tags

    def patch_solution(self, task_blob: dict, patch_text: str) -> tuple[dict, str]:
        blob = patch_solution(task_blob, patch_text)
        digest = hashlib.sha256(json.dumps(blob["hb"]["solution_tree"], sort_keys=True)
                                .encode()).hexdigest()[:12]
        return blob, digest

    def recorded_trials(self, root: str, spec) -> list[tuple[str, Bundle, float | None]]:
        dirs = [root] if os.path.isfile(os.path.join(root, "result.json")) else sorted(
            os.path.join(root, d) for d in os.listdir(root)
            if os.path.isfile(os.path.join(root, d, "result.json")))
        out = []
        for d in dirs:
            with open(os.path.join(d, "result.json")) as f:
                res = json.load(f)
            reward = runtime.primary_reward((res.get("verifier_result") or {}).get("rewards") or {})
            out.append((d, trials.from_harbor_trial(d, task.artifact_paths(spec)), reward))
        return out

    def verify(self, spec, bundle: Bundle) -> dict:
        return runtime.RUNTIME.verify(spec, bundle, {}, {}, None, {})


def patch_solution(task_blob: dict, patch_text: str) -> dict:
    """Task blob whose solution/ tree has a unified diff applied (paths
    relative to the task dir: `--- a/solution/x.py`)."""
    blob = copy.deepcopy(task_blob)
    tree = blob["hb"]["solution_tree"]
    with tempfile.TemporaryDirectory() as tmp:
        for rel, (b64, mode) in tree.items():
            dst = os.path.join(tmp, "solution", rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(base64.b64decode(b64))
        r = subprocess.run(["patch", "-p1", "-s", "-d", tmp, "--no-backup-if-mismatch"],
                           input=patch_text.encode(), capture_output=True)
        if r.returncode != 0:
            raise ValueError(f"solution patch failed: {(r.stdout + r.stderr).decode()[:400]}")
        new = {}
        for root, _, fns in os.walk(os.path.join(tmp, "solution")):
            for fn in fns:
                p = os.path.join(root, fn)
                rel = os.path.relpath(p, os.path.join(tmp, "solution"))
                with open(p, "rb") as f:
                    new[rel] = [base64.b64encode(f.read()).decode("ascii"),
                                tree.get(rel, [None, 0o644])[1]]
    blob["hb"]["solution_tree"] = new
    return blob


FORMAT = HarborFormat()
