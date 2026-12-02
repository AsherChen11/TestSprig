"""Compare TestSprig and the one-shot baseline on prepared benchmark cases."""

import argparse
import ast
import csv
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.prepare_cases import DEFAULT_CASES, DEFAULT_WORKSPACE, load_cases, venv_python
from evaluation.run_baseline import TEST_TIMEOUT_SECONDS, run_baseline
from testsprig.agent import run_agent
from testsprig.contracts import RunConfig, TestStatus, to_jsonable
from testsprig.coverage_report import read_coverage
from testsprig.llm_client import generate_tests, load_model_config
from testsprig.results import save_attempt, save_result
from testsprig.target import load_repository_target
from testsprig.test_runner import run_tests


def save(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def check_version(root, commit):
    for args, expected in [(["rev-parse", "HEAD"], commit), (["status", "--porcelain"], "")]:
        value = subprocess.check_output(["git", "-C", root, *args], text=True).strip()
        if value != expected:
            raise ValueError(f"Expected a clean checkout at {commit} in {root}: {value}")


def target_at(case, root, *, module_only=False):
    spec = case["target"]
    path = Path(spec["file"]).relative_to(case["environment"]["python_path"][0])
    parts = path.with_suffix("").parts
    module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    target = load_repository_target(
        repo_root=root, module_path=module, symbol=None if module_only else spec["symbol"],
        excluded_test_paths=tuple(case["excluded_from_context"]),
    )
    if target.path != root / spec["file"]:
        raise ValueError(f"Resolved unexpected module: {target.path}")
    return target


def mutants(target, limit):
    """Replace one explicit non-None return expression, in source order, per mutant."""
    lines = target.source.encode().splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    context = target.repository
    first = context.start_line or 1
    last = context.end_line or len(lines)
    returns = sorted((n for n in ast.walk(ast.parse(target.source))
                      if isinstance(n, ast.Return) and n.value is not None
                      and first <= n.lineno <= last
                      and not (isinstance(n.value, ast.Constant) and n.value.value is None)),
                     key=lambda n: (n.lineno, n.col_offset))
    source = target.source.encode()
    for node in returns[:limit]:
        expr = node.value
        start = offsets[expr.lineno - 1] + expr.col_offset
        end = offsets[expr.end_lineno - 1] + expr.end_col_offset
        yield node.lineno, source[:start] + b"None" + source[end:]


def replay(target, code, directory, runner):
    directory.mkdir()
    report = directory / "pytest.xml"
    result = runner(target=target, test_code=code, attempt_dir=directory,
                    timeout_seconds=TEST_TIMEOUT_SECONDS, junit_xml=report)
    if result.test_path.read_bytes() != code.encode():
        raise ValueError(f"Suite changed during replay in {directory}")
    status = result.status.value
    if result.status == TestStatus.PASSED:
        cases = ElementTree.parse(report).findall(".//testcase")
        if not cases:
            status = "no_tests"
        elif all(case.find("skipped") is not None for case in cases):
            status = "all_skipped"
    save(directory / "execution.json", {**to_jsonable(result), "scored_status": status})
    return result, status


def mutation_results(case, fixed, code, directory, runner, limit):
    records = []
    variants = list(mutants(fixed, limit))
    if variants:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "fixed"
            shutil.copytree(fixed.repository.repo_root, root, ignore=shutil.ignore_patterns(".git", "__pycache__"))
            target = target_at(case, root)
            _, control_status = replay(target, code, directory / "mutation-control", runner)
            if control_status != TestStatus.PASSED.value:
                return [], "unmodified scratch checkout did not pass"
            for i, (line, source) in enumerate(variants):
                target.path.write_bytes(source)
                _, status = replay(target, code, directory / f"mutant-{i}", runner)
                records.append({"line": line, "status": status})
    return records, None if variants else "no selected mutants"


def evaluate_case(case, prepared, out, model, limit, generate=generate_tests):
    roots = {v: prepared / v for v in ("fixed", "buggy")}
    for version, root in roots.items():
        check_version(root, case[f"{version}_commit"])
    verification = json.loads((prepared / "verification.json").read_text())
    if verification["case_id"] != case["id"] or verification["reproduced"] is not True:
        raise ValueError(f"Unverified benchmark pair: {case['id']}")
    fixed = target_at(case, roots["fixed"])
    buggy = target_at(case, roots["buggy"], module_only=True)
    interpreter = venv_python(prepared / "venv")
    if not interpreter.is_file():
        raise ValueError(f"Missing case interpreter: {interpreter}")
    runner = partial(run_tests, python_executable=interpreter)
    common = dict(target=fixed, generate=generate, runner=runner, coverage_reader=read_coverage,
                  attempt_writer=save_attempt, result_writer=save_result)
    initial_prompt = None
    rows = []
    for method in ("baseline", "testsprig"):
        directory = out / method
        directory.mkdir()
        if method == "baseline":
            result = run_baseline(model=model, run_dir=directory, **common)
            initial_prompt = result.attempts[0].prompt
        else:
            config = RunConfig(model=model, max_revisions=2, test_timeout_seconds=TEST_TIMEOUT_SECONDS)
            result = run_agent(config=config, run_dir=directory, **common)
            if initial_prompt != result.attempts[0].prompt:
                raise ValueError("Initial prompts differed between methods")
        index = result.final_suite_attempt_index
        encoded = to_jsonable(result)
        row = dict(case=case["id"], method=method, selected_attempt=index,
                   stop=result.stopping_reason.value, fixed=None, buggy=None, coverage=None,
                   coverage_unavailable_reason="no selected suite", detection="no_candidate",
                   mutations=[], mutation_unavailable_reason="requires passing fixed suite",
                   generation_seconds=sum(a.generation.elapsed_seconds for a in result.attempts),
                   pipeline_seconds=result.elapsed_seconds,
                   **{k: encoded[k] for k in ("api_calls", "input_tokens", "output_tokens")})
        if index is not None:
            suite = result.attempts[index].execution.test_path.read_bytes()
            code = suite.decode("utf-8")
            row["suite_sha256"] = hashlib.sha256(suite).hexdigest()
            for version, target in [("fixed", fixed), ("buggy", buggy)]:
                execution, status = replay(target, code, directory / version, runner)
                row[version] = status
                if version == "fixed":
                    coverage = read_coverage(target=target, execution=execution)
                    row.update(coverage=coverage.percent, coverage_unavailable_reason=coverage.unavailable_reason)
            if row["fixed"] == TestStatus.PASSED.value:
                if row["buggy"] == TestStatus.FAILED.value:
                    row["detection"] = "pending_review"
                records, reason = mutation_results(case, fixed, code, directory, runner, limit)
                row.update(mutations=records, mutation_unavailable_reason=reason)
        for version, root in roots.items():
            check_version(root, case[f"{version}_commit"])
        rows.append(row)
        save(directory / "metrics.json", row)
    return rows


def summarize(out):
    rows = [json.loads(p.read_text()) for p in sorted(out.glob("*/*/metrics.json"))]
    if not rows:
        raise ValueError(f"No case metrics found in {out}")
    settings_path = out / "settings.json"
    if settings_path.exists():
        cases = json.loads(settings_path.read_text())["cases"]
        expected = {(case["id"], method) for case in cases for method in ("baseline", "testsprig")}
        if {(row["case"], row["method"]) for row in rows} != expected:
            raise ValueError("Evaluation is incomplete: missing case or method metrics")
    reviews_path = out / "reviews.json"
    reviews = json.loads(reviews_path.read_text()) if reviews_path.exists() else {}
    summaries = []
    case_rows = []
    for method in ("baseline", "testsprig"):
        group = [r for r in rows if r["method"] == method]
        detected = pending = 0
        for row in group:
            decision = row["detection"]
            evidence = ""
            if row["detection"] == "pending_review":
                review = reviews.get(row["case"], {}).get(method)
                if review is None:
                    pending += 1
                elif (review.get("suite_sha256") != row["suite_sha256"] or
                      type(review.get("confirmed")) is not bool or not review.get("evidence")):
                    raise ValueError(f"Invalid review for {row['case']}/{method}")
                else:
                    detected += review["confirmed"]
                    decision = "confirmed" if review["confirmed"] else "rejected"
                    evidence = review["evidence"]
            statuses = [m["status"] for m in row["mutations"]]
            case_rows.append({
                **{k: row.get(k) for k in ("case", "method", "selected_attempt", "stop", "fixed",
                                            "buggy", "coverage", "coverage_unavailable_reason",
                                            "generation_seconds", "pipeline_seconds", "api_calls",
                                            "input_tokens", "output_tokens", "suite_sha256")},
                "mutants_killed": statuses.count("failed"),
                "mutants_measured": statuses.count("failed") + statuses.count("passed"),
                "detection": decision, "review_evidence": evidence,
            })
        mutations = [m["status"] for r in group for m in r["mutations"]]
        def ratio(n, d):
            return n / d if d else None
        measured = mutations.count("passed") + mutations.count("failed")
        executable = sum(r["fixed"] in ("passed", "failed") for r in group)
        summary = dict(method=method, cases=len(group), executable=executable,
                       executable_rate=ratio(executable, len(group)), confirmed=detected,
                       pending_review=pending, confirmed_detection_rate=ratio(detected, len(group)),
                       mutants_selected=len(mutations), mutants_measured=measured,
                       mutants_killed=mutations.count("failed"),
                       mutation_score=ratio(mutations.count("failed"), measured))
        for name in ("coverage", "generation_seconds", "pipeline_seconds", "api_calls",
                     "input_tokens", "output_tokens"):
            values = [r[name] for r in group if r[name] is not None]
            summary[name + "_cases"] = len(values)
            summary[name + "_mean"] = ratio(sum(values), len(values))
        summaries.append(summary)
    case_rows.sort(key=lambda row: (row["case"], row["method"]))
    for filename, table in [("summary.csv", summaries), ("case_results.csv", case_rows)]:
        with (out / filename).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=table[0])
            writer.writeheader()
            writer.writerows(table)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "runs/evaluation")
    parser.add_argument("--case", action="append", dest="ids")
    parser.add_argument("--max-mutants", type=int, default=5)
    parser.add_argument("--summarize", type=Path, metavar="RUN")
    args = parser.parse_args(argv)
    if args.summarize:
        summarize(args.summarize)
        return 0
    cases = load_cases(args.cases)
    if args.ids:
        if set(args.ids) - {c["id"] for c in cases}:
            parser.error("unknown case ID")
        cases = [c for c in cases if c["id"] in args.ids]
    if args.max_mutants < 0:
        parser.error("--max-mutants must be nonnegative")
    model = load_model_config()
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        parser.error("OPENAI_API_KEY is required for a live evaluation")
    out = args.output_dir.resolve() / uuid4().hex
    for case in cases:
        for version in ("fixed", "buggy"):
            if out.is_relative_to((args.workspace / case["id"] / version).resolve()):
                parser.error("choose an output directory outside the benchmark checkouts")
    out.mkdir(parents=True)
    print(f"Evaluation directory: {out}", flush=True)
    save(out / "settings.json", dict(cases=cases, model=to_jsonable(model),
                                     max_mutants=args.max_mutants, timeout_seconds=TEST_TIMEOUT_SECONDS))
    for case in cases:
        directory = out / case["id"]
        directory.mkdir()
        evaluate_case(case, args.workspace.resolve() / case["id"], directory, model, args.max_mutants)
    summarize(out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Evaluation failed: {exc}")
