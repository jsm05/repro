"""M11: the GitHub Action. On a bug issue, write a test in the repo's own CI and comment it
only if the gate passed, within a monthly token budget."""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repro.config import EvalConfig
from repro.eval.execute import LLMHandle
from repro.llm.budget import Ledger
from repro.llm.fake import FakeLLM
from repro.product.action import ActionError, Usage, parse_event, run_action, trigger_ok
from tests.helpers import FIXTURES_ROOT
from tests.unit.test_agent import act, write

F01 = FIXTURES_ROOT / "f01_off_by_one"
CFG = EvalConfig(config_id="action", kind="agent", llm="live", gate_timeout_s=30)
DEC = dt.date(2026, 12, 5)


def event(action: str = "labeled", labels: tuple[str, ...] = ("bug",), assoc: str = "NONE",
          title: str = "paginate returns one item too few", author: str = "someone",
          sender: str = "maintainer") -> dict[str, Any]:
    return {"action": action, "label": {"name": "bug"} if action == "labeled" else None,
            "sender": {"login": sender},
            "issue": {"number": 7, "title": title, "body": (F01 / "issue.md").read_text(),
                      "author_association": assoc, "user": {"login": author},
                      "labels": [{"name": n} for n in labels]}}


def test_only_trusted_bug_issues_trigger() -> None:
    """Anyone can open an issue on a public repo, and issue text reaches the model. GitHub
    sends `labeled` (and `opened`) when an issue is created with labels, so only `labeled`
    starts a run, once. It counts if someone other than the author applied the label (they
    need triage rights to), or if the author is an owner, member or collaborator. An issue
    template that auto-labels an outsider's issue doesn't start a run."""
    assert trigger_ok(parse_event(event()), "bug") == (True, "")
    assert trigger_ok(parse_event(event(author="me", sender="me", assoc="OWNER")), "bug")[0]
    ok, why = trigger_ok(parse_event(event(author="rando", sender="rando")), "bug")
    assert not ok and "trusted" in why
    ok, why = trigger_ok(parse_event(event("opened", assoc="OWNER")), "bug")
    assert not ok and "labeled" in why  # the matching `labeled` event does the work
    lab = event()
    lab["label"] = {"name": "docs"}
    assert not trigger_ok(parse_event(lab), "bug")[0]  # some other label was added
    with pytest.raises(ActionError, match="issue"):
        parse_event({"action": "opened"})


def test_usage_is_monthly(tmp_path: Path) -> None:
    p = tmp_path / "usage.json"
    u = Usage.load(p, DEC)
    assert u.month == "2026-12" and u.tokens == 0
    u.tokens = 400
    u.save(p)
    assert Usage.load(p, DEC).tokens == 400
    assert Usage.load(p, dt.date(2027, 1, 1)).tokens == 0  # a new month starts fresh


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    shutil.copytree(F01 / "repo", repo)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return repo


def _factory(script: list[str], ledger: Ledger) -> Any:
    return lambda iid: LLMHandle(FakeLLM(list(script)), ledger=ledger)


def test_gate_pass_writes_a_comment_and_counts_tokens(tmp_path: Path) -> None:
    """T11.3: the comment carries the test, the failure output and the token count."""
    repo = _repo(tmp_path)
    usage = tmp_path / "usage.json"
    script = [act("view", path="pager/pages.py"), write(), act("check"), act("submit")]
    res = run_action(event(), repo, label="bug", budget_tokens=1_000_000, usage_path=usage,
                     out_dir=tmp_path / "out", cfg=CFG,
                     llm_factory=_factory(script, Ledger(tmp_path / "l.jsonl")),
                     test_dirs=["tests"], today=DEC)
    assert res.comment and res.comment_path is not None
    text = res.comment_path.read_text()
    assert "fails on the current code" in text
    assert "test_full_page_has_size_items" in text and "AssertionError" in text
    assert "```diff" in text and "pytest" in text
    assert "suggestion" in text.lower()  # never presented as verified against a fix
    assert "Tokens:" in text
    assert Usage.load(usage, DEC).tokens == res.tokens > 0


