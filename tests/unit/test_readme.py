"""M10: the README's numbers come from `repro report`, never typed by hand."""

from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner

from repro.eval.report import (
    ReportError,
    failure_counts,
    fill_list_prices,
    fill_readme,
    readme_blocks,
)
from repro.eval.rows import ResultRow
from repro.models import InstanceOutcome as O


def row(i: int, out: O, cid: str, kind: str, gated: O | None = None, **kw: Any) -> ResultRow:
    base: dict[str, Any] = dict(run_id="r", instance_id=f"i{i}", config_id=cid,
                                config_hash=f"h-{cid}", kind=kind, logical_model="primary",
                                model="vendor/model-x", outcome=out,
                                outcome_gated=gated if gated is not None else out,
                                tokens_in=1000 * i, tokens_out=100 * i)
    base.update(kw)
    return ResultRow(**base)


def rows() -> list[ResultRow]:
    a = [row(1, O.REPRODUCED, "A", "agent", gate_passed=True),
         row(2, O.REPRODUCED, "A", "agent", gate_passed=True),
         row(3, O.WRONG_TEST, "A", "agent", gate_passed=True),
         row(4, O.NO_TEST, "A", "agent", O.NO_TEST)]
    b0 = [row(1, O.REPRODUCED, "B0", "B0"), row(2, O.NO_TEST, "B0", "B0"),
          row(3, O.NO_TEST, "B0", "B0"), row(4, O.NO_TEST, "B0", "B0")]
    b1 = [row(i, O.NO_TEST, "B1", "B1") for i in range(1, 5)]
    return a + b0 + b1


QUALITY = {"A": {
    "audit": {"i1": {"verdict": "stable"}, "i2": {"verdict": "stable"},
              "i3": {"verdict": "flaky"}},
    "mutation": {"i1": {"score_repro": 0.8, "score_gold": 0.6, "mutant_ids": ["m1"]},
                 "i2": {"score_repro": 0.6, "score_gold": 0.6, "mutant_ids": ["m2"]}}}}

FAILURES_MD = """\
| Instance | Outcome | Stop reason | Label | Note |
|---|---|---|---|---|
| `i3` | WRONG_TEST | SUBMITTED | reproduced the wrong behaviour | over-specified |
| `i4` | NO_TEST | BUDGET_EXHAUSTED(hard_cap) | slowed by rate limits until the hard cap ran out | |
"""


def test_list_price_is_filled_from_tokens_when_the_row_has_none() -> None:
    priced = fill_list_prices(rows(), {"vendor/model-x": (1.0, 2.0)})
    r1 = next(r for r in priced if r.config_id == "A" and r.instance_id == "i1")
    assert r1.list_price_usd == pytest.approx(1000 / 1e6 * 1.0 + 100 / 1e6 * 2.0)
    kept = fill_list_prices([row(1, O.REPRODUCED, "A", "agent", list_price_usd=9.0)],
                            {"vendor/model-x": (1.0, 2.0)})
    assert kept[0].list_price_usd == 9.0  # a recorded price is never overwritten
    unknown = fill_list_prices(rows(), {})
    assert all(r.list_price_usd is None for r in unknown)


def test_readme_blocks_carry_every_headline_number() -> None:
    priced = fill_list_prices(rows(), {"vendor/model-x": (1.0, 2.0)})
    blocks = readme_blocks(priced, QUALITY, a="A", b0="B0", b1="B1", failures_md=FAILURES_MD,
                           spread=[("A-r2", 1, 4), ("A-r3", 3, 4)])
    res = blocks["RESULTS"]
    assert "reproduces **50.0%**" in res and "of **4** real bugs" in res
    assert "against **25.0%** for a single prompt" in res
    assert "right **66.7%** of the time" in res  # gate precision: 2 of 3 claimed
    assert "**33.3%** of its tests are flaky" in res
    assert "kill **70.0%** of mutants" in res and "human-written tests: **60.0%**" in res
    assert "agent-only wins 1, baseline-only wins 0" in res
    assert "25.0%, 50.0% and 75.0%" in res  # headline plus the two reruns, sorted
    assert "`vendor/model-x`" in res and "$0.00" in res
    fails = blocks["FAILURES"]
    assert "| reproduced the wrong behaviour (misread the issue) | 1 |" in fails
    assert "| slowed by rate limits until the hard cap ran out | 1 |" in fails
    assert "1 WRONG_TEST passed the gate" in fails
    assert "total" in blocks["COST"].lower()


