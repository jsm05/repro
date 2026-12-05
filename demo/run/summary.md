repro run: sqlglot__local
  test: tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_decimal_not_truncated, tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_decimal_structure, tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_int_and_float_unchanged
  gate: passed (fails on the buggy code for the issue's reason, 3 of 3 runs); stop: SUBMITTED
  oracle (with the fix): test_negative_decimal_not_truncated P→P, test_negative_decimal_structure F→P, test_negative_int_and_float_unchanged P→P
  model: mistralai/mistral-large-4-1t-a52b; requests: 8; tokens: 25,390 (24,123 in, 1,267 out)
  paid list-price equivalent: $0.0195; actual spend: $0.00
  trace: repro show demo sqlglot__local --results-dir runs
