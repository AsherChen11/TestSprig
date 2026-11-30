
"""Tests for the TestSprig command-line interface."""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import run_agent
from testsprig import llm_client
from testsprig.contracts import (
    AttemptResult,
    CoverageResult,
    ExecutionResult,
    GenerationResult,
    ModelConfig,
    RunConfig,
    RunResult,
    StopReason,
    TestStatus,
    TokenUsage,
)


@pytest.fixture
def setup_cli(tmp_path, monkeypatch):
    """Create a temporary target and configure the CLI."""
    monkeypatch.setattr(llm_client, "load_dotenv", lambda *args, **kwargs: False)
    target = tmp_path / "example.py"
    target.write_text(
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TESTSPRIG_MODEL", "test-model")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("TESTSPRIG_MODEL_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(sys, "argv", ["run_agent.py", str(target)])

    return target


@pytest.fixture
def fake_agent(monkeypatch):
    """Replace the real agent with a controllable mock."""
    agent = Mock()
    monkeypatch.setattr(run_agent, "run_agent", agent)
    return agent


def make_result(target, run_dir, reason=StopReason.PASSED):
    """Create a valid fake RunResult for CLI tests."""
    config = RunConfig(
        model=ModelConfig(model="test-model"),
        test_timeout_seconds=60,
        max_revisions=2,
    )

    attempts = []
    count = 3 if reason == StopReason.MAX_REVISIONS else 1

    for index in range(count):
        if reason == StopReason.MODEL_ERROR:
            generation = GenerationResult(
                test_code=None,
                error="Fake model error",
                elapsed_seconds=0.1,
                api_calls=0,
                usage=TokenUsage(input_tokens=0, output_tokens=0),
            )
            execution = None
            coverage = None

        else:
            generation = GenerationResult(
                test_code="def test_example():\n    assert True\n",
                error=None,
                elapsed_seconds=0.1,
                api_calls=0,
                usage=TokenUsage(input_tokens=0, output_tokens=0),
            )

            if reason == StopReason.TEST_FAILED:
                status = TestStatus.FAILED
                exit_code = 1
            elif reason == StopReason.RUNNER_ERROR:
                status = TestStatus.RUNNER_ERROR
                exit_code = None
            elif reason == StopReason.MAX_REVISIONS:
                status = TestStatus.EXECUTION_ERROR
                exit_code = 2
            else:
                status = TestStatus.PASSED
                exit_code = 0

            execution = ExecutionResult(
                status=status,
                test_path=run_dir / f"attempt_{index}" / "test_generated.py",
                exit_code=exit_code,
                stdout="",
                stderr="",
                elapsed_seconds=0.1,
                detail=(
                    "Fake runner error"
                    if status == TestStatus.RUNNER_ERROR
                    else None
                ),
            )

            if reason == StopReason.COVERAGE_ERROR:
                coverage = CoverageResult(
                    percent=None,
                    unavailable_reason="Fake unavailable coverage",
                )
            else:
                coverage = CoverageResult(percent=100.0)

        attempts.append(
            AttemptResult(
                index=index,
                prompt="Generate pytest tests.",
                generation=generation,
                execution=execution,
                coverage=coverage,
            )
        )

    return RunResult(
        target_path=target.resolve(),
        config=config,
        attempts=tuple(attempts),
        stopping_reason=reason,
        elapsed_seconds=0.5,
    )


def test_valid_target(setup_cli, fake_agent, capsys):
    """A valid Python target should be accepted."""
    fake_agent.side_effect = lambda **kwargs: make_result(
        setup_cli, kwargs["run_dir"]
    )

    assert run_agent.main() == 0

    output = capsys.readouterr().out
    assert "Target loaded:" in output
    assert "Definitions found: add" in output
    assert "Model: test-model" in output


def test_missing_target(setup_cli, fake_agent, monkeypatch, capsys):
    """A missing target should return exit code 2."""
    monkeypatch.setattr(sys, "argv", ["run_agent.py", "missing.py"])

    assert run_agent.main() == 2
    assert "Error:" in capsys.readouterr().out

    fake_agent.assert_not_called()
    assert not Path("runs").exists()


def test_missing_model(setup_cli, fake_agent, monkeypatch, capsys):
    """Missing model configuration should return exit code 2."""
    monkeypatch.delenv("TESTSPRIG_MODEL")

    assert run_agent.main() == 2
    assert "TESTSPRIG_MODEL" in capsys.readouterr().out

    fake_agent.assert_not_called()
    assert not Path("runs").exists()


def test_invalid_python_file(setup_cli, fake_agent, monkeypatch):
    """A Python file with invalid syntax should be rejected."""
    invalid = setup_cli.parent / "invalid.py"
    invalid.write_text("def broken(:\n", encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["run_agent.py", str(invalid)])

    assert run_agent.main() == 2

    fake_agent.assert_not_called()
    assert not Path("runs").exists()


def test_run_directory_created(setup_cli, fake_agent):
    """The CLI should create a fresh absolute run directory."""
    fake_agent.side_effect = lambda **kwargs: make_result(
        setup_cli, kwargs["run_dir"]
    )

    assert run_agent.main() == 0

    run_dirs = list(Path("runs").resolve().iterdir())

    assert len(run_dirs) == 1
    assert run_dirs[0].is_dir()
    assert run_dirs[0].is_absolute()


def test_unique_run_directories(setup_cli, fake_agent):
    """Each invocation should create a different run directory."""
    fake_agent.side_effect = lambda **kwargs: make_result(
        setup_cli, kwargs["run_dir"]
    )

    assert run_agent.main() == 0
    assert run_agent.main() == 0

    run_dirs = list(Path("runs").iterdir())

    assert len(run_dirs) == 2
    assert run_dirs[0] != run_dirs[1]


def test_directory_creation_error(
    setup_cli, fake_agent, monkeypatch, capsys
):
    """A directory creation failure should return exit code 2."""
    def fail_mkdir(self, *args, **kwargs):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)

    assert run_agent.main() == 2
    assert "Failed to create run directory" in capsys.readouterr().out

    fake_agent.assert_not_called()


