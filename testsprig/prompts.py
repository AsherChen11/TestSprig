"""Initial-generation and revision prompts. Building a prompt never executes code."""

from __future__ import annotations

from .contracts import AttemptResult, ExecutionResult, TestStatus
from .target import TargetSource

# Trailing characters kept from each output stream; pytest reports errors at the end.
MAX_OUTPUT_CHARS = 16_000

_RULES = """\
Requirements for the test module:
- Reply with only the Python source of one standalone pytest module, without Markdown fences or commentary.
- Begin the module with a docstring that lists the behaviors and edge cases the tests check.
{import_rules}
- Never modify the target file. Use only pytest and the Python standard library.
- Keep tests fast and deterministic: no network access, and write files only under pytest's tmp_path.

How to choose assertions:
- Derive expected behavior from names, signatures, docstrings and common sense, not by tracing the
  implementation line by line; the implementation may contain bugs. If the code seems to disagree with
  its intended behavior, assert the intended behavior: a failing test may reveal a bug.
- Compute every expected value independently, by hand or with a trusted standard-library reference such
  as sorted(). Never obtain an expected value by calling the target code under test.
- Prefer exact equality, and pytest.raises with the specific exception, over weak checks such as
  `is not None` or isinstance alone. Check documented side effects, such as whether inputs are mutated.
- Cover normal cases, boundary values (such as empty, zero, single, duplicate, negative or extreme inputs
  where relevant) and documented errors, and try to execute every branch of the target."""


_STANDALONE_IMPORT = """\
- Load the target exactly like this, then call its definitions through `module`:
      import importlib.util
      import sys
      spec = importlib.util.spec_from_file_location("testsprig_target", {path!r})
      module = importlib.util.module_from_spec(spec)
      sys.modules["testsprig_target"] = module
      spec.loader.exec_module(module)
- Do not import the target by package or file name, depend on the working directory, or change sys.path."""


def build_initial_prompt(*, target: TargetSource) -> str:
    return (
        "Write pytest unit tests for the Python target below.\n\n"
        f"{_describe(target)}\n\n{_rules(target)}\n"
    )


def build_revision_prompt(*, target: TargetSource, previous: AttemptResult) -> str:
    generation, execution, coverage = previous.generation, previous.execution, previous.coverage
    if execution is None:
        run = "The tests were not run."
    else:
        hint = f"Likely cause: {_hint(execution)}\n" if not previous.coverage_gaps else ""
        run = (
            f"Status: {execution.status.value}\n"
            f"Exit code: {execution.exit_code}\n"
            f"Detail: {execution.detail or '(none)'}\n"
            f"{hint}"
            f"Stdout:\n{_tail(execution.stdout)}\n"
            f"Stderr:\n{_tail(execution.stderr)}"
        )
    if coverage is None:
        covered = "Coverage: not measured."
    elif coverage.percent is None:
        covered = f"Coverage: unavailable ({coverage.unavailable_reason})"
    else:
        lines = target.source.splitlines()
        missing_lines = previous.coverage_gaps or coverage.missing_lines
        missing = "".join(
            f"\n  line {n}: {lines[n - 1].strip()}" for n in missing_lines if n <= len(lines)
        )
        scope = "uncovered executable lines in the selected target" if previous.coverage_gaps else "lines not executed"
        covered = f"Coverage: {coverage.percent:.1f}% of target file lines; {scope}:{missing or ' none'}"

    if previous.coverage_gaps:
        request = (
            "Your previous pytest module passed. Improve coverage of the selected target. "
            "Add tests that exercise the behavior on the uncovered lines listed below. "
            "Each added test must assert a specific expected result, exception, or side effect. "
            "Keep the existing tests and their assertions.\n"
        )
    elif execution is not None and execution.status is TestStatus.FAILED:
        request = (
            "Your previous pytest module ran but reported test failures. Analyze the failure output. "
            "Distinguish incorrect test assumptions, API misuse, fixture problems and potential defects in the target. "
            "Correct a failing test only when the intended behavior or API contract provides independent evidence "
            "that the test is invalid. Preserve tests and assertions that may reveal a real target defect. "
            "If the cause is uncertain, keep the failing test unchanged. "
            "Never change an expected value solely to match the observed output. "
            "Keep unrelated tests unchanged and do not skip or xfail failing tests to hide failures.\n"
        )
    else:
        request = (
            "Your previous pytest module for the Python target below could not run successfully. "
            "Revise it so that it runs.\n"
            "Fix only what prevents the tests from running, such as imports, syntax, fixtures or hangs. "
            "Change only the tests involved in the error and keep every other test unchanged.\n"
        )
    return (
        request
        + "Keep the intended behavior of every assertion; do not weaken or delete an assertion "
        "just to make it pass, and do not change production code. "
        "Add a line starting with 'Revision:' to the module docstring saying what you changed and why.\n\n"
        f"{_describe(target)}\n\n"
        f"Previous test module (attempt {previous.index}):\n"
        f"{generation.test_code or '(no code: ' + str(generation.error) + ')'}\n\n"
        f"Execution feedback:\n{run}\n{covered}\n\n"
        f"{_rules(target)}\n"
    )


