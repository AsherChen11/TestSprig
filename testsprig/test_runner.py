"""Save and execute one generated pytest module under coverage on WSL/Linux."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .contracts import ExecutionResult, TestStatus
from .target import TargetSource


def run_tests(
    *, target: TargetSource, test_code: str,
    attempt_dir: Path, timeout_seconds: float,
) -> ExecutionResult:
    """Execute generated tests once and return their subprocess feedback."""

    started = time.perf_counter()
    test_path = attempt_dir / "test_generated.py"
    coverage_path = attempt_dir / ".coverage"
    with test_path.open("x", encoding="utf-8", newline="") as output:
        output.write(test_code)

    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    env.pop("COVERAGE_PROCESS_START", None)
    env.pop("COVERAGE_PROCESS_CONFIG", None)
    env.pop("COVERAGE_FORCE_CONFIG", None)
    env.pop("COVERAGE_CORE", None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    command = [
        sys.executable, "-u", "-m", "coverage",
        "run", f"--rcfile={os.devnull}", f"--data-file={coverage_path}",
        "-m", "pytest", "-c", os.devnull, "--noconftest", "-s", "-q",
        f"--rootdir={attempt_dir}", f"--basetemp={attempt_dir / '.pytest_tmp'}",
        str(test_path),
    ]
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            start_new_session=True,
        )
    except OSError as exc:
        return ExecutionResult(
            status=TestStatus.RUNNER_ERROR, test_path=test_path, exit_code=None,
            stdout="", stderr="", elapsed_seconds=time.perf_counter() - started,
            detail=f"Could not start test runner: {exc}",
        )

    status: TestStatus
    exit_code: int | None = None
    detail: str | None = None
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # The process group has already exited.
        stdout, stderr = process.communicate()
        status = TestStatus.TIMEOUT
        detail = f"Test execution exceeded {timeout_seconds} seconds."
    else:
        exit_code = process.returncode
        status = {0: TestStatus.PASSED, 1: TestStatus.FAILED}.get(
            exit_code, TestStatus.EXECUTION_ERROR,
        )

    return ExecutionResult(
        status=status, test_path=test_path, exit_code=exit_code,
        stdout=stdout.decode("utf-8", errors="replace"),
        stderr=stderr.decode("utf-8", errors="replace"),
        elapsed_seconds=time.perf_counter() - started,
        coverage_data_path=coverage_path if coverage_path.is_file() else None,
        detail=detail,
    )
