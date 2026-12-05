# Real-repo run: tobymao/sqlglot#9490

Repro run on a bug outside the benchmark, start to finish. The output in [run/](run/) is exactly what the run workflow pushed to the `results` branch.

## The bug

[sqlglot](https://github.com/tobymao/sqlglot) is a pure-Python SQL parser and transpiler. It isn't in SWE-bench or SWT-bench. Issue [#9490](https://github.com/tobymao/sqlglot/issues/9490): `Literal.number` silently truncates negative `Decimal`s to 28 significant digits, because it calls `abs()`, which uses the default `Decimal` context. The fix ([c4f748e](https://github.com/tobymao/sqlglot/commit/c4f748e0d51c6d02d0ae60c3939fadb61e0f19a7), 2026-12-03) is one line: `copy_abs()` instead of `abs()`.

Why this bug:
- It was fixed two months after the model (Mistral Large 4) was released, so the fix can't be in its training data.
- The issue has a clear reproducer, and the fix is small and separate from its test.
- One caveat: the issue itself names the cause and hints at the fix, which makes it an easy bug. It's a fair check that the product path works end to end, not a hard case.

## Setup, start to finish

1. **Describe the test environment.** This [`.repro.yml`](.repro.yml) is all the setup it needs:

   ```yaml
   python: "3.11"
   install:
     - pip install -e .
     - pip install pytest
   test_dirs: [tests]
   ```

   Repro builds a Docker image from it (`python:3.11-slim`, the repo copied to `/testbed`, the installs run at build time, the only time the network is on). Then it replaces `.git` with a single commit, so the fix can't be found in history.

2. **Run it.** Locally, with Docker and a model key:

   ```bash
   git clone https://github.com/tobymao/sqlglot && git -C sqlglot checkout c4f748e^
   # issue.md: the issue title and body; fix.patch: the fix commit's source changes
   repro run --repo sqlglot --issue issue.md --config examples/sqlglot-9490/.repro.yml \
     --fix fix.patch
   ```

   In GitHub Actions: **run** workflow, defaults as shown. It clones the repo at the commit before the fix, takes the issue text from the GitHub API (body only, no comments, the same as the benchmark), and builds the fix patch from the fix commit with the test folder left out.

3. **Read the result.** `summary.md` gives the outcome, `repro show` the step-by-step trace, and `candidates/` the test.

## What happened

From [run/summary.md](run/summary.md):

```
test: tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_decimal_not_truncated, ...
gate: passed (fails on the buggy code for the issue's reason, 3 of 3 runs); stop: SUBMITTED
oracle (with the fix): test_negative_decimal_not_truncated F→P, test_negative_decimal_high_precision_roundtrip F→P, test_negative_int_and_float_still_work P→P
model: mistralai/mistral-large-4-1t-a52b; requests: 7; tokens: 20,821 (19,863 in, 958 out)
paid list-price equivalent: $0.0159; actual spend: $0.00
```

The agent looked at `Literal.number`, ran the issue's reproducer in the sandbox, read the existing expression tests for style, and wrote a new test file. The test has two tests that fail on the bug, plus one that checks negative ints and floats still work. The gate passed it on the first check. With the real fix applied, the two bug tests went F→P and the guard test stayed P→P, so it counts as reproduced.

The run took about 3.5 minutes in Actions, including building the image (about 20 seconds) and about 2.7 minutes of agent time.

Things worth noting, good and bad:
- It didn't over-specify. That was the main failure mode on the benchmark, and this test asserts only what the issue states, plus a guard.
- One assertion builds its expected value with `copy_abs()`, which is the fix's own function. It's harmless here because the next assertion pins the literal string. But it's the kind of assertion that could quietly agree with a wrong fix.
- The instance id reads `target__local` because the workflow cloned into a folder called `target`. It now clones into a folder named after the repo.

## Every live run on this bug

Each run is live and the model samples differently, so outcomes vary. These are all the runs made on this bug, in order. None is left out.

| Run | Outcome | Requests | Tokens | Note |
|---|---|---|---|---|
| `run` workflow (above) | REPRODUCED | 7 | 20,821 | Two F→P tests and one P→P guard |
| demo recording 1 | REPRODUCED | 8 | 25,390 | Recorded before the subtest fix (D-M10-4), so one test's oracle label read P→P where pytest showed a failing subtest |
| demo recording 2 | WRONG_TEST | 22 | 108,920 | Over-specified: the last assertion, `neg_literal.to_py() == neg`, fails even with the fix. The same failure mode as most benchmark misses |
| demo recording 3 (in the README) | REPRODUCED | 7 | 20,184 | One test, F→P. Asserts only what the issue states |

The demo script used to print "it passes" after applying the fix no matter what happened. Recording 2 showed that it printed "it passes" over a failing test. The on-screen verdict now comes from the test runs' exit codes (D-M10-5).
