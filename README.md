# TestSprig

TestSprig is a planned single-agent tool for generating Python unit tests and improving them with execution feedback. This branch contains the **P0 foundation**, plus coverage reporting and result persistence: an importable package, single-file target validation, shared result types, and a small example. It does not yet generate or run tests for a target, call an LLM, or provide a command-line workflow.

## Requirements

- Python 3.12
- Dependencies pinned in `requirements.txt`

Set up an environment and install the dependencies:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

On macOS or Linux, use `.venv/bin/python` in place of `.venv\Scripts\python`.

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

## Coverage reporting and saved results (part 4)

`testsprig.coverage_report.read_coverage(target=..., execution=...)` reads the
coverage data path in an `ExecutionResult` and returns target-only line coverage.
It does not execute the target. Missing or unusable data returns `percent=None`
with an explanation; an unexecuted target with executable statements has 0%.

`testsprig.results.save_attempt(attempt_dir=..., attempt=...)` writes
`attempt.json`, and `save_result(run_dir=..., result=...)` writes `result.json`.
Pass the shared result types and existing, absolute `Path` directories. The
writers return the output path, preserve all feedback and unknown token counts,
and publish complete UTF-8 JSON files atomically without overwriting existing
output. Filesystem errors propagate to the caller. Publication uses a hard link
from a temporary file in the same directory, so the output filesystem must
support hard links.

These functions are ready for the agent's `coverage_reader`, `attempt_writer`,
and `result_writer` dependencies. The runner remains responsible for creating
`test_generated.py` and `.coverage`; the CLI and agent create the directories.

## Run the tests

```powershell
.venv\Scripts\python -m pytest -q
```

No API key or network request is needed for these tests.

## P0 collaboration contract

Before implementing the remaining modules, follow the public signatures, data
types, stopping rules, and file ownership in [the interface contract](docs/interface_contract.md).
Import shared types from `testsprig.contracts`. Contract checks run with the same
pytest command above; agent implementation and integration checks remain pending.
Continue using `load_target` and `TargetSource` from `testsprig.target`; the
contract does not introduce a replacement target type. The document assigns
the five workstreams and defines the shared boundaries for parallel development.
