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
_WINDOWS_GATE = "import sys; sys.stdin.buffer.read(1) == b'1' or sys.exit(1); "
_MISSING_TEST_DEPENDENCY = 86  # Outside pytest's documented exit codes.
_COVERAGE_BOOTSTRAP = (
    "import runpy, sys; "
    "sys.argv = ['coverage', *sys.argv[1:]]; "
    "runpy.run_module('coverage', run_name='__main__')"
)
_REPOSITORY_BOOTSTRAP = f"""\
import importlib.util
import os
import sys

missing = [name for name in ('pytest', 'coverage') if importlib.util.find_spec(name) is None]
if missing:
    print('Missing test dependencies: ' + ', '.join(missing), file=sys.stderr)
    sys.exit({_MISSING_TEST_DEPENDENCY})

# Resolve both tools before repository modules can participate in imports.
from coverage.cmdline import main
import pytest

import_root = sys.argv.pop(1)
os.environ['PYTHONPATH'] = import_root
sys.path[:0] = [os.getcwd(), import_root]
sys.exit(main())
"""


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


def _windows_interpreter(interpreter: Path, env: dict[str, str]) -> Path:
    """Bypass the venv redirector so the interpreter itself joins the job."""
    env.pop("__PYVENV_LAUNCHER__", None)
    if interpreter == Path(sys.executable):
        base = Path(sys._base_executable)
    else:
        config = interpreter.parent.parent / "pyvenv.cfg"
        if interpreter.parent.name.lower() != "scripts" or not config.is_file():
            return interpreter
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home" and value.strip():
                base = Path(value.strip()) / interpreter.name
                break
        else:
            raise OSError(f"No base Python installation configured in {config}")
    if base != interpreter:
        env["__PYVENV_LAUNCHER__"] = str(interpreter)
    return base


def run_tests(
    *, target: TargetSource, test_code: str,
    attempt_dir: Path, timeout_seconds: float,
    python_executable: Path | None = None,
    junit_xml: Path | None = None,
) -> ExecutionResult:
    """Execute generated tests once. Bind the target interpreter in repository mode."""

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

    repository = target.repository
    coverage_args = [
        "run", f"--rcfile={os.devnull}", f"--data-file={coverage_path}",
        "-m", "pytest", "-c", os.devnull, "--noconftest", "-s", "-q",
        f"--rootdir={attempt_dir}", f"--basetemp={attempt_dir / '.pytest_tmp'}",
        *([f"--junitxml={junit_xml}"] if junit_xml is not None else []),
        str(test_path),
    ]
    job = None
    try:
        try:
            if repository is not None and python_executable is None:
                raise OSError("Repository execution requires the target Python interpreter.")
            interpreter = python_executable if python_executable is not None else Path(sys.executable)
            if not interpreter.is_absolute() or not interpreter.is_file():
                raise OSError(f"Python interpreter must be an existing absolute path: {interpreter}")
            if repository is not None:
                env.pop("PYTHONHOME", None)
                env.pop("PYTHONPATH", None)
                env["PYTHONDONTWRITEBYTECODE"] = "1"

            if os.name == "nt":
                job = _WindowsJob()
                interpreter = _windows_interpreter(interpreter, env)
            if repository is not None:
                # -P keeps the working directory off sys.path during startup.
                bootstrap = (_WINDOWS_GATE if job else "") + _REPOSITORY_BOOTSTRAP
                command = [
                    str(interpreter), "-u", "-P", "-c", bootstrap,
                    str(repository.import_root), *coverage_args,
                ]
            elif job:
                command = [
                    str(interpreter), "-u", "-c", _WINDOWS_GATE + _COVERAGE_BOOTSTRAP,
                    *coverage_args,
                ]
            else:
                command = [str(interpreter), "-u", "-m", "coverage", *coverage_args]

            process = subprocess.Popen(
                command, stdin=subprocess.PIPE if job else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                cwd=repository.repo_root if repository is not None else None,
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
            if repository is not None and exit_code == _MISSING_TEST_DEPENDENCY:
                status = TestStatus.RUNNER_ERROR
                exit_code = None
                detail = "The Python interpreter must have pytest and coverage installed."
            else:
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