def test_failure_counts_reject_an_unknown_label() -> None:
    with pytest.raises(ReportError, match="unknown failure label"):
        failure_counts(FAILURES_MD.replace("reproduced the wrong behaviour", "vibes"))


def test_fill_readme_replaces_only_between_markers() -> None:
    text = ("intro\n<!-- RESULTS:START (generated) -->\nold\n<!-- RESULTS:END -->\nmiddle\n"
            "<!-- COST:START -->\nold\n<!-- COST:END -->\nend\n")
    out = fill_readme(text, {"RESULTS": "new results", "COST": "new cost"})
    assert out == ("intro\n<!-- RESULTS:START (generated) -->\nnew results\n"
                   "<!-- RESULTS:END -->\nmiddle\n<!-- COST:START -->\nnew cost\n"
                   "<!-- COST:END -->\nend\n")
    assert fill_readme(out, {"RESULTS": "new results", "COST": "new cost"}) == out
    with pytest.raises(ReportError, match="FAILURES"):
        fill_readme(text, {"FAILURES": "x"})


def test_report_cli_writes_the_readme(tmp_path: Any) -> None:
    import json

    from repro.cli import main

    res = tmp_path / "results"
    for rid, cid in (("ra", "A"), ("rb0", "B0"), ("rb1", "B1")):
        (res / rid).mkdir(parents=True)
        (res / rid / "shard-1.jsonl").write_text("".join(
            json.dumps(r.model_dump(mode="json")) + "\n" for r in rows() if r.config_id == cid))
    readme = tmp_path / "README.md"
    readme.write_text("<!-- RESULTS:START -->\n<!-- RESULTS:END -->\n"
                      "<!-- FAILURES:START -->\n<!-- FAILURES:END -->\n"
                      "<!-- COST:START -->\n<!-- COST:END -->\n")
    fails = tmp_path / "failures.md"
    fails.write_text(FAILURES_MD)
    out = CliRunner().invoke(main, [
        "report", "--run", "ra", "--run", "rb0", "--run", "rb1", "--results-dir", str(res),
        "--a-config", "A", "--b0-config", "B0", "--b1-config", "B1",
        "--readme", str(readme), "--failures", str(fails)])
    assert out.exit_code == 0, out.output
    text = readme.read_text()
    assert "reproduces **50.0%**" in text and "| slowed by rate limits" in text


def test_cost_block_uses_the_ledgers_and_rows_with_no_calls_cost_nothing() -> None:
    """The cost block counts every call made (ledgers), including attempts that crashed or
    were deferred and rerun, which result rows don't carry. A row with no model calls (an
    infra error before the first call) costs $0, not "unknown"."""
    priced = fill_list_prices(rows() + [row(5, O.INFRA_ERROR, "A", "agent", model="",
                                           tokens_in=0, tokens_out=0)],
                              {"vendor/model-x": (1.0, 2.0)})
    assert priced[-1].list_price_usd == 0.0
    blocks = readme_blocks(priced, None, a="A", b0="B0", b1="B1",
                           spend={"A": (123_456, 78, 1.5), "B0": (10, 1, 0.25),
                                  "B1": (20, 2, None)},
                           extra_spend=[("Agent reruns (`A-r2`)", 1000, 9, 0.5)])
    cost = blocks["COST"]
    assert "| Repro agent | 123,456 | 78 | $1.50 |" in cost
    assert "| Agent reruns (`A-r2`) | 1,000 | 9 | $0.50 |" in cost  # reruns cost too
    assert "| Total | 124,486 | 90 | n/a |" in cost
    assert "Actual spend: $0.00." in cost
    assert "``" not in blocks["RESULTS"]  # no empty model name from a call-less row


def test_t10_1_readme_numbers_match_a_fresh_report(tmp_path: Any) -> None:
    """T10.1: regenerating the README from the committed results changes nothing, so every
    number in its generated blocks comes from `repro report`."""
    import shutil

    from repro.cli import main
    from tests.helpers import ROOT

    readme = tmp_path / "README.md"
    shutil.copy(ROOT / "README.md", readme)
    res = ROOT / "eval" / "results"
    out = CliRunner().invoke(main, [
        "report", "--run", "test-A", "--run", "test-B0", "--run", "test-B1",
        "--run", "test-A-judge", "--results-dir", str(res), "--readme", str(readme),
        "--failures", str(ROOT / "eval" / "reports" / "test" / "failures.md"),
        "--spread-run", "test-A-r2", "--spread-run", "test-A-r3"])
    assert out.exit_code == 0, out.output
    assert readme.read_text() == (ROOT / "README.md").read_text()
