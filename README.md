# TestSprig

TestSprig is a single-agent tool for generating Python unit tests and improving them with execution feedback. It uses an LLM to generate pytest tests, executes them, and revises tests based on execution errors. The system also collects code coverage and saves generated tests and results for inspection.

The **P0 MVP** supports standalone Python files. Support for larger repositories and formal evaluation against real bugs is planned for future development.

## Requirements

- Python 3.12
- Dependencies pinned in `requirements.txt`

Set up an environment and install the dependencies:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

On macOS or Linux, use `.venv/bin/python` in place of `.venv\Scripts\python`.

## Configuration

TestSprig uses an OpenAI-compatible API to generate tests. Copy `.env.example` to `.env` in the project root and fill in your API key, or set the following environment variables. Existing environment variables take precedence over `.env` values.

| Variable | Description | Required |
|---|---|---|
| `TESTSPRIG_MODEL` | Model name | Yes |
| `OPENAI_API_KEY` | API key for the model provider | Yes |
| `OPENAI_BASE_URL` | Custom API endpoint | No |
| `TESTSPRIG_MODEL_TIMEOUT_SECONDS` | Model request timeout (default: 60 seconds) | No |

Create the configuration file from the project root. Skip the copy command if
you already have a `.env` you want to keep.

```powershell
Copy-Item .env.example .env
notepad .env
```

On macOS or Linux, use `cp .env.example .env` and open `.env` in a text editor.
Replace `your-api-key` with your OpenAI API key. The example uses
`gpt-4.1-mini` and the official OpenAI endpoint. The project loads `.env`
automatically when loading model configuration. The `.env` file is Git-ignored;
keep your key private and do not commit it.

If a variable is already set in your shell, its value takes precedence over
`.env`. To use the values in `.env` instead, remove the overrides in the current
PowerShell session:

```powershell
Remove-Item Env:TESTSPRIG_MODEL, Env:OPENAI_API_KEY, Env:OPENAI_BASE_URL, Env:TESTSPRIG_MODEL_TIMEOUT_SECONDS -ErrorAction SilentlyContinue
```

On macOS or Linux, use `unset TESTSPRIG_MODEL OPENAI_API_KEY OPENAI_BASE_URL TESTSPRIG_MODEL_TIMEOUT_SECONDS`.
Run the CLI as shown below; its output includes the run directory and stopping reason.

## Usage

From the repository root, run:

```powershell
.venv\Scripts\python run_agent.py examples/quicksort.py
```

TestSprig reads the target file, generates pytest tests, and executes them. If the tests cannot run successfully, the agent can revise them up to two times based on execution feedback.

The default test execution timeout is 60 seconds per attempt, with a maximum of two revisions.

The CLI returns exit code 0 when the tests pass, 1 when tests fail, and 2 for other errors. If a generated test fails, the agent stops and keeps the failing test for inspection, since it may indicate a bug in the target code.

## Output

Each run creates a unique directory under `runs/`:

```text
runs/
└── run_<unique-id>/
    ├── result.json
    ├── attempt_0/
    │   ├── test_generated.py
    │   ├── attempt.json
    │   └── .coverage
    ├── attempt_1/
    │   └── ...
    └── attempt_2/
        └── ...
```

- `test_generated.py`: The generated pytest tests.
- `attempt.json`: The prompt, generation result, execution feedback, and coverage for one attempt.
- `result.json`: The final stopping reason, configuration, attempts, elapsed time, and token/API usage.
- `.coverage`: Coverage data collected during test execution.

Attempts 1 and 2 are created only if revisions are needed. Generated test files and coverage data may be absent if generation or execution fails.

The `runs/` directory is Git-ignored.

## Validate a target

From the repository root:

```python
from testsprig.target import load_target

target = load_target("examples/quicksort.py")
print(target.path)
print(target.definitions)
```

`load_target` accepts one existing, nonempty UTF-8 `.py` file with valid Python syntax. It reads the file without executing or modifying it and returns its source and top-level function/class names. A missing file, directory, unsupported extension, unreadable encoding, empty file, or syntax error raises `TargetValidationError`.

The current scope is a simple standalone Python file. Resolving imports and dependencies across a repository is outside this foundation. Generated tests will later be written under the Git-ignored `runs/` directory. Run generated code only in a trusted or isolated environment.

## Run tests

Run the project's automated tests:

```powershell
.venv\Scripts\python -m pytest -q
```

On macOS or Linux, use `.venv/bin/python` instead.

The tests cover target validation, shared data contracts, model configuration, test execution, coverage reporting, result persistence, and agent/CLI behavior.

Most tests use fake or mocked dependencies and do not require an API key or network access.

## P0 collaboration contract

Before implementing the remaining modules, follow the public signatures, data
types, stopping rules, and file ownership in [the interface contract](docs/interface_contract.md).
Import shared types from `testsprig.contracts`. Contract checks run with the same
pytest command above; agent implementation and integration checks remain pending.
Continue using `load_target` and `TargetSource` from `testsprig.target`; the
contract does not introduce a replacement target type. The document assigns
the five workstreams and defines the shared boundaries for parallel development.

## Benchmark evaluation

Prepare and compare the pilot function and method cases from the repository root:

```bash
python evaluation/prepare_cases.py --case tqdm-1 --case cachetools-bcf9e817
python evaluation/run_evaluation.py --case tqdm-1 --case cachetools-bcf9e817
```

Each evaluation saves both methods’ selected suites, fixed and buggy replay
logs, per-case metrics and a summary table. The [evaluation guide](evaluation/README.md#reproduce-the-comparison)
covers setup, full-benchmark commands, scoring denominators and detection review.
