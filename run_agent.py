"""Command-line entry point for TestSprig."""

import argparse
from pathlib import Path
from uuid import uuid4

from testsprig.target import load_target, TargetValidationError
from testsprig.contracts import RunConfig, StopReason
from testsprig.llm_client import load_model_config, generate_tests
from testsprig.test_runner import run_tests
from testsprig.coverage_report import read_coverage
from testsprig.results import save_attempt, save_result
from testsprig.agent import run_agent


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate unit tests for a Python file."
    )

    parser.add_argument(
        "target",
        help="Path to the Python file to test."
    )

    args = parser.parse_args()

    # Load target and configuration
    try:
        target = load_target(args.target)
        model_config = load_model_config()

        config = RunConfig(
            model=model_config,
            test_timeout_seconds=60,
            max_revisions=2,
        )

    except (TargetValidationError, ValueError) as exc:
        print(f"Error: {exc}")
        return 2

    # Create a unique run directory
    try:
        runs_dir = Path("runs").resolve()
        runs_dir.mkdir(parents=True, exist_ok=True)

        run_dir = runs_dir / f"run_{uuid4().hex}"
        run_dir.mkdir(exist_ok=False)

    except OSError as exc:
        print(f"Error: Failed to create run directory: {exc}")
        return 2

    # Display configuration
    print(f"Target loaded: {target.path}")
    print(f"Definitions found: {', '.join(target.definitions)}")
    print(f"Model: {config.model.model}")
    print(f"Test timeout: {config.test_timeout_seconds}s")
    print(f"Max revisions: {config.max_revisions}")
    print(f"Run directory: {run_dir}")

    # Run the agent
    try:
        result = run_agent(
            target=target,
            config=config,
            run_dir=run_dir,
            generate=generate_tests,
            runner=run_tests,
            coverage_reader=read_coverage,
            attempt_writer=save_attempt,
            result_writer=save_result,
        )

    except (OSError, ValueError) as exc:
        print(f"Error: Agent execution failed: {exc}")
        print(f"Run directory: {run_dir}")
        return 2

    # Display results
    print(f"Stopping reason: {result.stopping_reason.value}")
    print(f"Total attempts: {len(result.attempts)}")
    print(f"Elapsed time: {result.elapsed_seconds:.2f}s")
    print(f"Results saved to: {run_dir / 'result.json'}")

    if result.stopping_reason == StopReason.PASSED:
        return 0

    if result.stopping_reason == StopReason.TEST_FAILED:
        return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())