def _rules(target: TargetSource) -> str:
    repository = target.repository
    if repository is None:
        import_rules = _STANDALONE_IMPORT.format(path=str(target.path))
    else:
        selected = f"module.{repository.symbol}" if repository.symbol else "module"
        import_rules = (
            f"- Import the target using `import {repository.module_path} as module`. "
            f"Access the selected target through `{selected}`.\n"
            "- Use the package import in every checkout. Do not hardcode checkout paths, "
            "load the module by file path, or modify sys.path."
        )
    return _RULES.format(import_rules=import_rules)


def _describe(target: TargetSource) -> str:
    repository = target.repository
    if repository is not None:
        symbol = repository.symbol or repository.module_path
        source_range = (
            "whole file" if repository.kind == "module"
            else f"{repository.start_line}-{repository.end_line}"
        )
        dependencies = "\n\n".join(repository.dependency_context) or "(none)"
        existing_tests = "\n\n".join(repository.existing_test_context) or "(none)"
        return (
            f"Repository module: {repository.module_path}\n"
            f"Selected {repository.kind}: {symbol}\n"
            f"Target source lines: {source_range}\n"
            f"Signature: {repository.signature or '(none)'}\n"
            f"Target module source:\n{target.source}\n"
            f"Relevant dependencies:\n{dependencies}\n"
            f"Relevant existing test excerpts:\n{existing_tests}"
        )
    definitions = ", ".join(target.definitions) or "(none)"
    return (
        f"Target absolute path: {target.path}\n"
        f"Top-level definitions: {definitions}\n"
        f"Target source:\n{target.source}"
    )


def _hint(execution: ExecutionResult) -> str:
    """Explain the statuses the agent revises (contract section 4)."""
    if execution.status is TestStatus.FAILED:
        return ("pytest reported failed tests; the cause may be an invalid test or a real target defect. "
                "Use the failure output and independent evidence of intended behavior to distinguish them.")
    if execution.status is TestStatus.TIMEOUT:
        return "the tests exceeded the time limit; remove infinite loops, sleeps, waits for input and very large inputs."
    if execution.status is TestStatus.EXECUTION_ERROR and execution.exit_code == 5:
        return "pytest collected no tests; define module-level functions whose names start with test_."
    if execution.status is TestStatus.EXECUTION_ERROR and execution.exit_code == 2:
        return ("pytest stopped before running tests, usually because of a syntax error, a failed import "
                "or an exception at module level; see the end of the output.")
    return "pytest reported an error outside the test assertions; see the output."


def _tail(text: str) -> str:
    if not text:
        return "(empty)"
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return f"[... {len(text) - MAX_OUTPUT_CHARS} earlier characters omitted ...]\n{text[-MAX_OUTPUT_CHARS:]}"
