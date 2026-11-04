# Failure testing and performance benchmarks (`breakwater.k8sbench`)

`python -m breakwater.k8sbench` drives Breakwater under injected faults and at
pinned worker counts, then accounts for every trial straight from Postgres
(trials table, result ledger, provenance events). Each run writes
`reports/k8s/<run-id>/report.json` (the record) and `report.md` (rendered from
it). Reports contain measured values and the environment that produced them,
never targets.

Fixed settings (deploy/CONTRACT.md): lease 6 s, heartbeat 2 s, reaper interval
1 s, worker pods tolerate `node.kubernetes.io/{unreachable,not-ready}` for 10 s.
Namespaces and names are the contract's: namespace `breakwater`, Deployment
`breakwater-worker`, Service `breakwater-postgres`, labels
`app.kubernetes.io/name=breakwater,app.kubernetes.io/component=worker`. All
names are flags if a cluster differs.

## Subcommands

| command | does |
|---|---|
| `campaign` | submit N trials (default 1000), inject a fault schedule while they run, wait for drain, analyze |
| `scale` | pin worker counts (and optionally node counts), run a fixed CPU workload per point, measure steady-state throughput and efficiency |
| `analyze` | recompute a report from Postgres for finished experiment(s) (`--experiment`, `--run-id` to include its faults) |
| `inject` | inject one fault now against a cluster backend (records the same events) |
| `env` | print the environment metadata a report would record (read-only) |

Backends: `--backend local` (worker processes on this machine), `kind`,
`aws` (EKS + RDS). Every kubectl call passes `--context` explicitly (kind
default `kind-<cluster>`; aws requires `--context`), so the harness never acts
on whatever context happens to be current.

## Running it

Local, no Kubernetes (uses database `bw_k8sbench` on the docker-compose
Postgres, `docker compose up -d postgres`; workers are
`python -m breakwater.worker` processes with `BW_EXECUTOR=subprocess`, the
reaper is `python -m breakwater.api`):

```bash
uv run python -m breakwater.k8sbench campaign --backend local --workers 4 --nodes 2 \
    --trials 400 --workload mix --units 2 \
    --faults pod_kill=2,worker_stall=2,node_loss=1 --fault-start 5 --fault-interval 7 \
    --stall-seconds 10 --node-down-seconds 8
uv run python -m breakwater.k8sbench scale --backend local --worker-counts 1,2,4,8 \
    --units 4 --trials-per-worker 16
```

kind (cluster `breakwater`; Postgres reached through a supervised
`kubectl port-forward`, restarted when the Postgres pod is replaced):

```bash
uv run python -m breakwater.k8sbench env --backend kind --port-forward --dsn-secret breakwater-db
uv run python -m breakwater.k8sbench campaign --backend kind --port-forward \
    --dsn-secret breakwater-db --stall-method node --pin-workers 12 \
    --trials 2400 --workload mix --units 2 --schedule faults.json   # or --faults pod_kill=3,...
uv run python -m breakwater.k8sbench scale --backend kind --port-forward \
    --dsn-secret breakwater-db --worker-counts 1,2,4,8,12 --units 4 --trials-per-worker 16
```

`--dsn-secret breakwater-db` reads the DSN from that Secret at run time (key
`dsn`); it is never printed or written to a report (`--dsn` works too). On the
local chart the worker runs as PID 1, so `--stall-method node` stops it from
the kind node's PID namespace directly instead of trying `kubectl exec` first.

AWS (EKS + RDS): `scripts/aws/bench.sh campaign|scale [args]` fills in every
AWS argument from the Terraform outputs (context, region, RDS instance and
endpoint, FIS templates, node group) and reaches the private RDS instance from
this machine through `breakwater-db-proxy` (`scripts/aws/db-proxy.yaml`, a
socat Deployment) plus `--port-forward`. The DSN comes from the
`breakwater-db` Secret. aws CLI credentials come from your normal AWS CLI
configuration (`AWS_PROFILE`). By hand, the equivalent is:

