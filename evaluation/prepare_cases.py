"""Check out and verify the buggy/fixed version pairs listed in cases.json.

For each case this script:

1. clones each repository once into ``<workspace>/repos/<name>`` (shared by its cases);
2. creates detached worktrees ``buggy/`` and ``fixed/`` at the recorded commits;
3. creates one virtual environment ``venv/`` with the case's pinned packages
   (the target is imported from a checkout through PYTHONPATH, not installed,
   so the same environment serves both versions);
4. verifies the pair: the reference (bug-revealing) tests from the fixed commit
   must pass on ``fixed/`` and fail on ``buggy/``. The reference test files are
   copied into ``buggy/`` only for this check and restored afterwards, so both
   checkouts end clean. The result is saved to ``verification.json``.

The reference tests and the fix patch are for verification only; they must
never be shown to TestSprig or the baseline (see ``excluded_from_context``).

Usage, from the repository root:

    python evaluation/prepare_cases.py                 # every case
    python evaluation/prepare_cases.py --case tqdm-1   # one case
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "evaluation" / "cases.json"
DEFAULT_WORKSPACE = ROOT / "runs" / "benchmark"  # runs/ is Git-ignored
VERSIONS = ("buggy", "fixed")
REFERENCE_TIMEOUT_SECONDS = 300


def load_cases(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"{path}: unsupported schema_version")
    cases = data["cases"]
    ids = [case["id"] for case in cases]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path}: case ids must be unique")
    return cases


def venv_python(venv: str | Path) -> Path:
    """Absolute path of a virtual environment's interpreter, e.g. for run_tests(python_executable=...).

    The path is made absolute but not resolved: a venv's python is often a symlink
    to the base interpreter, and following it would lose the venv's packages.
    For a prepared case: venv_python(<workspace>/<case id>/venv).
    """
    venv = Path(os.path.abspath(venv))
    return venv / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")


def case_env(checkout: Path, case: dict) -> dict[str, str]:
    """Environment for running code from one checkout of a case."""
    env = os.environ.copy()
    for name in ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(name, None)
    env["PYTHONPATH"] = os.pathsep.join(
        str(checkout / entry) for entry in case["environment"].get("python_path", ["."])
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # keep the checkout clean
    return env


def _run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    print("+", " ".join(str(part) for part in command), flush=True)
    return subprocess.run(command, check=True, **kwargs)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def checkout_versions(case: dict, case_dir: Path) -> None:
    name = case["repository"].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    repo = case_dir.parent / "repos" / name
    if not repo.is_dir():
        _run(["git", "clone", "--quiet", "--no-checkout", "--filter=blob:none", case["repository"], str(repo)])
    for version in VERSIONS:
        commit = case[f"{version}_commit"]
        worktree = case_dir / version
        if not worktree.is_dir():
            _run(["git", "-C", str(repo), "worktree", "add", "--quiet", "--detach", str(worktree), commit])
        if _git(worktree, "rev-parse", "HEAD") != commit:
            raise RuntimeError(f"{worktree} is not at {commit}")
        if _git(worktree, "status", "--porcelain", "--untracked-files=no"):
            raise RuntimeError(f"{worktree} has modified tracked files")


def create_environment(case: dict, case_dir: Path, python: str) -> Path:
    wanted = case["environment"]["python"]
    actual = subprocess.run(
        [python, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    if actual != wanted:
        raise RuntimeError(f"{case['id']} needs Python {wanted}, but {python} is {actual}; pass --python")
    venv = case_dir / "venv"
    if not venv_python(venv).is_file():
        _run([python, "-m", "venv", str(venv)])
        _run([str(venv_python(venv)), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *case["environment"]["packages"]])
    return venv_python(venv)


def verify(case: dict, case_dir: Path, python: Path) -> dict:
    """Run the reference tests on both versions; the bug reproduces if fixed passes and buggy fails."""
    reference = case["reference_tests"]
    buggy = case_dir / "buggy"
    outcomes = {}
    _git(buggy, "checkout", case["fixed_commit"], "--", *reference["files"])
    try:
        for version in VERSIONS:
            checkout = case_dir / version
            command = [
                str(python), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:warnings",
                "-c", os.devnull, f"--rootdir={checkout}", *reference["node_ids"],
            ]
            try:
                completed = subprocess.run(
                    command, cwd=checkout, env=case_env(checkout, case), capture_output=True,
                    text=True, errors="replace", timeout=REFERENCE_TIMEOUT_SECONDS,
                )
                exit_code, output = completed.returncode, completed.stdout + completed.stderr
            except subprocess.TimeoutExpired:
                exit_code, output = None, f"timed out after {REFERENCE_TIMEOUT_SECONDS} seconds"
            outcomes[version] = {"exit_code": exit_code, "output_tail": output[-4000:]}
    finally:
        _git(buggy, "checkout", "HEAD", "--", *reference["files"])

    # pytest exit 1 means tests ran and failed; other codes mean the tests could not run.
    reproduced = outcomes["fixed"]["exit_code"] == 0 and outcomes["buggy"]["exit_code"] == 1
    record = {"case_id": case["id"], "reproduced": reproduced, **outcomes}
    (case_dir / "verification.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--case", action="append", dest="case_ids", help="case id; repeatable")
    parser.add_argument("--python", default=sys.executable, help="interpreter used to create case environments")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    if args.case_ids:
        unknown = set(args.case_ids) - {case["id"] for case in cases}
        if unknown:
            parser.error(f"unknown case id(s): {', '.join(sorted(unknown))}")
        cases = [case for case in cases if case["id"] in args.case_ids]

    failed = []
    for case in cases:
        case_dir = args.workspace.resolve() / case["id"]
        case_dir.mkdir(parents=True, exist_ok=True)
        try:
            checkout_versions(case, case_dir)
            python = create_environment(case, case_dir, args.python)
            record = verify(case, case_dir, python)
        except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            print(f"{case['id']}: setup failed: {exc}", file=sys.stderr)
            failed.append(case["id"])
            continue
        status = "reproduced" if record["reproduced"] else "NOT reproduced"
        print(f"{case['id']}: {status} (fixed exit {record['fixed']['exit_code']}, "
              f"buggy exit {record['buggy']['exit_code']}) -> {case_dir}")
        if not record["reproduced"]:
            failed.append(case["id"])

    if failed:
        print(f"Failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
