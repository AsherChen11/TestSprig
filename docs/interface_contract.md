# TestSprig P0 interface contract (version 1)

This is the implementation agreement for the five workstreams. Shared types live
in `testsprig/contracts.py`; import them rather than creating equivalent classes
or dictionaries. Use keyword arguments for every public function below.
The contract is new infrastructure, not an implementation of the agent.

## 1. Ownership and exact public signatures

| Owner | Module | Required public functions |
| --- | --- | --- |
| 1 | `llm_client.py` | `load_model_config`, `generate_tests` |
| 1 | `prompts.py` | `build_initial_prompt`, `build_revision_prompt` |
| 2 | `test_runner.py` | `run_tests` |
| 3 | `agent.py` | `run_agent` |
| 4 | `coverage_report.py` | `read_coverage` |
| 4 | `results.py` | `save_attempt`, `save_result` |
| 5 | `run_agent.py` | CLI parsing, configuration, dependency wiring, exit code |

The signatures to copy into the assigned modules are:

```python
# llm_client.py
def load_model_config() -> ModelConfig: ...
def generate_tests(*, prompt: str, config: ModelConfig) -> GenerationResult: ...

# prompts.py
def build_initial_prompt(*, target: TargetSource) -> str: ...
def build_revision_prompt(*, target: TargetSource, previous: AttemptResult) -> str: ...

# test_runner.py
def run_tests(
    *, target: TargetSource, test_code: str,
    attempt_dir: Path, timeout_seconds: float,
) -> ExecutionResult: ...

# coverage_report.py
def read_coverage(
    *, target: TargetSource, execution: ExecutionResult,
) -> CoverageResult: ...

# results.py
def save_attempt(*, attempt_dir: Path, attempt: AttemptResult) -> Path: ...
def save_result(*, run_dir: Path, result: RunResult) -> Path: ...

# agent.py
def run_agent(
    *, target: TargetSource, config: RunConfig, run_dir: Path,
    generate: GenerateTests, runner: RunTests, coverage_reader: ReadCoverage,
    attempt_writer: SaveAttempt, result_writer: SaveResult,
) -> RunResult: ...
```

Import `Path` from `pathlib`, `TargetSource` from `testsprig.target`, and the
remaining types from `testsprig.contracts`. Functions return the stated type,
never a tuple or an ad hoc dictionary. Use `TestStatus` and `StopReason` members,
not raw strings. Implementations must keep these signatures and annotations.
For cross-module data definitions, import only `target.py` and `contracts.py`.
Implementation modules must not import `agent.py` or the CLI; the agent may
import the prompt builders. The CLI passes concrete dependencies to
`run_agent`, and agent tests pass fakes with the same callable signatures.

Owner 3 coordinates changes to this document and `contracts.py`. If the team
needs a new field or status, agree on that change before using it in modules.

## 2. Shared data and units

`contracts.py` is the authoritative field definition for the shared result and
configuration types. Dataclasses defined there are frozen and keyword-only.
Constructors validate the main cross-module invariants.

Keep the existing frozen `TargetSource` in `testsprig.target` unchanged; it has
`path`, `source`, and `definitions` fields and also permits positional arguments.
Obtain it through `load_target`, which resolves its path and validates source
without executing it. Pass that same object to prompt, runner and coverage
functions; use `target.path` for `RunResult.target_path`. Do not define another
target type in an implementation module.

| Type | Meaning |
| --- | --- |
| `ModelConfig` | Model name, optional base URL, request timeout |
| `RunConfig` | Model config, test timeout, maximum revisions (0 through 2) |
| `TokenUsage` | Input and output token counts; `None` means unavailable |
| `GenerationResult` | Generated Python source OR a model error, plus usage, API calls and elapsed time |
| `ExecutionResult` | Saved test path, status, subprocess exit code, text output, elapsed time and optional coverage data path |
| `CoverageResult` | Target-only line coverage, or an explicit unavailable reason |
| `AttemptResult` | Index, full prompt, generation, execution and coverage |
| `RunResult` | Target path, config, ordered attempts, stopping reason and total elapsed time |

All paths crossing module boundaries are **absolute `pathlib.Path` objects**.
All durations are finite seconds measured using `time.perf_counter()`.
All line numbers are positive, 1-based, sorted and unique. Coverage is a
percentage from 0 to 100, not a fraction. Tuples are used for line lists and
the attempts list. JSON encoding converts them to arrays and paths to strings.

