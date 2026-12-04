"""Fault injectors behind one interface.

    inj = make_injector("pod_kill", backend, rundb, rng, params)
    rec = await inj.inject(fault_id)     # choose target, record event + snapshot, act
    ...                                  # rec.clear_after_s says when to undo
    await inj.finish(rec)                # undo (if the fault has an undo) + fault_cleared

inject() always records `fault_injected` (Postgres now(), snapshot of the
campaign's trials running on the affected workers) before acting, so recovery
time includes the action's own latency, and `fault_applied` (second snapshot)
after the action returned, which catches a claim that committed just after the
first snapshot. If the action raises, a `fault_failed` event is recorded and the
campaign goes on.

| fault             | local                     | kind                         | aws                                  |
|-------------------|---------------------------|------------------------------|--------------------------------------|
| pod_kill          | SIGKILL + respawn         | kubectl delete --force       | kubectl delete --force               |
| worker_stall      | SIGSTOP .. SIGCONT        | exec / node-ns SIGSTOP..CONT | exec SIGSTOP..SIGCONT                |
| node_loss         | SIGKILL a process group   | docker kill/stop .. start    | ec2 terminate-instances / FIS        |
| spot_interruption | -                         | -                            | FIS send-spot-instance-interruptions |
| db_restart        | docker restart (opt-in)   | delete the postgres pod      | rds reboot-db-instance               |
| network_partition | -                         | Chaos Mesh NetworkChaos      | Chaos Mesh NetworkChaos (external)   |
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

from . import events
from .backends import AwsBackend, Backend, Unsupported

FAULT_TYPES = ("pod_kill", "worker_stall", "node_loss", "spot_interruption",
               "db_restart", "network_partition")

DEFAULT_PARAMS = {
    "pod_kill": {},
    "worker_stall": {"stall_seconds": 15.0},          # > lease (6 s): the lease must expire
    "node_loss": {"down_seconds": 30.0, "mode": "kill"},
    "spot_interruption": {"effective_timeout_s": 300.0},
    "db_restart": {"down_timeout_s": 120.0, "up_timeout_s": 600.0},
    "network_partition": {"seconds": 20.0, "workers": 0.5},
}


@dataclass
class FaultRecord:
    fault_id: str
    fault: str
    target: dict
    workers: list[str] | None
    params: dict
    event_id: int | None = None
    injected_at: object = None          # datetime (Postgres clock)
    injected_mono: float = 0.0
    running: list = field(default_factory=list)
    action: dict = field(default_factory=dict)
    error: str | None = None
    clear_after_s: float | None = None  # None: nothing to undo
    cleared: bool = False
    clear_info: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)
    watch: asyncio.Task | None = None

    def summary(self) -> dict:
        return {"fault_id": self.fault_id, "fault": self.fault, "target": self.target,
                "affected_workers": self.workers, "params": self.params,
                "event_id": self.event_id,
                "injected_at": self.injected_at.isoformat() if self.injected_at else None,
                "running_at_injection": len(self.running), "action": self.action,
                "error": self.error, "cleared": self.cleared, "clear": self.clear_info}


class Injector:
    fault = ""

    def __init__(self, backend: Backend, rundb: events.RunDb, rng: random.Random,
                 params: dict | None = None):
        self.backend, self.rundb, self.rng = backend, rundb, rng
        self.params = {**DEFAULT_PARAMS.get(self.fault, {}), **(params or {})}

    # -- subclass hooks
    async def choose(self) -> tuple[dict, list[str] | None]:
        raise NotImplementedError

    async def act(self, rec: FaultRecord) -> dict:
        raise NotImplementedError

    async def clear(self, rec: FaultRecord) -> dict:
        return {}

    def clear_after(self) -> float | None:
        return None

    def extra_payload(self) -> dict:
        return {}

    # -- shared
    async def pick_worker(self, exclude: set[str] = frozenset()) -> str:
        live = [w for w in await self.backend.live_workers()
                if w not in exclude and w not in self.backend.stalled]
        if not live:
            raise RuntimeError("no live worker to target")
        busy = await self.rundb.busy_workers()
        cands = sorted(w for w in live if w in busy) or sorted(live)
        return self.rng.choice(cands)

    async def inject(self, fault_id: str) -> FaultRecord:
        self.backend.check(self.fault)
        target, workers = await self.choose()
        rec = FaultRecord(fault_id, self.fault, target, workers, dict(self.params))
        ev = await self.rundb.record_injection(
            fault_id=fault_id, fault=self.fault, backend=self.backend.name, target=target,
            workers=workers, params=self.params, extra=self.extra_payload())
        rec.event_id, rec.injected_at, rec.running = ev["event_id"], ev["at"], ev["running"]
        rec.injected_mono = time.monotonic()
        try:
            rec.action = await self.act(rec) or {}
            rec.clear_after_s = self.clear_after()
            # Second snapshot once the action returned: a claim that raced the
            # first one (committed just after it) is caught here.
            try:
                await self.rundb.record("fault_applied", fault_id,
                                        {"action_s": round(time.monotonic() - rec.injected_mono, 3)},
                                        snapshot_workers=workers)
            except Exception:
                pass             # e.g. db_restart: the database is already down
        except Exception as e:
            rec.error = f"{type(e).__name__}: {e}"[:500]
            rec.clear_after_s = self.clear_after() if rec.state.get("needs_clear") else None
            await self.rundb.record("fault_failed", fault_id, {"error": rec.error})
        return rec

    async def finish(self, rec: FaultRecord) -> None:
        if rec.cleared:
            return
        rec.cleared = True
        try:
            rec.clear_info = await self.clear(rec) or {}
        except Exception as e:
            rec.clear_info = {"error": f"{type(e).__name__}: {e}"[:500]}
        try:
            await self.rundb.record("fault_cleared", rec.fault_id, rec.clear_info)
        except Exception as e:     # database down: keep the info in the report
            rec.clear_info["record_error"] = repr(e)[:200]


class PodKill(Injector):
    fault = "pod_kill"

    async def choose(self):
        w = await self.pick_worker()
        return {"kind": "pod", "name": w}, [w]

    async def act(self, rec):
        return await asyncio.to_thread(self.backend.kill_worker, rec.target["name"])


class WorkerStall(Injector):
    fault = "worker_stall"

    async def choose(self):
        w = await self.pick_worker()
        return {"kind": "pod", "name": w}, [w]

    def clear_after(self):
        return float(self.params["stall_seconds"])

    async def act(self, rec):
        rec.state["needs_clear"] = True     # a half-applied stop still gets a SIGCONT
        return await asyncio.to_thread(self.backend.signal_worker, rec.target["name"], "SIGSTOP")

    async def clear(self, rec):
        return await asyncio.to_thread(self.backend.signal_worker, rec.target["name"], "SIGCONT")


class NodeLoss(Injector):
    fault = "node_loss"

    def _fis(self) -> bool:
        b = self.backend
        return isinstance(b, AwsBackend) and b.node_loss_method == "fis"

    async def choose(self):
        if self._fis():
            return {"kind": "fis", "template_id": self.backend.fis_node_template}, None
        cands = await asyncio.to_thread(self.backend.node_candidates)
        if not cands:
            raise RuntimeError("no node eligible for node_loss (worker nodes that are not the "
                               "control plane and host no Postgres/MinIO)")
        if len(cands) < 2 and self.backend.name == "local":
            raise RuntimeError("node_loss needs at least 2 local nodes with workers")
        busy = set(await self.rundb.busy_workers())
        on = {n: await asyncio.to_thread(self.backend.workers_on_node, n) for n in cands}
        busy_nodes = sorted(n for n in cands if busy & set(on[n]))
        node = self.rng.choice(busy_nodes or cands)
        # pods scheduled there (k8s view) + workers that registered that node (DB view)
        workers = sorted(set(on[node]) | set(await self.rundb.workers_on_node(node)))
        return {"kind": "node", "name": node}, workers

    def extra_payload(self):
        self._extra = {}
        if self._fis():
            self._extra = {"worker_nodes": self.backend.worker_node_map()}
        return self._extra

    def clear_after(self):
        if self.backend.name in ("local", "kind"):
            return float(self.params["down_seconds"])
        return None

    async def act(self, rec):
        b = self.backend
        if isinstance(b, AwsBackend):
            if b.node_loss_method == "fis":
                if not b.fis_node_template:
                    raise RuntimeError("--node-loss-method fis needs --fis-node-template")
                rec.state["worker_nodes"] = getattr(self, "_extra", {}).get("worker_nodes")
                info = await asyncio.to_thread(
                    b.start_fis, b.fis_node_template,
                    {"bw_run": self.rundb.run_id, "bw_fault": rec.fault_id})
                await resolve_fis_targets(b, self.rundb, rec, info)
                return info
            return await asyncio.to_thread(b.terminate, rec.target.get("name"))
        rec.state["needs_clear"] = True
        return await asyncio.to_thread(b.node_down, rec.target["name"],
                                       self.params.get("mode", "kill"))

    async def clear(self, rec):
        info = await asyncio.to_thread(self.backend.node_up, rec.target["name"])
        return info


class SpotInterruption(Injector):
    fault = "spot_interruption"

    async def choose(self):
        b = self.backend
        if not getattr(b, "fis_spot_template", None):
            raise Unsupported("spot_interruption needs --fis-spot-template")
        return {"kind": "fis", "template_id": b.fis_spot_template}, None

    def extra_payload(self):
        self._extra = {"worker_nodes": self.backend.worker_node_map()}
        return self._extra

    async def act(self, rec):
        b = self.backend
        rec.state["worker_nodes"] = self._extra.get("worker_nodes")
        info = await asyncio.to_thread(b.start_fis, b.fis_spot_template,
                                       {"bw_run": self.rundb.run_id, "bw_fault": rec.fault_id})
        nodes = await resolve_fis_targets(b, self.rundb, rec, info)
        if nodes:
            rec.watch = asyncio.create_task(watch_effective(
                b, self.rundb, rec, nodes, float(self.params["effective_timeout_s"])))
        return info


async def resolve_fis_targets(b: AwsBackend, rundb: events.RunDb, rec: FaultRecord,
                              info: dict, timeout: float = 90) -> list[str]:
    """FIS picks its own targets; once resolved, record which nodes/workers they hit."""
    exp_id = info.get("experiment_id")
    if not exp_id:
        return []
    deadline = time.monotonic() + timeout
    instances: list[str] = []
    while time.monotonic() < deadline and not instances:
        instances = await asyncio.to_thread(b.fis_resolved_instances, exp_id)
        if not instances:
            await asyncio.sleep(3)
    nodes = await asyncio.to_thread(b.nodes_of_instances, instances)
    wn = rec.state.get("worker_nodes") or await asyncio.to_thread(b.worker_node_map)
    workers = sorted(w for w, n in wn.items() if n in set(nodes))
    rec.state["resolved"] = {"instances": instances, "nodes": nodes, "workers": workers}
    await rundb.record("fault_targets_resolved", rec.fault_id,
                       {"target": {"instances": instances, "nodes": nodes},
                        "affected_workers": workers})
    return nodes


async def watch_effective(b, rundb: events.RunDb, rec: FaultRecord, nodes: list[str],
                          timeout: float) -> None:
    """Record `fault_effective` (with a fresh snapshot) when a target node goes
    NotReady, gets cordoned, or disappears: when the interruption actually bites."""
    workers = (rec.state.get("resolved") or {}).get("workers") or []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cur = {n["name"]: n for n in await asyncio.to_thread(b.kube.nodes)}
        hit = [n for n in nodes if n not in cur or not cur[n]["ready"] or cur[n]["unschedulable"]]
        if hit:
            await rundb.record("fault_effective", rec.fault_id, {"nodes": hit},
                               snapshot_workers=workers)
            return
        await asyncio.sleep(2)


class DbRestart(Injector):
    fault = "db_restart"

    async def choose(self):
        b = self.backend
        if isinstance(b, AwsBackend) and b.rds_instance_id:
            return {"kind": "rds", "name": b.rds_instance_id}, None
        if b.name == "local":
            return {"kind": "container", "name": getattr(b, "pg_container", None)}, None
        return {"kind": "pod", "service": getattr(b, "pg_service", None)}, None

    def clear_after(self):
        return 0.0       # finish() waits for the outage and the recovery

    async def act(self, rec):
        return await asyncio.to_thread(self.backend.db_restart)

    async def clear(self, rec):
        dsn = self.backend.dsn
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        down = await wait_unreachable(lambda: dsn(), float(self.params["down_timeout_s"]))
        up = await events.wait_reachable(dsn(), float(self.params["up_timeout_s"]),
                                         on_fail=self.backend.on_db_fail)
        if up is None:
            raise RuntimeError("database did not come back within up_timeout_s")
        return {"outage_observed": down is not None,
                "down_detected_after_s": round(down, 3) if down is not None else None,
                "unreachable_s": round(up, 3), "since_action_s": round(loop.time() - t0, 3)}


async def wait_unreachable(dsn_fn, timeout: float, interval: float = 0.25) -> float | None:
    import asyncpg
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    while loop.time() - t0 < timeout:
        try:
            conn = await asyncpg.connect(dsn_fn(), timeout=2)
            try:
                await conn.fetchval("SELECT 1")
            finally:
                await conn.close()
        except Exception:
            return loop.time() - t0
        await asyncio.sleep(interval)
    return None


class NetworkPartition(Injector):
    fault = "network_partition"

    async def choose(self):
        live = [w for w in await self.backend.live_workers() if w not in self.backend.stalled]
        if not live:
            raise RuntimeError("no live workers to partition")
        spec = self.params.get("workers", 0.5)
        if spec == "all":
            k = len(live)
        elif isinstance(spec, float) and spec <= 1:
            k = max(1, round(len(live) * spec))
        else:
            k = min(len(live), int(spec))
        busy = await self.rundb.busy_workers()
        ranked = sorted(live, key=lambda w: (w not in busy, self.rng.random()))
        chosen = sorted(ranked[:k])
        name = f"bw-part-{self.rundb.run_id[-12:]}-{self.rng.randrange(10**6):06d}".lower()
        name = "".join(c if c.isalnum() or c == "-" else "-" for c in name)[:63].strip("-")
        return {"kind": "workers", "chaos": name, "count": k, "of": len(live)}, chosen

    def clear_after(self):
        return float(self.params["seconds"])

    async def act(self, rec):
        rec.state["needs_clear"] = True
        return await asyncio.to_thread(self.backend.partition, rec.target["chaos"],
                                       rec.workers, float(self.params["seconds"]))

    async def clear(self, rec):
        return await asyncio.to_thread(self.backend.heal, rec.target["chaos"])


INJECTORS = {c.fault: c for c in (PodKill, WorkerStall, NodeLoss, SpotInterruption,
                                  DbRestart, NetworkPartition)}


def make_injector(fault: str, backend: Backend, rundb: events.RunDb, rng: random.Random,
                  params: dict | None = None) -> Injector:
    if fault not in INJECTORS:
        raise ValueError(f"unknown fault {fault!r}; choose from {', '.join(FAULT_TYPES)}")
    return INJECTORS[fault](backend, rundb, rng, params)
