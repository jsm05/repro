"""repro audit and repro mutate on a fixture run, and the report sections they feed (M8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from repro.cli import main
from repro.eval.metrics import paired_bootstrap

ROOT = Path(__file__).resolve().parents[2]
F01 = "fixture__f01_off_by_one"


def test_audit_and_mutate_feed_the_report(tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    cli = CliRunner()
    res_dir = tmp_path / "results"
    r = cli.invoke(main, ["eval", "--config", "eval/configs/fixtures-a.yaml", "--run-id", "fx",
                          "--results-dir", str(res_dir)])
    assert r.exit_code == 0, r.output
    for phase in ("audit", "mutate"):
        r = cli.invoke(main, [phase, "--run", "fx", "--results-dir", str(res_dir),
                              "--instance", F01])
        assert r.exit_code == 0, r.output
        assert "1 written" in r.output
        again = cli.invoke(main, [phase, "--run", "fx", "--results-dir", str(res_dir),
                                  "--instance", F01])
        assert "0 written" in again.output and "1 already done" in again.output
    audit = json.loads((res_dir / "fx" / "audit" / f"{F01}.json").read_text())
    assert audit["verdict"] == "stable"
    mut = json.loads((res_dir / "fx" / "mutation" / f"{F01}.json").read_text())
    assert mut["mutant_ids"] and set(mut["repro"]["outcomes"]) == set(mut["mutant_ids"])

    out = tmp_path / "report.md"
    r = cli.invoke(main, ["report", "--run", "fx", "--results-dir", str(res_dir),
                          "--out", str(out)])
    assert r.exit_code == 0, r.output
    text = out.read_text()
    assert "## Flaky audit (H4)" in text and "## Mutation score (H5)" in text
    flaky_row = next(ln for ln in text.splitlines() if ln.startswith("| `fixtures-a` | 1 |"))
    assert "| 0 |" in flaky_row
    assert "fix-changed lines only" in text


def test_report_without_quality_data_has_no_quality_sections() -> None:
    """The golden fixture report stays byte-identical: no audit or mutation data, no sections."""
    text = (ROOT / "eval" / "reports" / "fixtures.md").read_text()
    assert "Flaky audit" not in text and "Mutation score" not in text


def test_paired_bootstrap_is_seeded() -> None:
    mean, ci = paired_bootstrap([0.5, 0.25, 0.0, 0.75], seed=0)
    assert mean == 0.375 and ci is not None and ci[0] <= mean <= ci[1]
    assert paired_bootstrap([0.5, 0.25, 0.0, 0.75], seed=0) == (mean, ci)
    assert paired_bootstrap([]) == (None, None)


def test_report_check_and_failure_sheet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """repro report --check adds EVAL section 6 checks and the section 9 targets; repro
    failures writes the seeded hand-reading sheet (M9 tooling, run on fixtures here)."""
    monkeypatch.chdir(ROOT)
    cli = CliRunner()
    res_dir = tmp_path / "results"
    for cid in ("fixtures-a", "fixtures-b0"):
        r = cli.invoke(main, ["eval", "--config", f"eval/configs/{cid}.yaml", "--run-id", cid,
                              "--results-dir", str(res_dir)])
        assert r.exit_code == 0, r.output
    out = tmp_path / "report.md"
    r = cli.invoke(main, ["report", "--run", "fixtures-a", "--run", "fixtures-b0",
                          "--results-dir", str(res_dir), "--out", str(out), "--check",
                          "--a-config", "fixtures-a", "--b0-config", "fixtures-b0"])
    text = out.read_text()
    assert "## Checks on the eval (EVAL section 6)" in text and "## Targets" in text
    assert "| Completeness | pass |" in text and "| Model purity | pass |" in text
    assert "| Determinism of scoring | pass |" in text
    assert "| Harness agreement | not run |" in text  # no official report for fixtures
    assert "| Actual spend | $0.00 | hit |" in text
    assert r.exit_code == 0, r.output  # "not run" is not a failure

    sheet = tmp_path / "failures.md"
    r = cli.invoke(main, ["failures", "--run", "fixtures-a", "--results-dir", str(res_dir),
                          "--n", "15", "--out", str(sheet)])
    assert r.exit_code == 0, r.output
    body = sheet.read_text()
    assert "fixture__f03_wrong_reason_trap" in body  # the one fixtures-a didn't reproduce
    assert "could not find the relevant code" in body and "| Label |" in body
