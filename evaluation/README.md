# TestSprig evaluation

This directory holds the benchmark cases, the one-shot baseline and (workstream 5)
the evaluation runner. All commands run from the repository root with the
Python 3.12 environment described in the main README. Every generated file goes
under the Git-ignored `runs/` directory.

| File | Purpose |
| --- | --- |
| `cases.json` | Benchmark targets with buggy/fixed commits and environment setup |
| `prepare_cases.py` | Check out each version pair, create its environment and verify that the bug reproduces |
| `run_baseline.py` | One-shot baseline: one generation call with no execution feedback |
| `run_evaluation.py` | Runs both methods and computes metrics (workstream 5) |

## Benchmark cases

`cases.json` holds 36 buggy/fixed pairs from 15 open-source projects. 13 come
from [BugsInPy](https://github.com/soarsmu/BugsInPy); the other 23 are bug-fix
commits from the projects' own Git history, each with the regression test that
was added or changed in the fix. Every case meets these criteria:

- the bug is in one function or method, so the target is clear (when the fixed
  commit also changes other code, only reference tests that exercise the target
  are used);
- it is a bug, not a new feature: the reference test fails on the buggy commit
  with a wrong result or an exception raised in the target, not because it calls
  an API that the fix introduced;
- the correct behavior follows from the function's name, signature, docstring
  or documented conventions, so a test writer can derive it without the fix;
- the project runs on Python 3.12 with only pure-Python packages, and the
  reference tests pass on the fixed commit;
- no two cases share a target function.

| Project | Source | Cases | Targets |
| --- | --- | --- | --- |
| youtube-dl | BugsInPy | 10 | `match_str`, `unescapeHTML`, `unified_timestamp`, `str_to_int`, `urljoin`, `cli_bool_option`, `get_element_by_attribute`, `unified_strdate`, `uppercase_escape`, `url_basename` |
| tqdm | BugsInPy | 2 | `tenumerate` (pilot), `format_sizeof` |
| black | BugsInPy | 1 | `lib2to3_parse` |
| more-itertools | Git history | 3 | `interleave_evenly`, `numeric_range.__reversed__`, `split_after` |
| boltons | Git history | 3 | `singularize`, `bytes2human`, `split_iter` |
| click | Git history | 2 | `Command.collect_usage_pieces`, `Argument.make_metavar` |
| packaging | Git history | 2 | `Version.__init__`, `_validate_pre` |
| dateutil | Git history | 2 | `relativedelta.weeks`, `relativedelta.__init__` |
| pyparsing | Git history | 2 | `pyparsing_common.as_datetime`, `delimited_list` |
| tabulate | Git history | 2 | `tabulate`, `_format` |
| parse | Git history | 2 | `date_convert`, `findall` |
| toolz | Git history | 2 | `interpose`, `accumulate` |
| cachetools | Git history | 1 | `RRCache.popitem` |
| semver | Git history | 1 | `compare` |
| markdown | Git history | 1 | `TocTreeprocessor.run` |

`tqdm-1` is the pilot pair. Each case's `bug_note` in `cases.json` describes
the bug for the report. All 36 pairs were verified with `prepare_cases.py` on
macOS with Python 3.12.14. Add a case only after the script reports it as
reproduced.

### How the Git-history cases were selected

We scanned the history of 17 pure-Python projects (since 2016) for commits
whose message mentions a fix or bug and that change at most 14 lines inside one
function of one source file, plus at least one test file. The added or modified
test functions became the reference tests. Of 138 such commits, 92 reproduced
(reference tests pass on the fix, fail on its parent). We then kept up to three
per project after reviewing each diff and failure against the criteria above,
dropping new features, behavior that depends on the local machine (such as the
system time zone), and failures that only concern an error message's wording.
Reference tests that pass on both versions were removed from `node_ids`.

### `cases.json` fields

| Field | Meaning |
| --- | --- |
| `id` | Unique case name, also the workspace directory name |
| `pilot` | `true` for the single case to try before the full benchmark |
| `source` | `BugsInPy` with project and bug number, or `GitHub history` with project and the fix commit URL |
| `repository` | Git URL to clone |
| `buggy_commit`, `fixed_commit` | Full 40-character commit hashes |
| `target.file`, `target.symbol`, `target.kind` | Target path relative to the repository root, the function name (`Class.method` for a method; `null` for a module), and `function`, `method`, `class` or `module` |
| `environment.python` | Python `major.minor` version for the case environment |
| `environment.python_path` | Directories, relative to a checkout, that must be on `PYTHONPATH` to import the target |
| `environment.packages` | Pinned packages for the case environment. `pytest` and `coverage` are required because generated tests run there |
| `reference_tests.files`, `reference_tests.node_ids` | The bug-revealing tests from the fixed commit; used only to verify the pair |
| `excluded_from_context` | Repository files that must not appear in any generation prompt |
| `bug_note` | Short description for the report; never part of a prompt |

### Prepare and verify the version pairs

```bash
python evaluation/prepare_cases.py                  # all cases
python evaluation/prepare_cases.py --case tqdm-1    # the pilot only
```

Use `--python <interpreter>` if the current interpreter is not the case's
Python version, and `--workspace <dir>` to use a directory other than
`runs/benchmark`. The script is safe to rerun: it reuses existing clones,
checkouts and environments, checks that each checkout is still at its commit
with no modified tracked files, and verifies the pair again. It exits with 1 if
any case fails to set up or does not reproduce. The layout is:

```text
runs/benchmark/
├── repos/<project>/          # one clone per repository, shared by its cases
└── <case id>/
    ├── buggy/                # detached worktree at buggy_commit
    ├── fixed/                # detached worktree at fixed_commit
    ├── venv/                 # environment.packages; the target is not installed
    └── verification.json     # exit code and output tail for each version
```

To import the target, run the case's `venv` interpreter with `PYTHONPATH` set to
the `environment.python_path` entries inside `buggy/` or `fixed/`. The same
environment serves both versions. For the repository runner, pass the case
interpreter as `run_tests(..., python_executable=venv_python(<workspace>/<case id>/venv))`
using `venv_python` from `evaluation/prepare_cases.py`. It returns an absolute
path even for a relative workspace, and does not follow the venv's symlink to
the base interpreter, which would lose the case's packages. During verification the reference test files
are copied from the fixed commit into `buggy/` and restored right after, so
both checkouts are left clean.

### Rules for a fair bug-detection measurement

- Generate and revise tests against `fixed/` only.
- Resolve the target once per case with `load_repository_target` on the fixed
  checkout, passing `excluded_test_paths=tuple(case["excluded_from_context"])`,
  and give the same `TargetSource`, model settings and runner configuration to
  both methods. `module_path` is `target.file` relative to the first
  `environment.python_path` entry, without `.py` or a trailing `.__init__`
  (for example `src/cachetools/__init__.py` with `python_path` `["src"]` is
  `cachetools`). `symbol` is `target.symbol`; for kind `method` it is the
  qualified name such as `RRCache.popitem`.
- Never put `excluded_from_context` files, the fix diff, `bug_note` or the
  buggy version in a prompt. Other existing tests may be used as context.
- Score the suite selected by `final_suite_attempt_index` in `result.json` (its
  `execution.test_path`). Run it unchanged on `fixed/` and on `buggy/`. Count the
  bug as detected only when one test passes on `fixed/` and fails on `buggy/`
  because of the target's behavior (an assertion or an exception from the target
  code), not because of an import or setup error.
