"""Tests for standalone and repository target loading."""

from pathlib import Path

import pytest

from testsprig.target import TargetValidationError, load_target, load_repository_target, load_dotted_repository_target


def test_load_valid_file_discovers_top_level_definitions(tmp_path: Path) -> None:
    target_file = tmp_path / "sample.py"
    source = "def helper():\n    pass\n\nasync def fetch():\n    pass\n\nclass Widget:\n    pass\n"
    target_file.write_text(source, encoding="utf-8")

    target = load_target(target_file)

    assert target.path == target_file.resolve()
    assert target.source == source
    assert target.definitions == ("helper", "fetch", "Widget")
    assert target.repository is None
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


# P1 repository tests
@pytest.fixture(params=["flat", "src"])
def repository(tmp_path: Path, request):
    repo = tmp_path / "repo"
    import_root = repo if request.param == "flat" else repo / "src"
    package = import_root / "mypackage"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    source = (
        "import math\n"
        "from .helpers import validate\n\n"
        "def square(x):\n    return x * x\n\n"
        "@staticmethod\n"
        "def calculate(x: int) -> float:\n    validate(x)\n    return math.sqrt(square(x))\n\n"
        "async def fetch(url):\n    return url\n\n"
        "class Widget:\n    def __init__(self, size=10):\n        self.size = size\n\n"
        "class Empty:\n    pass\n\n"
        "def unrelated():\n    pass\n"
    )
    module = package / "sorting.py"
    module.write_text(source, encoding="utf-8")
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_sorting.py").write_text("from mypackage.sorting import calculate\n", encoding="utf-8")
    (tests / "test_bug.py").write_text("from mypackage.sorting import calculate\n# regression\n", encoding="utf-8")
    (tests / "test_database.py").write_text("def test_database():\n    pass\n", encoding="utf-8")
    return repo, import_root, module


def test_repository_function(repository):
    repo, import_root, module = repository
    source = module.read_text(encoding="utf-8")
    target = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol="calculate")
    context = target.repository

    assert context is not None
    assert target.path == module.resolve()
    assert target.source == source
    assert target.definitions == ("square", "calculate", "fetch", "Widget", "Empty", "unrelated")
    assert context.repo_root == repo.resolve()
    assert context.import_root == import_root.resolve()
    assert context.module_path == "mypackage.sorting"
    assert context.kind == "function"
    assert context.symbol == "calculate"
    assert context.signature == "def calculate(x: int) -> float"
    assert (context.start_line, context.end_line) == (7, 10)
    assert module.read_text(encoding="utf-8") == source


def test_repository_async_function(repository):
    repo, _, _ = repository
    context = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol="fetch").repository
    assert context is not None
    assert context.kind == "function"
    assert context.signature == "async def fetch(url)"


@pytest.mark.parametrize("symbol, signature", [("Widget", "def __init__(self, size=10)"), ("Empty", None)])
def test_repository_class(repository, symbol, signature):
    repo, _, _ = repository
    context = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol=symbol).repository
    assert context is not None
    assert context.kind == "class"
    assert context.symbol == symbol
    assert context.signature == signature
    assert context.start_line is not None
    assert context.end_line >= context.start_line


def test_repository_module(repository):
    repo, _, module = repository
    target = load_repository_target(repo_root=repo, module_path="mypackage.sorting")
    assert target.path == module.resolve()
    assert target.repository is not None
    assert target.repository.kind == "module"
    assert target.repository.symbol is None
    assert target.repository.signature is None
    assert target.repository.start_line is None
    assert target.repository.end_line is None


def test_repository_empty_package(repository):
    repo, _, module = repository
    target = load_repository_target(repo_root=repo, module_path="mypackage")
    assert target.path == module.parent / "__init__.py"
    assert target.source == ""
    assert target.definitions == ()
    assert target.repository is not None
    assert target.repository.kind == "module"


def test_repository_dependency_context(repository):
    repo, _, _ = repository
    context = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol="calculate").repository
    assert context is not None
    assert "import math" in context.dependency_context
    assert "from .helpers import validate" in context.dependency_context
    assert "def square(x):\n    return x * x" in context.dependency_context
    assert not any("def unrelated" in item for item in context.dependency_context)


def test_repository_existing_test_context(repository):
    repo, _, _ = repository
    context = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol="calculate").repository
    assert context is not None
    assert len(context.existing_test_context) == 2
    assert any("test_sorting.py" in item for item in context.existing_test_context)
    assert any("test_bug.py" in item for item in context.existing_test_context)
    assert not any("test_database.py" in item for item in context.existing_test_context)


