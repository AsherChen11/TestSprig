"""Coordinate test generation, execution, feedback, and run persistence."""

from __future__ import annotations

from pathlib import Path
from time import perf_counter

from .contracts import (
    AttemptResult,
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
        )
        attempt_writer(attempt_dir=attempt_dir, attempt=attempt)
        attempts.append(attempt)

        if generation.error is None:
            assert execution is not None and coverage is not None
        if generation.error is not None:
            stopping_reason = StopReason.MODEL_ERROR
        elif execution.status is TestStatus.RUNNER_ERROR:
            stopping_reason = StopReason.RUNNER_ERROR
        elif execution.status is TestStatus.FAILED:
            stopping_reason = StopReason.TEST_FAILED
        elif execution.status is TestStatus.PASSED:
            stopping_reason = (
                StopReason.PASSED if coverage.percent is not None
                else StopReason.COVERAGE_ERROR
            )
        elif execution.status in (TestStatus.EXECUTION_ERROR, TestStatus.TIMEOUT):
            if index < config.max_revisions:
                continue
            stopping_reason = StopReason.MAX_REVISIONS
        else:
            raise ValueError(f"Unsupported test status: {execution.status}")
        break

    result = RunResult(
        target_path=target.path,
        config=config,
        attempts=tuple(attempts),
        stopping_reason=stopping_reason,
        elapsed_seconds=perf_counter() - started,
    )
    result_writer(run_dir=run_dir, result=result)
    return result
