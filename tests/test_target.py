"""Tests for read-only validation of a single-file target."""

from pathlib import Path

import pytest

from testsprig.target import TargetValidationError, load_target


def test_load_valid_file_discovers_top_level_definitions(tmp_path: Path) -> None:
    target_file = tmp_path / "sample.py"
    source = "def helper():\n    pass\n\nasync def fetch():\n    pass\n\nclass Widget:\n    pass\n"
    target_file.write_text(source, encoding="utf-8")

    target = load_target(target_file)

    assert target.path == target_file.resolve()
    assert target.source == source
    assert target.definitions == ("helper", "fetch", "Widget")
    assert target_file.read_text(encoding="utf-8") == source


def test_repository_example_is_a_valid_target() -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "quicksort.py"

    target = load_target(example)

    assert target.definitions == ("quicksort",)


@pytest.mark.parametrize("invalid", ["", None, 123])
def test_rejects_invalid_path_arguments(invalid: object) -> None:
    with pytest.raises(TargetValidationError, match="path to one Python file"):
        load_target(invalid)  # type: ignore[arg-type]


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(TargetValidationError, match="does not exist"):
        load_target(tmp_path / "missing.py")


def test_rejects_directory_with_py_suffix(tmp_path: Path) -> None:
    directory = tmp_path / "folder.py"
    directory.mkdir()

    with pytest.raises(TargetValidationError, match="not a regular file"):
        load_target(directory)


def test_rejects_non_python_file(tmp_path: Path) -> None:
    target_file = tmp_path / "sample.txt"
    target_file.write_text("def f(): pass\n", encoding="utf-8")

    with pytest.raises(TargetValidationError, match="must be a .py file"):
        load_target(target_file)


@pytest.mark.parametrize("source", ["", "  \n# comment only\n"])
def test_rejects_file_without_statements(tmp_path: Path, source: str) -> None:
    target_file = tmp_path / "empty.py"
    target_file.write_text(source, encoding="utf-8")

    with pytest.raises(TargetValidationError, match="no Python statements"):
        load_target(target_file)


def test_rejects_invalid_utf8(tmp_path: Path) -> None:
    target_file = tmp_path / "invalid.py"
    target_file.write_bytes(b"\xff\xfe")

    with pytest.raises(TargetValidationError, match="not valid UTF-8"):
        load_target(target_file)


def test_rejects_syntax_error_with_line_number(tmp_path: Path) -> None:
    target_file = tmp_path / "broken.py"
    target_file.write_text("x = 1\ndef broken(:\n    pass\n", encoding="utf-8")

    with pytest.raises(TargetValidationError, match="syntax at line 2"):
        load_target(target_file)


def test_reads_utf8_bom_and_module_without_definitions(tmp_path: Path) -> None:
    target_file = tmp_path / "constants.py"
    target_file.write_bytes(b"\xef\xbb\xbfANSWER = 42\n")

    target = load_target(target_file)

    assert target.source == "ANSWER = 42\n"
    assert target.definitions == ()
