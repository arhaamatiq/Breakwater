"""Where faults land and workers run.

  LocalBackend  worker processes on this machine (`python -m breakwater.worker`,
                the same entrypoint the pods run) against a local Postgres, the
                reaper from `python -m breakwater.api`. "Pods" are processes,
                "nodes" are groups of processes. For smoke tests without
                Kubernetes; no network partition or spot interruption.
  KindBackend   a kind cluster: kubectl for pods, `docker kill/stop/start` on
                the node containers for node loss, Chaos Mesh for partitions.
  AwsBackend    EKS + RDS: EC2 terminate / AWS FIS templates for node loss and
                spot interruption, `aws rds reboot-db-instance` for the database.

Every kubectl call names --context explicitly, so the harness never acts on
whatever context happens to be current.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from . import events
from .shell import Shell, CommandError

WORKER_SELECTOR = "app.kubernetes.io/name=breakwater,app.kubernetes.io/component=worker"
KEDA_PAUSE = "autoscaling.keda.sh/paused-replicas"
SETTING_VARS = ("BW_LEASE_SECONDS", "BW_HEARTBEAT_SECONDS", "BW_REAPER_INTERVAL",
                "BW_WORKER_DEAD_AFTER", "BW_WORKER_CONCURRENCY", "BW_EXECUTOR",
                "BW_MAX_ATTEMPTS", "BW_TRIAL_TIMEOUT")
CONTRACT_SETTINGS = {"BW_LEASE_SECONDS": "6", "BW_HEARTBEAT_SECONDS": "2",
                     "BW_REAPER_INTERVAL": "1"}
_SECRETISH = re.compile(r"DSN|SECRET|PASSWORD|TOKEN|KEY|CREDENTIAL", re.I)


class Unsupported(RuntimeError):
    pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def redact_env(env_list: list[dict]) -> dict:
    """k8s container env -> {name: value}, secrets never included."""
    out = {}
    for e in env_list or []:
        name = e.get("name", "")
        if "valueFrom" in e:
            src = next(iter(e["valueFrom"]), "valueFrom")
            out[name] = f"<{src}>"
        elif _SECRETISH.search(name):
            out[name] = "<redacted>"
        else:
            out[name] = e.get("value", "")
    return out


def instance_id_from_provider(provider_id: str) -> str | None:
    m = re.search(r"(i-[0-9a-f]{8,17})$", provider_id or "")
    return m.group(1) if m else None


def instance_ids_in(obj) -> list[str]:
    """Every EC2 instance id mentioned anywhere in a JSON document."""
    found = set(re.findall(r"\bi-[0-9a-f]{8,17}\b", json.dumps(obj)))
    return sorted(found)


def network_chaos_manifest(name: str, namespace: str, worker_pods: list[str], seconds: float,
                           *, target_labels: dict | None = None,
                           external_hosts: list[str] | None = None,
                           direction: str = "both") -> dict:
    """Chaos Mesh NetworkChaos partitioning the given worker pods from Postgres
    (in-cluster pods by label, or an external endpoint such as RDS)."""
    spec = {"action": "partition", "mode": "all",
            "selector": {"pods": {namespace: sorted(worker_pods)}},
            "duration": f"{max(1, int(round(seconds)))}s"}
    if not external_hosts and not target_labels:
        raise ValueError("partition needs target_labels or external_hosts")
    spec["direction"] = direction
    if target_labels:
        spec["target"] = {"mode": "all", "selector": {"namespaces": [namespace],
                                                      "labelSelectors": dict(target_labels)}}
    if external_hosts:
        spec["direction"] = "to"            # externalTargets only support egress
        spec["externalTargets"] = list(external_hosts)
    return {"apiVersion": "chaos-mesh.org/v1alpha1", "kind": "NetworkChaos",
            "metadata": {"name": name, "namespace": namespace,
                         "labels": {"app.kubernetes.io/managed-by": "breakwater-k8sbench"}},
            "spec": spec}


# Runs inside the worker container (kubectl exec): signal the worker process.
# The pattern is assembled at runtime so this script's own command line never
# matches it. PID 1 cannot be stopped from inside its own PID namespace, so a
# worker that is PID 1 is reported, not silently ignored.
STALL_SCRIPT = r"""
import os, signal, sys
sig = getattr(signal, sys.argv[1])
pat = 'breakwater' + '.worker'
me = os.getpid()
hits = []
for p in os.listdir('/proc'):
    if not p.isdigit() or int(p) == me:
        continue
    try:
        cmd = open('/proc/%s/cmdline' % p, 'rb').read().replace(b'\0', b' ').decode()
    except OSError:
        continue
    if pat in cmd:
        hits.append(int(p))
targets = [p for p in hits if p != 1]
if not targets:
    print('PID1' if 1 in hits else 'NOPROC')
    sys.exit(3 if 1 in hits else 2)
for p in targets:
    os.kill(p, sig)
