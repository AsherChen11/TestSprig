"""Save attempt and run results as JSON."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .contracts import AttemptResult, RunResult, to_jsonable


def save_attempt(*, attempt_dir: Path, attempt: AttemptResult) -> Path:
    """Write attempt.json and return its absolute path."""
    return _write_json(destination=attempt_dir / "attempt.json", value=attempt)


def save_result(*, run_dir: Path, result: RunResult) -> Path:
    """Write result.json and return its absolute path."""
    return _write_json(destination=run_dir / "result.json", value=result)


def _write_json(*, destination: Path, value: AttemptResult | RunResult) -> Path:
    if not destination.is_absolute():
        raise ValueError("Output directory must be an absolute pathlib.Path")
    content = json.dumps(to_jsonable(value), ensure_ascii=False, indent=2, allow_nan=False)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=destination.parent,
            prefix=f".{destination.name}.", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(content)
            temporary.flush()
            os.fsync(temporary.fileno())

        # link() publishes the finished file and fails if the destination exists,
        # including when another writer creates it while we're writing.
        os.link(temporary_path, destination)
        return destination
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