For generation success, supply `test_code=<nonempty source>, error=None`.
For generation failure, supply `test_code=None, error=<sanitized message>`.
On generation failure, the attempt has `execution=None, coverage=None`.
On generation success, both are required, even if execution failed; represent
unavailable coverage with `CoverageResult(percent=None, unavailable_reason=...)`.

## 3. Model and prompt agreement

`load_model_config()` reads `TESTSPRIG_MODEL` (required), `OPENAI_BASE_URL`
(optional; normalize an empty value to `None`) and
`TESTSPRIG_MODEL_TIMEOUT_SECONDS` (optional; default 60).
Invalid configuration raises `ValueError` before starting a run.
`ModelConfig.base_url` accepts only `None` or a nonempty string; the loader
normalizes an empty environment value before constructing it.
`generate_tests()` reads `OPENAI_API_KEY`; never place the key in a dataclass,
prompt, saved config, output or error message.

Each `generate_tests()` invocation makes at most one API request. Disable SDK
automatic retries. Record `api_calls=1` if a request was attempted, including
failed requests; use 0 if no request was attempted. A fake generator uses 0.
Record unavailable usage as `None`; if no request was made, use known zeroes.
For a fake or local failure before a request, explicitly supply
`api_calls=0, usage=TokenUsage(input_tokens=0, output_tokens=0)`.
Expected API, authentication, timeout and invalid-response failures return a
`GenerationResult` with `error`; they do not escape as provider exceptions.

The returned code is a standalone pytest module without Markdown fences.
Do not execute it in the model client or the prompts module. Syntax errors in
otherwise nonempty generated code are handled by the runner, so they can
become revision feedback.

Both prompts specify the target's absolute path. Generated tests load that file
with `importlib.util.spec_from_file_location("testsprig_target", <absolute path>)`,
register the created module in `sys.modules` before `exec_module`, and call its
definitions through that module. Do not depend on a working directory,
`from examples...`, or a package named after the target's file stem.
Generated code must not modify the target or change `sys.path` to resolve a
repository. The MVP accepts standalone Python files.

The revision prompt includes the previous code, status, exit code, stdout,
stderr, detail, coverage and unavailable reason. It must preserve the intended
behavior of assertions and must not alter production code.

## 4. Execution and coverage agreement

The runner saves the exact `test_code` as `attempt_dir/test_generated.py`
before attempting to launch the subprocess. It runs pytest under coverage once,
using the current interpreter and an argument list, with the configured timeout.
The coverage data file is `attempt_dir/.coverage`; disable inherited pytest
options, external pytest plugin autoloading and external coverage configuration
so collection and coverage do not depend on a teammate's local project settings.

| Subprocess outcome | `status` | `exit_code` | Agent action |
| --- | --- | --- | --- |
| pytest exit 0 | `PASSED` | 0 | Stop; coverage determines `PASSED` or `COVERAGE_ERROR` |
| pytest exit 1 | `FAILED` | 1 | Stop with `TEST_FAILED`; retain the test |
| Other completed subprocess exit, including collection errors or no tests | `EXECUTION_ERROR` | Actual integer code | Revise if budget remains |
| Time limit exceeded | `TIMEOUT` | `None` | Revise if budget remains |
| Process could not be started | `RUNNER_ERROR` | `None` | Stop with `RUNNER_ERROR` |

`FAILED` includes assertion failures and exceptions raised while tests execute.
It is a possible bug signal, not proof of a production bug. Do not infer
assertion validity from stderr text or silently rewrite a failing assertion.
This conservative P0 policy stops on `FAILED` so that a human can inspect it.

On timeout, terminate the process and its descendants and finish cleanup before
returning. Preserve partial stdout and stderr. Decode all output into strings
with replacement for invalid bytes. Timeout and startup failures require a
nonempty `detail`. Report a coverage path only if the file exists for this attempt.
Never reuse coverage from a previous attempt or run.

The runner owns execution; the coverage reader never reruns tests. It reads the
coverage data through the installed coverage library and reports only the target
file. Covered and missing executable statement lines are disjoint. Compute
`percent = 100 * covered / (covered + missing)`; an analyzed target with zero
executable statements has 100%. If the target has statements but no executed
lines, report 0%, not 100%. Missing, unreadable or unusable data produces
`percent=None`, empty line tuples and a nonempty `unavailable_reason`.

