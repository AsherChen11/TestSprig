"""Shared target context and standalone Python source loading."""

from __future__ import annotations

import ast
from keyword import iskeyword
from dataclasses import dataclass, replace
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


def _load_file(path: str | Path, allow_empty: bool = False) -> TargetSource:
    """Validate and read a Python source file."""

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

    if not tree.body and not allow_empty:
        raise TargetValidationError(f"Target contains no Python statements: {resolved}")

    definitions = tuple(
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )

    return TargetSource(path=resolved, source=source, definitions=definitions)


def load_target(path: str | Path) -> TargetSource:
    """Validate and read one UTF-8 Python file without importing or executing it."""
    return _load_file(path)


def _resolve_repository(repo_root: str | Path) -> Path:
    """Validate and resolve the repository root directory."""

    if not isinstance(repo_root, (str, Path)) or not str(repo_root).strip():
        raise TargetValidationError("Repository must be a directory path.")

    candidate = Path(repo_root).expanduser()

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise TargetValidationError(f"Repository does not exist: {candidate}") from exc
    except OSError as exc:
        raise TargetValidationError(f"Cannot access repository {candidate}: {exc}") from exc

    if not resolved.is_dir():
        raise TargetValidationError(f"Repository is not a directory: {candidate}")

    return resolved


def _resolve_module(repo_root: Path, module_path: str) -> tuple[Path, Path] | None:
    """Resolve a Python module in a flat or src repository layout."""

    parts = module_path.split(".")

    if not all(part.isidentifier() and not iskeyword(part) for part in parts):
        return None

    for import_root in (repo_root, repo_root / "src"):
        module = import_root.joinpath(*parts)

        candidates = (
            module / "__init__.py",
            module.with_suffix(".py"),
        )

        for candidate in candidates:
            if candidate.is_file():
                resolved = candidate.resolve()

                if not resolved.is_relative_to(repo_root):
                    raise TargetValidationError(f"Module is outside the repository: {resolved}")

                return resolved, import_root.resolve()

    return None


def _resolve_definition(
    tree: ast.Module, symbol: str
) -> ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef:
    """Resolve a top-level definition or a qualified class member."""

    parts = symbol.split(".")
    body = tree.body
    for index, part in enumerate(parts):
        node = next((item for item in reversed(body)
                     if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                     and item.name == part), None)
        if node is None:
            break
        if index == len(parts) - 1:
            return node
        if not isinstance(node, ast.ClassDef):
            break
        body = node.body

    raise TargetValidationError(f"Target definition not found: {symbol}")


def _extract_signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
) -> str | None:
    """Extract the signature of a function or class constructor."""

    if isinstance(node, ast.ClassDef):
        for member in node.body:
            if isinstance(member, ast.FunctionDef) and member.name == "__init__":
                return _extract_signature(member)
        return None

    parameters = ast.unparse(node.args)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"

    signature = f"{prefix} {node.name}({parameters})"

    if node.returns is not None:
        signature += f" -> {ast.unparse(node.returns)}"

    return signature


def _extract_source_range(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
) -> tuple[int, int]:
    """Extract the source line range, including decorators."""

    start_line = node.lineno
    end_line = node.end_lineno

    if node.decorator_list:
        start_line = min(decorator.lineno for decorator in node.decorator_list)

    if end_line is None:
        raise TargetValidationError(f"Cannot determine source range: {node.name}")

    return start_line, end_line


def _collect_dependencies(
    tree: ast.Module,
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | None
) -> tuple[str, ...]:
    """Collect imports and directly referenced top-level definitions."""

    dependencies = []

    # Collect top-level import statements.
    for item in tree.body:
        if isinstance(item, (ast.Import, ast.ImportFrom)):
            dependencies.append(ast.unparse(item))

    # Module targets already include all top-level definitions.
    if node is None:
        return tuple(dependencies)

    # Collect names referenced by the selected target.
    referenced_names = {
        item.id
        for item in ast.walk(node)
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)
    }

    # Collect referenced helper functions and classes.
    for item in tree.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if item is not node and item.name in referenced_names:
                dependencies.append(ast.unparse(item))

    return tuple(dependencies)


