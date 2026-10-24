"""Feedback-loop tests use only fake model, runner, coverage and writers."""

from pathlib import Path

import pytest

from testsprig.agent import run_agent
from testsprig.contracts import (
    CoverageResult,
    ExecutionResult,
    GenerationResult,
    ModelConfig,
    RunConfig,
    StopReason,
    TestStatus,
    TokenUsage,
)
from testsprig.prompts import build_initial_prompt, build_revision_prompt
from testsprig.target import load_target


def exercise(
    tmp_path: Path,
    statuses: tuple[TestStatus, ...] = (TestStatus.PASSED,),
    *,
    max_revisions: int = 2,
    coverages: tuple[CoverageResult, ...] | None = None,
    model_error_at: int | None = None,
):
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
        return attempt_dir / "attempt.json"

    def result_writer(*, run_dir: Path, result):
        assert run_dir == destination
        assert result.attempts == tuple(saved_attempts)
        assert result.target_path == target_source.path
        assert result.config is run_config
        assert events[-1] == f"save_attempt_{len(saved_attempts) - 1}"
        saved_results.append(result)
        events.append("save_result")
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
    result, events, run_dir = exercise(tmp_path, (status,), coverages=(coverage,))
    assert result.stopping_reason is reason
    assert len(result.attempts) == 1
    assert events == ["generate_0", "runner_0", "coverage_0", "save_attempt_0", "save_result"]
    assert (run_dir / "attempt_0" / "test_generated.py").exists()
    assert not (run_dir / "attempt_1").exists()


def test_failing_assertion_is_retained_without_revision(tmp_path: Path) -> None:
    result, _, run_dir = exercise(tmp_path, (TestStatus.FAILED,))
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


@pytest.mark.parametrize(
    "first_status", [TestStatus.EXECUTION_ERROR, TestStatus.TIMEOUT],
)
def test_only_recoverable_errors_get_a_revision(tmp_path: Path, first_status: TestStatus) -> None:
    result, events, run_dir = exercise(tmp_path, (first_status, TestStatus.PASSED))
    assert result.stopping_reason is StopReason.PASSED
    assert tuple(a.index for a in result.attempts) == (0, 1)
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
        (TestStatus.FAILED, StopReason.TEST_FAILED),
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
