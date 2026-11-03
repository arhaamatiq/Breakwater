"""Thin wrapper over the external CLIs the harness drives (kubectl, docker, aws).

Every call is recorded (argv, exit code, duration) so a report can show exactly
which commands injected which fault. Tests substitute ``FakeShell``.
"""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass, field


@dataclass
class CmdResult:
    argv: list[str]
    rc: int
    stdout: str
    stderr: str
    seconds: float

    def summary(self) -> dict:
        return {"argv": self.argv, "rc": self.rc, "seconds": round(self.seconds, 3),
                "stderr": self.stderr.strip()[-300:] if self.rc else ""}


class CommandError(RuntimeError):
    def __init__(self, res: CmdResult):
        super().__init__(f"command failed (rc={res.rc}): {' '.join(res.argv)}\n"
                         f"{res.stderr.strip()[-800:]}")
        self.result = res


def docker_env() -> dict:
    """Docker CLI calls use Breakwater's credential-free config dir (a credential
    helper can block on a keychain prompt with no terminal attached)."""
    env = dict(os.environ)
    env.setdefault("DOCKER_CONFIG", os.path.expanduser("~/.breakwater/docker-config"))
    return env


@dataclass
class Shell:
    history: list[CmdResult] = field(default_factory=list)
    verbose: bool = False

    def run(self, argv: list[str], *, input: str | None = None, timeout: float = 120,
            check: bool = True) -> CmdResult:
        env = docker_env() if argv and argv[0] == "docker" else None
        t0 = time.monotonic()
        try:
            p = subprocess.run(argv, input=input, capture_output=True, text=True,
                               timeout=timeout, env=env)
            res = CmdResult(list(argv), p.returncode, p.stdout, p.stderr, time.monotonic() - t0)
        except subprocess.TimeoutExpired as e:
            out = e.stdout if isinstance(e.stdout, str) else ""
            res = CmdResult(list(argv), 124, out, f"timeout after {timeout}s",
                            time.monotonic() - t0)
        except FileNotFoundError as e:
            res = CmdResult(list(argv), 127, "", str(e), time.monotonic() - t0)
        self.history.append(res)
        if self.verbose:
            print(f"[k8sbench] $ {' '.join(argv)} -> rc={res.rc} ({res.seconds:.2f}s)", flush=True)
        if check and res.rc != 0:
            raise CommandError(res)
        return res


class FakeShell(Shell):
    """Test double: answers by the longest matching argv prefix, records calls."""

    def __init__(self, responses: dict[tuple, str | tuple[int, str]] | None = None):
        super().__init__()
        self.responses = dict(responses or {})
        self.calls: list[list[str]] = []
        self.inputs: list[str | None] = []

    def run(self, argv, *, input=None, timeout=120, check=True):
        self.calls.append(list(argv))
        self.inputs.append(input)
        best, out = -1, (0, "")
        for prefix, resp in self.responses.items():
            n = len(prefix)
            if n > best and tuple(argv[:n]) == tuple(prefix):
                best, out = n, resp
        rc, stdout = (0, out) if isinstance(out, str) else out
        res = CmdResult(list(argv), rc, stdout, "" if rc == 0 else "fake failure", 0.0)
        self.history.append(res)
        if check and rc != 0:
            raise CommandError(res)
        return res
