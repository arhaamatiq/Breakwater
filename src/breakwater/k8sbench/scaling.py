"""Scaling benchmark: steady-state throughput at pinned worker counts.

For every node count (optional; AWS: a command template that resizes the node
group, then wait for that many Ready nodes) and every worker count N:
  1. pin the worker Deployment at N replicas (KEDA paused with
     autoscaling.keda.sh/paused-replicas=N, Deployment scaled to N) and wait
     until N pods are Ready and N workers heartbeat in Postgres;
  2. submit a fixed CPU workload of max(min_trials, N * trials_per_worker)
     identical trials (units work units each) as its own experiment;
  3. wait for drain, then measure steady-state throughput (analysis.steady_state:
     warm-up and drain windows excluded), latency percentiles, and the ledger
     checks for that experiment.
Efficiency per point: E(N) = T(N) / ((N/N0) * T(N0)). KEDA is un-paused (its
previous annotation restored) at the end, also on failure.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from . import analysis, events, workload
from .backends import Backend
from .campaign import CampaignConfig, analyze_run, environment, log, submit_trials
from .reporting import harness_info, utcnow, write_report


@dataclass
class ScaleConfig:
    run_id: str
    out_dir: str
    workers: list[int] = field(default_factory=lambda: [1, 2, 4, 8, 16, 32, 64, 96])
    node_counts: list[int] | None = None
    node_scale_cmd: str | None = None
    node_selector: str | None = None
    workload: str = "cpu"            # cpu or io
    units: int = 4
    io_ms: int = 2000
    trials_per_worker: int = 16
    min_trials: int = 32
    warmup_s: float | None = None
    seed: int = 0
    max_attempts: int = 5
    timeout_s: float = 3600.0
    poll_s: float = 1.0
    settle_s: float = 2.0
    tag_env: bool = False
    argv: list[str] | None = None


async def _drain(rundb: events.RunDb, timeout_s: float, poll_s: float) -> float | None:
    t0 = time.monotonic()
    last = 0.0
    while time.monotonic() - t0 < timeout_s:
        st = await rundb.status()
        if st and st["pending"] == 0:
            return time.monotonic() - t0
        if st and time.monotonic() - last > 15:
            last = time.monotonic()
            log(f"  results={st['results']}/{st['total']} states={st['states']}")
        await asyncio.sleep(poll_s)
    return None


async def run_point(cfg: ScaleConfig, backend: Backend, n: int, nodes: int | None) -> dict:
    exp_id = f"k8sb-{cfg.run_id}-n{nodes if nodes else 'x'}-w{n}"
    n_trials = max(cfg.min_trials, n * cfg.trials_per_worker)
    log(f"point workers={n} nodes={nodes or '-'}: pinning")
    names = await backend.set_workers(n)
    rundb = events.RunDb(backend.dsn, cfg.run_id, [exp_id], on_fail=backend.on_db_fail)
    trials = workload.build_trials(exp_id, n=n_trials, workload=cfg.workload, units=cfg.units,
                                   io_ms=cfg.io_ms, seed=cfg.seed,
                                   env=getattr(backend, "marker", None) if cfg.tag_env else None)
    sub = CampaignConfig(run_id=cfg.run_id, out_dir=cfg.out_dir, trials=n_trials,
                         workload=cfg.workload, units=cfg.units, seed=cfg.seed,
                         max_attempts=cfg.max_attempts)
    await submit_trials(sub, backend, exp_id, trials)
    each = f"{cfg.units} units" if cfg.workload == "cpu" else f"{cfg.io_ms} ms wait"
    log(f"  submitted {n_trials} {cfg.workload} trials ({each} each) as {exp_id}")
    try:
        took = await _drain(rundb, cfg.timeout_s, cfg.poll_s)
    except BaseException:
        await rundb.cancel_pending("k8sbench: scaling run aborted")
        raise
    if took is None:
        await rundb.cancel_pending("k8sbench: scaling point timed out")
    if cfg.settle_s:
        await asyncio.sleep(cfg.settle_s)
    res = await analyze_run(backend.dsn(), [exp_id], None, n_workers=n, warmup_s=cfg.warmup_s)
    st = res["throughput"].get("steady", {})
    log(f"  steady={st.get('throughput_per_s')}/s window={st.get('window_s')}s "
        f"engaged={st.get('workers_engaged')}/{n} correct={res['correct']}")
    return {"workers": n, "nodes": nodes, "experiment_id": exp_id, "trials": n_trials,
            "worker_ids": names, "drain_s": round(took, 3) if took else None,
            "timed_out": took is None, "throughput": res["throughput"],
            "latency": res["latency"], "accounting": res["accounting"],
            "checks": res["checks"], "correct": res["correct"]}


async def run_scaling(cfg: ScaleConfig, backend: Backend) -> dict:
    report: dict = {"kind": "scale", "run_id": cfg.run_id, "harness": harness_info(cfg.argv)}
    points: list[dict] = []
    try:
        await backend.setup()
        rundb = events.RunDb(backend.dsn, cfg.run_id, [])
        report["environment"] = {"before": await environment(backend, rundb)}
        for nodes in (cfg.node_counts or [None]):
            if nodes is not None:
                if not cfg.node_scale_cmd or not hasattr(backend, "scale_nodes"):
                    raise ValueError("--node-counts needs --node-scale-cmd on a kube backend")
                log(f"scaling node group to {nodes}")
                info = await asyncio.to_thread(backend.scale_nodes, nodes, cfg.node_scale_cmd,
                                               cfg.node_selector)
                report.setdefault("node_scaling", []).append({"nodes": nodes, **info})
            group = []
            for n in sorted(cfg.workers):
                p = await run_point(cfg, backend, n, nodes)
                p["environment"] = (await backend.environment())
                group.append(p)
            eff = analysis.scaling_efficiency(
                [(p["workers"], p["throughput"].get("steady", {}).get("throughput_per_s"))
                 for p in group])
            for p in group:
                p["efficiency"] = eff.get(p["workers"])
            points += group
        report["environment"]["after"] = await environment(backend, rundb)
    finally:
        if hasattr(backend, "unpin"):
            try:
                await asyncio.to_thread(backend.unpin)
            except Exception as e:
                log(f"could not restore KEDA annotation: {e}")
        await backend.teardown()
    report.update({"generated_at": utcnow(), "points": points,
                   "config": {**{k: v for k, v in cfg.__dict__.items() if k != "argv"},
                              "workload": {"kind": cfg.workload,
                                           **({"units": cfg.units,
                                               "rounds_per_unit": workload.ROUNDS_PER_UNIT}
                                              if cfg.workload == "cpu" else
                                              {"wait_ms": cfg.io_ms}),
                                           "trials_per_worker": cfg.trials_per_worker,
                                           "min_trials": cfg.min_trials}},
                   "correct": all(p["correct"] for p in points)})
    jp, mp = write_report(cfg.out_dir, report)
    log(f"report: {jp} / {mp}")
    return report
