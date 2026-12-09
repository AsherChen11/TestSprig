"""Meaningful boundary checks for the shared P0 contract; no model calls."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from testsprig.contracts import (
    AttemptResult,
    CoverageResult,
    ExecutionResult,
    GenerationResult,
    ModelConfig,
    RevisionTrigger,
    RunConfig,
    RunResult,
    StopReason,
    TestStatus,
    TokenUsage,
    to_jsonable,
)
from testsprig.target import load_target


def make_attempt(tmp_path: Path, *, index: int = 0, status: TestStatus = TestStatus.PASSED) -> AttemptResult:
    codes = {TestStatus.PASSED: 0, TestStatus.FAILED: 1, TestStatus.EXECUTION_ERROR: 2}
    execution = ExecutionResult(
        status=status,
        test_path=tmp_path / f"attempt_{index}" / "test_generated.py",
        exit_code=codes.get(status),
        stdout="pytest output",
        stderr="",
        elapsed_seconds=0.5,
        detail="timeout" if status is TestStatus.TIMEOUT else None,
    )
    return AttemptResult(
        index=index,
        prompt="Generate tests for the target.",
        generation=GenerationResult(
            test_code="def test_example():\n    assert True\n",
            error=None,
            elapsed_seconds=0.2,
            usage=TokenUsage(input_tokens=10, output_tokens=5),
        ),
        execution=execution,
        coverage=CoverageResult(percent=50.0, covered_lines=(1,), missing_lines=(2,)),
    )


def make_run(tmp_path: Path, *, attempts: tuple[AttemptResult, ...], reason: StopReason = StopReason.PASSED, max_revisions: int = 2) -> RunResult:
    return RunResult(
        target_path=tmp_path / "target.py",
        config=RunConfig(model=ModelConfig(model="fake-model"), max_revisions=max_revisions),
        attempts=attempts,
        stopping_reason=reason,
        elapsed_seconds=1.0,
    )


def test_json_round_trip_preserves_feedback_and_unknown_usage(tmp_path: Path) -> None:
    first = make_attempt(tmp_path, status=TestStatus.EXECUTION_ERROR)
    second = make_attempt(tmp_path, index=1)
    second = replace(second, generation=replace(second.generation, usage=TokenUsage(output_tokens=7)))
    result = make_run(tmp_path, attempts=(first, second))

    payload = json.loads(json.dumps(to_jsonable(result), allow_nan=False))

    assert payload["schema_version"] == 1
    assert payload["stopping_reason"] == "passed"
    assert payload["target_path"] == str(tmp_path / "target.py")
    assert payload["api_calls"] == 2
    assert payload["input_tokens"] is None
    assert payload["output_tokens"] == 12
    assert payload["attempts"][0]["execution"]["status"] == "execution_error"
    assert payload["attempts"][0]["execution"]["stdout"] == "pytest output"
    assert payload["attempts"][1]["coverage"]["missing_lines"] == [2]


@pytest.mark.parametrize("max_revisions", [-1, 3, True])
def test_rejects_invalid_revision_budget(max_revisions: int) -> None:
    with pytest.raises(ValueError):
        RunConfig(model=ModelConfig(model="fake"), max_revisions=max_revisions)


def test_three_recoverable_attempts_exhaust_budget(tmp_path: Path) -> None:
    attempts = tuple(make_attempt(tmp_path, index=i, status=TestStatus.TIMEOUT) for i in range(3))
    result = make_run(tmp_path, attempts=attempts, reason=StopReason.MAX_REVISIONS)
    assert len(result.attempts) == 3
    with pytest.raises(ValueError, match="revision limit"):
        make_run(tmp_path, attempts=attempts, reason=StopReason.MAX_REVISIONS, max_revisions=1)


def test_max_revisions_cannot_stop_before_budget_is_exhausted(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="stopping_reason"):
        make_run(tmp_path, attempts=(make_attempt(tmp_path, status=TestStatus.EXECUTION_ERROR),), reason=StopReason.MAX_REVISIONS)


def test_failing_assertion_is_retained_when_revision_budget_is_zero(tmp_path: Path) -> None:
    failed = make_attempt(tmp_path, status=TestStatus.FAILED)
    failed = replace(failed, generation=replace(failed.generation, test_code="def test_bug():\n    assert False\n"))
    result = make_run(tmp_path, attempts=(failed,), reason=StopReason.TEST_FAILED, max_revisions=0)
    assert "assert False" in to_jsonable(result)["attempts"][0]["generation"]["test_code"]
    assert failed.next_revision_trigger is RevisionTrigger.TEST_FAILED


def test_failed_attempt_can_be_revised_with_matching_trigger(tmp_path: Path) -> None:
    failed = make_attempt(tmp_path, status=TestStatus.FAILED)
    revised = replace(make_attempt(tmp_path, index=1), revision_trigger=RevisionTrigger.TEST_FAILED)
    result = make_run(tmp_path, attempts=(failed, revised))
    assert to_jsonable(result)["attempts"][1]["revision_trigger"] == "test_failed"
    for trigger in (None, RevisionTrigger.TIMEOUT, RevisionTrigger.COVERAGE_GAP, RevisionTrigger.EXECUTION_ERROR):
        with pytest.raises(ValueError, match="revision_trigger"):
            make_run(tmp_path, attempts=(failed, replace(revised, revision_trigger=trigger)))
    with pytest.raises(ValueError, match="revision limit"):
        make_run(tmp_path, attempts=(failed, revised), max_revisions=0)


def test_failed_attempts_can_exhaust_revision_budget(tmp_path: Path) -> None:
    attempts = tuple(
        replace(make_attempt(tmp_path, index=i, status=TestStatus.FAILED),
                revision_trigger=RevisionTrigger.TEST_FAILED if i else None)
        for i in range(3)
    )
    result = make_run(tmp_path, attempts=attempts, reason=StopReason.TEST_FAILED)
    assert len(result.attempts) == 3
    assert result.stopping_reason is StopReason.TEST_FAILED


def test_generation_error_is_saved_without_execution(tmp_path: Path) -> None:
    attempt = AttemptResult(
        index=0,
        prompt="Generate tests.",
        generation=GenerationResult(test_code=None, error="Request timed out", elapsed_seconds=1.0),
        execution=None,
        coverage=None,
    )
    payload = to_jsonable(make_run(tmp_path, attempts=(attempt,), reason=StopReason.MODEL_ERROR))
    assert payload["attempts"][0]["execution"] is None
    assert payload["api_calls"] == 1
    assert payload["input_tokens"] is None
    with pytest.raises(ValueError, match="model error"):
        replace(attempt, execution=make_attempt(tmp_path).execution)


def test_missing_coverage_is_not_zero_and_cannot_be_success(tmp_path: Path) -> None:
    attempt = replace(make_attempt(tmp_path), coverage=CoverageResult(percent=None, unavailable_reason="No data file"))
    result = make_run(tmp_path, attempts=(attempt,), reason=StopReason.COVERAGE_ERROR)
    assert to_jsonable(result)["attempts"][0]["coverage"]["percent"] is None
    with pytest.raises(ValueError, match="stopping_reason"):
        make_run(tmp_path, attempts=(attempt,))


@pytest.mark.parametrize(
    "values",
    [
        {"percent": 0, "covered_lines": (1,)},
        {"percent": 50, "covered_lines": (1,), "missing_lines": (1,)},
        {"percent": 100, "covered_lines": (2, 1)},
        {"percent": None},
        {"percent": float("nan")},
        {"percent": 100.005},
    ],
)
def test_rejects_misleading_coverage(values: dict) -> None:
    with pytest.raises(ValueError):
        CoverageResult(**values)


def test_zero_coverage_and_zero_statement_target_are_distinct() -> None:
    assert CoverageResult(percent=0, missing_lines=(1, 2)).percent == 0
    assert CoverageResult(percent=100).percent == 100


def test_status_and_exit_code_must_agree(tmp_path: Path) -> None:
    execution = make_attempt(tmp_path).execution
    with pytest.raises(ValueError, match="exit_code=0"):
        replace(execution, exit_code=1)
    with pytest.raises(ValueError, match="exit_code=None"):
        replace(execution, status=TestStatus.TIMEOUT, detail="Timed out")
    with pytest.raises(ValueError, match="absolute"):
        replace(execution, test_path=Path("relative.py"))


def test_attempts_cannot_skip_indices(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="contiguous"):
        make_run(tmp_path, attempts=(make_attempt(tmp_path, index=1),))


def test_attempts_cannot_overwrite_the_same_test_path(tmp_path: Path) -> None:
    first = make_attempt(tmp_path, status=TestStatus.EXECUTION_ERROR)
    second = make_attempt(tmp_path, index=1)
    second = replace(second, execution=replace(second.execution, test_path=first.execution.test_path))
    with pytest.raises(ValueError, match="distinct test_path"):
        make_run(tmp_path, attempts=(first, second))


def test_no_request_is_known_zero_usage(tmp_path: Path) -> None:
    attempt = make_attempt(tmp_path)
    attempt = replace(attempt, generation=replace(attempt.generation, api_calls=0, usage=TokenUsage(input_tokens=0, output_tokens=0)))
    payload = to_jsonable(make_run(tmp_path, attempts=(attempt,)))
    assert (payload["api_calls"], payload["input_tokens"], payload["output_tokens"]) == (0, 0, 0)


@pytest.mark.parametrize("usage", [TokenUsage(), TokenUsage(input_tokens=0, output_tokens=1)])
def test_no_request_rejects_unknown_or_nonzero_usage(usage: TokenUsage) -> None:
    with pytest.raises(ValueError, match="zero token usage"):
        GenerationResult(
            test_code=None, error="Missing API key", elapsed_seconds=0,
            api_calls=0, usage=usage,
        )


@pytest.mark.parametrize("base_url", ["", "   ", 123])
def test_rejects_invalid_model_base_url(base_url: object) -> None:
    with pytest.raises(ValueError, match="base_url"):
        ModelConfig(model="fake", base_url=base_url)


def test_existing_target_source_can_supply_shared_run_result(tmp_path: Path) -> None:
    target_file = tmp_path / "target.py"
    target_file.write_text("def identity(value):\n    return value\n", encoding="utf-8")
    target = load_target(target_file)
    result = replace(make_run(tmp_path, attempts=(make_attempt(tmp_path),)), target_path=target.path)

    assert target.definitions == ("identity",)
    assert result.target_path == target.path
    assert json.loads(json.dumps(to_jsonable(result)))["target_path"] == str(target.path)


@pytest.mark.parametrize("kwargs", [{"test_code": "", "error": None}, {"test_code": "code", "error": "error"}, {"test_code": None, "error": None}])
def test_generation_has_exactly_one_nonempty_outcome(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        GenerationResult(**kwargs, elapsed_seconds=0)



def test_coverage_revision_must_match_actionable_gaps(tmp_path: Path) -> None:
    first = make_attempt(tmp_path)
    revision = replace(make_attempt(tmp_path, index=1), revision_trigger=RevisionTrigger.COVERAGE_GAP)
    with pytest.raises(ValueError, match="coverage gaps may be revised"):
        make_run(tmp_path, attempts=(first, revision))
    with pytest.raises(ValueError, match="sorted subset"):
        replace(first, coverage_gaps=(3,))

    first = replace(first, coverage_gaps=(2,))
    result = make_run(tmp_path, attempts=(first, revision))
    assert result.attempts[0].coverage_gaps == (2,)
    with pytest.raises(ValueError, match="revision_trigger"):
        make_run(tmp_path, attempts=(first, replace(revision, revision_trigger=RevisionTrigger.TIMEOUT)))


def test_coverage_gaps_stop_detail_requires_an_exhausted_budget(tmp_path: Path) -> None:
    first = replace(make_attempt(tmp_path), coverage_gaps=(2,))
    with pytest.raises(ValueError, match="stopping_reason"):
        make_run(tmp_path, attempts=(first,))
    with pytest.raises(ValueError, match="stop_detail"):
        make_run(tmp_path, attempts=(first,), max_revisions=0)

    result = replace(make_run(tmp_path, attempts=(make_attempt(tmp_path),), max_revisions=0),
                     attempts=(first,), stop_detail="coverage_gaps_remain")
    assert result.stopping_reason is StopReason.PASSED
