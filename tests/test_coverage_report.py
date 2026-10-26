"""Tests for reading coverage data and handling missing measurements."""

from pathlib import Path
import runpy

from coverage import Coverage, CoverageData
import pytest

from testsprig.contracts import ExecutionResult, TestStatus
from testsprig.coverage_report import read_coverage
from testsprig.target import load_target


SOURCE = 'def choose(value):\n    if value:\n        return "yes"\n    return "no"\n'


def execution(directory: Path, data_path: Path | None) -> ExecutionResult:
    return ExecutionResult(
        status=TestStatus.PASSED, test_path=directory / "test_generated.py",
        exit_code=0, stdout="", stderr="", elapsed_seconds=0,
        coverage_data_path=data_path,
    )


def target_at(directory: Path, source: str = SOURCE):
    path = directory / "target.py"
    path.write_text(source, encoding="utf-8")
    return load_target(path)


def write_data(path: Path, lines: dict[str, list[int]]) -> None:
    data = CoverageData(basename=str(path))
    data.add_lines(lines)
    data.write()


@pytest.mark.parametrize(
    ("inputs", "percent", "covered", "missing"),
    [((True,), 75, (1, 2, 3), (4,)), ((True, False), 100, (1, 2, 3, 4), ())],
)
def test_reads_real_target_coverage_only(tmp_path, inputs, percent, covered, missing):
    target = target_at(tmp_path)
    other = tmp_path / "other.py"
    other.write_text("x = 1\ny = 2\n", encoding="utf-8")
    data_path = tmp_path / ".coverage"
    collector = Coverage(data_file=str(data_path), config_file=False, source=[str(tmp_path)])
    collector.start()
    try:
        namespace = runpy.run_path(str(target.path))
        for value in inputs:
            namespace["choose"](value)
        runpy.run_path(str(other))
    finally:
        collector.stop()
    collector.save()
    before = data_path.read_bytes()

    result = read_coverage(target=target, execution=execution(tmp_path, data_path))

    assert result.percent == percent
    assert result.covered_lines == covered
    assert result.missing_lines == missing
    assert result.unavailable_reason is None
    assert data_path.read_bytes() == before
    assert target.path.read_text(encoding="utf-8") == SOURCE


@pytest.mark.parametrize("record_target", [True, False])
def test_unexecuted_target_has_zero_coverage(tmp_path, record_target):
    target = target_at(tmp_path)
    data_path = tmp_path / ".coverage"
    lines = {str(tmp_path / "other.py"): [1]}
    if record_target:
        lines[str(target.path)] = []
    write_data(data_path, lines)

    result = read_coverage(target=target, execution=execution(tmp_path, data_path))

    assert result.percent == 0
    assert result.covered_lines == ()
    assert result.missing_lines == (1, 2, 3, 4)


def test_analyzed_target_without_executable_statements_has_full_coverage(tmp_path):
    target = target_at(tmp_path, '"""Documentation only."""\n')
    data_path = tmp_path / ".coverage"
    write_data(data_path, {str(target.path): []})

    result = read_coverage(target=target, execution=execution(tmp_path, data_path))

    assert result.percent == 100
    assert result.covered_lines == result.missing_lines == ()


@pytest.mark.parametrize("kind", ["none", "missing", "directory", "empty", "corrupt", "no_measurements"])
def test_unavailable_data_is_not_reported_as_a_percentage(tmp_path, kind):
    target = target_at(tmp_path)
    data_path = tmp_path / ".coverage"
    if kind == "none":
        data_path = None
    elif kind == "directory":
        data_path.mkdir()
    elif kind == "empty":
        data_path.touch()
    elif kind == "corrupt":
        data_path.write_bytes(b"not a coverage database")
    elif kind == "no_measurements":
        write_data(data_path, {})

    result = read_coverage(target=target, execution=execution(tmp_path, data_path))

    assert result.percent is None
    assert result.covered_lines == result.missing_lines == ()
    assert result.unavailable_reason
    if kind == "missing":
        assert not data_path.exists()
    elif kind == "empty":
        assert data_path.read_bytes() == b""


def test_read_failure_is_unavailable(tmp_path, monkeypatch):
    target = target_at(tmp_path)
    data_path = tmp_path / ".coverage"
    write_data(data_path, {str(target.path): [1]})

    def denied(self):
        raise PermissionError("coverage access denied")

    monkeypatch.setattr(Coverage, "load", denied)
    result = read_coverage(target=target, execution=execution(tmp_path, data_path))
    assert result.percent is None
    assert "access denied" in result.unavailable_reason


@pytest.mark.parametrize("change", ["deleted", "invalid_syntax"])
def test_unusable_source_is_unavailable(tmp_path, change):
    target = target_at(tmp_path)
    data_path = tmp_path / ".coverage"
    write_data(data_path, {str(target.path): [1]})
    if change == "deleted":
        target.path.unlink()
    else:
        target.path.write_text("def broken(:\n", encoding="utf-8")

    result = read_coverage(target=target, execution=execution(tmp_path, data_path))
    assert result.percent is None
    assert result.unavailable_reason


def test_ignores_external_config_and_previous_attempt_data(tmp_path, monkeypatch):
    target = target_at(tmp_path)
    current = tmp_path / "attempt_1"
    current.mkdir()
    previous = tmp_path / "attempt_0"
    previous.mkdir()
    data_path = current / ".coverage"
    write_data(data_path, {str(target.path): [1]})
    old_data = previous / ".coverage"
    write_data(old_data, {str(target.path): [1, 2, 3, 4]})
    rcfile = tmp_path / ".coveragerc"
    rcfile.write_text("[report]\nexclude_lines = .*\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COVERAGE_RCFILE", str(rcfile))
    monkeypatch.setenv("COVERAGE_FILE", str(old_data))

    result = read_coverage(target=target, execution=execution(current, data_path))

    assert result.percent == 25
    assert result.covered_lines == (1,)
    assert result.missing_lines == (2, 3, 4)
    missing = read_coverage(target=target, execution=execution(current, None))
    assert missing.percent is None


def test_analysis_never_executes_target(tmp_path):
    target = target_at(tmp_path, 'raise RuntimeError("must not execute")\n')
    data_path = tmp_path / ".coverage"
    write_data(data_path, {str(target.path): []})
    result = read_coverage(target=target, execution=execution(tmp_path, data_path))
    assert result.percent == 0
    assert result.missing_lines == (1,)
