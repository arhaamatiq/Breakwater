# Nightly audit on EKS, 2026-11-04

Three manual runs of the `breakwater-nightly-audit` WorkflowTemplate (the CronWorkflow's workflow).
Each audited Terminal-Bench `main` from `739cdddc29b9` to `73d6279f91eb`, capped at 1 task
(`max-tasks=1`, `repeats=1`).

**What worked:**
- Argo ran the detect → audit → report pipeline with the `breakwater` image from ECR.
- Detect found 4 tasks whose verifier files changed and picked `distributed-dedup`.
- The audit cloned upstream, pinned both commits and ran the Trust Diff.
- The report step wrote `report.md`, `latest.md` and `state.json` to S3 through EKS Pod Identity.
- Argo archived every step's log to the reports bucket (`logs/`).

**What did not:** no verifier verdict was produced. The reference solve never yielded a bundle,
for three different reasons:

| run | why the reference solve produced no bundle |
|---|---|
| `manual-vhcvw` | The cluster's own workers (subprocess executor, no Docker daemon) claimed the audit's container trials from the shared queue and failed them 5 times each: `Error while fetching server API version ... FileNotFoundError`. |
| `manual2-z7vvg` | With the cluster workers paused, the audit re-used those failed trials: solve trial ids are deterministic and have no epoch, so a failed solve stays cached. |
| `manual3-9cnkp` | After the two trials were requeued by hand, the audit pod's own workers reached the dind sidecar, and Docker refused to start the task container: `range of CPUs is from 0.01 to 4.00, as there are only 4 CPUs available`. `distributed-dedup` asks for more CPUs than a 4-vCPU `c7g.xlarge` node has. |

All three runs reported **"Clean"**, which was wrong: nothing had been compared.

**Fixed in the code:**
- **Worker pools.** A new `BW_POOL` setting: an experiment lands in its creator's pool, and a
  worker claims only from its own pool. The nightly audit runs in pool `nightly`, and KEDA counts
  only the cluster's own pool.
- **No more false "Clean".** A task whose reference solve yields no bundle now counts as not
  audited: it fails the audit step unless `--allow-task-failures` is set, and then the night is
  reported as "Incomplete", never "Clean".

**Not fixed:**
- Failed solve trials are still re-used on later nights.
- The node size: audits need a node with at least as many CPUs as the largest audited task
  requests.

None of these fixes ran on AWS. The stack was torn down after the third run.
