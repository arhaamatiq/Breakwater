# Nightly audits

`breakwater nightly` answers one question each night: **did upstream Terminal-Bench change, and
did any task's verifier get weaker, stricter or flakier because of it?** It is the scheduled
version of `breakwater diff`: same engine, same corpus, same classification, but it decides
by itself which two commits and which tasks to compare, remembers what it already audited, and
tells you only what is new since last night.

Deployment (Argo CronWorkflow, RBAC, the Docker sidecar) is in
[deploy/argo/README.md](../deploy/argo/README.md).

## One night

```
git ls-remote ──► same SHA as state.json? ──yes──► "no change" report, exit 0
        │no
        ▼
partial clone (filter=blob:none) ─► tasks changed under tasks/ between the two SHAs
        ▼
cap at --max-tasks (verifier edits first, then by name)
        ▼
Trust Diff per task, base SHA vs new SHA ─► compare with the previous nightly
        ▼
upload report ─► nightly/<date>-<head12>/ and nightly/latest.md ─► write state.json (last)
```

1. **Detect.** The upstream branch tip comes from `git ls-remote` (no clone). The last audited
   SHA comes from `nightly/state.json` in the artifact store (`BW_ARTIFACTS`: an S3/MinIO bucket,
   or a directory for `file://` stores). Equal: write the no-change report and stop, without
   cloning. Different: make a bare partial clone (every commit and tree, no file contents) and
   run `git diff --name-status` between the two SHAs, which needs trees only.
2. **Select.** A task is a directory under `tasks/`. Only tasks present at both commits can be
   diffed; added and removed tasks are reported, not audited. By default only tasks whose
   `tests/**` or `task.toml` changed qualify (the verifier is what a Trust Diff measures;
   `--all-changed` lifts that, and a task whose verifier *digest* is unchanged is skipped at audit
   time). Candidates are ordered verifier-edit first, then by name, and the first `--max-tasks`
   (default 5, `0` = all) are audited. The order depends only on the two commits, so reruns pick
   the same tasks.
3. **Audit.** The calls are the ones `cmd_diff` makes: `engine.run_diff` over a `Source` pair
   (base and head commit of the clone), `report.export` for `REPORT.md`, `trustdiff.json`,
   receipts and bundles. Defaults: corpus `reference,noop,degenerate`, `--repeats 2` (contested
   bundles are topped up to `--max-repeats 5`, as in `diff`), two local worker processes. Before
   the first trial all blobs of the audited tasks at both commits are fetched in one batched
   request (best effort; `git archive` otherwise fetches them one by one). It needs a Docker
   daemon (`DOCKER_HOST`; a `docker:dind` sidecar in Argo) and Postgres (`BW_DSN`).
4. **Compare.** The summary of the previous audited night (`state.json` points at it) is compared
   with tonight's, per task and bundle:

   | | meaning |
   |---|---|
   | **new alerts** | a false-pass, false-fail, verifier-error (or strictness regression, rejected reference, instability, error-in-both) class that the same task+bundle did not have last time |
   | **verdict changes** | the same task+bundle has a different head verdict or class than last time |
   | **resolved** | alerts from last time that are gone, for tasks audited again |

   The first audit has nothing to compare with, so every alert is new and the report says so.
   Persisting alerts are not new: they are in the per-task table but do not trigger tonight.
5. **Publish.** `report.md`, `report.json` (which embeds the compact results the next night
   compares against), `latest.md`, `latest.json` and, for nights that audited, `latest-audit.md`.
   Last, `state.json`.

## Failure semantics

`state.json` is the last object written, after every other upload succeeded. A failure anywhere
before that (GitHub down, clone error, Docker or Postgres unreachable, a task that could not be
diffed, a failed upload) leaves it as it was, so the next night covers the same range again.

- The engine records a per-task infrastructure exception as a note (`diff failed: ...`) and
  carries on. `nightly` treats any such note as a failed night (exit 1) unless
  `--allow-task-failures` is set; the Trust Diff output is still uploaded for diagnosis, but no
  report is published and no state moves.
- Before writing, the report step re-reads `state.json` and refuses to continue if it changed
  since detect (a concurrent run won).
- A corrupt `state.json`, or one without a valid `last_audited_sha`, is an error, never a silent
  reset to baseline.
- Exit codes: 0 success (including "no change"), 1 failure, 2 new CRITICAL/HIGH alert with
  `--fail-on-high` (the night itself succeeded and state advanced).

## Store layout

```
nightly/state.json                   {"last_audited_sha", "last_run", "last_report", "last_status",
                                      "last_audited_at", "last_checked_at", "repo", "branch"}
nightly/latest.md|json               newest report of any kind
nightly/latest-audit.md              newest night that audited
nightly/<date>-<head12>/detect.json  detection record; the hand-off between Argo steps
nightly/<date>-<head12>/report.md|json
nightly/<date>-<head12>/trustdiff/   REPORT.md, trustdiff.json, receipts/, bundles/
```

`last_run` is the prefix of the last night that audited, i.e. the comparison baseline; nights
that found nothing to audit do not replace it.

## Running it yourself

```bash
breakwater nightly --dry-run                       # what would be audited; writes nothing
breakwater nightly --dry-run --json --max-tasks 3
breakwater nightly                                 # the whole night, in this process
BW_ARTIFACTS=file:///tmp/nightly breakwater nightly --base-sha <older commit> --max-tasks 2
```

With no `state.json` the first run only records the current upstream SHA as the baseline (there
is no "last audit" to diff against). Pass `--base-sha` to audit from an earlier commit instead;
it also overrides the state for recovery after an upstream force-push.

`--phase detect|audit|report` runs one step; the later steps continue from `--run-key` (printed
by detect and written to `--outputs-dir/run-key`). `--expect-head/--expect-base/--expect-tasks`
make a step fail if the detect record differs from what the caller thinks it is continuing.

## Limits

- Tasks over the cap are not queued for later: the report lists them, with a `breakwater diff`
  command, and state moves past them. Raise `--max-tasks` if a night often overflows.
- Only tasks that exist at both commits and are supported by the Harbor-faithful runtime are
  audited (`unsupported_reason`, as in `diff`); the rest are listed with the reason.
- Comparison is by task and bundle label. A task not audited last night has no history: its
  alerts are "new" with `task_seen_before: false`.
- Two concurrent runs are caught by the state re-read, not by a lock: the loser's reports are
  already in the store under its own prefix, only `state.json` and the `latest*` pointers race.
- The cron relies on GitHub being reachable at 03:00; there is no in-night retry beyond Argo's
  step retries for the cheap steps.
