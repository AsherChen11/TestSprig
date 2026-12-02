# Comparison on 36 functional bugs

Both methods detected 5 of 36 bugs. They agreed on one detection, reversing an empty numeric range in more-itertools. Each found four bugs the other method missed. TestSprig produced two more executable suites and three more suites that passed the fixed checkout. Only one case triggered revisions, so this run provides little evidence about the effect of feedback itself.

| Metric | One-shot baseline | TestSprig |
| --- | ---: | ---: |
| Executable suites on fixed | 30/36 | 32/36 |
| Suites passing on fixed | 5/36 | 8/36 |
| Confirmed real bugs detected | 5/36 | 5/36 |
| Mean target-file line coverage (cases measured) | 26.66% (31) | 26.63% (33) |
| Mutants killed / measured | 5/5 | 13/13 |
| Mean generation time per case | 25.45 s | 25.80 s |
| Mean pipeline time per case, excluding replay and mutation | 28.52 s | 27.03 s |
| API calls | 36 | 38 |
| Recorded input / output tokens | 1,389,272 / 48,226 | 1,452,420 / 56,076 |
| Cases with known token usage | 32/36 | 33/36 |

All 13 fixed replays with exit 0 reported at least one passing test. Excluding all-skipped suites therefore preserves the reported rates. Seven model calls timed out. Their cases remain in the executable-suite and detection denominators. Their token counts are unknown. Mutation scoring used the same return-expression replacement for both methods and required a passing fixed suite and scratch control. The small, differently sized mutant pools limit comparisons of the two perfect kill rates.

## Two cases for the report

- **A detection on the first generation.** For `youtube-dl-17`, all seven TestSprig tests passed on fixed. On buggy, `test_param_missing_returns_empty_list` called `cli_bool_option` with an empty parameter dictionary. The buggy implementation asserted that the missing value was a boolean. The baseline suite had three failures on fixed and was ineligible for detection. Each method used one model call, so the difference came from their initial suites.
- **A revision that did not recover.** For `tqdm-1`, both suites skipped at collection. TestSprig used both available revisions. Its final suite still invoked `pytest.importorskip("numpy")` while evaluating a decorator at module import time. With NumPy absent, pytest skipped the entire module. Scope optional imports to the individual tests that need them and keep at least one core behavior runnable with the pinned dependencies.

## Reproduction and evidence

The run used the 36 pairs in `evaluation/cases.json`, the merged agent and runner at `eeaf938`, Python 3.12.1, `gpt-4.1-mini`, provider-default sampling, 60-second model and test timeouts, revision budgets of 0 and 2, and up to five mutants per case. The two pilot observations were retained. The remaining cases used the same settings with up to four cases evaluated concurrently. Timing includes local contention. Model output varies across runs.

From the repository root, follow the environment setup in the [evaluation guide](../README.md), then run:

```bash
python evaluation/prepare_cases.py
python evaluation/run_evaluation.py --max-mutants 5
```

All 36 reference pairs reproduced. Both methods had identical initial prompts for each pair. We checked the excluded test paths against the file headers in the prompt context and verified byte-identical fixed and buggy replays for all 65 selected suites. Seven runs ended before producing a suite.

[Per-case outcomes and review evidence](case_results.csv) · [Aggregate counts and denominators](summary.csv) · [Reviewed suite hashes](reviews.json)
