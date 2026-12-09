# TestSprig

TestSprig is a single-agent tool that generates `pytest` suites for Python code.
It reads the target and relevant source context, asks a language model for tests,
and runs them locally. The agent can use pytest output and coverage data to revise
the suite up to twice. Each run saves the generated tests, feedback, and final
suite selection.

## Install and configure

Use Python 3.12. Benchmark preparation also requires Git to create the pinned
buggy and fixed checkouts. Run the commands from the TestSprig repository root.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
```

If PowerShell blocks activation, use `.\.venv\Scripts\python.exe` in place of
`python` after creating the environment.

**macOS or Linux**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
```

Set your provider's API key in `.env`. The [example configuration](.env.example)
uses `gpt-4.1-mini` and OpenAI's endpoint. For another OpenAI-compatible provider,
use its API key, model name, and Chat Completions base URL. Shell variables take
precedence over `.env`. Keep credentials out of Git.

| Variable | Purpose |
| --- | --- |
| `TESTSPRIG_MODEL` | Required model name |
| `OPENAI_API_KEY` | Required provider API key for live runs |
| `OPENAI_BASE_URL` | Optional base URL. Defaults to `https://api.openai.com/v1`. |
| `TESTSPRIG_MODEL_TIMEOUT_SECONDS` | Optional request timeout. Defaults to 60 seconds. |

## Generate tests

Run the agent on the included standalone Python file.

```bash
python run_agent.py examples/quicksort.py
```

Use `--output-dir` to change where the agent writes its run. The same example
can be run with the one-shot baseline, which generates one suite with zero
revisions.

```bash
python evaluation/run_baseline.py examples/quicksort.py
```

**Repository targets.** The benchmark runner tests modules, functions, classes,
and qualified methods in their repository context. It binds each case's Python
interpreter and uses a separate checkout for each version. For custom repository
integrations, use `load_repository_target` and pass the target environment's
absolute `python_executable` to `run_tests`, as the
[evaluator does](evaluation/run_evaluation.py). The standalone CLI can resolve
a dotted target with `--repo`, but currently has no option to pass the required
target interpreter, so use the benchmark runner or Python API for repository
execution.

Generated tests execute Python code locally. Use a trusted checkout and an
isolated environment for generated code.

## How feedback works

1. **Generate.** Read the Python target and build a prompt for the model.
2. **Execute.** Run the generated suite with pytest under coverage.py. Each
   attempt has a 60-second test timeout in the CLI and benchmark.
3. **Revise or stop.** Execution errors, timeouts, and test failures can request
   a revision. In repository mode, a passing suite can also be revised when
   executable lines within the selected target are still uncovered. All triggers
   share the same budget of two revisions after the initial generation.

For a failing test, the revision prompt asks the model to use independent
evidence of intended behavior and preserve assertions that may reveal a bug.
The model can still weaken a valid assertion. A coverage revision that ends
with `TEST_FAILED` can also be selected after an earlier attempt passed.
Use the attempt history to review what changed.

## Run the benchmark

The [main manifest](evaluation/cases.json) contains **36 buggy/fixed pairs from
15 Python projects**. Start with the two pilot cases to try a function and a
qualified method.

```bash
python evaluation/prepare_cases.py --case tqdm-1 --case cachetools-bcf9e817
python evaluation/run_evaluation.py --case tqdm-1 --case cachetools-bcf9e817
```

To run all 36, omit `--case` from both commands. To run a subset, pass the same
`--cases` path to both scripts. The following commands run `needs_revision`.

```bash
python evaluation/prepare_cases.py --cases evaluation/subsets/needs_revision.json
python evaluation/run_evaluation.py --cases evaluation/subsets/needs_revision.json --output-dir runs/evaluation-needs-revision
```

The preparation script creates the pinned checkouts and case environments
under `runs/benchmark/` by default. Reuse the same `--workspace` in both
commands if you choose a different location. The three revision subsets are
`clear_wins` (6 cases), `needs_revision` (15), and `revised_once` (77). Their
membership comes from earlier screening runs. Report subset results separately
from the main 36 cases.

The evaluator gives both methods the same initial prompt and samples each
initial suite independently. TestSprig can revise up to twice on the fixed
checkout. Reference regression tests, the fix diff, the bug description, and
the buggy checkout are excluded from generation and revision. The evaluator
replays each method's selected suite unchanged on fixed and buggy. A bug
detection is confirmed after review verifies that the suite passed on fixed
and that the same test failed on buggy because of the target behavior.

Each evaluation writes `summary.csv`, `case_results.csv`, and per-case run
and replay logs. The [evaluation guide](evaluation/README.md#reproduce-the-comparison)
covers scoring, mutation settings, and detection review. The
[reviewed 36-case results](evaluation/results/README.md) describe an earlier
run. The [updated feedback experiment in PR #17](https://github.com/AsherChen11/TestSprig/pull/17)
reports 18/36 suites passing on fixed for TestSprig versus 4/36 for one-shot.
Its bug-detection candidates still require review, and the independently
sampled initial suites limit attribution to the feedback loop.

## Read a run

A standalone run creates `runs/run_<id>/` by default. Open `result.json` and
follow `final_suite_attempt_index` to find the selected suite.

| File | Contents |
| --- | --- |
| `result.json` | Final stopping reason, selected attempt, timing, and model usage |
| `attempt_0/test_generated.py` | Initial pytest suite, if generation succeeded |
| `attempt_0/attempt.json` | Prompt, generation result, pytest output, and coverage for the attempt |
| `attempt_0/.coverage` | Raw coverage data, if collected |
| `attempt_1/`, `attempt_2/` | Corresponding files for revisions, when attempted |

The CLI returns `0` for `PASSED`, `1` for `TEST_FAILED`, and `2` for other
stopping reasons or setup errors. `runs/` is Git-ignored.

## Run the project tests

```bash
python -m pytest -q
```

The project tests cover target loading, model configuration, pytest execution,
coverage, feedback decisions, result files, and benchmark scoring. They use
local fixtures and fake or mocked model responses.