def test_dependency_wiring(setup_cli, fake_agent):
    """The CLI should pass the correct configuration and dependencies."""
    fake_agent.side_effect = lambda **kwargs: make_result(
        setup_cli, kwargs["run_dir"]
    )

    assert run_agent.main() == 0

    fake_agent.assert_called_once()
    kwargs = fake_agent.call_args.kwargs

    assert kwargs["target"].path == setup_cli.resolve()

    assert kwargs["config"].model.model == "test-model"
    assert kwargs["config"].test_timeout_seconds == 60
    assert kwargs["config"].max_revisions == 2

    assert kwargs["run_dir"].is_absolute()
    assert kwargs["run_dir"].is_dir()

    assert kwargs["generate"] is run_agent.generate_tests
    assert kwargs["runner"] is run_agent.run_tests
    assert kwargs["coverage_reader"] is run_agent.read_coverage
    assert kwargs["attempt_writer"] is run_agent.save_attempt
    assert kwargs["result_writer"] is run_agent.save_result


@pytest.mark.parametrize(
    ("reason", "expected_code"),
    [
        (StopReason.PASSED, 0),
        (StopReason.TEST_FAILED, 1),
        (StopReason.MODEL_ERROR, 2),
        (StopReason.RUNNER_ERROR, 2),
        (StopReason.COVERAGE_ERROR, 2),
        (StopReason.MAX_REVISIONS, 2),
    ],
)
def test_exit_codes(
    setup_cli, fake_agent, reason, expected_code
):
    """CLI exit codes should match the interface contract."""
    fake_agent.side_effect = lambda **kwargs: make_result(
        setup_cli, kwargs["run_dir"], reason
    )

    assert run_agent.main() == expected_code


def test_agent_error(setup_cli, fake_agent, capsys):
    """An agent error should return exit code 2."""
    fake_agent.side_effect = OSError("Unable to save results")

    assert run_agent.main() == 2

    output = capsys.readouterr().out
    assert "Agent execution failed" in output
    assert "Run directory:" in output


def test_result_output(setup_cli, fake_agent, capsys):
    """The CLI should report the agent's final result."""
    fake_agent.side_effect = lambda **kwargs: make_result(
        setup_cli, kwargs["run_dir"]
    )

    assert run_agent.main() == 0

    output = capsys.readouterr().out

    assert "Stopping reason: passed" in output
    assert "Total attempts: 1" in output
    assert "Elapsed time: 0.50s" in output
    assert "Results saved to:" in output