## 5. Agent algorithm and persistence

The CLI validates the target with `load_target`, loads config and creates a fresh
absolute run directory. The agent receives that existing empty directory and
creates each fresh attempt directory. The runner and writers receive these
already-created directories; they must not reject them merely for existing.
Creation fails if a requested run or attempt directory already exists. Never
overwrite an existing generated test or JSON output. Do not discover files by
selecting the newest directory.

```text
for index in range(config.max_revisions + 1):
    build initial prompt (index 0) or revision prompt (previous attempt)
    call generate(prompt=..., config=config.model)
    if generation succeeded:
        call runner(target=..., test_code=..., attempt_dir=...,
                    timeout_seconds=config.test_timeout_seconds)
        call coverage_reader(target=..., execution=...)
    construct AttemptResult and call attempt_writer(...) before continuing
    choose the next action using the table below
construct RunResult and call result_writer(...)
return that same RunResult
```

| Final/current attempt | Next action or stopping reason |
| --- | --- |
| Generation has an error | `MODEL_ERROR` |
| `RUNNER_ERROR` | `RUNNER_ERROR` |
| `FAILED` | `TEST_FAILED` |
| `PASSED`, coverage available | `PASSED` |
| `PASSED`, coverage unavailable | `COVERAGE_ERROR` |
| `EXECUTION_ERROR` or `TIMEOUT`, revisions remain | Generate a revision |
| `EXECUTION_ERROR` or `TIMEOUT`, no revisions remain | `MAX_REVISIONS` |

Coverage is recorded in P0; there is no minimum coverage threshold. Attempt 0 is
the initial generation; attempts 1 and 2 are revisions. Never perform a fourth
generation. Model errors and unavailable coverage alone do not trigger model
retries. Total elapsed time covers the run through the final attempt save and
outcome selection, excluding the final `result.json` write.

```text
runs/<unique-run-id>/
    result.json
    attempt_0/
        attempt.json
        test_generated.py   # absent if generation failed
        .coverage           # may be absent if execution did not produce data
    attempt_1/              # only when a revision was attempted
    attempt_2/              # only when a second revision was attempted
```

The runner writes `test_generated.py` and subprocess coverage output. The results
module writes only `attempt.json` and `result.json`; it never executes tests or
rewrites generated code. It returns the absolute path it wrote.

For both JSON files, use the shared `to_jsonable(...)` followed by
`json.dumps(..., ensure_ascii=False, indent=2, allow_nan=False)` and UTF-8 output.
`result.json` includes every attempt, `schema_version=1`, summed `api_calls`,
and input/output token totals. A total is `null` if any contributing count is
unknown; individual known counts remain available in the attempts.
Write JSON via a temporary file in the same directory and replace the destination
only after the complete content is written. Filesystem write failures propagate
as `OSError`; the CLI reports failure rather than claiming results were saved.

The CLI uses exit code 0 for `PASSED`, 1 for `TEST_FAILED`, and 2 for other
stopping reasons or invalid input/configuration. Always report the run directory
when a run was created, including unsuccessful runs.

## 6. Merge checks

Importing any implementation module must not call an API, read secrets, create
output directories or start subprocesses. Do this work only inside functions.

Use the fake generator through the same `GenerateTests` signature. Before the
final merge, the team must test these integrated paths:

1. Passing tests with valid target coverage: one attempt and `PASSED`.
2. Collection error followed by passing tests: two attempts, both retained.
3. Three execution errors/timeouts: exactly three attempts and `MAX_REVISIONS`.
4. A failing test: `TEST_FAILED`, original assertion retained, no revision.
5. Model failure: saved attempt, no subprocess and `MODEL_ERROR`.
6. A timed-out subprocess: cleanup finishes, output is text, code is `None`.
7. Passing tests with unusable coverage: `COVERAGE_ERROR`, no invented percentage.
8. JSON round-trip: all attempts, statuses, paths, unknown usage and totals survive.
9. CLI example using a real model: inspect the generated tests and final result.

Run the existing and contract checks with `.venv\Scripts\python -m pytest -q`.
These checks validate shared data and serialization today. Passing them does not
replace the integrated checks above once all implementation modules exist.
