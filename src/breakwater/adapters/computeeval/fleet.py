"""The GPU host: one container with a GPU, reached over SSH.

ComputeEval solutions need a GPU and the upstream evaluation image. The host
is provisioned separately (deploy/computeeval/README.md). This module syncs
the code to it, replays the evaluation image's layers (pod_setup.sh), keeps a
reverse tunnel open so its workers reach the local queue and artifact store,
and starts and stops those workers.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
from pathlib import Path

from . import problems as pr

REPO = Path(__file__).resolve().parents[4]
CE_SRC = REPO / "external/compute-eval-src/repo"
WORKER_SH = "bash /opt/bw/deploy/computeeval/pod_worker.sh"


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


class Host:
    def __init__(self, spec: str, key: str | None = None):
        user_host, _, port = spec.rpartition(":") if spec.count(":") else (spec, "", "22")
        self.target, self.port = user_host, port or "22"
        self.opts = ["-p", self.port, "-o", "StrictHostKeyChecking=accept-new",
                     "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8",
                     "-o", "ExitOnForwardFailure=yes"]
        if key:
            self.opts += ["-i", key]

    def ssh(self, cmd: str, check=True, capture=False, timeout=None):
        r = subprocess.run(["ssh", *self.opts, self.target, cmd], text=True, timeout=timeout,
                           capture_output=capture)
        if check and r.returncode:
            raise SystemExit(f"remote command failed ({r.returncode}): {cmd}\n{r.stderr if capture else ''}")
        return r

    def rsync(self, src: str, dst: str, excludes=()):
        e = " ".join(["ssh", *self.opts])
        cmd = ["rsync", "-az", "--delete", "-e", e, *sum((["--exclude", x] for x in excludes), []),
               src, f"{self.target}:{dst}"]
        subprocess.run(cmd, check=True)

    def tunnel(self) -> subprocess.Popen:
        """Reverse tunnel (queue :55432, artifacts :59000) that reconnects
        forever, so a dropped connection does not stall the GPU workers."""
        host = self.target.split("@", 1)[-1]
        return subprocess.Popen(["bash", str(REPO / "deploy/computeeval/tunnel_supervisor.sh"),
                                 host, self.port], stdin=subprocess.DEVNULL, start_new_session=True)

    # ---- workers

    def start_workers(self, concurrency: int, pool: str | None = None, name: str | None = None):
        env = (f"BW_POOL={pool} " if pool else "") + (f"BW_WORKER_NAME={name} " if name else "")
        self.ssh(f"{env}{WORKER_SH} start {concurrency}")

    def stop_workers(self, name: str | None = None):
        env = f"BW_WORKER_NAME={name} " if name else ""
        self.ssh(f"{env}{WORKER_SH} stop", check=False, timeout=60)

    def worker_action(self, action: str, concurrency: int | None = None):
        extra = f" {concurrency}" if action == "start" else ""
        self.ssh(f"{WORKER_SH} {action}{extra}")


def pinned_checkout():
    """Refuse to grade with anything but the pinned, unmodified upstream harness."""
    head = subprocess.run(["git", "-C", str(CE_SRC), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()
    if head != pr.UPSTREAM_SHA:
        raise SystemExit(f"{CE_SRC} is at {head[:10]}, not the pinned {pr.UPSTREAM_SHA[:10]}")
    dirty = subprocess.run(["git", "-C", str(CE_SRC), "status", "--porcelain", "--untracked-files=no"],
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        raise SystemExit(f"{CE_SRC} has local changes; refusing to grade with a modified harness")
    (CE_SRC / ".bw-pinned-sha").write_text(head + "\n")


def sync_and_setup(h: Host):
    pinned_checkout()
    h.ssh("mkdir -p /opt/bw /opt/compute-eval-src")
    h.rsync(f"{CE_SRC}/", "/opt/compute-eval-src/", excludes=[".git"])
    h.rsync(f"{REPO}/", "/opt/bw/", excludes=[".git", ".venv", "external", "studies", "runs",
                                             "demo-out", "logs", "dist", "fixtures", "docs",
                                             "__pycache__", ".*/", "tests", "terraform"])
    log("setup: replaying Dockerfile.eval on the GPU host (first run takes 5 to 10 min)")
    h.ssh("bash /opt/bw/deploy/computeeval/pod_setup.sh 2>&1 | tail -20")


def fetch_provenance(h: Host, out: Path) -> dict:
    r = h.ssh("cat /opt/bw-ce-provenance.json", capture=True)
    out.write_text(r.stdout)
    return json.loads(r.stdout)


def stop_tunnel(tun: subprocess.Popen | None):
    if tun is not None:
        with contextlib.suppress(Exception):
            os.killpg(tun.pid, 15)