def test_gate_fail_posts_nothing(tmp_path: Path) -> None:
    """T11.1: the gate fails, so no comment."""
    repo = _repo(tmp_path)
    passing = ("from pager.pages import paginate\n\n\ndef test_ok():\n"
               "    assert paginate([1, 2, 3], 0, 1) is not None\n")
    script = [write(passing), act("check"), act("abstain", reason="cannot reproduce")]
    res = run_action(event(), repo, label="bug", budget_tokens=1_000_000,
                     usage_path=tmp_path / "usage.json", out_dir=tmp_path / "out", cfg=CFG,
                     llm_factory=_factory(script, Ledger(tmp_path / "l.jsonl")),
                     test_dirs=["tests"], today=DEC)
    assert not res.comment and res.comment_path is None
    assert "gate" in res.reason


def test_exhausted_budget_skips_before_any_model_call(tmp_path: Path) -> None:
    """T11.2: the monthly budget is spent: no run, no comment."""
    repo = _repo(tmp_path)
    usage = tmp_path / "usage.json"
    Usage(month="2026-12", tokens=1000).save(usage)

    def boom(iid: str) -> LLMHandle:
        raise AssertionError("no model call when the budget is spent")

    res = run_action(event(), repo, label="bug", budget_tokens=1000, usage_path=usage,
                     out_dir=tmp_path / "out", cfg=CFG, llm_factory=boom,
                     test_dirs=["tests"], today=DEC)
    assert not res.comment and "budget" in res.reason


def test_the_run_is_capped_by_what_is_left_of_the_budget(tmp_path: Path) -> None:
    from repro.product.action import capped_config

    assert capped_config(CFG, budget_tokens=10_000, used=4_000).per_bug_tokens == 6_000
    assert capped_config(CFG, budget_tokens=10**9, used=0).per_bug_tokens == CFG.per_bug_tokens


def test_the_run_ends_well_inside_the_job_timeout() -> None:
    """The demo's second run hit the 60-minute job timeout (the agent's own hard cap is 120
    minutes), so it was killed before it could record its tokens. The Action caps the
    agent's wall clock below the job's, so it always stops on its own and saves usage."""
    from repro.product.action import capped_config

    cfg = capped_config(CFG, budget_tokens=10**9, used=0, max_minutes=40)
    assert cfg.hard_cap_minutes == 40 and cfg.active_minutes <= 40
    assert capped_config(CFG, budget_tokens=10**9, used=0, max_minutes=500).hard_cap_minutes \
        == CFG.hard_cap_minutes


def test_refuses_to_run_with_persisted_checkout_credentials(tmp_path: Path) -> None:
    """The agent's commands run on the CI runner. A token left in .git/config by
    actions/checkout would be readable, so the action insists on persist-credentials: false."""
    repo = _repo(tmp_path)
    subprocess.run(["git", "config", "http.https://github.com/.extraheader",
                    "AUTHORIZATION: basic xyz"], cwd=repo, check=True)
    with pytest.raises(ActionError, match="persist-credentials"):
        run_action(event(), repo, label="bug", budget_tokens=10**6,
                   usage_path=tmp_path / "u.json", out_dir=tmp_path / "out", cfg=CFG,
                   llm_factory=_factory([], Ledger(tmp_path / "l.jsonl")),
                   test_dirs=["tests"], today=DEC)


def test_action_cli_skips_untrusted_issues_and_says_so(tmp_path: Path) -> None:
    from repro.cli import main

    ev = tmp_path / "event.json"
    ev.write_text(json.dumps(event(author="rando", sender="rando")))
    gh_out = tmp_path / "gh_output"
    out = CliRunner().invoke(main, ["action", "--event", str(ev), "--repo", str(_repo(tmp_path)),
                                    "--usage", str(tmp_path / "u.json"),
                                    "--out", str(tmp_path / "out"),
                                    "--github-output", str(gh_out)])
    assert out.exit_code == 0, out.output
    assert "comment=false" in gh_out.read_text()
    assert "trusted" in out.output
