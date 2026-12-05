#!/usr/bin/env bash
# The README demo: a live `repro run` on a real bug, recorded with asciinema in Actions
# (.github/workflows/demo.yml). Every output is real. Pauses longer than the recording's
# idle limit (model calls, test runs) are compressed, and the recording says so.
# Expects the working directory to hold: sqlglot/ (at the commit before the fix, installed
# with pytest), issue.md, fix.patch and .repro.yml.
set -u

say() { printf '\n\033[1;36m# %s\033[0m\n' "$1"; sleep 1.2; }
type_run() {
  printf '\033[1;32m$\033[0m '
  local i
  for ((i = 0; i < ${#1}; i++)); do printf '%s' "${1:i:1}"; sleep 0.015; done
  printf '\n'
  eval "$1"
}

say "Repro: bug report in, failing test out. Live run, waiting time compressed."
say "The bug: tobymao/sqlglot#9490, fixed on 2026-12-03 (after the model's release)."
type_run "sed -n '1,12p' issue.md"
sleep 2

say "Run Repro on the repo at the commit before the fix. It builds the test environment"
say "from .repro.yml, runs the agent and the gate, then checks the test against the fix."
type_run "repro run --repo sqlglot --issue issue.md --config .repro.yml --fix fix.patch --run-id demo 2>&1 | sed -n '1,9p' | cut -c1-140"
sleep 3

say "What the agent did (model calls, commands, the gate check):"
type_run "repro show demo sqlglot__local --results-dir runs | cut -c1-108 | grep -E '^ *[0-9]+ +(llm_call|tool_call|gate_check|oracle)' | grep -vE '^ +[0-9]+ +tool_call +failed_check' | head -16"
sleep 3

say "The test it wrote:"
type_run "sed -n '1,26p' runs/demo/candidates/sqlglot__local.diff"
sleep 3

say "Run it on the buggy code: it fails."
ids=$(python -c "import json; print(' '.join(json.load(open('runs/demo/candidates/sqlglot__local.json'))['test_ids']))")
type_run "echo \$ids | tr ' ' '\\n' | sed 's/^tests/  tests/'"
type_run "git -C sqlglot apply ../runs/demo/candidates/sqlglot__local.diff"
type_run "(cd sqlglot && python -m pytest -q -p no:cacheprovider \$ids 2>&1 | tail -4)"
sleep 2

say "Apply the real fix (source only) and run it again: it passes."
type_run "git -C sqlglot apply ../fix.patch"
type_run "(cd sqlglot && python -m pytest -q -p no:cacheprovider \$ids 2>&1 | tail -2)"
sleep 2

say "Cost:"
type_run "grep -E 'tokens|list-price' runs/demo/summary.md"
sleep 3
