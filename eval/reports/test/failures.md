# Failure notes: `test-A` (EVAL section 8)

`test-A` (A-main, Test, 47 bugs) reproduced 25. That leaves 22 not reproduced: 17 WRONG_TEST, 4 NO_TEST and 1 INFRA_ERROR. Below is a seeded pick of 15 of those 22 (`repro failures --run test-A`, seed 0, so nothing was cherry-picked), each given one label from the EVAL section 8 list.

How they were read: I compared the trace, the candidate diff and the oracle's per-test transitions against the real fix (the gold patch from the sealed SWT-bench records). The oracle records only pass or fail after the fix, not the error message. So each reason a test fails after the fix comes from reading the test against the real fix, not from re-running it. The two cases where that reading is uncertain are marked.

## Counts

| Label | Count |
|---|---|
| reproduced the wrong behaviour (misread the issue) | 11 |
| slowed by rate limits until the hard cap ran out | 2 |
| test placement or runner problem | 1 |
| ran out of token or step budget while converging | 1 |
| could not find the relevant code | 0 |
| test fails for the wrong reason and the gate passed it (gate miss) | 0 |
| right idea, gate rejected it (gate false reject) | 0 |
| lost track after context trimming | 0 |
| issue needs something the sandbox does not have | 0 |
| infra error | 0 |

The main pattern is **over-specified tests**. Ten of the eleven "wrong behaviour" tests fail before the fix for the right reason, so the gate is right to pass them. But they also assert something the real fix doesn't deliver: an extra case, a wrong expected value, a different design choice, or a date-dependent string. So they still fail after the fix (F→F), and the oracle marks them WRONG_TEST. The eleventh (django-12155) checks an internal helper that the fix deletes. Only the fix can reveal any of this, and the gate never sees the fix. That is why gate precision missed its target (62.2% against 85%).

## The 15

| Instance | Outcome | Stop reason | Label | Note |
|---|---|---|---|---|
| `astropy__astropy-14365` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | The lower-case part is right. An extra mixed-case block (`Read Terr 1` / `Read Serr 2`) asserts column names the reader doesn't produce. |
| `django__django-11087` | NO_TEST | BUDGET_EXHAUSTED(tool_errors) | ran out of token or step budget while converging | The model kept sending tool calls with the wrong argument names (`timeout`, `command` instead of `cmd`) plus empty replies that hit the output limit. That used up the tool-error budget in 23 steps. |
| `django__django-11138` | NO_TEST | BUDGET_EXHAUSTED(hard_cap) | slowed by rate limits until the hard cap ran out | No 429 waits. Calls averaged about 5 minutes each (24 calls, about 2 h of model time), and the hard cap ran out. Endpoint slowness, the closest label. |
| `django__django-11728` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | The named-group test goes F→P. A second test asserts the same trailing-group fix for `replace_unnamed_groups`, which the real fix doesn't touch (F→F). |
| `django__django-12155` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | The tests call `trim_docstring`, which the real fix deletes (it switches to `inspect.cleandoc`). After the fix, the whole test file fails to import. |
| `django__django-13820` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | Mocks `import_module` to fake a frozen package. Still fails after the fix. Uncertain: the exact cause isn't clear from the diff alone. |
| `django__django-14752` | WRONG_TEST | SUBMITTED | test placement or runner problem | The test uses `dict \| dict` (Python 3.9+), and this environment runs Python 3.8. Before the fix it fails on the assertion; after the fix it hits the `\|` and errors. Also one of the two disagreements with the official harness (D-M9-4). |
| `django__django-15098` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | `en-latn-us` goes F→P. An extra BCP 47 mixed-case test (`/en-Latn-US/`) asserts more than the regex fix delivers. |
| `django__django-16429` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | Expected strings depend on the calendar: "1 year" for 366 days and "1 month" for 31 days are only right on some dates. |
| `matplotlib__matplotlib-21568` | NO_TEST | BUDGET_EXHAUSTED(hard_cap) | slowed by rate limits until the hard cap ran out | Same as 11138: no 429 waits, about 6 minutes per call over 21 calls, and the hard cap ran out. |
| `pydata__xarray-4356` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | Two of the new tests go F→P. The others reduce over every dimension at once, and the real fix doesn't handle that case. |
| `pydata__xarray-4687` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | Assumes `xr.where` keeps attrs by default and takes them from `y` when `x` is a scalar. The real fix makes keeping attrs opt-in (`keep_attrs`) and takes them from `x`. |
| `sphinx-doc__sphinx-9281` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | `object_description` goes F→P. The signature test expects `e: MyEnum` for a class defined inside the test function, whose annotation renders differently. |
| `sphinx-doc__sphinx-9658` | WRONG_TEST | BUDGET_EXHAUSTED(steps) | reproduced the wrong behaviour | The mocked-base asserts match the real fix's own test, but the extra plain-class assert expects `test_ext_autodoc_mock.PlainBase` for a class defined inside the test function. Uncertain on the second (config) test. |
| `sympy__sympy-22456` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | Asserts `String('foo').args == ('foo',)`. The real fix makes `String` an `Atom` with no args and a custom `func`, a different design from the one the test pins. |

## Examples for the README ("Where it fails")

1. **Extra case beyond the fix.** django-11728: the issue is trailing *named* groups. The test also asserts the same thing for *unnamed* groups, which the real fix leaves alone. One test reproduces the bug, the other can't pass.
2. **Pinning a design the fix didn't choose.** sympy-22456: the issue asks for `expr.func(*expr.args) == expr`. The test also fixes what `args` should be. The real fix satisfies the invariance with empty `args`, so the test's extra assertion fails.
3. **Endpoint slowness, not reasoning.** django-11138 and matplotlib-21568 never got to a test. Each model call took 5 to 6 minutes on the free endpoint, and the wall-clock cap ran out.

## Every WRONG_TEST that passed the gate (14)

In every case below, the gate judged the test as failing for the right reason before the fix, and it can't see the fix.

- `astropy__astropy-12907`: right failure before the fix. An extra assertion says swapping the operand order gives the same matrix, which it doesn't.
- `astropy__astropy-14365`: wrong expected columns in the extra mixed-case block (above).
- `django__django-11728`: an extra unnamed-group test the fix doesn't cover (above).
- `django__django-12155`: tests an internal helper the fix deletes (above).
- `django__django-13820`: mocked frozen package. The after-fix failure isn't pinned down (above).
- `django__django-14752`: Python 3.9 syntax in a 3.8 environment. The before-fix failure looked right (above).
- `django__django-15098`: an extra BCP 47 case-format test (above).
- `django__django-15554`: two FilteredRelations on one relation. Right failure before the fix. The extra assertions (exact `JOIN` count and an exact row list) don't hold after the fix. Uncertain which one fails.
- `django__django-16429`: calendar-dependent expected strings (above).
- `pydata__xarray-4356`: full reductions, which the fix doesn't handle (above).
- `pydata__xarray-4687`: assumes attrs are kept by default (above).
- `sphinx-doc__sphinx-9281`: wrong expected annotation for a local class (above).
- `sphinx-doc__sphinx-9658`: wrong expected name for a local class (above).
- `sympy__sympy-22456`: pins `args` (above).

**What would fix it:** the gate can't see the fix, so the cheapest lever is the agent itself. Assert only what the issue states, and split each extra expectation into its own test, so one wrong extra doesn't sink a right reproduction (11728, 15098, 9281 and xarray-4356 each had a test that went F→P next to one that didn't). In always-emit scoring, a candidate counts only if all its tests pass after the fix.