```bash
uv run python -m breakwater.k8sbench campaign --backend aws --context <eks-context> \
    --dsn "$BW_DSN" --aws-region us-west-2 --rds-instance-id <rds-id> --db-host <rds-endpoint> \
    --node-loss-method fis --fis-node-template <EXT...> --fis-spot-template <EXT...> \
    --faults pod_kill=3,worker_stall=2,node_loss=1,spot_interruption=1,db_restart=1,network_partition=1 \
    --trials 2000 --pin-workers 32
uv run python -m breakwater.k8sbench scale --backend aws --context <eks-context> --dsn "$BW_DSN" \
    --worker-counts 1,2,4,8,16,32,64,96 --units 4 --trials-per-worker 16 \
    --node-counts 2,4,8 --node-selector eks.amazonaws.com/nodegroup=workers \
    --node-scale-cmd "aws eks update-nodegroup-config --cluster-name <c> --nodegroup-name workers --scaling-config minSize={n},maxSize={n},desiredSize={n}"
```

`--node-loss-method` picks how an AWS node is lost:

- `terminate` (default): `ec2 terminate-instances` on the instance behind the
  chosen node (`spec.providerID`), or `--instance-id`. EC2 shuts the OS down
  gracefully, so pods get SIGTERM; with short trials the workers finish or
  release their work first, and nothing waits out a lease.
- `force-stop`: `ec2 stop-instances --force`, a power cut with no OS shutdown
  and no SIGTERM. Trials on the node wait out their lease, which is the
  recovery path a host failure exercises. The stopped instance and its
  NotReady Node stay until the node group terminates it (pods there show
  `Terminating`); delete the Node or terminate the instance before a scaling run.
- `fis`: start the FIS template (`--fis-node-template`), which terminates one
  random node of the cluster, the same graceful terminate as above. A schedule can also be
given explicitly: `--schedule faults.json` with
`[{"at_s": 30, "fault": "pod_kill", "params": {}}, ...]` (seconds after
submission).

Exit status: 0 when the run's checks hold (0 lost, one result per finished
trial, every trial finished, safety invariants hold), 1 otherwise.

## Workloads

Every trial carries its own task blob (`spec.task_blob`), so workers need no
registry. Trial ids are `{experiment}/{task_id}/r{index:06d}` with `index`
0..N-1, so the id set is known before submission and every trial is accounted
for. Specs are byte-identical for the same arguments and `--seed`.

- `cpu`: identical CPU-bound trials. One work unit = 250,000 chained SHA-256
  rounds in the solve phase (about 0.085 s of one Apple-silicon core in
  CPython); no sleeps or I/O, so throughput scales only with real compute. The
  expected digest is precomputed once per unit count and checked by the strict
  verifier.
- `io` (`scale --workload io`): identical trials that sleep `--io-ms` (2000)
  and return a digest of (seed, wait), standing in for eval trials that mostly
  wait on a model API or a container. Throughput then measures the scheduler
  (claim, lease, artifact store, ledger) rather than node CPUs, which is how
  worker counts above the cluster's vCPU count are measured.
- `suite`: built-in suite tasks (`benchmarks/suite.py`), uniform draw.
- `mix` (campaign default): a suite task with probability `--suite-fraction`
  (0.5), else a CPU task of `--units` x {1,2,4,8} units with weights
  .4/.3/.2/.1 (short-task heavy, long tail).

`--submit api` posts a `suite` workload through `POST /experiments`; the
default submits through `db.create_experiment` (the API takes built-in task
names only).

## Faults

All injectors share one interface (`faults.Injector`: choose target, record,
act, later clear). Targets are drawn with a seeded RNG, preferring workers
that are running one of the campaign's trials at that moment.

| fault | local | kind | aws | cleared by |
|---|---|---|---|---|
| `pod_kill` | SIGKILL the process, respawn under a new id | `kubectl delete pod --grace-period=0 --force` | same | - (Deployment replaces it) |
| `worker_stall` | SIGSTOP .. SIGCONT | SIGSTOP via `kubectl exec` (python scans /proc); if the worker is PID 1, from the node container's PID namespace (`docker exec <node> pkill -STOP`) | `kubectl exec` | SIGCONT after `--stall-seconds` |
| `node_loss` | SIGKILL a process group ("node") | `docker kill` (or `stop`, `--node-stop-mode`) the node container | EC2 terminate, or FIS template | kind/local: `docker start` / respawn after `--node-down-seconds`; aws: the node group replaces it |
| `spot_interruption` | - | - | FIS template with `aws:ec2:send-spot-instance-interruptions` | - |
| `db_restart` | `docker restart --pg-container` (opt-in) | restart Postgres behind the Service: container restart in place (SIGINT to the postmaster, fast shutdown; the kubelet restarts it on the same volume) when the pod has no PVC, else delete the pod (`--db-restart-method`) | `aws rds reboot-db-instance [--force-failover]` | outage observed, then Postgres reachable again |
| `network_partition` | - | Chaos Mesh `NetworkChaos` partition (direction `to`): chosen worker pods vs the Postgres pods by label and the Service ClusterIP in `externalTargets` | same, `externalTargets: [<rds endpoint>]` | the chaos object is deleted after `--partition-seconds` |