- Generated tests must not modify the checkouts. `git -C <checkout> status --porcelain`
  should report no changes to tracked files after a run.

## One-shot baseline

```bash
python evaluation/run_baseline.py <target.py> [--runs-dir runs/baseline]
```

The baseline reads the same environment variables as `run_agent.py`
(`TESTSPRIG_MODEL`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`,
`TESTSPRIG_MODEL_TIMEOUT_SECONDS`). It calls TestSprig's `run_agent` with
`max_revisions=0`, so the prompt, target context, model client, test runner,
coverage reader and output files are the same as TestSprig's. Each run creates
`runs/baseline/baseline_<id>/` with the same `result.json` and `attempt_0/`
layout as a TestSprig run. Exit codes match `run_agent.py`: 0 when the tests
pass, 1 when a test fails, and 2 otherwise.

`run_evaluation.py` can call `run_baseline.run_baseline(target=..., model=...,
run_dir=...)` directly. It accepts the same `generate`, `runner`,
`coverage_reader`, `attempt_writer` and `result_writer` arguments as
`run_agent`, so the evaluation can pass the same repository-aware runner to
both methods.

### Call and token budget

| | TestSprig | One-shot baseline |
| --- | --- | --- |
| Model calls per target | 1 to 3 (initial + up to 2 revisions, shared by execution errors, timeouts and coverage gaps) | Exactly 1 |
| Requests per call | 1, SDK retries disabled | 1, SDK retries disabled |
| Prompt | Initial prompt, then revision prompts with execution or coverage-gap feedback | Initial prompt only |
| Model and settings | `TESTSPRIG_MODEL`, provider-default temperature, request timeout `TESTSPRIG_MODEL_TIMEOUT_SECONDS` (default 60 s) | Same |
| Output token limit | None set (provider default) | Same |
| Test execution timeout | 60 s per attempt | 60 s |
| Stops on a failing test | Yes, `test_failed` | Yes, `test_failed` |
| Tests pass but lines of the selected target stay uncovered (repository mode) | Revises if budget remains; otherwise `passed` with `stop_detail: coverage_gaps_remain` | `passed` with `stop_detail: coverage_gaps_remain` |

In the baseline, an attempt that cannot run (`execution_error` or `timeout`)
ends with stopping reason `max_revisions`, because its revision budget is zero.
Both methods record API calls, input and output tokens, and elapsed time in
`result.json`; report the totals per method, not only per call.

## Reproduce the comparison

From the root, install the pinned requirements in the controller environment and
configure the model as described in the main README. Use Python 3.12 for the
case environments. To evaluate the pilot function and a qualified method:

```bash
python evaluation/prepare_cases.py --case tqdm-1 --case cachetools-bcf9e817
python evaluation/run_evaluation.py --case tqdm-1 --case cachetools-bcf9e817 --max-mutants 5
```

Omit both case filters from both commands for the full manifest. Use the same
`--workspace` for preparation and evaluation. The evaluator prints its fresh
run directory under `runs/evaluation/`. It records the case manifest entries,
model settings and scoring limits in `settings.json`. Each case contains
`baseline/` and `testsprig/` with generation attempts, the selected suite
index, its SHA-256, separate fixed/buggy replay logs and `metrics.json`.
The evaluator checks the pinned commits and checkout cleanliness, binds the
case interpreter for all executions and verifies the initial prompts match.

### Read the summary

`case_results.csv` places both methods next to each other for each case. Use it
to compare the selected attempt, fixed and buggy outcomes, coverage, mutation
counts, time, tokens and detection review evidence. Both CSVs update when
you use `--summarize`.

`summary.csv` has one row per method. Rates are fractions. Coverage is a
percentage. Missing observations are JSON null or blank CSV cells.

- **Executable-suite rate** counts selected suites whose fixed replay completed
  with pytest exit 0 or 1, divided by all evaluated cases. For exit 0 the
  evaluator reads the pytest JUnit report. A replay with zero test cases or
  only skipped cases counts as neither passing nor executable. This suite-level
  metric includes ordinary test failures. Missing suites count against the rate.
- **Coverage** is mean fixed-replay target-file statement coverage across cases
  with measured data, including measured zeroes. Each mean has a case count.
- **Mutation score** is killed / (killed + survived) across mutants with a
  completed test outcome. For each passing suite, the evaluator copies the
  fixed checkout to scratch, verifies that the unchanged suite still passes,
  and replaces each of the first five explicit non-None return expressions in
  target source order with None, one at a time. Both methods use the same
  operator, limit and timeout. Exit 1 kills a mutant. A passing replay with at least one non-skipped case survives.
  Other outcomes remain in the logs and are excluded from the denominator.
  Equivalent mutants can survive. Targets without eligible returns have no
  score. Set `--max-mutants 0` to disable this metric.
- **Confirmed real-bug detection rate** is reviewed detections / all evaluated
  cases. Fixed-pass/buggy-fail pairs start as pending. Inspect the suite and
  both replay logs: identify the same test, verify it actually ran and passed
  on fixed, and confirm that its assertion or exception on buggy is caused
  by the target behavior. Reject fixture failures, import errors, skips,
  hard-coded checkout paths, nondeterminism and unrelated failures.
- **Runtime and usage** report mean summed generation seconds, pipeline seconds
  from initial prompting through final attempt selection, API calls and tokens.
  Replay, mutation scoring and human review are outside pipeline timing.
  Unknown usage is excluded per field and the contributing case count is saved.

To record a decision, create `reviews.json` inside the evaluation run. Use the
case ID and method as keys. Copy the hash from that method's metrics and give
the test name and traceback or other evidence supporting the decision:

```json
{"tqdm-1": {"testsprig": {
  "suite_sha256": "<hash from metrics.json>",
  "confirmed": true,
  "evidence": "<test name, fixed outcome, and reason for the buggy failure>"
}}}
```

Set `confirmed` to false for an unrelated failure. Regenerate the summary
without running tests or making model calls:

```bash
python evaluation/run_evaluation.py --summarize runs/evaluation/<run-id>
```

For the report, compare each method's selected attempt and replay logs on the
same case. Use the revision trigger, changed assertions, coverage and reviewed
failure to explain an improvement or limitation. Report the pending review
count alongside confirmed detections.

The [36-case comparison](results/README.md) includes the results tables,
reviewed detections, execution settings and two examples for the report.