print('OK ' + ' '.join(map(str, targets)))
"""


class Backend:
    name = "base"
    supports: frozenset = frozenset()

    def __init__(self):
        self.stalled: set[str] = set()

    def dsn(self) -> str:
        raise NotImplementedError

    def on_db_fail(self) -> None:
        pass

    async def setup(self) -> None:
        pass

    async def teardown(self) -> None:
        pass

    async def live_workers(self) -> list[str]:
        raise NotImplementedError

    async def environment(self) -> dict:
        return {}

    def check(self, fault: str) -> None:
        if fault not in self.supports:
            raise Unsupported(f"backend {self.name!r} cannot inject {fault!r} "
                              f"(supports: {', '.join(sorted(self.supports))})")


# ====================================================================== local


class LocalBackend(Backend):
    name = "local"

    def __init__(self, dsn: str, *, workers: int = 3, nodes: int = 2, concurrency: int = 1,
                 settings: dict | None = None, log_dir: str | None = None, reaper: str = "api",
                 pg_container: str | None = None, executor: str | None = None,
                 tag: str = "lw", python: str | None = None, verbose: bool = False):
        super().__init__()
        self._dsn = dsn
        self.n_workers, self.n_nodes, self.concurrency = workers, max(1, nodes), concurrency
        self.settings = {**CONTRACT_SETTINGS, "BW_WORKER_DEAD_AFTER": "8", **(settings or {})}
        self.log_dir = Path(log_dir or tempfile.mkdtemp(prefix="k8sbench-logs-"))
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.reaper_mode = reaper
        self.pg_container = pg_container
        self.executor = executor or detect_executor()
        self.tag = tag
        self.python = python or sys.executable
        self.verbose = verbose
        self.shell = Shell(verbose=verbose)
        self.procs: dict[str, subprocess.Popen] = {}
        self.node_of: dict[str, str] = {}
        self.dead: set[str] = set()
        self.down_nodes: dict[str, int] = {}
        self._seq = 0
        self.api: subprocess.Popen | None = None
        self.api_port: int | None = None
        self._inline: asyncio.Task | None = None
        self.artifacts_dir: str | None = None     # created in setup(), removed in teardown()
        self.supports = frozenset({"pod_kill", "worker_stall", "node_loss"} |
                                  ({"db_restart"} if pg_container else set()))
        self.marker = {"BW_K8SBENCH_RUN": tag}

    def dsn(self) -> str:
        return self._dsn

    # ---- processes
    def _env(self, wid: str | None, node: str | None) -> dict:
        env = dict(os.environ)
        env.update(self.settings)
        env.update({"BW_DSN": self._dsn, "BW_EXECUTOR": self.executor,
                    "BW_WORKER_CONCURRENCY": str(self.concurrency),
                    "BW_METRICS_PORT": "0", "BW_TRACING": "0",
                    "BW_ARTIFACTS": f"file://{self.artifacts_dir}",
                    "PYTHONUNBUFFERED": "1"})
        if wid:
            env.update({"POD_NAME": wid, "NODE_NAME": node or ""})
        return env

    def _spawn(self, node: str) -> str:
        self._seq += 1
        wid = f"{self.tag}-{node}-w{self._seq}"
        out = open(self.log_dir / f"{wid}.log", "w")
        p = subprocess.Popen([self.python, "-m", "breakwater.worker", "--id", wid],
                             stdout=out, stderr=subprocess.STDOUT, env=self._env(wid, node),
                             start_new_session=True)
        out.close()
        self.procs[wid] = p
        self.node_of[wid] = node
        return wid

    def nodes(self) -> dict[str, list[str]]:
        out = {f"node{i}": [] for i in range(self.n_nodes)}
        for wid, node in self.node_of.items():
            if wid not in self.dead:
                out.setdefault(node, []).append(wid)
        return out

    def start_workers(self, n: int) -> list[str]:
        return [self._spawn(f"node{i % self.n_nodes}") for i in range(n)]

    async def stop_all_workers(self) -> None:
        for wid, p in self.procs.items():
            if p.poll() is None:
                for sig in (signal.SIGCONT, signal.SIGTERM):
                    try:
                        p.send_signal(sig)
                    except ProcessLookupError:
                        pass
        deadline = time.monotonic() + 15
        for p in self.procs.values():
            while p.poll() is None and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            if p.poll() is None:
                p.kill()
                p.wait()
        self.dead.update(self.procs)
        self.stalled.clear()

    async def _start_reaper(self) -> None:
        if self.reaper_mode == "inline":
            self._inline = asyncio.create_task(self._inline_reaper())
            return
        import httpx
        self.api_port = free_port()
        env = self._env(None, None)
        env.update({"BW_API_HOST": "127.0.0.1", "BW_API_PORT": str(self.api_port)})
        out = open(self.log_dir / "api.log", "w")
        self.api = subprocess.Popen([self.python, "-m", "breakwater.api"], stdout=out,
                                    stderr=subprocess.STDOUT, env=env, start_new_session=True)
        out.close()
        deadline = time.monotonic() + 30
        async with httpx.AsyncClient(timeout=2) as c:
            while time.monotonic() < deadline:
                if self.api.poll() is not None:
                    break
                try:
                    if (await c.get(f"http://127.0.0.1:{self.api_port}/healthz")).status_code == 200:
                        return
                except Exception:
                    pass
                await asyncio.sleep(0.3)
        raise RuntimeError(f"API (reaper) did not come up; see {self.log_dir / 'api.log'}")

    async def _inline_reaper(self) -> None:
        from .. import db as bwdb
        interval = float(self.settings["BW_REAPER_INTERVAL"])
        dead_after = float(self.settings["BW_WORKER_DEAD_AFTER"])
        pool = None
        while True:
            try:
                if pool is None:
                    pool = await bwdb.make_pool(self._dsn, min_size=1, max_size=2)
                await bwdb.reap_expired_leases(pool)
                await bwdb.mark_dead_workers(pool, dead_after)
            except asyncio.CancelledError:
                break
            except Exception:
                pool = None
            await asyncio.sleep(interval)
        if pool is not None:
            await pool.close()

    async def setup(self) -> None:
        self.artifacts_dir = tempfile.mkdtemp(prefix="k8sbench-artifacts-")
        await events.ensure_database(self._dsn)
        await self._start_reaper()
        self.start_workers(self.n_workers)
        await self.wait_workers(self.n_workers)

    async def wait_workers(self, n: int, timeout: float = 60) -> list[str]:
        ids = [w for w in self.procs if w not in self.dead]
        deadline = time.monotonic() + timeout
        alive: list[str] = []
        while time.monotonic() < deadline:
            conn = await events.connect(self._dsn)
            try:
                alive = [r["worker_id"] for r in await conn.fetch(
                    "SELECT worker_id FROM workers WHERE worker_id = ANY($1::text[]) "
                    "AND state = 'alive'", ids)]
            finally:
                await conn.close()
            if len(alive) >= n:
                return alive
            for wid in ids:
                if self.procs[wid].poll() is not None:
                    raise RuntimeError(f"worker {wid} exited; see {self.log_dir}/{wid}.log")
            await asyncio.sleep(0.3)
        raise RuntimeError(f"only {len(alive)}/{n} local workers registered within {timeout}s")

    async def set_workers(self, n: int, timeout: float = 90) -> list[str]:
        await self.stop_all_workers()
        self.start_workers(n)
        return await self.wait_workers(n, timeout)

    async def teardown(self) -> None:
        await self.stop_all_workers()
        if self._inline:
            self._inline.cancel()
            await asyncio.gather(self._inline, return_exceptions=True)
        if self.api and self.api.poll() is None:
            self.api.terminate()
            try:
                self.api.wait(10)
            except subprocess.TimeoutExpired:
                self.api.kill()
        if self.artifacts_dir:
            shutil.rmtree(self.artifacts_dir, ignore_errors=True)
        if self.executor == "docker":
            self.cleanup_containers()

    def cleanup_containers(self) -> int:
        """Remove Docker phase containers left by SIGKILLed workers: only those
        carrying this run's marker env (BW_K8SBENCH_RUN=<tag>)."""
        try:
            ids = self.shell.run(["docker", "ps", "-aq", "--filter", "label=breakwater.phase"],
                                 check=False).stdout.split()
            if not ids:
                return 0
            info = json.loads(self.shell.run(["docker", "inspect", *ids], check=False).stdout or "[]")
        except Exception:
            return 0
        mine = [c["Id"] for c in info
                if f"BW_K8SBENCH_RUN={self.tag}" in (c.get("Config", {}).get("Env") or [])]
        if mine:
            self.shell.run(["docker", "rm", "-f", *mine], check=False)
        return len(mine)

    async def live_workers(self) -> list[str]:
        return [w for w, p in self.procs.items() if w not in self.dead and p.poll() is None]

    # ---- fault primitives
    def kill_worker(self, wid: str, respawn: bool = True) -> dict:
        p = self.procs[wid]
        p.send_signal(signal.SIGKILL)
        p.wait()
        self.dead.add(wid)
        self.stalled.discard(wid)
        info = {"signal": "SIGKILL", "pid": p.pid}
        if respawn:   # like a Deployment replacing the pod: new identity, same "node"
            info["replacement"] = self._spawn(self.node_of[wid])
        return info

    def signal_worker(self, wid: str, sig: str) -> dict:
        p = self.procs[wid]
        p.send_signal(getattr(signal, sig))
        (self.stalled.add if sig == "SIGSTOP" else self.stalled.discard)(wid)
        return {"signal": sig, "pid": p.pid}

    def node_candidates(self) -> list[str]:
        return [n for n, ws in self.nodes().items() if ws and n not in self.down_nodes]

    def workers_on_node(self, node: str) -> list[str]:
        return self.nodes().get(node, [])

    def node_down(self, node: str, mode: str = "kill") -> dict:
        ws = self.workers_on_node(node)
        for w in ws:
            self.kill_worker(w, respawn=False)
        self.down_nodes[node] = len(ws)
        return {"killed": ws}

    def node_up(self, node: str) -> dict:
        n = self.down_nodes.pop(node, 0)
        return {"started": [self._spawn(node) for _ in range(n)]}

    def db_restart(self) -> dict:
        if not self.pg_container:
            raise Unsupported("local db_restart needs --pg-container (it restarts that container)")
        r = self.shell.run(["docker", "restart", "-t", "5", self.pg_container], timeout=120)
        return {"command": r.summary()}

    async def environment(self) -> dict:
        return {"cluster_type": "local-processes", "host": platform.node(),
                "platform": platform.platform(), "cpu_count": os.cpu_count(),
                "node_count": self.n_nodes, "nodes_simulated": True,
                "instance_type": f"local ({platform.machine()})",
                "worker_count": len(await self.live_workers()),
                "worker_concurrency": self.concurrency, "executor": self.executor,
                "reaper": "breakwater.api (leader-elected)" if self.reaper_mode == "api"
                else "inline (harness)",
                "settings": {k: self.settings.get(k) for k in
                             ("BW_LEASE_SECONDS", "BW_HEARTBEAT_SECONDS",
                              "BW_REAPER_INTERVAL", "BW_WORKER_DEAD_AFTER")},
                "worker_command": f"{self.python} -m breakwater.worker --id <id>"}


