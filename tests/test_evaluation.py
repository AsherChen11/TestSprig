import csv

import pytest

from evaluation.run_evaluation import mutants, replay, save, summarize
from testsprig.target import load_repository_target, load_target
from testsprig.test_runner import run_tests


def test_mutation_plan_handles_utf8_multiline_returns_and_method_range(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("class Cache:\n    def get(self):\n        é = 2; return (é +\n                       1)\n\ndef other():\n    return 42\n", encoding="utf-8")
    target = load_repository_target(repo_root=tmp_path, module_path="example", symbol="Cache.get")
    [(line, source)] = mutants(target, 5)
    assert line == 3
    assert "é = 2; return (None)" in source.decode()
    assert b"return 42" in source
    compile(source, str(path), "exec")


def test_review_and_metric_denominators(tmp_path):
    directory = tmp_path / "example" / "baseline"
    directory.mkdir(parents=True)
    row = dict(case="example", method="baseline", detection="pending_review", suite_sha256="abc",
               fixed="passed", mutations=[{"status": "timeout"}], coverage=0,
               generation_seconds=1, pipeline_seconds=3, api_calls=1, input_tokens=None,
               output_tokens=4)
    save(directory / "metrics.json", row)

    def summary():
        summarize(tmp_path)
        with (tmp_path / "summary.csv").open() as stream:
            return next(csv.DictReader(stream))

    current = summary()
    assert current["pending_review"] == "1" and current["confirmed"] == "0"
    assert current["mutation_score"] == "" and current["mutants_selected"] == "1"
    assert float(current["coverage_mean"]) == 0 and current["input_tokens_cases"] == "0"
    review = dict(suite_sha256="abc", confirmed=True, evidence="test_get: incorrect target result")
    save(tmp_path / "reviews.json", {"example": {"baseline": review}})
    assert summary()["confirmed"] == "1"
    with (tmp_path / "case_results.csv").open() as stream:
        case_row, = csv.DictReader(stream)
    assert case_row["detection"] == "confirmed"
    assert case_row["review_evidence"] == review["evidence"]
    assert case_row["mutants_measured"] == "0"
    assert case_row["input_tokens"] == ""
    review["suite_sha256"] = "different"
    save(tmp_path / "reviews.json", {"example": {"baseline": review}})
    with pytest.raises(ValueError, match="Invalid review"):
        summary()


@pytest.mark.parametrize(("extra_test", "expected"), [
    ("", "all_skipped"),
    ("def test_runs(): assert True", "passed"),
])
def test_scoring_exit_zero_with_skips(tmp_path, extra_test, expected):
    path = tmp_path / "example.py"
    path.write_text("value = 1", encoding="utf-8")
    code = "import pytest\ndef test_optional(): pytest.skip('optional')\n" + extra_test
    execution, status = replay(load_target(path), code, tmp_path / "replay", run_tests)
    assert execution.exit_code == 0
    assert status == expected
