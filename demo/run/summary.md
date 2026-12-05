repro run: sqlglot__local
  test: tests/test_literal_number_precision.py::test_literal_number_negative_decimal_precision
  gate: passed (fails on the buggy code for the issue's reason, 3 of 3 runs); stop: SUBMITTED
  oracle (with the fix): test_literal_number_negative_decimal_precision F→P
  model: mistralai/mistral-large-4-1t-a52b; requests: 7; tokens: 20,184 (19,443 in, 741 out)
  paid list-price equivalent: $0.0152; actual spend: $0.00
  trace: repro show demo sqlglot__local --results-dir runs