def detect_executor() -> str:
    """subprocess when this checkout's runner supports it (no Docker per trial), else docker."""
    try:
        from .. import runner
        if "subprocess" in getattr(runner, "EXECUTORS", ()):
            return "subprocess"
    except Exception:
        pass
    return "docker"


# ====================================================================== kube


def parse_pod(item: dict) -> dict:
    md, spec, st = item.get("metadata", {}), item.get("spec", {}), item.get("status", {})
    cs = st.get("containerStatuses") or []
    return {"name": md.get("name"), "uid": md.get("uid"), "node": spec.get("nodeName"),
            "phase": st.get("phase"),
            "ready": bool(cs) and all(c.get("ready") for c in cs),
            "terminating": bool(md.get("deletionTimestamp")),
            "containers": [c.get("name") for c in spec.get("containers", [])],
            "restarts": sum(c.get("restartCount", 0) for c in cs),
            "pvc": [v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes", [])
                    if "persistentVolumeClaim" in v],
            "labels": md.get("labels", {})}


def parse_node(item: dict) -> dict:
    md, spec, st = item.get("metadata", {}), item.get("spec", {}), item.get("status", {})
    labels = md.get("labels", {})
    conds = {c.get("type"): c.get("status") for c in st.get("conditions", [])}
    alloc = st.get("allocatable", {})
    return {"name": md.get("name"), "ready": conds.get("Ready") == "True",
            "unschedulable": bool(spec.get("unschedulable")),
            "provider_id": spec.get("providerID", ""),
            "instance_type": labels.get("node.kubernetes.io/instance-type")
            or labels.get("beta.kubernetes.io/instance-type"),
            "capacity_type": labels.get("eks.amazonaws.com/capacityType")
            or labels.get("karpenter.sh/capacity-type"),
            "nodegroup": labels.get("eks.amazonaws.com/nodegroup"),
            "zone": labels.get("topology.kubernetes.io/zone"),
            "control_plane": "node-role.kubernetes.io/control-plane" in labels
            or "node-role.kubernetes.io/master" in labels,
            "cpu": alloc.get("cpu"), "memory": alloc.get("memory"),
            "kubelet": st.get("nodeInfo", {}).get("kubeletVersion")}


