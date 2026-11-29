"""Exercise generated tests through the real pytest subprocess."""

import os
import sys
import time
from pathlib import Path

import coverage
import pytest

from testsprig import test_runner
from testsprig.contracts import TestStatus
from testsprig.target import TargetSource, load_target


@pytest.fixture
def target(tmp_path: Path) -> TargetSource:
    target_file = tmp_path / "target.py"
    target_file.write_text("def increment(value):\n    return value + 1\n", encoding="utf-8")
    return load_target(target_file)


@pytest.fixture
def attempt_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "attempt_0"
    directory.mkdir()
    return directory


def test_passing_test_is_saved_exactly_and_collects_target_coverage(
    target: TargetSource, attempt_dir: Path,
) -> None:
    test_code = (
        "import importlib.util, sys\r\n"
        f"spec = importlib.util.spec_from_file_location('testsprig_target', {str(target.path)!r})\r\n"
        "module = importlib.util.module_from_spec(spec)\r\n"
        "sys.modules[spec.name] = module\r\n"
        "spec.loader.exec_module(module)\r\n"
        "def test_increment(tmp_path):\r\n"
        "    print('test output: caf\u00e9')\r\n"
        "    assert module.increment(2) == 3\r\n"
        "    assert tmp_path.is_dir()\r\n"
        f"    assert sys.executable == {sys.executable!r}\r\n"
        f"    assert sys.prefix == {sys.prefix!r}\r\n"
    )

    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=15,
    )

    assert result.status is TestStatus.PASSED
    assert result.exit_code == 0
    assert result.test_path == attempt_dir / "test_generated.py"
    assert result.test_path.read_bytes() == test_code.encode("utf-8")
    assert "test output: caf\u00e9" in result.stdout
    assert result.elapsed_seconds >= 0
    assert result.coverage_data_path == attempt_dir / ".coverage"
    data = coverage.CoverageData(basename=str(result.coverage_data_path))
    data.read()
    assert target.path in {Path(name) for name in data.measured_files()}


@pytest.mark.parametrize(
    ("test_code", "status", "exit_code"),
    [
        ("def test_failure():\n    assert False\n", TestStatus.FAILED, 1),
        ("def test_exception():\n    raise RuntimeError('failure')\n", TestStatus.FAILED, 1),
        ("def test_bad(:\n    pass\n", TestStatus.EXECUTION_ERROR, 2),
        ("value = 1\n", TestStatus.EXECUTION_ERROR, 5),
    ],
)
def test_maps_pytest_exit_codes(
    target: TargetSource, attempt_dir: Path, test_code: str,
    status: TestStatus, exit_code: int,
) -> None:
    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=15,
    )

    assert (result.status, result.exit_code) == (status, exit_code)
    assert result.test_path.read_text(encoding="utf-8") == test_code
    assert result.detail is None
    if result.coverage_data_path is not None:
        assert result.coverage_data_path.is_file()


def test_decodes_invalid_bytes_from_both_output_streams(
    target: TargetSource, attempt_dir: Path,
) -> None:
    test_code = (
        "import os\n"
        "def test_output():\n"
        "    os.write(1, b'out:\\xff\\n')\n"
        "    os.write(2, b'err:\\xfe\\n')\n"
    )
    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=15,
    )

    assert result.status is TestStatus.PASSED
    assert "out:\ufffd" in result.stdout
    assert "err:\ufffd" in result.stderr


def test_ignores_external_pytest_and_coverage_configuration(
    target: TargetSource, attempt_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --invalid-option\n", encoding="utf-8")
    (tmp_path / "conftest.py").write_text("raise RuntimeError('external conftest loaded')\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--invalid-option")
    monkeypatch.setenv("PYTEST_PLUGINS", "missing_external_plugin")
    monkeypatch.setenv("COVERAGE_RCFILE", str(tmp_path / "missing.coveragerc"))
    monkeypatch.setenv("COVERAGE_FILE", str(tmp_path / "external.coverage"))
    forced_config = tmp_path / "forced.coveragerc"
    forced_config.write_text("[run]\ncore = invalid-core\n", encoding="utf-8")
    monkeypatch.setenv("COVERAGE_FORCE_CONFIG", str(forced_config))

    result = test_runner.run_tests(
        target=target, test_code="def test_ok(tmp_path):\n    assert tmp_path.is_dir()\n",
        attempt_dir=attempt_dir, timeout_seconds=15,
    )

    assert result.status is TestStatus.PASSED
    assert result.coverage_data_path == attempt_dir / ".coverage"
    assert not (tmp_path / "external.coverage").exists()


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("COVERAGE_PROCESS_START", "invalid-coverage-startup-configuration"),
        ("COVERAGE_PROCESS_START", os.devnull),
        ("COVERAGE_PROCESS_CONFIG", "invalid-coverage-startup-configuration"),
        ("COVERAGE_CORE", "invalid-core"),
    ],
)
def test_ignores_inherited_coverage_startup_settings(
    target: TargetSource, attempt_dir: Path, monkeypatch: pytest.MonkeyPatch,
    variable: str, value: str,
) -> None:
    monkeypatch.setenv(variable, value)
    test_code = (
        "import subprocess, sys\n"
        "def test_child_interpreter():\n"
        "    child = subprocess.run([sys.executable, '-c', "
        "'import coverage; print(coverage.Coverage.current() is None)'], "
        "capture_output=True, text=True)\n"
        "    assert child.returncode == 0\n"
        "    assert child.stdout.strip() == 'True'\n"
        "    assert child.stderr == ''\n"
    )

    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=15,
    )

    assert result.status is TestStatus.PASSED, result.stdout + result.stderr
    assert result.stderr == ""


