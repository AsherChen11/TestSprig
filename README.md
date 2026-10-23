# TestSprig

TestSprig is a planned single-agent tool for generating Python unit tests and improving them with execution feedback. This branch contains the **P0 foundation**: an importable package, single-file target validation, and a small example. It does not yet generate or run tests for a target, call an LLM, or provide a command-line workflow.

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

## Run the foundation tests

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
