"""Checks on the eval itself (EVAL section 6), targets (section 9), failure-note pick
(section 8). M9 tooling: runs over finished results only, never calls a model."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from repro.eval.checks import (
    budget_invariants,
    completeness,
    determinism,
    failure_sample,
    harness_agreement,
    memorisation,
    model_purity,
    overlap,
    targets,
)
from repro.eval.rows import ResultRow
from repro.models import InstanceOutcome as O

R, W, N, X = O.REPRODUCED, O.WRONG_TEST, O.NO_TEST, O.INFRA_ERROR


def row(i: int, out: O = N, *, cid: str = "A-main", gated: O | None = None,
        **kw: Any) -> ResultRow:
    base: dict[str, Any] = dict(
        run_id="main", instance_id=f"i{i:02d}", config_id=cid, config_hash="h",
        kind="agent", logical_model="primary", model="mistral", outcome=out,
        outcome_gated=gated if gated is not None else out)
    base.update(kw)
    return ResultRow(**base)


IDS = [f"i{i:02d}" for i in range(4)]


def test_completeness_needs_one_row_per_unit() -> None:
    ok = completeness({"A-main": [row(i) for i in range(4)]}, IDS)
    assert ok.passed
    missing = completeness({"A-main": [row(0), row(1), row(1)]}, IDS)
    assert not missing.passed
    assert "missing i02, i03" in missing.detail and "duplicate i01" in missing.detail
    deferred = completeness({"A-main": [row(i, deferrals=4 if i == 0 else 0)
                                        for i in range(4)]}, IDS)
    assert not deferred.passed and "i00" in deferred.detail


def test_model_purity_flags_mixed_rows_and_second_models() -> None:
    assert model_purity([row(0), row(1)]).passed
    assert not model_purity([row(0), row(1, mixed=True)]).passed
    two = model_purity([row(0), row(1, model="other")])
    assert not two.passed and "other" in two.detail


def test_budget_invariants() -> None:
    rows = [row(0, tokens_in=500_000, tokens_out=50_000), row(1, tokens_in=10, tokens_out=1)]
    assert budget_invariants(rows, per_bug=600_000, run_total=1_000_000).passed
    over = budget_invariants(rows, per_bug=100_000, run_total=1_000_000)
    assert not over.passed and "i00" in over.detail
    assert not budget_invariants(rows, per_bug=600_000, run_total=100).passed


def test_harness_agreement_counts_scored_instances_and_lists_disagreements() -> None:
    rows = [row(0, R), row(1, R), row(2, W), row(3, R)]
    official = {"i00": "resolved", "i01": "unresolved", "i02": "unresolved",
                "i03": "not scored"}
    c = harness_agreement(rows, official, exceptions={})
    assert (c.agree, c.scored) == (2, 3) and c.disagreements == ["i01"]
    assert not c.check.passed  # 67% < 95%
    explained = harness_agreement(rows, official,
                                  exceptions={"i01": {"official": "unresolved"}})
    assert explained.disagreements == [] and explained.explained == ["i01"]
    assert explained.check.passed


def test_overlap_is_normalised_token_overlap_on_added_lines() -> None:
    a = "+def test_x():\n+    assert f(1) == 2\n"
    assert overlap(a, a) == 1.0
    assert overlap(a, "+def test_y():\n+    assert g(3) == 4\n") < 0.6
    assert overlap("", a) == 0.0


def test_memorisation_share_and_s_without() -> None:
    gold = "+def test_x():\n+    assert f(1) == 2\n"
    rows = [row(0, R), row(1, R), row(2, N)]
    diffs = {"i00": gold, "i01": "+def test_q():\n+    assert h() is None\n"}
    m = memorisation(rows, diffs, {"i00": gold, "i01": gold, "i02": gold})
    assert m.high == ["i00"] and m.share == 0.5
    assert (m.s_without, m.n_without) == (1, 2)


def test_determinism_compares_two_builds() -> None:
    assert determinism(lambda: "same").passed
    texts = iter(["a", "b"])
    assert not determinism(lambda: next(texts)).passed


def test_targets_table_marks_hit_and_miss() -> None:
    a = [row(i, R if i < 6 else N, tokens_in=100_000) for i in range(10)]
    b0 = [row(i, R if i < 1 else N, cid="B0-main", kind="B0") for i in range(10)]
    t = {name: (value, hit) for name, value, hit in targets(
        a, b0, gate_precision=0.9, flaky_rate=0.0, mutation_gap=-0.05,
        harness_rate=0.97, routes_free=True)}
    assert t["A-main always-emit S on Test"][1] is True  # 60% >= 35%
    assert t["Median tokens per bug (A-main)"][1] is True
    assert t["Gate precision"][1] is True and t["Audit flaky rate"][1] is True
    assert t["Mutation score gap to gold tests"][1] is True
    assert t["Actual spend"] == ("$0.00", True)
    assert t["A-main beats B0-main (McNemar)"][1] is False  # 5 vs 0 discordant: p = 0.0625
    missing = {n: h for n, _, h in targets(a, b0, gate_precision=None, flaky_rate=None,
                                           mutation_gap=None, harness_rate=None,
                                           routes_free=True)}
    assert missing["Gate precision"] is None  # not measured is not a miss


def test_failure_sample_is_seeded_and_only_non_reproduced() -> None:
    rows = [row(i, R if i % 3 == 0 else W) for i in range(40)]
    a = failure_sample(rows, n=15, seed=7)
    assert a == failure_sample(rows, n=15, seed=7) and len(a) == 15
    assert all(int(i[1:]) % 3 != 0 for i in a)
    assert failure_sample(rows, n=15, seed=8) != a
    assert len(failure_sample(rows[:6], n=15)) == 4


def test_leak_scan_skips_post_run_events_and_separates_model_authored_text(
        tmp_path: Path) -> None:
    """A gold name in the oracle's verdict isn't a leak (the model never sees it); one the
    model wrote itself is listed apart; one in a tool result it didn't write is a leak."""
    import json

    from repro.eval.checks import leak_scan
    from repro.models import SealedView

    sealed = {"i00": SealedView(gold_fix_patch="", gold_test_patch="",
                                fail_to_pass=["t.py::test_gold_name_here"], pass_to_pass=[])}
    traces = tmp_path / "traces"
    traces.mkdir()
    (tmp_path / "candidates").mkdir()

    def write(events: list[tuple[str, str]], diff: str = "") -> tuple[list[str], list[str]]:
        (traces / "i00.jsonl").write_text("".join(
            json.dumps({"seq": k, "type": t, "payload": {"text": s}}) + "\n"
            for k, (t, s) in enumerate(events)))
        (tmp_path / "candidates" / "i00.diff").write_text(diff)
        return leak_scan(tmp_path, sealed)

    assert write([("oracle", "F→P test_gold_name_here"), ("freeze", "test_gold_name_here")]) \
        == ([], [])
    leaks, authored = write([("gate_check", "test_gold_name_here fails")],
                            diff="+def test_gold_name_here():\n")
    assert leaks == [] and authored == ["i00: fail_to_pass in gate_check"]
    leaks, _ = write([("tool_call", "output mentions test_gold_name_here")])
    assert leaks == ["i00: fail_to_pass in tool_call"]