class Kube:
    def __init__(self, shell: Shell, context: str | None, namespace: str):
        self.shell, self.context, self.namespace = shell, context, namespace

    def argv(self, *args, namespaced: bool = True) -> list[str]:
        a = ["kubectl"]
        if self.context:
            a += ["--context", self.context]
        if namespaced:
            a += ["-n", self.namespace]
        return a + list(args)

    def run(self, *args, namespaced=True, input=None, check=True, timeout=120):
        return self.shell.run(self.argv(*args, namespaced=namespaced), input=input,
                              check=check, timeout=timeout)

    def json(self, *args, namespaced=True, check=True) -> dict:
        r = self.run(*args, "-o", "json", namespaced=namespaced, check=check)
        return json.loads(r.stdout) if r.rc == 0 and r.stdout.strip() else {}

    def pods(self, selector: str) -> list[dict]:
        return [parse_pod(i) for i in self.json("get", "pods", "-l", selector).get("items", [])]

    def nodes(self) -> list[dict]:
        return [parse_node(i) for i in self.json("get", "nodes", namespaced=False).get("items", [])]

    def service_selector(self, name: str) -> dict:
        return self.json("get", "svc", name, check=False).get("spec", {}).get("selector") or {}


class KubeBackend(Backend):
    name = "kube"
    cluster_type = "kubernetes"
    supports = frozenset({"pod_kill", "worker_stall", "db_restart", "network_partition"})

    def __init__(self, shell: Shell, *, context: str | None, namespace: str, dsn: str,
                 worker_deployment: str = "breakwater-worker", worker_selector: str = WORKER_SELECTOR,
                 worker_container: str | None = None, api_deployment: str = "breakwater-api",
                 pg_service: str = "breakwater-postgres", minio_service: str = "breakwater-minio",
                 port_forward: bool = False, local_port: int | None = None,
                 allow_stateful_node: bool = False, allow_ephemeral_db: bool = False,
                 stall_method: str = "auto", partition_direction: str = "both",
                 node_stop_mode: str = "kill", db_restart_method: str = "auto",
                 dsn_secret: str | None = None):
        super().__init__()
        self.shell = shell
        self.kube = Kube(shell, context, namespace)
        self.namespace = namespace
        self._dsn = dsn
        self.worker_deployment, self.worker_selector = worker_deployment, worker_selector
        self.worker_container = worker_container
        self.api_deployment, self.pg_service, self.minio_service = api_deployment, pg_service, minio_service
        self.allow_stateful_node, self.allow_ephemeral_db = allow_stateful_node, allow_ephemeral_db
        self.stall_method, self.partition_direction = stall_method, partition_direction
        self.node_stop_mode = node_stop_mode
        self.db_restart_method = db_restart_method
        self.dsn_secret = dsn_secret
        self.pf: PortForward | None = (PortForward(self.kube, pg_service, local_port=local_port)
                                       if port_forward else None)
        self._keda_prev: tuple[str, str | None] | None = None

    # ---- db access
    def dsn(self) -> str:
        if self.pf:
            return events.with_hostport(self._dsn, "127.0.0.1", self.pf.local_port)
        return self._dsn

    def on_db_fail(self) -> None:
        if self.pf:
            self.pf.ensure(restart=True)

    def load_dsn_secret(self) -> None:
        """Take the DSN from a k8s Secret (`name` or `name:key`, key default `dsn`)
        at runtime; the value is never logged or written to a report."""
        if not self.dsn_secret or getattr(self, "_dsn_loaded", False):
            return
        import base64
        name, _, key = self.dsn_secret.partition(":")
        key = key or "dsn"
        r = self.kube.run("get", "secret", name, "-o", "jsonpath={.data." + key + "}")
        self._dsn = base64.b64decode(r.stdout.strip()).decode()
        r.stdout = "<secret>"                      # keep it out of the command history
        self._dsn_loaded = True

    async def setup(self) -> None:
        await asyncio.to_thread(self.load_dsn_secret)
        if self.pf:
            self.pf.ensure()
        if await events.wait_reachable(self.dsn(), timeout=60, on_fail=self.on_db_fail) is None:
            raise RuntimeError(f"Postgres unreachable at {events.redact_dsn(self.dsn())}")

    async def teardown(self) -> None:
        if self.pf:
            self.pf.stop()

    # ---- workers
    def worker_pods(self) -> list[dict]:
        return self.kube.pods(self.worker_selector)

    async def live_workers(self) -> list[str]:
        pods = await asyncio.to_thread(self.worker_pods)
        return [p["name"] for p in pods if p["phase"] == "Running" and not p["terminating"]]

    def kill_worker(self, wid: str, respawn: bool = True) -> dict:
        r = self.kube.run("delete", "pod", wid, "--grace-period=0", "--force", "--wait=false")
        self.stalled.discard(wid)
        return {"command": r.summary()}

    def _container_args(self, pod: str) -> list[str]:
        return ["-c", self.worker_container] if self.worker_container else []

    def _signal_exec(self, wid: str, sig: str):
        return self.kube.run("exec", wid, *self._container_args(wid), "--", "python", "-c",
                             STALL_SCRIPT, sig, check=False, timeout=30)

    def signal_worker(self, wid: str, sig: str) -> dict:
        r = self._signal_exec(wid, sig)
        if r.rc != 0:
            raise RuntimeError(f"could not {sig} worker in {wid}: rc={r.rc} {r.stdout.strip()} "
                               f"{r.stderr.strip()[-200:]}" +
                               (" (worker is PID 1: use --stall-method node on kind)"
                                if "PID1" in r.stdout else ""))
        (self.stalled.add if sig == "SIGSTOP" else self.stalled.discard)(wid)
        return {"method": "exec", "command": r.summary(), "out": r.stdout.strip()}

    def stateful_nodes(self) -> set[str]:
        nodes = set()
        for svc in (self.pg_service, self.minio_service):
            sel = self.kube.service_selector(svc)
            if sel:
                for p in self.kube.pods(",".join(f"{k}={v}" for k, v in sel.items())):
                    if p["node"]:
                        nodes.add(p["node"])
        return nodes

    def node_candidates(self) -> list[str]:
        nodes = {n["name"]: n for n in self.kube.nodes()}
        with_workers = {p["node"] for p in self.worker_pods() if p["node"] and not p["terminating"]}
        bad = set() if self.allow_stateful_node else self.stateful_nodes()
        return sorted(n for n in with_workers
                      if n in nodes and nodes[n]["ready"] and not nodes[n]["control_plane"]
                      and n not in bad)

    def workers_on_node(self, node: str) -> list[str]:
        return [p["name"] for p in self.worker_pods() if p["node"] == node and not p["terminating"]]

    def worker_node_map(self) -> dict[str, str]:
        return {p["name"]: p["node"] for p in self.worker_pods() if p["node"]}

    def node_down(self, node: str, mode: str = "kill") -> dict:
        raise Unsupported(f"node_loss is not implemented for backend {self.name!r}")

    def node_up(self, node: str) -> dict:
        return {}

    # ---- database
    def pg_pods(self) -> list[dict]:
        sel = self.kube.service_selector(self.pg_service)
        if not sel:
            raise Unsupported(f"service {self.pg_service!r} not found in {self.namespace!r}")
        return self.kube.pods(",".join(f"{k}={v}" for k, v in sel.items()))

    def db_restart(self) -> dict:
        """Restart the in-cluster Postgres.

        pod-delete         delete the pod (the StatefulSet recreates it); needs a
                           PVC, else the database comes back empty
        container-restart  SIGINT to the postmaster (PID 1 in the container, which
                           handles it: fast shutdown, like a managed-database
                           reboot); the container exits and the kubelet restarts
                           it in the same pod, on the same volume, emptyDir included
        auto               pod-delete when every pod has a PVC, else container-restart
        """
        pods = [p for p in self.pg_pods() if not p["terminating"]]
        if not pods:
            raise RuntimeError("no running postgres pod behind service " + self.pg_service)
        no_pvc = [p["name"] for p in pods if not p["pvc"]]
        method = self.db_restart_method
        if method == "auto":
            method = "container-restart" if no_pvc else "pod-delete"
        if method == "container-restart":
            out = {"method": method, "signal": "SIGINT", "pods": [], "commands": []}
            for p in pods:
                before = p["restarts"]
                r = self.kube.run("exec", p["name"], "-c", p["containers"][0], "--",
                                  "sh", "-c", "kill -INT 1")
                out["pods"].append({"name": p["name"], "restarts_before": before,
                                    "pvc": p["pvc"]})
                out["commands"].append(r.summary())
            return out
        if no_pvc and not self.allow_ephemeral_db:
            raise RuntimeError(f"refusing to delete {no_pvc}: no PersistentVolumeClaim, the "
                               "database would come back empty (pass --allow-ephemeral-db "
                               "or use --db-restart-method container-restart)")
        r = self.kube.run("delete", "pod", *[p["name"] for p in pods], "--wait=false")
        return {"method": "pod-delete", "pods": [p["name"] for p in pods],
                "command": r.summary()}

    # ---- network partition (Chaos Mesh)
    def partition_target(self) -> dict:
        """Postgres pods by label AND the Service's ClusterIP. Workers dial the
        Service; kube-proxy DNATs ClusterIP -> pod IP in the node's network
        namespace, after the packet has left the pod, so rules matching only
        pod IPs inside the worker pods never see that traffic (a pods-only
        partition measured on kind left every worker connected)."""
        svc = self.kube.json("get", "svc", self.pg_service, check=False).get("spec", {})
        out = {"target_labels": svc.get("selector") or {}}
        ip = svc.get("clusterIP")
        if ip and ip != "None":
            out["external_hosts"] = [ip]
        return out

    def partition(self, name: str, workers: list[str], seconds: float) -> dict:
        crd = self.kube.run("get", "crd", "networkchaos.chaos-mesh.org", namespaced=False,
                            check=False)
        if crd.rc != 0:
            raise Unsupported("Chaos Mesh NetworkChaos CRD not installed")
        tgt = self.partition_target()
        manifest = network_chaos_manifest(name, self.namespace, workers, seconds,
                                          direction=self.partition_direction, **tgt)
        r = self.kube.run("apply", "-f", "-", input=json.dumps(manifest))
        return {"chaos": name, "manifest": manifest, "command": r.summary()}

    def heal(self, name: str) -> dict:
        r = self.kube.run("delete", "networkchaos", name, "--ignore-not-found", "--wait=false",
                          check=False)
        return {"command": r.summary()}

    # ---- scaling
    def scaled_object(self) -> dict | None:
        doc = self.kube.json("get", "scaledobjects.keda.sh", check=False)
        for so in doc.get("items", []):
            if so.get("spec", {}).get("scaleTargetRef", {}).get("name") == self.worker_deployment:
                return so
        return None

    def pin_workers(self, n: int) -> dict:
        so = self.scaled_object()
        info = {}
        if so is not None:
            name = so["metadata"]["name"]
            if self._keda_prev is None:
                self._keda_prev = (name, so["metadata"].get("annotations", {}).get(KEDA_PAUSE))
            self.kube.run("annotate", "scaledobject", name, f"{KEDA_PAUSE}={n}", "--overwrite")
            info["scaledobject"] = name
        self.kube.run("scale", "deployment", self.worker_deployment, f"--replicas={n}")
        return info

    def unpin(self) -> None:
        if self._keda_prev is None:
            return
        name, prev = self._keda_prev
        if prev is None:
            self.kube.run("annotate", "scaledobject", name, f"{KEDA_PAUSE}-", check=False)
        else:
            self.kube.run("annotate", "scaledobject", name, f"{KEDA_PAUSE}={prev}",
                          "--overwrite", check=False)
        self._keda_prev = None

    async def set_workers(self, n: int, timeout: float = 600) -> list[str]:
        await asyncio.to_thread(self.pin_workers, n)
        deadline = time.monotonic() + timeout
        names: list[str] = []
        while time.monotonic() < deadline:
            pods = await asyncio.to_thread(self.worker_pods)
            running = [p for p in pods if p["ready"] and not p["terminating"]]
            if len(running) == n and len(pods) == n:
                names = [p["name"] for p in running]
                try:
                    conn = await events.connect(self.dsn())
                    try:
                        alive = await conn.fetchval(
                            """SELECT count(*) FROM workers WHERE worker_id = ANY($1::text[])
                               AND state = 'alive' AND last_heartbeat > now() - interval '10 seconds'""",
                            names)
                    finally:
                        await conn.close()
                    if alive == n:
                        return names
                except Exception:
                    self.on_db_fail()
            await asyncio.sleep(2)
        raise RuntimeError(f"{self.worker_deployment} did not reach {n} ready, registered "
                           f"workers within {timeout}s")

    def scale_nodes(self, n: int, command_template: str, node_selector: str | None,
                    timeout: float = 1200) -> dict:
        r = self.shell.run(shlex.split(command_template.format(n=n)), timeout=300)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            args = ["get", "nodes"] + (["-l", node_selector] if node_selector else [])
            items = self.kube.json(*args, namespaced=False).get("items", [])
            ready = [parse_node(i) for i in items]
            ready = [x for x in ready if x["ready"] and not x["control_plane"]]
            if len(ready) == n:
                return {"command": r.summary(), "ready_nodes": [x["name"] for x in ready]}
            time.sleep(10)
        raise RuntimeError(f"node count did not reach {n} within {timeout}s")

    # ---- metadata
    def _deployment(self, name: str) -> dict:
        d = self.kube.json("get", "deployment", name, check=False)
        if not d:
            return {"name": name, "found": False}
        tpl = d.get("spec", {}).get("template", {}).get("spec", {})
        ctrs = tpl.get("containers", [])
        c = ctrs[0] if ctrs else {}
        return {"name": name, "found": True, "replicas": d.get("spec", {}).get("replicas"),
                "ready_replicas": d.get("status", {}).get("readyReplicas"),
                "image": c.get("image"), "env": redact_env(c.get("env", [])),
                "resources": c.get("resources", {}),
                "termination_grace_period_s": tpl.get("terminationGracePeriodSeconds"),
                "tolerations": tpl.get("tolerations", [])}

    async def environment(self) -> dict:
        def collect():
            ver = self.kube.json("version", namespaced=False, check=False)
            nodes = self.kube.nodes()
            workers = self._deployment(self.worker_deployment)
            api = self._deployment(self.api_deployment)
            pods = self.worker_pods()
            so = self.scaled_object()
            chaos = self.kube.run("get", "crd", "networkchaos.chaos-mesh.org",
                                  namespaced=False, check=False).rc == 0
            return ver, nodes, workers, api, pods, so, chaos
        ver, nodes, workers, api, pods, so, chaos = await asyncio.to_thread(collect)
        settings = {}
        for k in ("BW_LEASE_SECONDS", "BW_HEARTBEAT_SECONDS", "BW_WORKER_CONCURRENCY",
                  "BW_EXECUTOR"):
            settings[k] = (workers.get("env") or {}).get(k)
        for k in ("BW_REAPER_INTERVAL", "BW_WORKER_DEAD_AFTER", "BW_LEASE_SECONDS"):
            settings[f"api.{k}"] = (api.get("env") or {}).get(k)
        non_cp = [n for n in nodes if not n["control_plane"]]
        provider = (nodes[0]["provider_id"].split(":")[0] if nodes else "")
        return {
            "cluster_type": self.cluster_type_from(provider),
            "context": self.kube.context, "namespace": self.namespace,
            "server_version": (ver.get("serverVersion") or {}).get("gitVersion"),
            "node_count": len(nodes), "worker_node_count": len(non_cp),
            "instance_types": dict(Counter(n["instance_type"] or "unknown" for n in non_cp)),
            "capacity_types": dict(Counter(n["capacity_type"] or "unknown" for n in non_cp)),
            "nodes": nodes,
            "worker_count": sum(1 for p in pods if p["ready"] and not p["terminating"]),
            "worker_pods_per_node": dict(Counter(p["node"] for p in pods if not p["terminating"])),
            "worker_deployment": workers, "api_deployment": api,
            "settings": settings,
            "settings_note": "None = not set in the Deployment env; config.py default applies",
            "scaledobject": None if so is None else {
                "name": so["metadata"]["name"],
                "min": so.get("spec", {}).get("minReplicaCount"),
                "max": so.get("spec", {}).get("maxReplicaCount"),
                "paused_replicas": so["metadata"].get("annotations", {}).get(KEDA_PAUSE)},
            "chaos_mesh_networkchaos_crd": chaos,
            "postgres_port_forward": bool(self.pf),
        }

    def cluster_type_from(self, provider: str) -> str:
        return {"kind": "kind", "aws": "eks"}.get(provider, self.cluster_type)