Guard rails:
- `node_loss` never picks the control plane or a node hosting the Postgres/MinIO
  pods (`--allow-stateful-node` overrides).
- `db_restart` never deletes a Postgres pod without a PersistentVolumeClaim:
  the local chart's bundled Postgres keeps its data in an emptyDir, which a pod
  deletion would wipe, so `auto` restarts the container in place instead
  (`--db-restart-method pod-delete --allow-ephemeral-db` forces a deletion).
- KEDA is paused with `autoscaling.keda.sh/paused-replicas=N` and its previous
  annotation restored at the end, also on failure.
- Faults with an undo (stall, partition, node down) are undone on any exit.
- An aborted or timed-out run fails its own queued/running trials
  (`last_error 'k8sbench: ...'`, event `k8sbench_cancelled`) so the fleet stops
  working on them.

### Fault provenance in Postgres

Fault events go into the platform's `events` table, on the database clock, with
`payload.run_id` and `payload.fault_id`:

| kind | when | payload |
|---|---|---|
| `fault_injected` | immediately before the injecting command, in one transaction with the snapshot | fault type, backend, target, params, `affected_workers` (null = all), `running`: [{trial_id, worker_id, epoch, attempt}] |
| `fault_applied` | after the command returned | `action_s`, second `running` snapshot of the same workers |
| `fault_failed` | the command raised | `error` |
| `fault_targets_resolved` | FIS resolved its targets | instances, nodes, `affected_workers` |
| `fault_effective` | spot: the node went NotReady/cordoned/away | `running` snapshot at that instant |
| `fault_cleared` | the undo finished | command, or `unreachable_s` for `db_restart` |

## Definitions

- **lost**: a trial with no result row that is not `failed`, after drain.
- **failed**: exhausted `max_attempts` (campaign default 10) without a result.
- **executions started**: `claimed` events. **Re-executions**: claims beyond a
  trial's first. **Duplicate executions completed**: submissions the ledger
  suppressed (`duplicate_suppressed`).
- **Duplicate results recorded**: result rows beyond one per trial, plus trials
  with more than one `result_accepted` event. Must be 0.
- **Safety invariants**: `breakwater.report.verify_invariants` for each
  experiment (trials, ledger and event log reconcile).
- **Affected trial** of a fault: a lease an affected worker held at some instant
  of the fault's window, rebuilt from the event log (`analysis.leases_during`).
  That is a `claimed` event before the window ended whose (trial, epoch) had not
  ended (result, suppression, release, reap) before the fault instant.
  - Kills, stalls and node loss: the window runs from injection to when the
    command returned plus 2 s, for kubelet signal delivery after an API-side pod
    deletion. A dead or stopped worker cannot claim, so the grace adds no false
    positives.
  - `db_restart` and `network_partition`: the window runs until the fault was
    cleared. Their effect builds up after the command returns (chaos-daemon
    applies the rules a second or two after `kubectl apply`), and a lease claimed
    in that gap and then lost belongs to the fault.

  Event times are each transaction's start (`now()`), so a claim whose
  transaction began before the fault but committed after the fault
  transaction's own query is still found. A READ COMMITTED snapshot misses it.
  The snapshots stored in `fault_injected`/`fault_applied` are a cross-check.
  `found_only_in_log` counts what they missed, and
  `already_finished_at_injection` counts stored entries whose lease had already
  ended.
- **Fleet progress** (every fault): the longest stretch with no `claimed` event
  and with no accepted result, from the fault until 20 s after it was cleared.
  A database restart can stall every claim and submit without any single lease
  expiring, so it shows up here rather than as a recovery time.
- **Interrupted**: an affected trial claimed again with a newer lease epoch.
  Affected trials that were not interrupted finished by the original execution
  (e.g. a stall shorter than the remaining lease).
