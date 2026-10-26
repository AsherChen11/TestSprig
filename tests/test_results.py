"""Tests for saved results, overwrite protection, and write failures."""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from testsprig.contracts import (
    AttemptResult, CoverageResult, ExecutionResult, GenerationResult,
    ModelConfig, RunConfig, RunResult, StopReason, TestStatus, TokenUsage,
    to_jsonable,
)
from testsprig.results import save_attempt, save_result
import testsprig.results as results_module


@pytest.fixture
def result(tmp_path):
    attempts = []
    for index in range(2):
        timeout = index == 0
        coverage = (
            CoverageResult(percent=None, unavailable_reason="No data")
            if timeout else CoverageResult(percent=50, covered_lines=(1,), missing_lines=(2,))
        )
        attempts.append(AttemptResult(
            index=index, prompt="Check café and 日本語 values.",
            generation=GenerationResult(
                test_code="def test_value():\n    assert True\n", error=None,
                elapsed_seconds=0.1,
                usage=TokenUsage(input_tokens=10 if timeout else None, output_tokens=5),
            ),
            execution=ExecutionResult(
                status=TestStatus.TIMEOUT if timeout else TestStatus.PASSED,
                test_path=tmp_path / f"attempt_{index}" / "test_generated.py",
                exit_code=None if timeout else 0, stdout="partial output", stderr="details",
                elapsed_seconds=0.2, detail="Timed out" if timeout else None,
                coverage_data_path=None if timeout else tmp_path / f"attempt_{index}" / ".coverage",
            ),
            coverage=coverage,
        ))
    return RunResult(
        target_path=tmp_path / "target.py", config=RunConfig(model=ModelConfig(model="fake")),
        attempts=tuple(attempts), stopping_reason=StopReason.PASSED, elapsed_seconds=0.7,
    )


@pytest.fixture(params=["attempt", "result"])
def output(request, result):
    if request.param == "attempt":
        return "attempt.json", result.attempts[0], lambda directory: save_attempt(
            attempt_dir=directory, attempt=result.attempts[0],
        )
    return "result.json", result, lambda directory: save_result(run_dir=directory, result=result)


def test_json_round_trip_in_existing_directory(tmp_path, output):
    name, value, save = output
    generated = tmp_path / "test_generated.py"
    generated.write_text("# retain original code\n", encoding="utf-8")
    path = save(tmp_path)

    assert path == tmp_path / name
    assert path.is_absolute()
    text = path.read_text(encoding="utf-8")
    assert json.loads(text) == to_jsonable(value)
    assert "café" in text and "日本語" in text
    assert '\n  "' in text
    assert generated.read_text(encoding="utf-8") == "# retain original code\n"
    assert {file.name for file in tmp_path.iterdir()} == {name, "test_generated.py"}


def test_result_preserves_attempts_feedback_and_totals(tmp_path, result):
    payload = json.loads(save_result(run_dir=tmp_path, result=result).read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["api_calls"] == 2
    assert payload["input_tokens"] is None
    assert payload["output_tokens"] == 10
    assert [attempt["index"] for attempt in payload["attempts"]] == [0, 1]
    first = payload["attempts"][0]
    assert first["execution"]["status"] == "timeout"
    assert first["execution"]["exit_code"] is None
    assert first["execution"]["stdout"] == "partial output"
    assert first["coverage"]["percent"] is None
    assert payload["attempts"][1]["coverage"]["missing_lines"] == [2]


def test_model_error_is_saved_without_execution(tmp_path, result):
    attempt = AttemptResult(
        index=0, prompt="Generate tests.",
        generation=GenerationResult(
            test_code=None, error="No API key", elapsed_seconds=0,
            api_calls=0, usage=TokenUsage(input_tokens=0, output_tokens=0),
        ),
        execution=None, coverage=None,
    )
    run = replace(result, attempts=(attempt,), stopping_reason=StopReason.MODEL_ERROR)
    save_attempt(attempt_dir=tmp_path, attempt=attempt)
    payload = json.loads(save_result(run_dir=tmp_path, result=run).read_text(encoding="utf-8"))
    assert payload["attempts"][0]["execution"] is None
    assert payload["attempts"][0]["coverage"] is None
    assert payload["api_calls"] == payload["input_tokens"] == payload["output_tokens"] == 0
    assert {path.name for path in tmp_path.iterdir()} == {"attempt.json", "result.json"}


@pytest.mark.parametrize("existing", ["file", "symlink", "dangling_symlink", "directory"])
def test_existing_output_is_never_overwritten(tmp_path, output, existing):
    name, _, save = output
    destination = tmp_path / name
    original = tmp_path / "original"
    if existing == "file":
        destination.write_bytes(b"original output")
    elif existing == "directory":
        destination.mkdir()
    else:
        if existing == "symlink":
            original.write_bytes(b"original output")
        destination.symlink_to(original)
    before = set(tmp_path.iterdir())

    with pytest.raises(FileExistsError):
        save(tmp_path)

    assert set(tmp_path.iterdir()) == before
    if existing in ("file", "symlink"):
        assert destination.read_bytes() == b"original output"
    elif existing == "directory":
        assert destination.is_dir()
    else:
        assert destination.is_symlink() and not original.exists()


def test_concurrent_creation_is_not_overwritten(tmp_path, output, monkeypatch):
    name, value, save = output
    original_link = results_module.os.link

    def competing_writer(source, destination):
        # The temporary file must contain valid JSON before it becomes visible.
        assert Path(source).parent == destination.parent
        assert json.loads(Path(source).read_text(encoding="utf-8")) == to_jsonable(value)
        destination.write_bytes(b"another writer won")
        return original_link(source, destination)

    monkeypatch.setattr(results_module.os, "link", competing_writer)
    with pytest.raises(FileExistsError):
        save(tmp_path)
    assert (tmp_path / name).read_bytes() == b"another writer won"
    assert {path.name for path in tmp_path.iterdir()} == {name}


@pytest.mark.parametrize("stage", ["flush", "publish"])
def test_write_failure_propagates_and_cleans_temporary_file(tmp_path, output, monkeypatch, stage):
    _, _, save = output

    def fail(*args, **kwargs):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(results_module.os, "fsync" if stage == "flush" else "link", fail)
    with pytest.raises(OSError, match="simulated disk failure"):
        save(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_missing_directory_is_not_created(tmp_path, output):
    _, _, save = output
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError):
        save(missing)
    assert not missing.exists()


def test_relative_directory_is_rejected(tmp_path, output, monkeypatch):
    _, _, save = output
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="absolute"):
        save(Path("."))
    assert list(tmp_path.iterdir()) == []


def test_imports_have_no_execution_or_output_side_effects(tmp_path):
    script = """
import os
import sys
sys.dont_write_bytecode = True

def audit(event, args):
    if event in {"subprocess.Popen", "os.system", "os.mkdir", "os.rename", "os.link", "os.remove"}:
        raise AssertionError(f"Import side effect: {event}")
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise AssertionError(f"File write during import: {args[0]}")

original_getitem = type(os.environ).__getitem__
def getitem(self, key):
    if key == "OPENAI_API_KEY":
        raise AssertionError("Secret read during import")
    return original_getitem(self, key)
type(os.environ).__getitem__ = getitem
sys.addaudithook(audit)
import testsprig.coverage_report
import testsprig.results
"""
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, env=environment,
        capture_output=True, text=True, timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    assert list(tmp_path.iterdir()) == []