class KindBackend(KubeBackend):
    name = "kind"
    cluster_type = "kind"
    supports = frozenset({"pod_kill", "worker_stall", "node_loss", "db_restart",
                          "network_partition"})

    def __init__(self, shell: Shell, *, kind_cluster: str = "breakwater", **kw):
        if not kw.get("context"):
            kw["context"] = f"kind-{kind_cluster}"
        super().__init__(shell, **kw)
        self.kind_cluster = kind_cluster

    def signal_worker(self, wid: str, sig: str) -> dict:
        if self.stall_method in ("auto", "exec"):
            r = self._signal_exec(wid, sig)
            if r.rc == 0:
                (self.stalled.add if sig == "SIGSTOP" else self.stalled.discard)(wid)
                return {"method": "exec", "command": r.summary(), "out": r.stdout.strip()}
            if self.stall_method == "exec":
                raise RuntimeError(f"exec {sig} failed in {wid}: {r.stdout.strip()} "
                                   f"{r.stderr.strip()[-200:]}")
        # From the node container's PID namespace (an ancestor of the pod's) the
        # worker is an ordinary process even if it is PID 1 inside the pod.
        node = self.worker_node_map().get(wid)
        if not node:
            raise RuntimeError(f"pod {wid} has no node")
        # pod names are [a-z0-9.-]; "[b]" keeps pkill's own argv from matching
        pattern = "[b]reakwater[.]worker.*" + wid.replace(".", "[.]")
        r = self.shell.run(["docker", "exec", node, "pkill", f"-{sig.replace('SIG', '')}",
                            "-f", pattern], timeout=30)
        (self.stalled.add if sig == "SIGSTOP" else self.stalled.discard)(wid)
        return {"method": "node", "node": node, "command": r.summary()}

    def node_down(self, node: str, mode: str | None = None) -> dict:
        mode = mode or self.node_stop_mode
        argv = ["docker", "kill", node] if mode == "kill" else ["docker", "stop", "-t", "10", node]
        r = self.shell.run(argv, timeout=120)
        return {"mode": mode, "container": node, "command": r.summary()}

    def node_up(self, node: str) -> dict:
        r = self.shell.run(["docker", "start", node], timeout=120)
        return {"container": node, "command": r.summary()}