@pytest.mark.parametrize("absolute", [False, True])
def test_repository_excludes_existing_tests(repository, absolute):
    repo, _, _ = repository
    excluded = Path("tests/test_bug.py")
    if absolute:
        excluded = repo / excluded
    context = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol="calculate", excluded_test_paths=(excluded,)).repository
    assert context is not None
    assert len(context.existing_test_context) == 1
    assert "test_sorting.py" in context.existing_test_context[0]
    assert "regression" not in context.existing_test_context[0]


@pytest.mark.parametrize("name", ["", "mypackage..sorting", "mypackage/sorting", "mypackage.sorting.bad-name"])
def test_repository_rejects_invalid_target(repository, name):
    repo, _, _ = repository
    with pytest.raises(TargetValidationError):
        load_repository_target(repo_root=repo, module_path=name)


def test_repository_rejects_missing_module(repository):
    repo, _, _ = repository
    with pytest.raises(TargetValidationError, match="Repository target not found"):
        load_repository_target(repo_root=repo, module_path="missing_package.missing_module")


def test_repository_rejects_missing_symbol(repository):
    repo, _, _ = repository
    with pytest.raises(TargetValidationError, match="Target definition not found"):
        load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol="missing")


def test_repository_rejects_missing_directory(tmp_path):
    with pytest.raises(TargetValidationError, match="Repository does not exist"):
        load_repository_target(repo_root=tmp_path / "missing", module_path="mypackage")


def test_repository_rejects_file_as_root(tmp_path):
    path = tmp_path / "file.py"
    path.write_text("", encoding="utf-8")
    with pytest.raises(TargetValidationError, match="Repository is not a directory"):
        load_repository_target(repo_root=path, module_path="mypackage")


def test_repository_does_not_execute_source(tmp_path):
    module = tmp_path / "danger.py"
    module.write_text("raise RuntimeError('must not execute')\n\ndef f():\n    pass\n", encoding="utf-8")
    target = load_repository_target(repo_root=tmp_path, module_path="danger", symbol="f")
    assert target.repository is not None
    assert target.repository.symbol == "f"


@pytest.mark.parametrize("symbol, signature, line_range", [
    ("RRCache.popitem", "def popitem(cls)", (2, 4)),
    ("RRCache.fetch", "async def fetch(self, key: str) -> str", (6, 7)),
])
def test_repository_method(repository, symbol, signature, line_range):
    repo, import_root, module = repository
    source = (
        "class RRCache:\n"
        "    @classmethod\n"
        "    def popitem(cls):\n"
        "        return None\n\n"
        "    async def fetch(self, key: str) -> str:\n"
        "        return key\n"
    )
    module.write_text(source, encoding="utf-8")
    target = load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol=symbol)
    context = target.repository
    assert context is not None
    assert context.kind == "function"
    assert context.symbol == symbol
    assert context.signature == signature
    assert (context.start_line, context.end_line) == line_range
    assert context.import_root == import_root.resolve()
    assert target.path == module.resolve()
    assert target.source == source
    assert module.read_text(encoding="utf-8") == source
    assert load_dotted_repository_target(repo_root=repo, target=f"mypackage.sorting.{symbol}") == target


@pytest.mark.parametrize("symbol", ["Widget.missing", "calculate.missing", "Missing.method"])
def test_repository_rejects_missing_method(repository, symbol):
    repo, _, _ = repository
    with pytest.raises(TargetValidationError, match="Target definition not found"):
        load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol=symbol)


@pytest.mark.parametrize("symbol", ["", "Widget..method", "Widget.bad-name", "Widget.class"])
def test_repository_rejects_invalid_symbol(repository, symbol):
    repo, _, _ = repository
    with pytest.raises(TargetValidationError):
        load_repository_target(repo_root=repo, module_path="mypackage.sorting", symbol=symbol)


def test_repository_method_excludes_regression_test(repository):
    repo, _, _ = repository
    tests = repo / "tests"
    (tests / "test_constructor.py").write_text("Widget(size=5)\n", encoding="utf-8")
    (tests / "test_constructor_bug.py").write_text("Widget(size=-1)\n# regression\n", encoding="utf-8")
    target = load_repository_target(
        repo_root=repo, module_path="mypackage.sorting", symbol="Widget.__init__",
        excluded_test_paths=("tests/test_constructor_bug.py",),
    )
    assert target.repository is not None
    assert any("test_constructor.py" in item for item in target.repository.existing_test_context)
    assert not any("test_constructor_bug.py" in item for item in target.repository.existing_test_context)
