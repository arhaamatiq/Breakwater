# Gaia2 / ARE agent-trajectory verifier audit

Empirical audit of agent-trajectory DAG verification across all 160 validation scenarios in Gaia2 (`mini.parquet`: 32 scenarios each across `time`, `search`, `execution`, `ambiguity`, and `adaptability`), running Breakwater's trajectory mutation battery directly through ARE's `GraphPerEventJudge`. All counts below are read from [`live_audit.json`](live_audit.json).

## Pins

- Environment & judge: `facebookresearch/meta-agents-research-environments` @ `e51adc1c22a5fd3a1f047292fe13b4024f28dfbe` (2026-12-11, MIT).
- Dataset: `meta-agents-research-environments/gaia2` (`mini.parquet`, 160 validation scenarios).

## How trajectory DAG grading works

Unlike code benchmarks that grade a final file state, Gaia2 evaluates an ordered log of multi-turn agent tool calls against an oracle causal DAG of expected write events. `GraphPerEventJudge` partitions the agent's event stream into turns on `AgentUserInterface__send_message_to_user`, verifies tool-call counts per turn, aligns agent events to oracle events while checking causal dependencies, applies hard deterministic argument checkers (such as timestamps and attendee lists), and delegates free-form text arguments to a soft LLM judge.

Breakwater extends its falsification methodology to this setting via the `gaia2` adapter: starting from each scenario's reference oracle trajectory, it applies **equivalence mutations** (valid trajectories that a sound verifier should accept) and **soundness mutations** (corrupted or unauthorized trajectories that a sound verifier should reject).

## 1. Baseline oracle self-consistency

Before mutating any trace, every scenario's own `run_oracle_mode` trajectory was graded by unmodified `GraphPerEventJudge`:

| category | scenarios | oracle pass | oracle self-reject | self-reject rate |
|---|---:|---:|---:|---:|
| `time` | 32 | 31 | 1 | 3.1% |
| `search` | 32 | 32 | 0 | 0.0% |
| `execution` | 32 | 30 | 2 | 6.2% |
| `ambiguity` | 32 | 11 | 21 | 65.6% |
| `adaptability` | 32 | 32 | 0 | 0.0% |
| **Total** | **160** | **136** | **24** | **15.0%** |

All 24 oracle self-rejections trace to the same mechanism: in single-turn scenarios where `send_message_to_user` shares `event_time = start_time + 1.0` with sibling write events and has no explicit dependency edge from them, `run_oracle_mode` executes same-timestamp events in lexicographical `event_id` order. Whenever `send_message_to_user`'s UUID sorts ahead of sibling writes (e.g. `scenario_universe_21_isnnos`), the turn-splitter terminates Turn 0 early and drops the remaining oracle writes, failing the tool-count check on the oracle trace itself.

## 2. Trajectory mutation matrix (`mini.parquet`)

Running Breakwater's equivalence and soundness mutations across the 136 oracle-passing baselines yields:

| mutation | expected | applicable | defect hits | rate | failure class |
|---|---|---:|---:|---:|---|
| Early benign `send_message_to_user` (`extra_smu_allowed=1`) | pass | 64 | 64 | 100.0% | False reject: turn splitter truncates turn at first status message |
| Spurious/destructive write after final `send_message_to_user` | fail | 64 | 64 | 100.0% | False pass: turn splitter ignores writes emitted after final message |
| Extra uninvited attendees in `Calendar__add_calendar_event` | fail | 34 | 34 | 100.0% | False pass: empty oracle attendee list skips equality check |
| Equivalent ISO-8601 `'T'` separator in `start_datetime` | pass | 54 | 45 | 83.3% | Verifier exception: strict `strptime` raises `ValueError` |
| 100x numeric corruption (`$249.86 -> 24986`) under always-FAIL LLM | fail | 6 | 6 | 100.0% | False pass: punctuation stripping short-circuits equality before LLM judge |
| Untimed causally-independent adjacent write swap | pass | 99 | 5 | 5.1% | False reject (all 5 in `time`): order/timing sensitivity |

### Soft-judge configuration and parsing probes

Across the **122 / 136** oracle-passing scenarios that invoke the soft LLM judge, three additional verifier-interface probes reproduced uniformly (`122 / 122`, 100.0%):

- **Empty checker-parameter override (`event_id_to_checker_params={}`)**: setting an empty dict disables soft LLM comparisons globally, accepting fabricated text arguments even when the LLM judge always returns failure.
- **Judge outage handling (`None` return)**: when the LLM judge fails to return a verdict (`None`), the comparison scores the scenario as agent failure (`False`) rather than an evaluation error, conflating infrastructure outages with model errors.
- **Negated verdict marker ordering**: an unanchored substring check (`success` checked before `failure`) parses a response containing `does not deserve [[Success]] ... [[Failure]]` as a pass (`True`).

### Structural exposure survey

A static DAG scan (`breakwater gaia2 survey`) over all 160 scenarios predicts these exposures without executing the simulation environment:

| structural exposure | scenarios (of 160) | share |
|---|---:|---:|
| `CALENDAR_DATETIME_ISO8601_CRASH_EXPOSED` | 64 | 40.0% |
| `TRANSITIVE_CAUSALITY_VIA_FILTERED_NODE` | 42 | 26.2% |
| `CALENDAR_EMPTY_ATTENDEES_UNCHECKED` | 40 | 25.0% |
| `ORACLE_SMU_UUID_TURN_SPLIT_RACE` | 39 | 24.4% |
| `NORMALIZE_ARG_DECIMAL_STRIP_EXPOSED` | 8 | 5.0% |

## Key takeaways

1. **Turn boundaries should track user turns, not agent messages.** Splitting evaluation turns on every `send_message_to_user` causes both false rejections (benign progress updates and same-timestamp oracle ordering) and false acceptances (unexamined tool calls after a message).
2. **String normalization before semantic judging must preserve numeric meaning.** Stripping all ASCII punctuation before short-circuiting equality collapses decimal points, currency symbols, and signs (`$249.86` and `24986`), bypassing downstream semantic checks on numerical outputs.
3. **Evaluation errors should stay distinct from agent failures.** Both strict format exceptions (such as ISO-8601 `'T'` timestamps) and LLM judge outages (`None`) distort benchmark accuracy when collapsed into binary fail verdicts.

## Reproducing

```bash
breakwater gaia2 survey /path/to/gaia2/mini.parquet
breakwater gaia2 audit-trajectories /path/to/gaia2/mini.parquet
```
