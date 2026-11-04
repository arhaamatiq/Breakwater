"""python -m breakwater.k8sbench {campaign,scale,analyze,inject,env} ...

Backends: --backend local (worker processes here), kind (cluster `breakwater`,
context kind-breakwater), aws (EKS; pass --context). See docs/failure-testing.md.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
from pathlib import Path

from ..config import CFG
from . import events
from .backends import AwsBackend, KindBackend, LocalBackend, WORKER_SELECTOR
from .campaign import (CampaignConfig, analyze_run, build_schedule, log, new_run_id, parse_mix,
                       run_campaign)
from .faults import DEFAULT_PARAMS, FAULT_TYPES, make_injector
from .reporting import harness_info, iso, utcnow, write_report
from .scaling import ScaleConfig, run_scaling
from .shell import Shell

DEFAULT_MIX = {
    "local": "pod_kill=2,worker_stall=2,node_loss=1",
    "kind": "pod_kill=3,worker_stall=2,node_loss=1,db_restart=1,network_partition=1",
    "aws": "pod_kill=3,worker_stall=2,node_loss=1,db_restart=1,network_partition=1",
}


def _ints(s: str) -> list[int]:
    return [int(x) for x in s.split(",") if x.strip()]


def _num(v: str):
    if v == "all":
        return v
    try:
        return int(v)
    except ValueError:
        return float(v)


def backend_args(ap: argparse.ArgumentParser) -> None:
    g = ap.add_argument_group("backend")
    g.add_argument("--backend", choices=("local", "kind", "aws"), default="local")
    g.add_argument("--dsn", help="Postgres DSN (default: $BW_DSN / config.py; local: database "
                                 "bw_k8sbench on that server)")
    g.add_argument("--verbose", action="store_true", help="echo every external command")
    k = ap.add_argument_group("kubernetes (kind, aws)")
    k.add_argument("--context", help="kube context (kind default: kind-<cluster>)")
    k.add_argument("--namespace", default="breakwater")
    k.add_argument("--worker-deployment", default="breakwater-worker")
    k.add_argument("--worker-selector", default=WORKER_SELECTOR)
    k.add_argument("--worker-container", help="container name for kubectl exec (default: first)")
    k.add_argument("--api-deployment", default="breakwater-api")
    k.add_argument("--pg-service", default="breakwater-postgres")
    k.add_argument("--port-forward", action="store_true",
                   help="reach Postgres via kubectl port-forward svc/<pg-service> (kept alive "
                        "across Postgres restarts); --dsn credentials are kept, host:port rewritten")
    k.add_argument("--local-port", type=int)
    k.add_argument("--stall-method", choices=("auto", "exec", "node"), default="auto",
                   help="SIGSTOP via kubectl exec, or (kind) from the node container's PID namespace")
    k.add_argument("--node-stop-mode", choices=("kill", "stop"), default="kill",
                   help="kind node loss: docker kill (abrupt) or docker stop (graceful)")
    k.add_argument("--partition-direction", choices=("to", "from", "both"), default="both")
    k.add_argument("--allow-stateful-node", action="store_true",
                   help="node_loss may pick the node hosting Postgres/MinIO")
    k.add_argument("--allow-ephemeral-db", action="store_true",
                   help="db_restart even if the postgres pod has no PVC (data would be lost)")
    k.add_argument("--kind-cluster", default="breakwater")
    k.add_argument("--dsn-secret", help="read the DSN at runtime from this Secret "
                                        "(name or name:key, key default dsn); never logged")
    k.add_argument("--db-restart-method", choices=("auto", "pod-delete", "container-restart"),
                   default="auto", help="auto: delete the pod if it has a PVC, else restart "
                                        "the Postgres container in place (data kept)")
    a = ap.add_argument_group("aws")
    a.add_argument("--aws-region")
    a.add_argument("--aws-profile")
    a.add_argument("--rds-instance-id", help="db_restart = aws rds reboot-db-instance")
    a.add_argument("--rds-force-failover", action="store_true")
    a.add_argument("--db-host", help="RDS endpoint for the NetworkChaos externalTargets")
    a.add_argument("--node-loss-method", choices=("terminate", "force-stop", "fis"),
                   default="terminate",
                   help="terminate: ec2 terminate-instances (graceful OS shutdown); force-stop: "
                        "ec2 stop-instances --force (power cut, no SIGTERM); fis: FIS template")
    a.add_argument("--fis-node-template", help="FIS experiment template id (node termination)")
    a.add_argument("--fis-spot-template", help="FIS template id (aws:ec2:send-spot-instance-"
                                               "interruptions) for spot_interruption")
    a.add_argument("--instance-id", help="node_loss terminate: this instance instead of the "
                                         "chosen node's")
    l = ap.add_argument_group("local")
    l.add_argument("--workers", type=int, default=3, help="local worker processes")
    l.add_argument("--nodes", type=int, default=2, help="local 'nodes' (process groups)")
    l.add_argument("--worker-concurrency", type=int, default=1)
    l.add_argument("--reaper", choices=("api", "inline"), default="api")
    l.add_argument("--executor", choices=("subprocess", "docker"),
                   help="BW_EXECUTOR for local workers (default: subprocess if supported)")
    l.add_argument("--pg-container", help="local db_restart: docker restart this container")
    l.add_argument("--lease", type=float, help="local BW_LEASE_SECONDS (default 6)")


def make_backend(args, run_id: str, out_dir: Path):
    shell = Shell(verbose=args.verbose)
    if args.backend == "local":
        dsn = args.dsn or events.with_database(os.environ.get("BW_DSN", CFG.dsn), "bw_k8sbench")
        settings = {"BW_LEASE_SECONDS": str(args.lease)} if args.lease else {}
        return LocalBackend(dsn, workers=args.workers, nodes=args.nodes,
                            concurrency=args.worker_concurrency, settings=settings,
                            log_dir=str(out_dir / "logs"), reaper=args.reaper,
                            pg_container=args.pg_container, executor=args.executor,
                            tag=f"k8sb{run_id[-4:]}", verbose=args.verbose)
    kw = dict(context=args.context, namespace=args.namespace,
              dsn=args.dsn or os.environ.get("BW_DSN", CFG.dsn),
              worker_deployment=args.worker_deployment, worker_selector=args.worker_selector,
              worker_container=args.worker_container, api_deployment=args.api_deployment,
              pg_service=args.pg_service, port_forward=args.port_forward,
              local_port=args.local_port, allow_stateful_node=args.allow_stateful_node,
              allow_ephemeral_db=args.allow_ephemeral_db, stall_method=args.stall_method,
              partition_direction=args.partition_direction, node_stop_mode=args.node_stop_mode,
              db_restart_method=args.db_restart_method, dsn_secret=args.dsn_secret)
    if args.backend == "kind":
        return KindBackend(shell, kind_cluster=args.kind_cluster, **kw)
    if not args.context:
        raise SystemExit("--backend aws needs --context (the EKS cluster's kube context)")
    return AwsBackend(shell, region=args.aws_region, profile=args.aws_profile,
                      rds_instance_id=args.rds_instance_id,
                      rds_force_failover=args.rds_force_failover, db_host=args.db_host,
                      node_loss_method=args.node_loss_method,
                      fis_node_template=args.fis_node_template,
                      fis_spot_template=args.fis_spot_template, instance_id=args.instance_id, **kw)


def fault_params(args) -> dict[str, dict]:
    p = {k: dict(v) for k, v in DEFAULT_PARAMS.items()}
    p["worker_stall"]["stall_seconds"] = args.stall_seconds
    p["node_loss"]["down_seconds"] = args.node_down_seconds
    p["node_loss"]["mode"] = args.node_stop_mode
    p["network_partition"]["seconds"] = args.partition_seconds
    p["network_partition"]["workers"] = _num(args.partition_workers)
    return p


def fault_args(ap):
    f = ap.add_argument_group("faults")
    f.add_argument("--faults", help="mix, e.g. pod_kill=3,worker_stall=2,node_loss=1,"
                                    "db_restart=1,network_partition=1,spot_interruption=1 "
                                    "(default depends on --backend; '' = none)")
    f.add_argument("--schedule", help="JSON file: [{\"at_s\": 30, \"fault\": \"pod_kill\", "
                                      "\"params\": {}}] (overrides --faults)")
    f.add_argument("--fault-start", type=float, default=15.0, help="first fault, s after submit")
    f.add_argument("--fault-interval", type=float, default=25.0)
    f.add_argument("--stall-seconds", type=float, default=15.0)
    f.add_argument("--node-down-seconds", type=float, default=30.0)
    f.add_argument("--partition-seconds", type=float, default=20.0)
    f.add_argument("--partition-workers", default="0.5", help="fraction, count or 'all'")


def out_dir_for(args, run_id: str) -> Path:
    return Path(args.out_dir) if args.out_dir else Path(args.reports_root) / run_id


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(prog="python -m breakwater.k8sbench", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        backend_args(p)
        p.add_argument("--run-id")
        p.add_argument("--out-dir", help="default: <reports-root>/<run-id>")
        p.add_argument("--reports-root", default="reports/k8s")
        p.add_argument("--seed", type=int, default=0)

    c = sub.add_parser("campaign", help="submit N trials, inject faults, account for all")
    common(c)
    fault_args(c)
    w = c.add_argument_group("workload")
    w.add_argument("--trials", type=int, default=1000)
    w.add_argument("--workload", choices=("cpu", "mix", "suite"), default="mix")
    w.add_argument("--units", type=int, default=2, help="CPU work units (base for mix)")
    w.add_argument("--suite-fraction", type=float, default=0.5)
    w.add_argument("--mix-units", default="1,2,4,8")
    w.add_argument("--max-attempts", type=int, default=10)
    w.add_argument("--submit", choices=("db", "api"), default="db")
    w.add_argument("--api-url", default=CFG.api_url)
    w.add_argument("--pin-workers", type=int, help="pin the worker count (KEDA paused)")
    w.add_argument("--settle-seconds", type=float, default=15.0)
    w.add_argument("--timeout", type=float, default=3600.0)

    s = sub.add_parser("scale", help="steady-state throughput vs pinned worker count")
    common(s)
    s.add_argument("--worker-counts", default="1,2,4,8,16,32,64,96")
    s.add_argument("--node-counts", help="e.g. 2,4,8 (needs --node-scale-cmd)")
    s.add_argument("--node-scale-cmd", help="template with {n}, e.g. 'aws eks "
                   "update-nodegroup-config --cluster-name bw --nodegroup-name workers "
                   "--scaling-config minSize={n},maxSize={n},desiredSize={n}'")
    s.add_argument("--node-selector", help="label selector counting the scaled nodes")
    s.add_argument("--workload", choices=("cpu", "io"), default="cpu",
                   help="cpu: CPU-bound trials; io: trials that sleep --io-ms (scheduler-bound)")
    s.add_argument("--units", type=int, default=4)
    s.add_argument("--io-ms", type=int, default=2000)
    s.add_argument("--trials-per-worker", type=int, default=16)
    s.add_argument("--min-trials", type=int, default=32)
    s.add_argument("--warmup", type=float, help="extra warm-up s (default: median claim-to-result)")
    s.add_argument("--timeout", type=float, default=3600.0)

    an = sub.add_parser("analyze", help="re-analyze a finished run from Postgres")
    common(an)
    an.add_argument("--experiment", action="append", required=True)
    an.add_argument("--workers-pinned", type=int, help="compute steady-state for N workers")
    an.add_argument("--update-report", help="report dir: recompute its analysis in place "
                                            "(environment, schedule, commands kept)")

    i = sub.add_parser("inject", help="inject one fault now (records fault_injected)")
    common(i)
    fault_args(i)
    i.add_argument("fault", choices=FAULT_TYPES)
    i.add_argument("--experiment", required=True, help="experiment the fault event belongs to")
    i.add_argument("--clear-after", type=float, help="override the fault's clear delay")

    e = sub.add_parser("env", help="print environment metadata (read-only)")
    common(e)

    args = ap.parse_args(argv)
    run_id = args.run_id or new_run_id(args.cmd, args.backend)
    out = out_dir_for(args, run_id)
    if args.backend == "local" and args.cmd in ("campaign", "scale"):
        out.mkdir(parents=True, exist_ok=True)
    backend = make_backend(args, run_id, out)

    if args.cmd == "campaign":
        if args.schedule:
            schedule = json.loads(Path(args.schedule).read_text())
        else:
            mix = parse_mix(DEFAULT_MIX[args.backend] if args.faults is None else args.faults)
            schedule = build_schedule(mix, args.fault_start, args.fault_interval, args.seed)
        cfg = CampaignConfig(run_id=run_id, out_dir=str(out), trials=args.trials,
                             workload=args.workload, units=args.units,
                             suite_fraction=args.suite_fraction,
                             mix_units=tuple(_ints(args.mix_units)), seed=args.seed,
                             max_attempts=args.max_attempts, schedule=schedule,
                             params=fault_params(args), settle_s=args.settle_seconds,
                             timeout_s=args.timeout, pin_workers=args.pin_workers,
                             submit=args.submit, api_url=args.api_url,
                             tag_env=args.backend == "local", argv=sys.argv)
        rep = asyncio.run(run_campaign(cfg, backend))
        return 0 if rep["analysis"]["correct"] else 1

    if args.cmd == "scale":
        cfg = ScaleConfig(run_id=run_id, out_dir=str(out), workers=_ints(args.worker_counts),
                          node_counts=_ints(args.node_counts) if args.node_counts else None,
                          node_scale_cmd=args.node_scale_cmd, node_selector=args.node_selector,
                          workload=args.workload, units=args.units, io_ms=args.io_ms,
                          trials_per_worker=args.trials_per_worker,
                          min_trials=args.min_trials, warmup_s=args.warmup, seed=args.seed,
                          timeout_s=args.timeout, tag_env=args.backend == "local", argv=sys.argv)
        rep = asyncio.run(run_scaling(cfg, backend))
        return 0 if rep["correct"] else 1

    if args.cmd == "analyze":
        async def analyze_cmd():
            async with KubeSetup(backend):
                res = await analyze_run(backend.dsn(), args.experiment, args.run_id,
                                        n_workers=args.workers_pinned)
            for f in res["faults"]["per_fault"]:
                f["injected_at"] = iso(f["injected_at"])
            if args.update_report:
                old = json.loads((Path(args.update_report) / "report.json").read_text())
                offsets = {f["fault_id"]: f.get("offset_s")
                           for f in old.get("analysis", {}).get("faults", {}).get("per_fault", [])}
                for f in res["faults"]["per_fault"]:
                    f["offset_s"] = offsets.get(f["fault_id"])
                rep = {**old, "analysis": res, "reanalyzed_at": utcnow()}
                jp, mp = write_report(args.update_report, rep)
                log(f"report updated: {jp} / {mp}")
                return 0 if res["correct"] else 1
            rep = {"kind": "campaign", "run_id": args.run_id, "experiment_ids": args.experiment,
                   "generated_at": utcnow(), "harness": harness_info(), "analysis": res,
                   "environment": {}}
            jp, mp = write_report(out, rep)
            log(f"report: {jp} / {mp}")
            return 0 if res["correct"] else 1
        return asyncio.run(analyze_cmd())

    if args.cmd == "inject":
        if args.backend == "local":
            raise SystemExit("inject needs a cluster backend (local workers only exist "
                             "inside a campaign or scale run)")

        async def inject_cmd():
            async with KubeSetup(backend):
                rundb = events.RunDb(backend.dsn, run_id, [args.experiment],
                                     on_fail=backend.on_db_fail)
                inj = make_injector(args.fault, backend, rundb, random.Random(args.seed),
                                    fault_params(args).get(args.fault))
                rec = await inj.inject(f"{args.fault}-manual")
                print(json.dumps(rec.summary(), indent=2, default=str))
                delay = args.clear_after if args.clear_after is not None else rec.clear_after_s
                if delay is not None:
                    log(f"clearing in {delay:.0f}s")
                    await asyncio.sleep(delay)
                    await inj.finish(rec)
                    print(json.dumps(rec.clear_info, indent=2, default=str))
                return 1 if rec.error else 0
        return asyncio.run(inject_cmd())

    if args.cmd == "env":
        async def env_cmd():
            async with KubeSetup(backend):
                print(json.dumps(await backend.environment(), indent=2, default=str))
            return 0
        return asyncio.run(env_cmd())
    return 2


class KubeSetup:
    """Port-forward only (no worker processes) for the read-mostly subcommands."""

    def __init__(self, backend):
        self.backend = backend

    async def __aenter__(self):
        if hasattr(self.backend, "load_dsn_secret"):
            await asyncio.to_thread(self.backend.load_dsn_secret)
        pf = getattr(self.backend, "pf", None)
        if pf:
            pf.ensure()
        return self

    async def __aexit__(self, *exc):
        pf = getattr(self.backend, "pf", None)
        if pf:
            pf.stop()


if __name__ == "__main__":
    sys.exit(main())
