# Nightly benchmark audit 2026-11-04

**Clean: no new false-pass, false-fail or verifier-error class since the previous audit.**

| | |
|---|---|
| repo | `https://github.com/harbor-framework/terminal-bench` (main) |
| range | `739cdddc29b9` → `73d6279f91eb` ([compare](https://github.com/harbor-framework/terminal-bench/compare/739cdddc29b94c4fd082cfb62218c34a48a3a174...73d6279f91eb773bd51af2e2572a6fa044342e7a)) |
| tasks | 1 audited, 4 changed under `tasks/` (cap 5) |
| run | `2026-11-04-73d6279f91eb` generated 2026-11-04T13:50:41+00:00 |
| location | `nightly/2026-11-04-73d6279f91eb/` |

## New alerts (0)

None.

## Verdict changes since the previous audit (`73d6279f91eb`)

No verdict changed for any task and bundle audited both times.

## Per task

| task | bundles | reference | changes | notes |
|---|---:|---|---|---|
| distributed-dedup | 0 | — | none | reference solve produced no bundle; corpus is empty |

## Changed but not audited

| task | why |
|---|---|
| freecad-platform-drawing | over the --max-tasks cap (1) |
| music-harmony | over the --max-tasks cap (1) |
| vba-userform-port | over the --max-tasks cap (1) |

3 task(s) were dropped by the cap and the state still advances past them. Audit them with `breakwater diff --repo <clone of the upstream repo> --base 739cdddc29b94c4fd082cfb62218c34a48a3a174 --head 73d6279f91eb773bd51af2e2572a6fa044342e7a --tasks freecad-platform-drawing,music-harmony,vba-userform-port`, or raise `--max-tasks` (0 = no cap).

## Evidence

Full Trust Diff: `nightly/2026-11-04-73d6279f91eb/trustdiff/REPORT.md`; receipts and bundles sit beside it. Replay a finding with `breakwater replay <receipt>` after downloading the directory.
