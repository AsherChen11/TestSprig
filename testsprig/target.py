"""Shared target context and standalone Python source loading."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


class TargetValidationError(ValueError):
    """The requested target cannot be used as a Python source file."""


@dataclass(frozen=True, kw_only=True)
class RepositoryContext:
    """Metadata resolved by the repository loader before test generation."""

    repo_root: Path
    import_root: Path
    module_path: str
    kind: Literal["function", "class", "module"]
    symbol: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    signature: str | None = None
    dependency_context: tuple[str, ...] = ()
    existing_test_context: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in ("function", "class", "module"):
            raise ValueError("repository target kind must be function, class, or module")
        if self.kind != "module" and (
            not self.symbol
            or self.start_line is None
            or self.end_line is None
            or not 1 <= self.start_line <= self.end_line
        ):
            raise ValueError("function and class targets require a symbol and valid source range")


@dataclass(frozen=True)
class TargetSource:
    """Validated source and top-level definitions of one Python file."""

    path: Path
    source: str
    definitions: tuple[str, ...]
    repository: RepositoryContext | None = None


def load_target(path: str | Path) -> TargetSource:
    """Validate and read one UTF-8 Python file without importing or executing it."""

    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise TargetValidationError("Target must be a path to one Python file.")

    candidate = Path(path).expanduser()
    if candidate.suffix.lower() != ".py":
        raise TargetValidationError(f"Target must be a .py file: {candidate}")

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise TargetValidationError(f"Target does not exist: {candidate}") from exc
    except OSError as exc:
        raise TargetValidationError(f"Cannot access target {candidate}: {exc}") from exc

    if not resolved.is_file():
        raise TargetValidationError(f"Target is not a regular file: {candidate}")

    try:
        source = resolved.read_text(encoding="utf-8-sig")
    except UnicodeError as exc:
        raise TargetValidationError(f"Target is not valid UTF-8: {resolved}") from exc
    except OSError as exc:
        raise TargetValidationError(f"Cannot read target {resolved}: {exc}") from exc

    try:
        tree = ast.parse(source, filename=str(resolved))
    except SyntaxError as exc:
        raise TargetValidationError(
            f"Target has invalid Python syntax at line {exc.lineno}: {exc.msg}"
        ) from exc

    if not tree.body:
        raise TargetValidationError(f"Target contains no Python statements: {resolved}")

    definitions = tuple(
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )
    return TargetSource(path=resolved, source=source, definitions=definitions)
