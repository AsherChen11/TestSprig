"""Shared interfaces. Import these types instead of redefining them.

The signatures and behavior are specified in docs/interface_contract.md.
This module uses only the standard library and never calls a model or subprocess.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from .target import TargetSource


class TestStatus(str, Enum):
    __test__ = False  # Prevent pytest from treating this enum as a test class.
    PASSED = "passed"
    FAILED = "failed"
    EXECUTION_ERROR = "execution_error"
    TIMEOUT = "timeout"
    RUNNER_ERROR = "runner_error"


class RevisionTrigger(str, Enum):
    EXECUTION_ERROR = "execution_error"
    TIMEOUT = "timeout"
    COVERAGE_GAP = "coverage_gap"
    TEST_FAILED = "test_failed"


class StopReason(str, Enum):
    PASSED = "passed"
    TEST_FAILED = "test_failed"
    MAX_REVISIONS = "max_revisions"
    MODEL_ERROR = "model_error"
    RUNNER_ERROR = "runner_error"
    COVERAGE_ERROR = "coverage_error"


COVERAGE_GAPS_REMAIN = "coverage_gaps_remain"


def _integer(value: int, name: str, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def _seconds(value: float, name: str, *, positive: bool = False) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or (value <= 0 if positive else value < 0)
    ):
        raise ValueError(f"{name} must be finite and {'positive' if positive else 'nonnegative'}")


def _absolute(path: Path, name: str) -> None:
    if not isinstance(path, Path) or not path.is_absolute():
        raise ValueError(f"{name} must be an absolute pathlib.Path")


@dataclass(frozen=True, kw_only=True)
class ModelConfig:
    model: str
    base_url: str | None = None
    request_timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a nonempty string")
        if self.base_url is not None and (
            not isinstance(self.base_url, str) or not self.base_url.strip()
        ):
            raise ValueError("base_url must be None or a nonempty string")
        _seconds(self.request_timeout_seconds, "request_timeout_seconds", positive=True)


@dataclass(frozen=True, kw_only=True)
class RunConfig:
    model: ModelConfig
    test_timeout_seconds: float = 30.0
    max_revisions: int = 2

    def __post_init__(self) -> None:
        if not isinstance(self.model, ModelConfig):
            raise ValueError("model must be ModelConfig")
        _seconds(self.test_timeout_seconds, "test_timeout_seconds", positive=True)
        _integer(self.max_revisions, "max_revisions")
        if self.max_revisions > 2:
            raise ValueError("at most two revisions are permitted")


@dataclass(frozen=True, kw_only=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens"):
            value = getattr(self, name)
            if value is not None:
                _integer(value, name)


@dataclass(frozen=True, kw_only=True)
class GenerationResult:
    # Exactly one of test_code and error is a nonempty string.
    test_code: str | None
    error: str | None
    elapsed_seconds: float
    usage: TokenUsage = field(default_factory=TokenUsage)
    api_calls: int = 1

    def __post_init__(self) -> None:
        selected = self.test_code if self.error is None else self.error
        if (self.test_code is None) == (self.error is None) or not isinstance(selected, str) or not selected.strip():
            raise ValueError("provide exactly one nonempty test_code or error")
        if not isinstance(self.usage, TokenUsage):
            raise ValueError("usage must be TokenUsage")
        _seconds(self.elapsed_seconds, "elapsed_seconds")
        _integer(self.api_calls, "api_calls")
        if self.api_calls > 1:
            raise ValueError("one generate_tests call permits at most one API request")
        if self.api_calls == 0 and (
            self.usage.input_tokens != 0 or self.usage.output_tokens != 0
        ):
            raise ValueError("zero API calls require known zero token usage")


@dataclass(frozen=True, kw_only=True)
class ExecutionResult:
    status: TestStatus
    test_path: Path
    exit_code: int | None
    stdout: str
    stderr: str
    elapsed_seconds: float
    coverage_data_path: Path | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, TestStatus):
            raise ValueError("status must be TestStatus")
        _absolute(self.test_path, "test_path")
        if self.coverage_data_path is not None:
            _absolute(self.coverage_data_path, "coverage_data_path")
        _seconds(self.elapsed_seconds, "elapsed_seconds")
        if not isinstance(self.stdout, str) or not isinstance(self.stderr, str):
            raise ValueError("stdout and stderr must be decoded strings")
        if self.status in (TestStatus.TIMEOUT, TestStatus.RUNNER_ERROR):
            if self.exit_code is not None or not isinstance(self.detail, str) or not self.detail.strip():
                raise ValueError("timeout/runner_error require exit_code=None and a detail")
        else:
            if type(self.exit_code) is not int:
                raise ValueError("a completed subprocess requires an integer exit_code")
            if self.status is TestStatus.PASSED and self.exit_code != 0:
                raise ValueError("passed requires exit_code=0")
            if self.status is TestStatus.FAILED and self.exit_code != 1:
                raise ValueError("failed requires exit_code=1")
            if self.status is TestStatus.EXECUTION_ERROR and self.exit_code in (0, 1):
                raise ValueError("execution_error requires an exit code other than 0 or 1")


@dataclass(frozen=True, kw_only=True)
class CoverageResult:
    percent: float | None
    covered_lines: tuple[int, ...] = ()
    missing_lines: tuple[int, ...] = ()
    unavailable_reason: str | None = None

    def __post_init__(self) -> None:
        for name in ("covered_lines", "missing_lines"):
            lines = getattr(self, name)
            if not isinstance(lines, tuple):
                raise ValueError(f"{name} must be a tuple")
            for line in lines:
                _integer(line, name, minimum=1)
            if lines != tuple(sorted(set(lines))):
                raise ValueError(f"{name} must be sorted and unique")
        if set(self.covered_lines) & set(self.missing_lines):
            raise ValueError("covered_lines and missing_lines must be disjoint")
        if self.percent is None:
            if self.covered_lines or self.missing_lines or not isinstance(self.unavailable_reason, str) or not self.unavailable_reason.strip():
                raise ValueError("unavailable coverage requires empty lines and a reason")
        else:
            _seconds(self.percent, "percent")
            if self.percent > 100:
                raise ValueError("percent must be between 0 and 100")
            count = len(self.covered_lines) + len(self.missing_lines)
            expected = 100.0 * len(self.covered_lines) / count if count else 100.0
            if self.unavailable_reason is not None or not math.isclose(self.percent, expected, abs_tol=0.01):
                raise ValueError("percent must match line counts and have no unavailable_reason")


@dataclass(frozen=True, kw_only=True)
class AttemptResult:
    index: int
    prompt: str
    generation: GenerationResult
    execution: ExecutionResult | None
    coverage: CoverageResult | None
    # The trigger for this attempt comes from the preceding attempt.
    revision_trigger: RevisionTrigger | None = None
    revision_summary: str | None = None
    # In-scope gaps for this attempt. CoverageResult retains the full file data.
    coverage_gaps: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        _integer(self.index, "index")
        if self.index > 2:
            raise ValueError("attempt index must be 0, 1, or 2")
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("prompt must be nonempty")
        if not isinstance(self.generation, GenerationResult):
            raise ValueError("generation must be GenerationResult")
        if self.generation.error is not None:
            if self.execution is not None or self.coverage is not None:
                raise ValueError("a model error must not contain execution or coverage")
        elif not isinstance(self.execution, ExecutionResult) or not isinstance(self.coverage, CoverageResult):
            raise ValueError("successful generation requires execution and coverage results")
        if self.revision_trigger is not None and (
            self.index == 0 or not isinstance(self.revision_trigger, RevisionTrigger)
        ):
            raise ValueError("revision_trigger must identify a revision attempt")
        if self.coverage_gaps:
            gaps = set(self.coverage_gaps)
            if (
                self.execution is None
                or self.execution.status is not TestStatus.PASSED
                or self.coverage is None
                or self.coverage.percent is None
                or self.coverage_gaps != tuple(sorted(gaps))
                or not gaps.issubset(self.coverage.missing_lines)
            ):
                raise ValueError("coverage_gaps must be a sorted subset of missing lines from a passing attempt")

    @property
    def next_revision_trigger(self) -> RevisionTrigger | None:
        if self.coverage_gaps:
            return RevisionTrigger.COVERAGE_GAP
        status = self.execution.status if self.execution else None
        if status is TestStatus.EXECUTION_ERROR:
            return RevisionTrigger.EXECUTION_ERROR
        if status is TestStatus.TIMEOUT:
            return RevisionTrigger.TIMEOUT
        if status is TestStatus.FAILED:
            return RevisionTrigger.TEST_FAILED
        return None


@dataclass(frozen=True, kw_only=True)
class RunResult:
    target_path: Path
    config: RunConfig
    attempts: tuple[AttemptResult, ...]
    stopping_reason: StopReason
    elapsed_seconds: float
    stop_detail: str | None = None
    final_suite_attempt_index: int | None = None

    def __post_init__(self) -> None:
        _absolute(self.target_path, "target_path")
        _seconds(self.elapsed_seconds, "elapsed_seconds")
        if not isinstance(self.config, RunConfig) or not isinstance(self.stopping_reason, StopReason):
            raise ValueError("config and stopping_reason must use the shared types")
        if not isinstance(self.attempts, tuple) or not self.attempts or not all(isinstance(a, AttemptResult) for a in self.attempts):
            raise ValueError("attempts must be a nonempty tuple of AttemptResult")
        if len(self.attempts) > 1 + self.config.max_revisions:
            raise ValueError("attempt count exceeds the configured revision limit")
        if tuple(a.index for a in self.attempts) != tuple(range(len(self.attempts))):
            raise ValueError("attempt indices must be contiguous, starting at 0")
        test_paths = [a.execution.test_path for a in self.attempts if a.execution is not None]
        if len(set(test_paths)) != len(test_paths):
            raise ValueError("each attempt must use a distinct test_path")
        for attempt, revision in zip(self.attempts, self.attempts[1:]):
            trigger = attempt.next_revision_trigger
            if trigger is None:
                raise ValueError("only failed, execution_error, timeout, or passing attempts with coverage gaps may be revised")
            # Older callers may omit the trigger for execution-error and timeout revisions.
            if revision.revision_trigger is None and trigger in (RevisionTrigger.EXECUTION_ERROR, RevisionTrigger.TIMEOUT):
                continue
            if revision.revision_trigger is not trigger:
                raise ValueError("revision_trigger does not match the preceding attempt")

        final = self.attempts[-1]
        status = final.execution.status if final.execution else None
        budget_exhausted = final.index == self.config.max_revisions
        coverage_available = final.coverage is not None and final.coverage.percent is not None
        valid = {
            StopReason.MODEL_ERROR: final.generation.error is not None,
            StopReason.TEST_FAILED: status is TestStatus.FAILED,
            StopReason.RUNNER_ERROR: status is TestStatus.RUNNER_ERROR,
            StopReason.PASSED: (
                status is TestStatus.PASSED and coverage_available
                and (not final.coverage_gaps or budget_exhausted)
            ),
            StopReason.COVERAGE_ERROR: status is TestStatus.PASSED and not coverage_available,
            StopReason.MAX_REVISIONS: (
                status in (TestStatus.EXECUTION_ERROR, TestStatus.TIMEOUT) and budget_exhausted
            ),
        }
        if not valid[self.stopping_reason]:
            raise ValueError("stopping_reason does not match the final attempt")
        expected_detail = COVERAGE_GAPS_REMAIN if final.coverage_gaps else None
        if self.stop_detail != expected_detail:
            raise ValueError("stop_detail does not match the final attempt")
        if self.final_suite_attempt_index is not None:
            index = self.final_suite_attempt_index
            _integer(index, "final_suite_attempt_index")
            if index >= len(self.attempts) or self.attempts[index].execution is None:
                raise ValueError("final_suite_attempt_index must identify an executed attempt")


def to_jsonable(value: Any) -> Any:
    """Canonical encoding for attempt.json and result.json; unknown usage stays null."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        result = {item.name: to_jsonable(getattr(value, item.name)) for item in fields(value)}
        if isinstance(value, RunResult):
            result["schema_version"] = 1
            result["api_calls"] = sum(a.generation.api_calls for a in value.attempts)
            for name in ("input_tokens", "output_tokens"):
                counts = [getattr(a.generation.usage, name) for a in value.attempts]
                result[name] = None if any(n is None for n in counts) else sum(counts)
        return result
    if isinstance(value, (tuple, list)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("JSON object keys must be strings")
        return {key: to_jsonable(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


# Implement these callable signatures in the assigned modules. Keeping imports
# here pointed only at target.py prevents circular imports between implementations.
class GenerateTests(Protocol):
    def __call__(self, *, prompt: str, config: ModelConfig) -> GenerationResult: ...


class RunTests(Protocol):
    def __call__(self, *, target: TargetSource, test_code: str, attempt_dir: Path, timeout_seconds: float) -> ExecutionResult: ...


class ReadCoverage(Protocol):
    def __call__(self, *, target: TargetSource, execution: ExecutionResult) -> CoverageResult: ...


class SaveAttempt(Protocol):
    def __call__(self, *, attempt_dir: Path, attempt: AttemptResult) -> Path: ...


class SaveResult(Protocol):
    def __call__(self, *, run_dir: Path, result: RunResult) -> Path: ...
