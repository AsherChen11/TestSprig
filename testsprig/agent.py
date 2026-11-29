"""Coordinate test generation, execution, feedback, and run persistence."""

from __future__ import annotations

import ast
from pathlib import Path
from time import perf_counter

from .contracts import (
    COVERAGE_GAPS_REMAIN,
    AttemptResult,
    CoverageResult,
    GenerateTests,
    ReadCoverage,
    RunConfig,
    RunResult,
    RunTests,
    SaveAttempt,
    SaveResult,
    StopReason,
    TestStatus,
)
from .prompts import build_initial_prompt, build_revision_prompt
from .target import TargetSource


def run_agent(
    *, target: TargetSource, config: RunConfig, run_dir: Path,
    generate: GenerateTests, runner: RunTests, coverage_reader: ReadCoverage,
    attempt_writer: SaveAttempt, result_writer: SaveResult,
) -> RunResult:
    """Run one generation and up to two feedback-based revisions."""
    started = perf_counter()
    attempts: list[AttemptResult] = []
    revision_trigger = None
    stop_detail = None

    for index in range(config.max_revisions + 1):
        prompt = (
            build_initial_prompt(target=target)
            if index == 0
            else build_revision_prompt(target=target, previous=attempts[-1])
        )
        attempt_dir = run_dir / f"attempt_{index}"
        attempt_dir.mkdir()

        generation = generate(prompt=prompt, config=config.model)
        execution = None
        coverage = None
        if generation.error is None:
            test_code = generation.test_code
            assert test_code is not None  # Guaranteed by GenerationResult.
            execution = runner(
                target=target,
                test_code=test_code,
                attempt_dir=attempt_dir,
                timeout_seconds=config.test_timeout_seconds,
            )
            coverage = coverage_reader(target=target, execution=execution)

        attempt = AttemptResult(
            index=index,
            prompt=prompt,
            generation=generation,
            execution=execution,
            coverage=coverage,
            revision_trigger=revision_trigger,
            revision_summary=_revision_summary(generation.test_code),
            coverage_gaps=(
                _coverage_gaps(target, coverage)
                if execution is not None and execution.status is TestStatus.PASSED
                else ()
            ),
        )
        attempt_writer(attempt_dir=attempt_dir, attempt=attempt)
        attempts.append(attempt)

        revision_trigger = attempt.next_revision_trigger
        if revision_trigger is not None and index < config.max_revisions:
            continue

        if execution is None:
            stopping_reason = StopReason.MODEL_ERROR
        elif execution.status is TestStatus.RUNNER_ERROR:
            stopping_reason = StopReason.RUNNER_ERROR
        elif execution.status is TestStatus.FAILED:
            stopping_reason = StopReason.TEST_FAILED
        elif execution.status is TestStatus.PASSED:
            assert coverage is not None  # Guaranteed by AttemptResult.
            stopping_reason = (
                StopReason.PASSED if coverage.percent is not None
                else StopReason.COVERAGE_ERROR
            )
            if attempt.coverage_gaps:
                stop_detail = COVERAGE_GAPS_REMAIN
        elif execution.status in (TestStatus.EXECUTION_ERROR, TestStatus.TIMEOUT):
            stopping_reason = StopReason.MAX_REVISIONS
        else:
            raise ValueError(f"Unsupported test status: {execution.status}")
        break

    result = RunResult(
        target_path=target.path,
        config=config,
        attempts=tuple(attempts),
        stopping_reason=stopping_reason,
        stop_detail=stop_detail,
        final_suite_attempt_index=_select_final_suite(attempts, stopping_reason),
        elapsed_seconds=perf_counter() - started,
    )
    result_writer(run_dir=run_dir, result=result)
    return result


def _coverage_gaps(target: TargetSource, coverage: CoverageResult | None) -> tuple[int, ...]:
    repository = target.repository
    if repository is None or coverage is None or coverage.percent is None:
        return ()
    line_count = len(target.source.splitlines())
    if repository.kind == "module":
        first_line, last_line = 1, line_count
    else:
        # Function and class metadata must include an inclusive source range.
        assert repository.start_line is not None and repository.end_line is not None
        first_line = repository.start_line
        last_line = min(repository.end_line, line_count)
    return tuple(line for line in coverage.missing_lines if first_line <= line <= last_line)


def _revision_summary(test_code: str | None) -> str | None:
    if test_code is None:
        return None
    try:
        docstring = ast.get_docstring(ast.parse(test_code))
    except SyntaxError:
        return None
    for line in (docstring or "").splitlines():
        label, _, summary = line.strip().partition(":")
        if label == "Revision" and summary.strip():
            return summary.strip()
    return None


def _select_final_suite(attempts: list[AttemptResult], stopping_reason: StopReason) -> int | None:
    if stopping_reason is StopReason.TEST_FAILED:
        return attempts[-1].index
    for attempt in reversed(attempts):
        if attempt.execution is not None and attempt.execution.status is TestStatus.PASSED:
            return attempt.index
    for attempt in reversed(attempts):
        if attempt.execution is not None and attempt.execution.test_path.is_file():
            return attempt.index
    return None
