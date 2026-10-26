"""Read line coverage for a single target file."""

from __future__ import annotations

from coverage import Coverage
from coverage.exceptions import CoverageException

from .contracts import CoverageResult, ExecutionResult
from .target import TargetSource


def read_coverage(
    *, target: TargetSource, execution: ExecutionResult,
) -> CoverageResult:
    """Return target coverage from the execution's saved data file."""
    data_path = execution.coverage_data_path
    if data_path is None:
        return _unavailable("Execution did not produce a coverage data file.")

    try:
        # Check first: coverage.load() accepts missing files and initializes empty ones.
        if not data_path.is_file() or data_path.stat().st_size == 0:
            return _unavailable(f"Coverage data file is missing or empty: {data_path}")

        coverage = Coverage(data_file=str(data_path), config_file=False)
        coverage.load()
        if not coverage.get_data().measured_files():
            return _unavailable(f"Coverage data contains no measured files: {data_path}")

        # A target that was never imported still has statements to count as missing.
        _, statements, _, missing, _ = coverage.analysis2(str(target.path))
        covered_lines = tuple(sorted(set(statements) - set(missing)))
        missing_lines = tuple(sorted(set(missing)))
        total = len(covered_lines) + len(missing_lines)
        return CoverageResult(
            percent=100.0 * len(covered_lines) / total if total else 100.0,
            covered_lines=covered_lines,
            missing_lines=missing_lines,
        )
    except (CoverageException, OSError, UnicodeError) as exc:
        return _unavailable(f"Cannot read target coverage: {exc}")


def _unavailable(reason: str) -> CoverageResult:
    return CoverageResult(percent=None, unavailable_reason=reason)