FIX = """\
diff --git a/pkg/m.py b/pkg/m.py
--- a/pkg/m.py
+++ b/pkg/m.py
@@ -1,3 +1,4 @@
 def keep_attrs_default(x):
     if keep_attrs is None:
-        return compute(x, flag=False)
+        if keep_attrs is None:
+        return compute(x, flag=keep_attrs_flag_value)
"""


def test_leak_scan_leaves_out_markers_already_in_the_repo(tmp_path: Path) -> None:
    """D-M9-4: markers already in the repo at the base commit aren't sealed, so finding them
    isn't a leak. Lines the gold fix keeps or removes are in the repo by definition, and
    fetched base files (when given) rule out the rest."""
    import json

    from repro.eval.checks import leak_scan
    from repro.models import SealedView

    sealed = {"i00": SealedView(gold_fix_patch=FIX, gold_test_patch="",
                                fail_to_pass=["t.py::test_depth_invalid_value"],
                                pass_to_pass=[])}
    (tmp_path / "traces").mkdir()
    (tmp_path / "traces" / "i00.jsonl").write_text(json.dumps(
        {"seq": 0, "type": "llm_call", "payload": {"raw_note":
         "if keep_attrs is None: then return compute(x, flag=keep_attrs_flag_value) and "
         "test_depth_invalid_value"}})
        + "\n")
    leaks, _ = leak_scan(tmp_path, sealed)
    assert leaks == ["i00: fail_to_pass in llm_call", "i00: fix_line in llm_call"]
    # The kept line (`if keep_attrs is None:`) is context in the fix: never a marker. The new
    # line `return compute(...)` is, until the base files show it was already there.
    leaks, _ = leak_scan(tmp_path, sealed, repo_texts={
        "i00": "return compute(x, flag=keep_attrs_flag_value)\ndef test_depth_invalid_value():"})
    assert leaks == []


def test_repo_texts_fetch_the_files_both_gold_patches_touch(tmp_path: Path) -> None:
    from repro.eval.checks import repo_texts

    got: list[tuple[str, str, str]] = []

    def fetch(repo: str, commit: str, path: str) -> str:
        got.append((repo, commit, path))
        return f"<{path}>"

    records = {"i00": {"repo": "o/r", "base_commit": "abc", "patch": FIX,
                       "test_patch": FIX.replace("pkg/m.py", "tests/test_m.py"),
                       "problem_statement": "the issue names `flag=keep_attrs_flag_value`"}}
    texts = repo_texts(records, ["i00"], fetch)
    assert sorted(p for _, _, p in got) == ["pkg/m.py", "tests/test_m.py"]
    assert "<pkg/m.py>" in texts["i00"] and "<tests/test_m.py>" in texts["i00"]
    assert "flag=keep_attrs_flag_value" in texts["i00"]  # the issue is public, not sealed
