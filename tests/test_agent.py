"""Feedback-loop tests run without a model or API key."""

import json
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path
from shutil import copyfile, copytree

import pytest

from testsprig.agent import run_agent
from testsprig.contracts import (
    CoverageResult,
    ExecutionResult,
    GenerationResult,
    ModelConfig,
    RevisionTrigger,
    RunConfig,
    StopReason,
    TestStatus,
    TokenUsage,
)
from testsprig.coverage_report import read_coverage
from testsprig.prompts import build_initial_prompt, build_revision_prompt
from testsprig.results import save_attempt, save_result
from testsprig.target import RepositoryContext, TargetSource, load_target
from testsprig.test_runner import run_tests


def exercise(
    tmp_path: Path,
    statuses: tuple[TestStatus, ...] = (TestStatus.PASSED,),
    *,
    max_revisions: int = 2,
    coverages: tuple[CoverageResult, ...] | None = None,
    model_error_at: int | None = None,
    target: TargetSource | None = None,
    test_codes: tuple[str, ...] | None = None,
    persist: bool = False,
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    if target is None:
        target_file = tmp_path / "target.py"
        target_file.write_text("def answer():\n    return 42\n", encoding="utf-8")
        target = load_target(target_file)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    config = RunConfig(
        model=ModelConfig(model="fake"), test_timeout_seconds=7,
        max_revisions=max_revisions,
    )
    events: list[str] = []
    saved_attempts = []
    saved_results = []
    generations = []
    executions = []

    def code_for(index: int) -> str:
        if test_codes is not None:
            return test_codes[index]
        assertion = "False" if statuses[index] is TestStatus.FAILED else "True"
        return f"def test_attempt_{index}():\n    assert {assertion}\n"

    def generate(*, prompt, config: ModelConfig):
        index = len(generations)
        assert config is run_config.model
        assert prompt == (
            build_initial_prompt(target=target) if index == 0
            else build_revision_prompt(target=target, previous=saved_attempts[-1])
        )
        assert (run_dir / f"attempt_{index}").is_dir()
        if index:
            assert f"save_attempt_{index - 1}" in events
        generations.append(prompt)
        events.append(f"generate_{index}")
        if index == model_error_at:
            return GenerationResult(
                test_code=None, error="model unavailable", elapsed_seconds=0.1,
                api_calls=0, usage=TokenUsage(input_tokens=0, output_tokens=0),
            )
        return GenerationResult(
            test_code=code_for(index),
            error=None, elapsed_seconds=0.1, api_calls=0,
            usage=TokenUsage(input_tokens=0, output_tokens=0),
        )

    def runner(*, target: object, test_code: str, attempt_dir: Path, timeout_seconds: float):
        index = len(executions)
        assert target is target_source
        assert test_code == code_for(index)
        assert attempt_dir == run_dir / f"attempt_{index}"
        assert attempt_dir.is_dir()
        assert timeout_seconds == 7
        events.append(f"runner_{index}")
        test_path = attempt_dir / "test_generated.py"
        test_path.write_text(test_code, encoding="utf-8")
        status = statuses[index]
        exit_code = {
            TestStatus.PASSED: 0,
            TestStatus.FAILED: 1,
            TestStatus.EXECUTION_ERROR: 2,
        }.get(status)
        execution = ExecutionResult(
            status=status, test_path=test_path, exit_code=exit_code,
            stdout=f"stdout {index}", stderr=f"stderr {index}",
            elapsed_seconds=0.2,
            detail="timed out" if status is TestStatus.TIMEOUT else
                   "could not start" if status is TestStatus.RUNNER_ERROR else None,
        )
        executions.append(execution)
        return execution

    def coverage_reader(*, target: object, execution: ExecutionResult):
        index = len(executions) - 1
        assert target is target_source
        assert execution is executions[index]
        events.append(f"coverage_{index}")
        if coverages is None:
            return CoverageResult(percent=100)
        return coverages[index]

    def attempt_writer(*, attempt_dir: Path, attempt):
        index = len(saved_attempts)
        assert attempt_dir == run_dir / f"attempt_{index}"
        assert attempt_dir.is_dir()
        assert attempt.index == index
        assert attempt.prompt == generations[index]
        if attempt.generation.error is None:
            assert attempt.execution is executions[index]
            assert attempt.coverage is not None
            assert events[-1] == f"coverage_{index}"
        else:
            assert attempt.execution is None and attempt.coverage is None
            assert events[-1] == f"generate_{index}"
        saved_attempts.append(attempt)
        events.append(f"save_attempt_{index}")
        if persist:
            return save_attempt(attempt_dir=attempt_dir, attempt=attempt)
        return attempt_dir / "attempt.json"

    def result_writer(*, run_dir: Path, result):
        assert run_dir == destination
        assert result.attempts == tuple(saved_attempts)
        assert result.target_path == target_source.path
        assert result.config is run_config
        assert events[-1] == f"save_attempt_{len(saved_attempts) - 1}"
        saved_results.append(result)
        events.append("save_result")
        if persist:
            return save_result(run_dir=run_dir, result=result)
        return run_dir / "result.json"

    run_config = config
    target_source = target
    destination = run_dir
    result = run_agent(
        target=target, config=config, run_dir=run_dir,
        generate=generate, runner=runner, coverage_reader=coverage_reader,
        attempt_writer=attempt_writer, result_writer=result_writer,
    )
    assert saved_results == [result]
    assert saved_results[0] is result
    assert result.elapsed_seconds >= 0
    return result, events, run_dir


@pytest.mark.parametrize(
    ("status", "coverage", "reason"),
    [
        (TestStatus.PASSED, CoverageResult(percent=100), StopReason.PASSED),
        (TestStatus.PASSED, CoverageResult(percent=0, missing_lines=(1,)), StopReason.PASSED),
        (TestStatus.PASSED, CoverageResult(percent=None, unavailable_reason="no data"), StopReason.COVERAGE_ERROR),
        (TestStatus.FAILED, CoverageResult(percent=None, unavailable_reason="no data"), StopReason.TEST_FAILED),
        (TestStatus.RUNNER_ERROR, CoverageResult(percent=None, unavailable_reason="no data"), StopReason.RUNNER_ERROR),
    ],
)
def test_terminal_execution_outcomes_stop_after_saving(
    tmp_path: Path, status: TestStatus, coverage: CoverageResult, reason: StopReason,
) -> None:
    result, events, run_dir = exercise(
        tmp_path, (status,), coverages=(coverage,),
        max_revisions=0 if status is TestStatus.FAILED else 2,
    )
    assert result.stopping_reason is reason
    assert len(result.attempts) == 1
    assert events == ["generate_0", "runner_0", "coverage_0", "save_attempt_0", "save_result"]
    assert (run_dir / "attempt_0" / "test_generated.py").exists()
    assert not (run_dir / "attempt_1").exists()


def test_failing_assertion_is_retained_without_revision_when_budget_is_zero(tmp_path: Path) -> None:
    result, _, run_dir = exercise(tmp_path, (TestStatus.FAILED,), max_revisions=0)
    assert len(result.attempts) == 1
    assert result.final_suite_attempt_index == 0
    assert not (run_dir / "attempt_1").exists()
    assert result.stopping_reason is StopReason.TEST_FAILED
    assert "assert False" in result.attempts[0].generation.test_code
    assert result.attempts[0].generation.test_code == (
        run_dir / "attempt_0" / "test_generated.py"
    ).read_text(encoding="utf-8")


def test_model_error_saves_attempt_without_running(tmp_path: Path) -> None:
    result, events, run_dir = exercise(tmp_path, model_error_at=0)
    assert result.stopping_reason is StopReason.MODEL_ERROR
    assert result.attempts[0].execution is None
    assert result.attempts[0].coverage is None
    assert events == ["generate_0", "save_attempt_0", "save_result"]
    assert (run_dir / "attempt_0").is_dir()
    assert not (run_dir / "attempt_0" / "test_generated.py").exists()
    assert result.final_suite_attempt_index is None


@pytest.mark.parametrize(
    "first_status", [TestStatus.EXECUTION_ERROR, TestStatus.TIMEOUT, TestStatus.FAILED],
)
def test_revisable_errors_get_a_revision(tmp_path: Path, first_status: TestStatus) -> None:
    result, events, run_dir = exercise(tmp_path, (first_status, TestStatus.PASSED))
    assert result.stopping_reason is StopReason.PASSED
    assert tuple(a.index for a in result.attempts) == (0, 1)
    assert result.attempts[1].revision_trigger is {
        TestStatus.EXECUTION_ERROR: RevisionTrigger.EXECUTION_ERROR,
        TestStatus.TIMEOUT: RevisionTrigger.TIMEOUT,
        TestStatus.FAILED: RevisionTrigger.TEST_FAILED,
    }[first_status]
    assert result.final_suite_attempt_index == 1
    assert result.attempts[1].prompt == build_revision_prompt(
        target=load_target(tmp_path / "target.py"), previous=result.attempts[0],
    )
    assert events == [
        "generate_0", "runner_0", "coverage_0", "save_attempt_0",
        "generate_1", "runner_1", "coverage_1", "save_attempt_1", "save_result",
    ]
    assert (run_dir / "attempt_0" / "test_generated.py").read_text(encoding="utf-8") != (
        run_dir / "attempt_1" / "test_generated.py"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize("max_revisions", [0, 1, 2])
def test_revision_budget_is_exact_and_never_exceeds_two(tmp_path: Path, max_revisions: int) -> None:
    statuses = (TestStatus.EXECUTION_ERROR, TestStatus.TIMEOUT, TestStatus.EXECUTION_ERROR)
    result, events, run_dir = exercise(tmp_path, statuses, max_revisions=max_revisions)
    assert result.stopping_reason is StopReason.MAX_REVISIONS
    assert len(result.attempts) == max_revisions + 1
    assert events.count("save_result") == 1
    assert sum(event.startswith("generate_") for event in events) == max_revisions + 1
    assert not (run_dir / f"attempt_{max_revisions + 1}").exists()


def test_model_error_on_revision_stops_without_another_run(tmp_path: Path) -> None:
    result, events, _ = exercise(
        tmp_path, (TestStatus.EXECUTION_ERROR,), model_error_at=1,
    )
    assert result.stopping_reason is StopReason.MODEL_ERROR
    assert len(result.attempts) == 2
    assert events[-3:] == ["generate_1", "save_attempt_1", "save_result"]


@pytest.mark.parametrize(
    ("second_status", "reason"),
    [
        (TestStatus.RUNNER_ERROR, StopReason.RUNNER_ERROR),
        (TestStatus.PASSED, StopReason.COVERAGE_ERROR),
    ],
)
def test_terminal_result_after_revision_never_starts_attempt_two(
    tmp_path: Path, second_status: TestStatus, reason: StopReason,
) -> None:
    unavailable = CoverageResult(percent=None, unavailable_reason="no data")
    result, events, run_dir = exercise(
        tmp_path, (TestStatus.TIMEOUT, second_status),
        coverages=(unavailable, unavailable),
    )
    assert result.stopping_reason is reason
    assert len(result.attempts) == 2
    assert events[-1] == "save_result"
    assert not (run_dir / "attempt_2").exists()


def test_elapsed_time_excludes_final_result_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import testsprig.agent as agent_module

    ticks = iter((10.0, 12.5))
    monkeypatch.setattr(agent_module, "perf_counter", lambda: next(ticks))
    result, _, _ = exercise(tmp_path)
    assert result.elapsed_seconds == 2.5


@pytest.mark.parametrize("failing_writer", ["attempt", "result"])
def test_save_failures_propagate(tmp_path: Path, failing_writer: str) -> None:
    target_file = tmp_path / "target.py"
    target_file.write_text("x = 1\n", encoding="utf-8")
    target = load_target(target_file)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    result_calls = []

    def runner(*, attempt_dir, **kwargs):
        return ExecutionResult(
            status=TestStatus.PASSED,
            test_path=attempt_dir / "test_generated.py", exit_code=0,
            stdout="", stderr="", elapsed_seconds=0,
        )

    def attempt_writer(*, attempt_dir, attempt):
        if failing_writer == "attempt":
            raise OSError("attempt write failed")
        return attempt_dir / "attempt.json"

    def result_writer(*, run_dir, result):
        result_calls.append(result)
        raise OSError("result write failed")

    with pytest.raises(OSError, match=f"{failing_writer} write failed"):
        run_agent(
            target=target, config=RunConfig(model=ModelConfig(model="fake")),
            run_dir=run_dir,
            generate=lambda **kwargs: GenerationResult(test_code="assert True", error=None, elapsed_seconds=0),
            runner=runner,
            coverage_reader=lambda **kwargs: CoverageResult(percent=100),
            attempt_writer=attempt_writer,
            result_writer=result_writer,
        )
    assert len(result_calls) == (0 if failing_writer == "attempt" else 1)


def test_existing_attempt_directory_is_not_reused(tmp_path: Path) -> None:
    target_file = tmp_path / "target.py"
    target_file.write_text("x = 1\n", encoding="utf-8")
    run_dir = tmp_path / "run"
    (run_dir / "attempt_0").mkdir(parents=True)
    calls = []

    def unexpected(**kwargs):
        calls.append(kwargs)
        raise AssertionError("dependency must not run")

    with pytest.raises(FileExistsError):
        run_agent(
            target=load_target(target_file),
            config=RunConfig(model=ModelConfig(model="fake")),
            run_dir=run_dir,
            generate=unexpected, runner=unexpected, coverage_reader=unexpected,
            attempt_writer=unexpected, result_writer=unexpected,
        )
    assert calls == []



@pytest.fixture
def repository_target(tmp_path: Path) -> TargetSource:
    repo = tmp_path / "checkout"
    package = repo / "src" / "sample_package"
    package.mkdir(parents=True)
    path = package / "logic.py"
    path.write_text(
        "from .helpers import add\n"
        "\n"
        "def answer(flag):\n"
        "    if flag:\n"
        "        return add(40, 2)\n"
        "    return 0\n"
        "\n"
        "class Counter:\n"
        "    def total(self):\n"
        "        return add(40, 2)\n"
        "\n"
        "def outside():\n"
        "    return -1\n",
        encoding="utf-8",
    )
    return replace(
        load_target(path),
        repository=RepositoryContext(
            repo_root=repo, import_root=repo / "src", module_path="sample_package.logic",
            kind="function", symbol="answer", start_line=3, end_line=6, signature="answer(flag)",
            dependency_context=("helpers.add(left, right) returns the sum.",),
            existing_test_context=("A filtered smoke test verifies answer(True).",),
        ),
    )


def test_standalone_prompts_keep_absolute_file_loading(tmp_path: Path) -> None:
    result, _, _ = exercise(tmp_path, (TestStatus.EXECUTION_ERROR, TestStatus.PASSED))
    for attempt in result.attempts:
        assert "spec_from_file_location" in attempt.prompt
        assert repr(str(result.target_path)) in attempt.prompt
        assert "sys.modules" in attempt.prompt
        assert "Repository module:" not in attempt.prompt
    assert result.attempts[1].revision_trigger is RevisionTrigger.EXECUTION_ERROR
    assert "Fix only what prevents the tests from running" in result.attempts[1].prompt


@pytest.mark.parametrize(
    ("kind", "symbol", "first_line", "last_line", "expected"),
    [
        ("function", "answer", 3, 6, (3, 6)),
        ("class", "Counter", 8, 10, (8, 10)),
        ("module", None, None, None, (1, 3, 6, 8, 10, 13)),
    ],
)
def test_repository_coverage_feedback_uses_selected_source_range(
    tmp_path: Path, repository_target: TargetSource, kind, symbol, first_line, last_line, expected,
) -> None:
    target = replace(
        repository_target,
        repository=replace(
            repository_target.repository, kind=kind, symbol=symbol,
            start_line=first_line, end_line=last_line,
            signature="answer(flag)" if kind == "function" else None,
        ),
    )
    missing = (1, 3, 6, 8, 10, 13)
    result, _, _ = exercise(
        tmp_path, (TestStatus.PASSED, TestStatus.PASSED), target=target,
        coverages=(CoverageResult(percent=0, missing_lines=missing), CoverageResult(percent=100)),
    )
    first, revision = result.attempts
    assert first.coverage.missing_lines == missing
    assert first.coverage_gaps == expected
    assert revision.revision_trigger is RevisionTrigger.COVERAGE_GAP
    for attempt in result.attempts:
        assert "import sample_package.logic as module" in attempt.prompt
        assert f"Selected {kind}: {symbol or 'sample_package.logic'}" in attempt.prompt
        assert "helpers.add(left, right) returns the sum." in attempt.prompt
        assert "A filtered smoke test verifies answer(True)." in attempt.prompt
        assert str(target.repository.repo_root) not in attempt.prompt
        assert "spec_from_file_location" not in attempt.prompt
    signature = "answer(flag)" if kind == "function" else "(none)"
    assert f"Signature: {signature}" in first.prompt
    assert "Your previous pytest module passed" in revision.prompt
    assert "must assert a specific expected result" in revision.prompt
    assert "Keep the existing tests and their assertions" in revision.prompt
    assert "Likely cause" not in revision.prompt
    for line in missing:
        excerpt = f"\n  line {line}: {target.source.splitlines()[line - 1].strip()}"
        assert (excerpt in revision.prompt) == (line in expected)
    assert result.final_suite_attempt_index == 1


@pytest.mark.parametrize(
    ("coverage", "reason"),
    [
        (CoverageResult(percent=0, missing_lines=(1, 8, 13)), StopReason.PASSED),
        (CoverageResult(percent=None, unavailable_reason="no data"), StopReason.COVERAGE_ERROR),
    ],
)
def test_out_of_scope_or_unavailable_coverage_does_not_trigger_revision(
    tmp_path: Path, repository_target: TargetSource, coverage: CoverageResult, reason: StopReason,
) -> None:
    result, _, _ = exercise(tmp_path, target=repository_target, coverages=(coverage,))
    assert result.stopping_reason is reason
    assert len(result.attempts) == 1
    assert result.attempts[0].coverage is coverage
    assert result.attempts[0].coverage_gaps == ()
    assert result.stop_detail is None


@pytest.mark.parametrize(
    ("statuses", "triggers", "reason", "detail", "final_index"),
    [
        (
            (TestStatus.EXECUTION_ERROR, TestStatus.PASSED, TestStatus.TIMEOUT),
            (None, RevisionTrigger.EXECUTION_ERROR, RevisionTrigger.COVERAGE_GAP),
            StopReason.MAX_REVISIONS, None, 1,
        ),
        (
            (TestStatus.PASSED, TestStatus.TIMEOUT, TestStatus.PASSED),
            (None, RevisionTrigger.COVERAGE_GAP, RevisionTrigger.TIMEOUT),
            StopReason.PASSED, "coverage_gaps_remain", 2,
        ),
    ],
)
def test_mixed_feedback_shares_generation_budget(
    tmp_path: Path, repository_target: TargetSource, statuses, triggers, reason, detail, final_index,
) -> None:
    gaps = CoverageResult(percent=0, missing_lines=(6,))
    result, events, run_dir = exercise(
        tmp_path, statuses, target=repository_target, coverages=(gaps,) * len(statuses),
    )
    assert sum(event.startswith("generate_") for event in events) == 3
    assert len(result.attempts) == 3
    assert tuple(attempt.revision_trigger for attempt in result.attempts) == triggers
    assert result.stopping_reason is reason
    assert result.stop_detail == detail
    assert result.final_suite_attempt_index == final_index
    assert not (run_dir / "attempt_3").exists()


@pytest.mark.parametrize("status", [TestStatus.FAILED, TestStatus.RUNNER_ERROR, None])
def test_suite_selection_after_coverage_revision(
    tmp_path: Path, repository_target: TargetSource, status: TestStatus | None,
) -> None:
    result, _, _ = exercise(
        tmp_path, (TestStatus.PASSED,) if status is None else (TestStatus.PASSED, status),
        target=repository_target, coverages=(CoverageResult(percent=0, missing_lines=(6,)),) * 2,
        max_revisions=1 if status is TestStatus.FAILED else 2,
        model_error_at=1 if status is None else None,
    )
    assert len(result.attempts) == 2
    reason, selected = {
        TestStatus.FAILED: (StopReason.TEST_FAILED, 1),
        TestStatus.RUNNER_ERROR: (StopReason.RUNNER_ERROR, 0),
        None: (StopReason.MODEL_ERROR, 0),
    }[status]
    assert result.stopping_reason is reason
    assert result.final_suite_attempt_index == selected
    selected_suite = result.attempts[selected]
    assert selected_suite.execution.test_path.read_text(encoding="utf-8") == selected_suite.generation.test_code
    if status is TestStatus.FAILED:
        assert "assert False" in selected_suite.generation.test_code


def test_selects_last_saved_suite_when_no_attempt_passed(tmp_path: Path) -> None:
    result, _, _ = exercise(tmp_path, (TestStatus.TIMEOUT, TestStatus.EXECUTION_ERROR), max_revisions=1)
    assert result.stopping_reason is StopReason.MAX_REVISIONS
    assert result.final_suite_attempt_index == 1
    assert result.attempts[1].execution.test_path.is_file()


def test_one_shot_shares_the_initial_repository_prompt(
    tmp_path: Path, repository_target: TargetSource,
) -> None:
    gaps = CoverageResult(percent=0, missing_lines=(6,))
    baseline, events, _ = exercise(
        tmp_path / "baseline", target=repository_target, max_revisions=0, coverages=(gaps,),
    )
    iterative, _, _ = exercise(
        tmp_path / "iterative", (TestStatus.PASSED, TestStatus.PASSED),
        target=repository_target, coverages=(gaps, CoverageResult(percent=100)),
    )
    assert [event for event in events if event.startswith("generate_")] == ["generate_0"]
    assert baseline.attempts[0].prompt == iterative.attempts[0].prompt
    assert baseline.stopping_reason is StopReason.PASSED
    assert baseline.stop_detail == "coverage_gaps_remain"
    assert baseline.final_suite_attempt_index == 0


def test_saves_revision_fields_and_selected_suite_in_json(
    tmp_path: Path, repository_target: TargetSource, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Check the real writers' JSON payload independently of filesystem publication.
    monkeypatch.setattr("testsprig.results.os.link", copyfile)
    first = '# Revision: ignore this comment\ndef test_first():\n    assert True\n'
    revised = (
        '"""Behaviors checked.\n\nRevision: Add the false case.\n"""\n'
        'raise RuntimeError("must never execute to extract the summary")\n'
    )
    result, _, run_dir = exercise(
        tmp_path, (TestStatus.PASSED, TestStatus.PASSED), target=repository_target, max_revisions=1,
        coverages=(CoverageResult(percent=0, missing_lines=(1, 6)),) * 2,
        test_codes=(first, revised), persist=True,
    )
    payload = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    previous = json.loads((run_dir / "attempt_0" / "attempt.json").read_text(encoding="utf-8"))
    revision = json.loads((run_dir / "attempt_1" / "attempt.json").read_text(encoding="utf-8"))
    assert payload["attempts"] == [previous, revision]
    assert payload["final_suite_attempt_index"] == result.final_suite_attempt_index == 1
    assert payload["stopping_reason"] == "passed"
    assert payload["stop_detail"] == "coverage_gaps_remain"
    assert previous["revision_trigger"] is None
    assert previous["revision_summary"] is None
    assert revision["revision_trigger"] == "coverage_gap"
    assert revision["revision_summary"] == "Add the false case."
    assert revision["coverage_gaps"] == [6]
    assert revision["coverage"]["missing_lines"] == [1, 6]
    assert Path(revision["execution"]["test_path"]).read_text(encoding="utf-8") == revised


def test_same_generated_suite_imports_fixed_and_buggy_packages(
    tmp_path: Path, repository_target: TargetSource,
) -> None:
    fixed = repository_target
    fixed_root = fixed.repository.repo_root
    (fixed.path.parent / "__init__.py").write_text("", encoding="utf-8")
    helpers = fixed.path.parent / "helpers.py"
    helpers.write_text("def add(left, right):\n    return left + right\n", encoding="utf-8")
    buggy_root = tmp_path / "buggy"
    copytree(fixed_root, buggy_root)
    (buggy_root / helpers.relative_to(fixed_root)).write_text(
        "def add(left, right):\n    return left - right\n", encoding="utf-8",
    )
    run_dir = tmp_path / "out"
    run_dir.mkdir()

    def generate(*, prompt, config):
        import_statement = "import sample_package.logic as module"
        assert import_statement in prompt
        return GenerationResult(
            test_code=f"{import_statement}\n\ndef test_answer():\n    assert module.answer(True) == 42\n",
            error=None, elapsed_seconds=0, api_calls=0, usage=TokenUsage(input_tokens=0, output_tokens=0),
        )

    runner = partial(run_tests, python_executable=Path(sys.executable))
    result = run_agent(
        target=fixed, config=RunConfig(model=ModelConfig(model="fake"), max_revisions=0),
        run_dir=run_dir, generate=generate, runner=runner, coverage_reader=read_coverage,
        attempt_writer=lambda *, attempt_dir, attempt: attempt_dir / "attempt.json",
        result_writer=lambda *, run_dir, result: run_dir / "result.json",
    )
    assert result.stopping_reason is StopReason.PASSED
    suite = result.attempts[result.final_suite_attempt_index].execution.test_path.read_text(encoding="utf-8")
    assert str(fixed_root) not in suite
    assert "sys.path" not in suite

    buggy = replace(
        fixed, path=buggy_root / fixed.path.relative_to(fixed_root),
        repository=replace(fixed.repository, repo_root=buggy_root, import_root=buggy_root / "src"),
    )
    buggy_run_dir = tmp_path / "buggy_attempt"
    buggy_run_dir.mkdir()
    execution = runner(target=buggy, test_code=suite, attempt_dir=buggy_run_dir, timeout_seconds=15)
    assert execution.status is TestStatus.FAILED


@pytest.mark.parametrize("max_revisions", [0, 1, 2])
def test_persistent_failed_tests_respect_revision_budget(tmp_path: Path, max_revisions: int) -> None:
    result, events, run_dir = exercise(
        tmp_path, (TestStatus.FAILED,) * 3, max_revisions=max_revisions,
    )
    assert result.stopping_reason is StopReason.TEST_FAILED
    assert len(result.attempts) == max_revisions + 1
    assert result.final_suite_attempt_index == max_revisions
    assert tuple(a.revision_trigger for a in result.attempts) == (
        None, *((RevisionTrigger.TEST_FAILED,) * max_revisions),
    )
    assert sum(event.startswith("generate_") for event in events) == max_revisions + 1
    assert not (run_dir / f"attempt_{max_revisions + 1}").exists()
    for attempt in result.attempts:
        assert "assert False" in attempt.generation.test_code
        assert attempt.execution.test_path.read_text(encoding="utf-8") == attempt.generation.test_code


def test_failed_revision_prompt_protects_assertions(tmp_path: Path) -> None:
    result, _, _ = exercise(tmp_path, (TestStatus.FAILED, TestStatus.PASSED))
    prompt = result.attempts[1].prompt
    assert "Status: failed" in prompt
    assert "stdout 0" in prompt and "stderr 0" in prompt
    assert "independent evidence" in prompt
    assert "If the cause is uncertain, keep the failing test unchanged" in prompt
    assert "Never change an expected value solely to match the observed output" in prompt
    assert "do not skip or xfail" in prompt
    assert "assert False" in prompt
    assert "do not change production code" in prompt


def test_timeout_then_failed_uses_remaining_revision(tmp_path: Path) -> None:
    result, _, _ = exercise(tmp_path, (TestStatus.TIMEOUT, TestStatus.FAILED, TestStatus.PASSED))
    assert tuple(a.revision_trigger for a in result.attempts) == (
        None, RevisionTrigger.TIMEOUT, RevisionTrigger.TEST_FAILED,
    )
    assert result.stopping_reason is StopReason.PASSED
    assert result.final_suite_attempt_index == 2


def test_failed_coverage_revision_uses_remaining_budget(tmp_path: Path, repository_target: TargetSource) -> None:
    gaps = CoverageResult(percent=0, missing_lines=(6,))
    result, _, _ = exercise(
        tmp_path, (TestStatus.PASSED, TestStatus.FAILED, TestStatus.PASSED),
        target=repository_target, coverages=(gaps, gaps, CoverageResult(percent=100)),
    )
    assert tuple(a.revision_trigger for a in result.attempts) == (
        None, RevisionTrigger.COVERAGE_GAP, RevisionTrigger.TEST_FAILED,
    )
    assert result.attempts[1].coverage_gaps == ()
    assert result.stopping_reason is StopReason.PASSED
    assert result.final_suite_attempt_index == 2