class AwsBackend(KubeBackend):
    name = "aws"
    cluster_type = "eks"
    supports = frozenset({"pod_kill", "worker_stall", "node_loss", "spot_interruption",
                          "db_restart", "network_partition"})

    def __init__(self, shell: Shell, *, region: str | None = None, profile: str | None = None,
                 rds_instance_id: str | None = None, rds_force_failover: bool = False,
                 db_host: str | None = None, node_loss_method: str = "terminate",
                 fis_node_template: str | None = None, fis_spot_template: str | None = None,
                 instance_id: str | None = None, **kw):
        super().__init__(shell, **kw)
        self.region, self.profile = region, profile
        self.rds_instance_id, self.rds_force_failover = rds_instance_id, rds_force_failover
        self.db_host = db_host
        self.node_loss_method = node_loss_method
        self.fis_node_template, self.fis_spot_template = fis_node_template, fis_spot_template
        self.instance_id = instance_id

    def aws(self, *args) -> list[str]:
        a = ["aws"]
        if self.region:
            a += ["--region", self.region]
        if self.profile:
            a += ["--profile", self.profile]
        return a + list(args) + ["--output", "json"]

    def instance_of(self, node: str) -> str | None:
        for n in self.kube.nodes():
            if n["name"] == node:
                return instance_id_from_provider(n["provider_id"])
        return None

    def nodes_of_instances(self, instance_ids: list[str]) -> list[str]:
        want = set(instance_ids)
        return sorted(n["name"] for n in self.kube.nodes()
                      if instance_id_from_provider(n["provider_id"]) in want)

    def terminate(self, node: str | None) -> dict:
        """Take the node's EC2 instance away. `terminate` is a graceful OS shutdown, so pods get
        SIGTERM and may finish or release their trials first; `force-stop` cuts power (no
        shutdown, no SIGTERM), the abrupt loss a hardware or host failure causes. The node
        group replaces either one."""
        iid = self.instance_id or (self.instance_of(node) if node else None)
        if not iid:
            raise RuntimeError(f"no EC2 instance id for node {node!r} (pass --instance-id)")
        if self.node_loss_method == "force-stop":
            r = self.shell.run(self.aws("ec2", "stop-instances", "--force", "--instance-ids", iid))
        else:
            r = self.shell.run(self.aws("ec2", "terminate-instances", "--instance-ids", iid))
        return {"instance_id": iid, "node": node, "method": self.node_loss_method,
                "command": r.summary()}

    def start_fis(self, template_id: str, tags: dict) -> dict:
        tag_arg = ",".join(f"{k}={v}" for k, v in tags.items())
        r = self.shell.run(self.aws("fis", "start-experiment", "--experiment-template-id",
                                    template_id, "--tags", tag_arg))
        exp = json.loads(r.stdout or "{}").get("experiment", {})
        return {"template_id": template_id, "experiment_id": exp.get("id"),
                "state": (exp.get("state") or {}).get("status"), "command": r.summary()}

    def fis_resolved_instances(self, experiment_id: str) -> list[str]:
        r = self.shell.run(self.aws("fis", "list-experiment-resolved-targets",
                                    "--experiment-id", experiment_id), check=False)
        return instance_ids_in(json.loads(r.stdout or "{}")) if r.rc == 0 else []

    def db_restart(self) -> dict:
        if not self.rds_instance_id:
            return super().db_restart()          # in-cluster Postgres
        argv = self.aws("rds", "reboot-db-instance", "--db-instance-identifier",
                        self.rds_instance_id)
        if self.rds_force_failover:
            argv.insert(-2, "--force-failover")
        r = self.shell.run(argv)
        return {"rds_instance_id": self.rds_instance_id,
                "force_failover": self.rds_force_failover, "command": r.summary()}

    def partition_target(self) -> dict:
        if self.db_host or self.rds_instance_id:
            from urllib.parse import urlparse
            host = self.db_host or urlparse(self._dsn).hostname
            if not host or host in ("127.0.0.1", "localhost"):
                raise RuntimeError("partition from RDS needs --db-host <rds endpoint>")
            return {"external_hosts": [host]}
        return super().partition_target()


# ====================================================================== port-forward


class PortForward:
    """`kubectl port-forward svc/<pg>` kept alive across Postgres pod restarts."""

    def __init__(self, kube: Kube, service: str, remote_port: int = 5432,
                 local_port: int | None = None):
        self.kube, self.service, self.remote_port = kube, service, remote_port
        self.local_port = local_port or free_port()
        self.proc: subprocess.Popen | None = None
        self.restarts = 0
        self._last_start = 0.0

    def _ready(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self.local_port), timeout=0.5):
                return True
        except OSError:
            return False

    def ensure(self, restart: bool = False) -> None:
        if self.proc and self.proc.poll() is None and not restart:
            return
        if restart and time.monotonic() - self._last_start < 2.0:
            return                      # rate limit: callers retry every poll
        self._last_start = time.monotonic()
        self.stop()
        self.proc = subprocess.Popen(
            self.kube.argv("port-forward", f"svc/{self.service}",
                           f"{self.local_port}:{self.remote_port}"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.restarts += 1
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and self.proc.poll() is None:
            if self._ready():
                return
            time.sleep(0.2)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
