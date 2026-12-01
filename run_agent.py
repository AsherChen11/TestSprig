"""Command-line entry point for TestSprig."""

import argparse
from pathlib import Path
from uuid import uuid4

from testsprig.target import load_target, load_dotted_repository_target, TargetValidationError
from testsprig.contracts import RunConfig, StopReason
from testsprig.llm_client import load_model_config, generate_tests
from testsprig.test_runner import run_tests
from testsprig.coverage_report import read_coverage
from testsprig.results import save_attempt, save_result
from testsprig.agent import run_agent


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate unit tests for a Python file or repository target."
    )

    parser.add_argument(
        "target",
        help="Python file path or dotted repository target (module, function, class, or method)."
    )

    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Path to the target repository."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("runs"),
        help="Directory for run artifacts (default: runs)."
    )
    parser.add_argument(
        "--exclude-test",
        action="append",
        default=[],
        help="Existing test file to exclude from context; repeat as needed."
    )

    args = parser.parse_args()

    # Load target and configuration
    try:
        if args.repo is None:
            if args.exclude_test:
                raise TargetValidationError("--exclude-test requires --repo.")
            target = load_target(args.target)
        else:
            target = load_dotted_repository_target(
                repo_root=args.repo,
                target=args.target,
                excluded_test_paths=tuple(args.exclude_test),
            )

        runs_dir = args.output_dir.expanduser().resolve()
        if target.repository is not None and runs_dir.is_relative_to(target.repository.repo_root):
            raise TargetValidationError(
                "Output directory must be outside the target repository. Use --output-dir."
            )
        model_config = load_model_config()

        config = RunConfig(
            model=model_config,
            test_timeout_seconds=60,
            max_revisions=2,
        )

    except (TargetValidationError, ValueError, OSError) as exc:
        print(f"Error: {exc}")
        return 2

    # Create a unique run directory
    try:
        runs_dir.mkdir(parents=True, exist_ok=True)

        run_dir = runs_dir / f"run_{uuid4().hex}"
        run_dir.mkdir(exist_ok=False)

    except OSError as exc:
        print(f"Error: Failed to create run directory: {exc}")
        return 2

    # Display configuration
    print(f"Target loaded: {target.path}")
    print(f"Definitions found: {', '.join(target.definitions)}")
    if target.repository is not None:
        repository = target.repository
        print(f"Repository: {repository.repo_root}")
        print(f"Import root: {repository.import_root}")
        print(f"Module: {repository.module_path}")
        print(f"Target kind: {repository.kind}")
        if repository.symbol is not None:
            print(f"Target symbol: {repository.symbol}")
        if repository.signature is not None:
            print(f"Signature: {repository.signature}")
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