- **Recovery time**: next `claimed` event with epoch > snapshot epoch, minus the
  `fault_injected` time (both Postgres `now()`). The event is written before the
  command runs, so command latency (kubectl/docker/aws round trip) is included.
  Each interrupted trial also records how it was requeued: `released` (worker
  SIGTERM handling) or `lease_expired` (reaper). For spot interruptions the
  contract clock still starts at FIS start, which includes the 2-minute notice.
  `recovery_from_effective_s` measures from `fault_effective` as well.
- **Time to result**: accepted result `submitted_at` - fault time, interrupted
  trials only.
- **Grouping**: recovery and time-to-result are reported for worker/node faults
  (`pod_kill`, `worker_stall`, `node_loss`, `spot_interruption`), per fault
  type, and only then for all faults including `db_restart` and
  `network_partition`, on a labelled row. Those two cut the database path for
  many workers at once and are never folded into the worker/node figures.
- **Latency**: e2e = result - `trials.created_at`; queue wait = first claim -
  created; exec = the winning execution's `exec_ms`; claim to result = result -
  the winning (worker, epoch) claim.
- **Percentiles**: linear interpolation between closest ranks (= Postgres
  `percentile_cont`, numpy default); tested against `percentile_cont`.
- **Steady state** (scale): the window starts when every pinned worker has made
  its first claim, plus a warm-up of one median claim-to-result time (`--warmup`
  overrides). It ends at the last first-claim of any trial, when the queue ran
  dry and drain began. Throughput = the sum over workers of
  (results - 1) / (last - first result time) inside the window. That
  completion-to-completion rate does not depend on where the window edges fall.
  `count/window` (results in window / length) is reported as a cross-check and
  carries up to ±1 completion per worker of edge quantization.
- **Scaling efficiency**: E(N) = T(N) / ((N/N0) · T(N0)), N0 = the smallest
  measured worker count (per node count).

## Environment metadata

`report.json.environment.{before,after}` records:
- cluster type: `kind` / `eks` (from node `providerID`) / `local-processes`;
- kube context and server version;
- nodes: count, per-node instance type, capacity type, zone, allocatable;
- worker and API Deployments: replicas, image, env with secrets redacted, resources;
- worker pods per node, and the KEDA ScaledObject (min, max, paused replicas);
- whether the Chaos Mesh CRD is present;
- lease, heartbeat and reaper settings as set in the Deployment env (null = the
  `config.py` default applies);
- Postgres version and DSN (password masked);
- harness git sha and dirty-file count.

The report also records the exact external commands run (`commands`), the
planned, injected and skipped faults, and the workload composition. The git sha
is the harness checkout; the workers run the image named in the environment.

## Caveats

- Every fault type except `spot_interruption` has run on both kind and EKS
  (`reports/k8s/`, summarized in its README). `spot_interruption` is covered by
  unit tests only: the AWS account used denies spot instances.
- `worker_stall` needs a non-PID-1 worker for `kubectl exec`; on kind the
  node-namespace fallback handles PID 1, on EKS it does not, so the AWS values
  set `worker.shareProcessNamespace: true` (the pause container is PID 1). A
  liveness probe may restart a stalled container before SIGCONT; the report
  then shows the clear error.
- Recovery is measured from the `fault_injected` event, written before the
  injecting command runs, so it includes that command's latency: about 2 s for
  an RDS reboot, about 3.5 s for an EC2 stop, about 5.5 s for Chaos Mesh to
  apply a partition (the report's `command s` column).
- kind node loss: a restarted node container can come back with a new IP.
  Worker nodes usually re-register; the control plane is never targeted.
- A partition drops packets, it does not reset connections: in-flight
  Postgres calls on partitioned workers hang until the partition heals.
- Workers reach Postgres through the Service ClusterIP, and kube-proxy rewrites
  it to the pod IP in the node's network namespace. A NetworkChaos that names
  only the Postgres pods therefore never matches worker traffic; the first kind
  campaign measured exactly that (no lease lost during a 15 s partition). The
  injector now adds the ClusterIP to `externalTargets`.
- Throughput assumes the campaign's experiment is the only work in the queue;
  the report records `other_pending_trials_at_start`.
- Local "nodes" are process groups on one host. Local scaling numbers measure
  this host (workers, Postgres and the harness share its cores), not a cluster.