def test_startup_failure_keeps_generated_test(
    target: TargetSource, attempt_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_to_start(*args: object, **kwargs: object) -> None:
        raise OSError("cannot start")

    monkeypatch.setattr(test_runner.subprocess, "Popen", fail_to_start)
    test_code = "def test_ok():\n    assert True\n"
    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=15,
    )

    assert result.status is TestStatus.RUNNER_ERROR
    assert result.exit_code is None
    assert "cannot start" in result.detail
    assert result.stdout == result.stderr == ""
    assert result.coverage_data_path is None
    assert result.test_path.read_text(encoding="utf-8") == test_code


def test_does_not_overwrite_existing_generated_test(target: TargetSource, attempt_dir: Path) -> None:
    existing = attempt_dir / "test_generated.py"
    existing.write_bytes(b"existing test\n")

    with pytest.raises(FileExistsError):
        test_runner.run_tests(
            target=target, test_code="def test_new(): pass\n",
            attempt_dir=attempt_dir, timeout_seconds=15,
        )

    assert existing.read_bytes() == b"existing test\n"


@pytest.mark.parametrize(
    "assignment_delay",
    [
        0.0,
        pytest.param(0.5, marks=pytest.mark.skipif(os.name != "nt", reason="Windows Job assignment.")),
    ],
    ids=["normal", "delayed-windows-job"],
)
def test_timeout_cleans_descendant_and_preserves_output(
    target: TargetSource, attempt_dir: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, assignment_delay: float,
) -> None:
    if assignment_delay:
        assign = test_runner._WindowsJob.assign

        def delayed_assign(job: test_runner._WindowsJob, pid: int) -> None:
            time.sleep(assignment_delay)
            assign(job, pid)

        monkeypatch.setattr(test_runner._WindowsJob, "assign", delayed_assign)

    ready = tmp_path / "child-ready"
    survived = tmp_path / "child-survived"
    deadline = time.time() + 10.0
    child_code = (
        "from pathlib import Path; import time; "
        f"Path({str(ready)!r}).write_text('ready'); "
        f"time.sleep(max(0, {deadline!r} - time.time())); "
        f"Path({str(survived)!r}).write_text('survived')"
    )
    test_code = (
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "def test_hangs():\n"
        f"    subprocess.Popen([sys.executable, '-u', '-c', {child_code!r}], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"    while not Path({str(ready)!r}).exists():\n"
        "        time.sleep(0.01)\n"
        "    print('parent-ready', flush=True)\n"
        "    print('error-ready', file=sys.stderr, flush=True)\n"
        "    time.sleep(30)\n"
    )

    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=8,
    )
    time.sleep(max(0, deadline + 0.5 - time.time()))

    assert result.status is TestStatus.TIMEOUT
    assert result.exit_code is None
    assert result.detail
    assert result.stdout.count("parent-ready") == 1
    assert result.stderr.count("error-ready") == 1
    assert ready.exists()
    assert not survived.exists()


def test_timeout_cleans_child_even_after_pytest_has_exited(
    target: TargetSource, attempt_dir: Path,
) -> None:
    child_code = "import time; print('child-ready', flush=True); time.sleep(30)"
    test_code = (
        "import subprocess, sys\n"
        "def test_spawns_child():\n"
        f"    subprocess.Popen([sys.executable, '-u', '-c', {child_code!r}])\n"
        "    print('pytest-finished', flush=True)\n"
    )

    result = test_runner.run_tests(
        target=target, test_code=test_code, attempt_dir=attempt_dir, timeout_seconds=8,
    )

    assert result.status is TestStatus.TIMEOUT
    assert result.exit_code is None
    assert "pytest-finished" in result.stdout
    assert "child-ready" in result.stdout
    assert result.coverage_data_path == attempt_dir / ".coverage"
