"""One-shot baseline: a single generation call with no execution feedback.

The baseline is TestSprig's own pipeline with the revision budget set to zero.
It therefore uses the same model client and settings, the same initial prompt
and target context, the same test runner, coverage reader and result files;
the only difference is that it never sends a revision prompt.

Usage, from the repository root (same environment variables as run_agent.py):

    python evaluation/run_baseline.py examples/quicksort.py
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # allow `python evaluation/run_baseline.py`
    sys.path.insert(0, str(ROOT))

from testsprig.agent import run_agent  # noqa: E402
from testsprig.contracts import (  # noqa: E402
    GenerateTests, ModelConfig, ReadCoverage, RunConfig, RunResult, RunTests,
    SaveAttempt, SaveResult, StopReason,
)
from testsprig.coverage_report import read_coverage  # noqa: E402
from testsprig.llm_client import generate_tests, load_model_config  # noqa: E402
from testsprig.results import save_attempt, save_result  # noqa: E402
from testsprig.target import TargetSource, TargetValidationError, load_target  # noqa: E402
from testsprig.test_runner import run_tests  # noqa: E402

# Keep equal to the TestSprig CLI (run_agent.py) so only the revision budget differs.
TEST_TIMEOUT_SECONDS = 60
BASELINE_MAX_REVISIONS = 0
DEFAULT_RUNS_DIR = ROOT / "runs" / "baseline"


def run_baseline(
    *, target: TargetSource, model: ModelConfig, run_dir: Path,
    test_timeout_seconds: float = TEST_TIMEOUT_SECONDS,
    generate: GenerateTests = generate_tests, runner: RunTests = run_tests,
    coverage_reader: ReadCoverage = read_coverage,
    attempt_writer: SaveAttempt = save_attempt, result_writer: SaveResult = save_result,
) -> RunResult:
    """Generate and run tests once; result.json records max_revisions=0."""
    config = RunConfig(
        model=model, test_timeout_seconds=test_timeout_seconds,
        max_revisions=BASELINE_MAX_REVISIONS,
    )
    return run_agent(
        target=target, config=config, run_dir=run_dir, generate=generate,
        runner=runner, coverage_reader=coverage_reader,
        attempt_writer=attempt_writer, result_writer=result_writer,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the one-shot test-generation baseline.")
    parser.add_argument("target", help="Path to the Python file to test.")
    parser.add_argument(
        "--runs-dir", type=Path, default=DEFAULT_RUNS_DIR,
        help="Directory that receives a new baseline_<id> run directory (default: runs/baseline).",
    )
    args = parser.parse_args(argv)

    try:
        target = load_target(args.target)
        model = load_model_config()
    except (TargetValidationError, ValueError) as exc:
        print(f"Error: {exc}")
        return 2

    try:
        runs_dir = args.runs_dir.resolve()
        runs_dir.mkdir(parents=True, exist_ok=True)
        run_dir = runs_dir / f"baseline_{uuid4().hex}"
        run_dir.mkdir(exist_ok=False)
    except OSError as exc:
        print(f"Error: Failed to create run directory: {exc}")
        return 2

    print(f"Target loaded: {target.path}")
    print(f"Model: {model.model}")
    print(f"Method: one-shot baseline (max_revisions={BASELINE_MAX_REVISIONS})")
    print(f"Run directory: {run_dir}")
    try:
        result = run_baseline(target=target, model=model, run_dir=run_dir)
    except (OSError, ValueError) as exc:
        print(f"Error: Baseline execution failed: {exc}")
        print(f"Run directory: {run_dir}")
        return 2

    print(f"Stopping reason: {result.stopping_reason.value}")
    print(f"Elapsed time: {result.elapsed_seconds:.2f}s")
    print(f"Results saved to: {run_dir / 'result.json'}")
    if result.stopping_reason is StopReason.PASSED:
        return 0
    if result.stopping_reason is StopReason.TEST_FAILED:
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
