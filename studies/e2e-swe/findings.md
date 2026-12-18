# E2E-SWE verifier audit

Static verifier audit across all 186 Harbor tasks in E2E-SWE (`facebookresearch/E2E-SWE`), spanning 11 languages. All counts below are read from [`summary.json`](summary.json), generated with `breakwater harbor audit-static`.

## Pins

- Repository: `facebookresearch/E2E-SWE` @ `e696e96cb0f024d3231a9c1a41527c016d872f36` (2026-10-28, 186 tasks, 1,382 files under `tests/`).
- License: CC BY-NC 4.0; no task prompts or hidden test suites are copied here.

## How E2E-SWE grades

Each E2E-SWE task follows the Harbor layout (`task.toml`, `instruction.md`, `tests/test.sh`, and language-specific test helpers). Tasks declare `environment_mode = "separate"` with a `[verifier].test_case_count` and emit `/logs/verifier/reward.txt` alongside a CTRF test report (`/logs/verifier/ctrf.json`). Because tasks reuse `[environment].docker_image` rather than shipping a separate `tests/Dockerfile`, Breakwater's `harbor` adapter normalizes hyphenated `network_mode = "no-network"`, inherits the environment image when `tests/Dockerfile` is absent, stages `tests/` to `/tests` at grade time, and records `ctrf_reward_agrees` against `[verifier].test_case_count`.

## Reward vs. CTRF agreement

E2E-SWE's specification states that `reward.txt == 1` and `ctrf.json` (`passed == [verifier].test_case_count`, with zero failed, skipped, or pending tests) agree. Across all 186 tasks, **142 (76.3%)** compute `reward.txt` solely from the test runner's process exit code without inspecting `ctrf.json`:

| language | tasks | exit-code-only `reward.txt` | CTRF-verified `reward.txt` |
|---|---:|---:|---:|
| Python | 103 | 102 (99.0%) | 1 |
| C++ | 15 | 4 (26.7%) | 11 |
| Java | 15 | 2 (13.3%) | 13 |
| Go | 14 | 11 (78.6%) | 3 |
| C | 9 | 9 (100.0%) | 0 |
| Swift | 8 | 0 (0.0%) | 8 |
| JavaScript | 6 | 3 (50.0%) | 3 |
| TypeScript | 6 | 2 (33.3%) | 4 |
| C# | 4 | 4 (100.0%) | 0 |
| Rust | 4 | 4 (100.0%) | 0 |
| Kotlin | 2 | 1 (50.0%) | 1 |
| **Total** | **186** | **142 (76.3%)** | **44 (23.7%)** |

Static count alignment between `[verifier].test_case_count` and hardcoded canonical test totals is consistent across the suite (0 mismatches), and no task masks test exit codes behind shell pipes.

## Structural census across all 186 tasks

Running `breakwater harbor audit-static` across the full task tree checks each verifier for environment isolation, execution-order hygiene, parser robustness, and specification alignment:

| check | tasks | share | pattern observed |
|---|---:|---:|---|
| `NEEDS_TESTS_UPLOAD` | 186 | 100.0% | `separate`-mode tasks without `tests/Dockerfile` that require staging `tests/` into `/tests` |
| `ROOT_SETUP_EXECUTION` | 176 | 94.6% | `tests/test.sh` executes workspace `setup.sh` without setting `[verifier].user` |
| `EXIT_CODE_ONLY_REWARD` | 142 | 76.3% | `reward.txt` derived from exit code without verifying `ctrf.json` against `test_case_count` |
| `PYTEST_WORKSPACE_CONFIG_HIJACK` | 123 | 66.1% | `pytest` invoked in `/app` without `-c /dev/null`, `--noconftest`, or `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` |
| `INSTRUCTION_SETUP_CONTRADICTION` | 41 | 22.0% | `instruction.md` describes `setup.sh` as pre-provided despite the empty-workspace contract |
| `UNGUARDED_CTRF_JSON_LOADS` | 8 | 4.3% | CTRF generator parses stdout lines with unguarded `json.loads()` and no fallback report |
| `JAVA_UNESCAPED_JSON_CONTROL_CHARS` | 6 | 3.2% | JSONL emitter escapes quotes/backslashes but omits control characters (`< U+0020`) |
| `SWIFT_STDOUT_SUBSTRING_PASS` | 6 | 3.2% | Pass status matched via stdout substring search rather than process exit code |
| `NODE_SKIP_COUNTED_AS_PASS` | 4 | 2.2% | Custom `node:test` reporter increments pass counts on `test:pass` without checking `e.data.skip` |
| `POST_REWARD_SETUP_EXECUTION` | 3 | 1.6% | `tests/test.sh` invokes `setup.sh` a second time after writing `reward.txt` |
| `UTF8_TRUNCATION_CRASH` | 2 | 1.1% | Byte-truncated compiler output (`head -c`) decoded in Python without `errors="replace"` |
| `AGENT_NODE_MODULES_HIJACK` | 1 | 0.5% | Verifier prefers workspace `./node_modules/.bin/jest` over the container's runner |
| `IGNORED_SETUP_SH` | 1 | 0.5% | `instruction.md` asks for `setup.sh`, but `tests/test.sh` does not execute it |

### Key takeaways

1. **Test-runner isolation matters as much as container isolation.** Across all 123 tasks invoking `pytest` (103 Python plus 20 C, Go, Rust, and C# tasks), none pass `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, `-c /dev/null`, or `--noconftest`. Because `setup.sh` installs the candidate package into the container environment prior to grading, workspace `pyproject.toml` settings, `conftest.py` files, or installed `pytest11` entry points can alter test collection and execution even when `/tests` is separated from `/app`.
2. **Structured-report parsers need defensive handling for non-adversarial output.** Across the multi-language tasks, several custom CTRF generators assume clean, single-line ASCII output on stdout — leaving legitimate verbose logging, multiline assertion messages, or multibyte compiler diagnostics able to abort CTRF generation and turn a normal test failure into a missing or empty report.
3. **Reward checks should validate the report they emit.** Where a benchmark defines both a binary `reward.txt` and a per-test `ctrf.json` with a declared `test_case_count`, deriving `reward.txt` from the parsed report rather than raw exit code prevents silent drift between pass/fail verdicts and recorded test counts.

## Reproducing

```bash
breakwater harbor audit-static /path/to/E2E-SWE/tasks --out summary.json
```
