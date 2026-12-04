# Nightly benchmark audit on Argo Workflows

Every night at 03:00 UTC a `CronWorkflow` checks whether upstream Terminal-Bench moved since
the last audit. If it did, it runs a verifier diff (`breakwater diff`'s engine) on up to
five changed tasks between the last audited commit and the new one, compares the result with the
previous night, and publishes a Markdown + JSON report. If nothing changed it publishes a
"no change" report and stops. How the logic works: [docs/nightly-audits.md](../../docs/nightly-audits.md).

| file | what |
|---|---|
| `nightly-audit.yaml` | `WorkflowTemplate breakwater-nightly-audit` (steps `detect` -> `audit` -> `report`) and `CronWorkflow breakwater-nightly-audit` (`0 3 * * *`, UTC) |
| `rbac.yaml` | `ServiceAccount breakwater-argo`, `Role`, `RoleBinding` in namespace `breakwater` |
| `network-policy.yaml` | denies all ingress to audit pods (the Docker sidecar's API is unauthenticated) |

## Prerequisites

- Argo Workflows >= 3.4 in the cluster (namespace `argo`), with its controller watching namespace
  `breakwater` (the default cluster-wide install does).
- The Breakwater release in `breakwater`: Secret `breakwater-db` (key `dsn`), the schema applied,
  the artifact bucket created, and for MinIO the Secret `breakwater-s3` (keys `accessKey`,
  `secretKey`). `deploy/helm/breakwater` provides all of them.
- The image must contain `git`. `breakwater nightly` shells out to it (`ls-remote`, partial
  clone, `archive`). The slim Python base image does not ship it: add
  `apt-get install -y --no-install-recommends git` to the runtime stage of the `Dockerfile`.
- A namespace that admits one privileged container: the audit step runs `docker:dind`
  (`privileged: true`). With Pod Security Admission, label the namespace
  `pod-security.kubernetes.io/enforce=privileged` (`baseline` forbids privileged containers).
  The `NetworkPolicy` keeps the sidecar's unauthenticated `tcp://:2375` unreachable from other
  pods on clusters whose CNI enforces policies.
- Node capacity for the audit pod: requests 2 CPU / 4 GiB; limits 6 CPU / 12 GiB and 70 GiB of
  ephemeral storage (the audited tasks' Docker images live in a 50 GiB `emptyDir`).

## Install

```bash
kubectl apply -n breakwater -f deploy/argo/
argo template get breakwater-nightly-audit -n breakwater      # sanity check
argo cron get breakwater-nightly-audit -n breakwater          # next scheduled run
```

Local kind (image loaded as `breakwater:dev`, MinIO artifacts): the defaults are right.
AWS: override the image and artifact parameters, here for every scheduled run by editing the
`CronWorkflow`, or per submission with `-p`:

```bash
argo submit --from cronwf/breakwater-nightly-audit -n breakwater \
  -p image=<account>.dkr.ecr.<region>.amazonaws.com/breakwater:<git-sha> \
  -p artifacts=s3://<bucket> -p s3-endpoint=""
```

and annotate `ServiceAccount breakwater-argo` with the IRSA role (`rbac.yaml` has the line).
With no `breakwater-s3` Secret the S3 credentials are passed as empty, which means the boto3
default chain.

## Run one by hand

```bash
argo submit --from cronwf/breakwater-nightly-audit -n breakwater --watch
argo logs @latest -n breakwater                    # all steps
argo logs @latest -n breakwater -c main            # just the container output
```

Useful parameters (`-p name=value`):

| parameter | default | |
|---|---|---|
| `max-tasks` | `5` | changed tasks audited per run, verifier edits first then by name; `0` = no cap |
| `repeats` | `2` | verifications per bundle and verifier version |
| `corpus` | `reference,noop,degenerate` | which outputs are judged |
| `base-sha` | empty | audit from this commit instead of the last audited one (see below) |
| `all-changed` | `false` | also audit tasks whose `tests/` and `task.toml` did not change |
| `allow-task-failures` | `false` | advance state even if some task could not be diffed |
| `fail-on-high` | `false` | fail the workflow on a new CRITICAL/HIGH alert (state still advances) |
| `repo`, `branch` | upstream Terminal-Bench, `main` | |
| `image`, `dind-image`, `artifacts`, `s3-endpoint` | see the file | |

`argo submit --from workflowtemplate/breakwater-nightly-audit` works too.

Preview without running anything (no trials, nothing written; needs `git` and the store):

```bash
BW_ARTIFACTS=s3://... breakwater nightly --dry-run          # from any host that can reach the store
```

## Where the reports land

In the artifact bucket `BW_ARTIFACTS` (`s3://breakwater-artifacts` by default):

```
nightly/latest.md                    newest report of any kind (also latest.json)
nightly/latest-audit.md              newest night that actually audited something
nightly/state.json                   last audited SHA; written last, only after a good night
nightly/<date>-<head12>/report.md    the night's report (and report.json)
nightly/<date>-<head12>/detect.json  what was found and chosen (hand-off between the steps)
nightly/<date>-<head12>/trustdiff/   report.md, trustdiff.json, receipts/, bundles/
```

Read them on the local kind cluster (MinIO):

```bash
kubectl -n breakwater port-forward svc/breakwater-minio 9000:9000 &
export AWS_ACCESS_KEY_ID=$(kubectl -n breakwater get secret breakwater-s3 -o jsonpath='{.data.accessKey}' | base64 -d)
export AWS_SECRET_ACCESS_KEY=$(kubectl -n breakwater get secret breakwater-s3 -o jsonpath='{.data.secretKey}' | base64 -d)
aws --endpoint-url http://127.0.0.1:9000 s3 cp s3://breakwater-artifacts/nightly/latest.md -
aws --endpoint-url http://127.0.0.1:9000 s3 cp s3://breakwater-artifacts/nightly/state.json -
```

On AWS drop `--endpoint-url`.

## When a night fails

Nothing is advanced: `nightly/state.json` is only written by the last step after every upload
succeeded, so tomorrow's run covers the same commit range again (plus whatever landed meanwhile).
The pods of a failed run are kept (`podGC: OnWorkflowSuccess`) for `argo logs` and
`kubectl logs`; the audit container prints the tail of its worker logs when it fails.

- *"N task(s) could not be diffed"*: infrastructure trouble (image build, Docker, disk), not a
  finding. Fix it and wait for tomorrow, or submit again now. Verdicts already computed are
  cached in Postgres, so a rerun resumes. If one task fails every night and blocks the rest,
  submit once with `-p allow-task-failures=true`: the failure is recorded in the report and the
  state moves on.
- *"commit ... is not in the upstream history"*: upstream was force-pushed past the last audited
  commit. Submit with `-p base-sha=<a commit you trust>`.
- *"state.json moved ... since detect"*: two runs overlapped (a manual submit during the
  cron). The loser wrote nothing; just resubmit.
- To start over from a clean baseline delete `nightly/state.json`; the next run records the
  current upstream SHA without auditing it.

## Limits

- The workflow's three `breakwater nightly` command lines parse against the
  current CLI, but no night has run since the package was reorganised on
  2026-12-03.
- Tasks beyond `max-tasks` are listed in the report as not audited, and the state still moves
  past them. The report prints the `breakwater diff` command for the dropped ones.
- One audit pod, two local workers: it is a nightly batch, not a fleet job. The queue workers
  (`breakwater-worker`, no Docker) are not used.
- Nothing pages anyone by itself. Alert on a failed `CronWorkflow` run (Argo's
  `argo_workflows_count{status="Failed"}` metric) and read `latest.md` for findings, or set
  `fail-on-high=true` to turn a new CRITICAL/HIGH alert into a failed workflow.
