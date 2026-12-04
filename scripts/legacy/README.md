# Legacy scripts

The scripts behind the September results, kept so each result can be traced to
the code that produced it. None of them is part of the package.

| script | produced | state |
|---|---|---|
| `hb_classify.py` | the task classification table in `studies/terminal-bench/v1-runtime/harbor-v4-audit.md` | runs. It carries the first runtime's skip rules and reproduces the table (32 supported of 66) from a v4.0.0 checkout at `external/harbor-tb` |
| `reliability.py` | `studies/builtin-suite/reliability-v1.json` | imports resolve; needs the queue API, Postgres and Docker. `breakwater audit` replaced it |
| `ablate.py`, `ablate_report.py`, `replicate_checks.py` | `studies/terminal-bench/v1-runtime/mutation-run-2026-09-10/` | imports resolve against the current package, but they were written for the first Harbor runtime and have not been run since it was replaced. `breakwater diff` (`src/breakwater/audit/diff/`) measures the same ablation operators through the current runtime |

The first Harbor runtime differed from the official harness in ways that
matter for verdicts:

- solves always ran offline (Harbor's default network is public), so 11 tasks
  were wrongly classed unrunnable and some references failed for lack of PyPI;
- every timeout was clamped to 300 s;
- declared artifact directories were overlaid instead of emptied before
  upload, so a deleted artifact that also existed in the verifier image would
  still look present. Re-judging the 41 rebuildable September survivors under
  the current runtime shows none of them came from this: all 34 distinct
  bundles still pass (`studies/terminal-bench/diff/v1-rejudge/`);
- file modes were not preserved;
- verdicts were taken from CTRF test names, not from the reward file Harbor
  records.

Results from that runtime are superseded wherever something was measured
again.