def _collect_existing_tests(
    repo_root: Path,
    module_path: str,
    symbol: str | None,
    excluded_test_paths: tuple[str | Path, ...] = ()
) -> tuple[str, ...]:
    """Collect existing tests related to the selected target."""

    excluded = {
        (repo_root / path).resolve()
        for path in excluded_test_paths
    }

    module_name = module_path.split(".")[-1]
    symbol_names = symbol.split(".") if symbol is not None else []
    existing_tests = []

    for path in sorted(repo_root.rglob("*.py")):
        if not (path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue

        resolved = path.resolve()

        if not resolved.is_relative_to(repo_root) or resolved in excluded:
            continue

        relative = resolved.relative_to(repo_root)

        if any(part.startswith(".") or part in ("venv", "__pycache__", "build", "dist", "site-packages") for part in relative.parts):
            continue

        try:
            source = resolved.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue

        if (
            module_path in source
            or module_name in source
            or module_name in path.stem
            or any(name in source for name in symbol_names)
        ):
            existing_tests.append(f"# File: {relative}\n{source}")

    return tuple(existing_tests)


def _validate_dotted_name(value: str, label: str) -> str:
    """Validate a dotted Python module or symbol name."""
    if not isinstance(value, str) or not value.strip():
        raise TargetValidationError(f"{label} must be a nonempty string.")
    value = value.strip()
    if not all(part.isidentifier() and not iskeyword(part) for part in value.split(".")):
        raise TargetValidationError(f"Invalid {label.lower()}: {value}")
    return value


def load_repository_target(
    *, repo_root: str | Path, module_path: str, symbol: str | None = None,
    excluded_test_paths: tuple[str | Path, ...] = ()
) -> TargetSource:
    """Load a module, function, class, or qualified method without executing it."""

    repo_root = _resolve_repository(repo_root)
    module_path = _validate_dotted_name(module_path, "Repository module path")
    if symbol is not None:
        symbol = _validate_dotted_name(symbol, "Repository symbol")

    kind = "module"
    resolved = _resolve_module(repo_root, module_path)
    if resolved is None:
        raise TargetValidationError(f"Repository target not found: {module_path}")

    path, import_root = resolved
    loaded = _load_file(path, allow_empty=True)
    tree = ast.parse(loaded.source, filename=str(path))

    node = None
    start_line = None
    end_line = None
    signature = None

    # Resolve the selected function or class.
    if symbol is not None:
        node = _resolve_definition(tree, symbol)
        kind = "class" if isinstance(node, ast.ClassDef) else "function"
        start_line, end_line = _extract_source_range(node)
        signature = _extract_signature(node)

    # Collect repository context.
    dependency_context = _collect_dependencies(tree, node)
    existing_test_context = _collect_existing_tests(repo_root, module_path, symbol, excluded_test_paths)

    repository = RepositoryContext(
        repo_root=repo_root,
        import_root=import_root,
        module_path=module_path,
        kind=kind,
        symbol=symbol,
        start_line=start_line,
        end_line=end_line,
        signature=signature,
        dependency_context=dependency_context,
        existing_test_context=existing_test_context,
    )

    return replace(loaded, repository=repository)


def load_dotted_repository_target(
    *, repo_root: str | Path, target: str,
    excluded_test_paths: tuple[str | Path, ...] = ()
) -> TargetSource:
    """Resolve the CLI's combined dotted target using the longest module prefix."""
    repo_root = _resolve_repository(repo_root)
    target = _validate_dotted_name(target, "Repository target")
    parts = target.split(".")
    for count in range(len(parts), 0, -1):
        module_path = ".".join(parts[:count])
        if _resolve_module(repo_root, module_path) is not None:
            return load_repository_target(
                repo_root=repo_root, module_path=module_path,
                symbol=".".join(parts[count:]) or None,
                excluded_test_paths=excluded_test_paths,
            )
    raise TargetValidationError(f"Repository target not found: {target}")