repro run: target__local
  test: tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_decimal_not_truncated, tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_decimal_high_precision_roundtrip, tests/test_literal_number_precision.py::TestLiteralNumberPrecision::test_negative_int_and_float_still_work
  gate: passed (fails on the buggy code for the issue's reason, 3 of 3 runs); stop: SUBMITTED
  oracle (with the fix): test_negative_decimal_not_truncated F→P, test_negative_decimal_high_precision_roundtrip F→P, test_negative_int_and_float_still_work P→P
  model: mistralai/mistral-large-4-1t-a52b; requests: 7; tokens: 20,821 (19,863 in, 958 out)
  paid list-price equivalent: $0.0159; actual spend: $0.00
  trace: repro show sqlglot-9490 target__local --results-dir /tmp/runs
