#!/usr/bin/env bash
# The README demo: a live `repro run` on a real bug, recorded with asciinema in Actions
# (.github/workflows/demo.yml). Every output is real. Pauses longer than the recording's
# idle limit (model calls, test runs) are compressed at playback, and the recording says so.
# For readability, the typed command is the plain one, and some output is trimmed (shorter
# test ids, fewer trace columns). The trimming commands are in this file.
# Expects the working directory to hold: sqlglot/ (at the commit before the fix, installed
# with pytest), issue.md, fix.patch and .repro.yml.
set -u

say() { printf '\n\033[1;36m# %s\033[0m\n' "$1"; sleep 1.5; }
# show TYPED [ACTUAL]: type TYPED, then run ACTUAL (default: TYPED)
show() {
  printf '\033[1;32m$\033[0m '
  local i
  for ((i = 0; i < ${#1}; i++)); do printf '%s' "${1:i:1}"; sleep 0.02; done
  printf '\n'
  eval "${2:-$1}"
}
short_ids() { sed -E 's#tests/[A-Za-z0-9_/]+\.py::([A-Za-z0-9_]+::)?##g'; }

say "Repro: bug report in, failing test out. Live run; waiting time is compressed."
say "The bug: tobymao/sqlglot#9490, fixed on 2026-12-03, after the model was released."
show "head -12 issue.md"
sleep 4

say "Run Repro on the repo at the commit before the fix: it builds the test environment"
say "from .repro.yml, runs the agent and the gate, then checks the test against the real fix."
show "repro run --repo sqlglot --issue issue.md --config .repro.yml --fix fix.patch --run-id demo" \
  "repro run --repo sqlglot --issue issue.md --config .repro.yml --fix fix.patch --run-id demo 2>/dev/null | sed -n '1,8p' | short_ids"
sleep 5

say "What the agent did: model calls, its commands in the sandbox, the gate check."
show "repro show demo sqlglot__local --results-dir runs" \
  "repro show demo sqlglot__local --results-dir runs | grep -E '^ *[0-9]+ +(llm_call|tool_call|gate_check|oracle)' | grep -vE 'tool_call +failed_check' | sed -E 's/^( *[0-9]+  [a-z_]+) +([a-z]+\/[^ ]+ +)?([0-9,]+ +[0-9.]+ +)?/\1  /; s/mistralai\/[^ ]+ //; s/, retries 0//' | cut -c1-124 | head -18"
sleep 5

say "The test it wrote:"
show "cat runs/demo/candidates/sqlglot__local.diff" \
  "sed -n '6,30p' runs/demo/candidates/sqlglot__local.diff"
sleep 5

ids=$(python -c "import json; print(' '.join(json.load(open('runs/demo/candidates/sqlglot__local.json'))['test_ids']))")
files=$(python -c "import json; print(' '.join(sorted({t.split('::')[0] for t in json.load(open('runs/demo/candidates/sqlglot__local.json'))['test_ids']})))")
say "Run it on the buggy code:"
show "git -C sqlglot apply ../runs/demo/candidates/sqlglot__local.diff"
show "pytest -q $files" "(cd sqlglot && python -m pytest -q -p no:cacheprovider $ids > /tmp/before.txt 2>&1); before=\$?; tail -5 /tmp/before.txt"
sleep 4

say "Apply the real fix (source only, its tests left out) and run it again:"
show "git -C sqlglot apply ../fix.patch"
show "pytest -q $files" "(cd sqlglot && python -m pytest -q -p no:cacheprovider $ids > /tmp/after.txt 2>&1); after=\$?; tail -3 /tmp/after.txt"
sleep 3
# The verdict comes from the exit codes above, never from this script's expectations.
if [ "$before" -ne 0 ] && [ "$after" -eq 0 ]; then
  say "Fails on the bug, passes with the fix: reproduced."
elif [ "$before" -ne 0 ]; then
  say "Still fails with the fix: the test asserts more than the fix does (WRONG_TEST)."
else
  say "Passes on the buggy code: not a reproduction."
fi
sleep 2

say "Cost:"
show "grep -E 'tokens|list-price' runs/demo/summary.md"
sleep 5
