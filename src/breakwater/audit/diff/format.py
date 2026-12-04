"""What the diff method needs from a benchmark.

`breakwater diff` judges a fixed corpus of outputs with two versions of a
task's verifier. It is written against this interface, so any benchmark whose
tasks are versioned directories and whose verifier judges a bundle of
artifact files can use it. Harbor (Terminal-Bench) is the implementation in
this repository: adapters/harbor/format.py.

A benchmark exposes its format as `Benchmark.versions`.

The spec object returned by `parse` must have:

  name         task name
  version      the task's own version string, or None
  platform     settable; a forced platform such as "linux/amd64", or None
  digests      dict of content digests with keys "environment", "solution",
               "verifier", "instruction" and "artifact_contract"

The runtime behind `task_dict` must accept these trial specs:

  {"mode": "solve", "solution": "oracle" | "noop", ...}   -> detail["bundle"]
  {"mode": "snapshot"}                                    -> detail["bundle"]
  {"mode": "verify_only", "outputs": [{"bundle": DIGEST}]} -> pass / fail / error
"""
from __future__ import annotations

from typing import Protocol

from ...core.bundle import Bundle


class Format(Protocol):
    name: str
    marker: str          # file whose presence marks a task directory
    tasks_subdir: str    # where task directories live in a repository checkout

    def parse(self, task_dir: str):
        """Read one task directory into a spec."""

    def unsupported(self, spec) -> tuple[str, str] | None:
        """(category, detail) if this runtime cannot run the task, else None."""

    def task_dict(self, spec) -> dict:
        """The task in the internal representation, ready to travel in a trial."""

    def task_id(self, spec) -> str:
        """Queue task id for the spec."""

    def runtime_tag(self, spec) -> str:
        """Version tag of the runtime, part of every content-addressed trial id.
        It changes whenever a runtime fix could change a verdict."""

    def artifact_paths(self, spec) -> list[str]:
        """Paths that cross from the solve container to the verifier."""

    def image_tags(self, spec) -> list[str]:
        """Local image tags built for this spec (removed by --prune-images)."""

    def patch_solution(self, task: dict, patch_text: str) -> tuple[dict, str]:
        """A copy of the task with a unified diff applied to its reference
        solution, and a short digest of the patched solution."""

    def recorded_trials(self, root: str, spec) -> list[tuple[str, Bundle, float | None]]:
        """(directory, bundle, recorded reward) for each recorded run of the
        official harness found under `root`."""

    def verify(self, spec, bundle: Bundle) -> dict:
        """Judge one bundle with the spec's verifier, outside the queue.
        Returns at least {"outcome": "pass" | "fail" | "error"}."""
