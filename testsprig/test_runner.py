"""Save and execute one generated pytest module under coverage."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from .contracts import ExecutionResult, TestStatus
from .target import TargetSource


# The Windows child waits until it belongs to the job before running any tests.
_WINDOWS_BOOTSTRAP = (
    "import runpy, sys; "
    "sys.stdin.buffer.read(1) == b'1' or sys.exit(1); "
    "sys.argv = ['coverage', *sys.argv[1:]]; "
    "runpy.run_module('coverage', run_name='__main__')"
)


class _JobAccounting(ctypes.Structure):
    _fields_ = [
        ("total_user_time", ctypes.c_longlong),
        ("total_kernel_time", ctypes.c_longlong),
        ("period_user_time", ctypes.c_longlong),
        ("period_kernel_time", ctypes.c_longlong),
        ("page_faults", wintypes.DWORD),
        ("total_processes", wintypes.DWORD),
        ("active_processes", wintypes.DWORD),
        ("terminated_processes", wintypes.DWORD),
    ]


class _WindowsJob:
    """Keep a test process and its descendants together for timeout cleanup."""

    def __init__(self) -> None:
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self._kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self._kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        self._kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._kernel32.TerminateJobObject.restype = wintypes.BOOL
        self._kernel32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel32.QueryInformationJobObject.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        self._handle = self._kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, pid: int) -> None:
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE, required to assign a process.
        process = self._kernel32.OpenProcess(0x0101, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self._kernel32.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self._kernel32.CloseHandle(process)

    def terminate(self) -> None:
        if not self._kernel32.TerminateJobObject(self._handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        accounting = _JobAccounting()
        while True:
            if not self._kernel32.QueryInformationJobObject(
                self._handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            if accounting.active_processes == 0:
                break
            time.sleep(0.01)

    def close(self) -> None:
        self._kernel32.CloseHandle(self._handle)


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

    coverage_args = [
        "run", f"--rcfile={os.devnull}", f"--data-file={coverage_path}",
        "-m", "pytest", "-c", os.devnull, "--noconftest", "-s", "-q",
        f"--rootdir={attempt_dir}", f"--basetemp={attempt_dir / '.pytest_tmp'}",
        str(test_path),
    ]
    job = None
    try:
        try:
            if os.name == "nt":
                job = _WindowsJob()
                # Put the waiting interpreter itself in the job, preserving the current venv.
                env["__PYVENV_LAUNCHER__"] = sys.executable
                command = [sys._base_executable, "-u", "-c", _WINDOWS_BOOTSTRAP, *coverage_args]
            else:
                command = [sys.executable, "-u", "-m", "coverage", *coverage_args]

            process = subprocess.Popen(
                command, stdin=subprocess.PIPE if job else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                start_new_session=os.name != "nt",
            )
            if job:
                try:
                    job.assign(process.pid)
                except OSError:
                    process.kill()
                    process.communicate()
                    raise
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
            stdout, stderr = process.communicate(
                input=b"1" if job else None, timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            if job:
                job.terminate()
            else:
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
    finally:
        if job:
            job.close()
