"""Named audit stages, run in order.

An audit is a list of stages. Each one plans some trials, runs them through
the queue, and leaves what it learned on the audit object for the stages
after it. Because trial ids are content addresses, running a stage again only
grades what is new, so `--stages` can pick any subset and a stopped audit can
be restarted from the top.

Two scheduling options cover what the audits here need:

  background   start the stage and move on. Used for low-priority repetitions
               that fill worker slots the following stages leave idle.
  barrier      wait for every background stage before starting this one.
               Used by stages that read the background stage's results.

A stage marked `external` is skipped by `run`. It needs the caller to change
something outside the audit first (for example restart workers at
concurrency 1), so the caller runs it.
"""
import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable


@dataclass(frozen=True)
class Stage:
    name: str
    run: Callable[[], Awaitable]
    background: bool = False
    barrier: bool = False
    external: bool = False


def select(stages: list[Stage], names) -> list[Stage]:
    """The stages named in `names` (None or empty = all), in pipeline order."""
    if not names:
        return list(stages)
    known = {s.name for s in stages}
    unknown = [n for n in names if n not in known]
    if unknown:
        raise SystemExit(f"unknown stage(s) {unknown}; choose from {sorted(known)}")
    return [s for s in stages if s.name in set(names)]


async def run(stages: list[Stage], log=print, label: str = "audit") -> list[str]:
    """Run stages in order. Returns the names that ran here."""
    pending: list[asyncio.Task] = []
    ran = []

    async def join():
        while pending:
            await pending.pop(0)

    try:
        for st in stages:
            if st.external:
                continue
            if st.barrier:
                await join()
            if st.background:
                pending.append(asyncio.create_task(st.run()))
                ran.append(st.name)
                continue
            t0 = time.time()
            await st.run()
            ran.append(st.name)
            log(f"[{label}] stage {st.name} done in {(time.time() - t0) / 60:.1f} min")
        await join()
    finally:
        for t in pending:
            t.cancel()
    return ran
