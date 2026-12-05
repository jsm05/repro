"""`repro action`: the GitHub Action (M11).

On a bug issue, run the agent and the online gate inside the repository's own CI job (the
job has already installed the project), and write a comment only if the gate passed.
A monthly token budget per repository is checked before any model call and caps the run.

Safety, because issue text reaches the model and the agent's commands run on the CI runner
(`LocalSandbox` is not a security boundary):
- A run starts only on a `labeled` event: someone with triage rights applied the label to
  another person's issue, or a trusted author (owner, member, collaborator) labelled their
  own. One event, one run.
- The model keys are never passed to the agent's commands (`LocalSandbox.exec` uses a
  minimal environment), and the action refuses to run if `actions/checkout` left a token
  in `.git/config` (use `persist-credentials: false`).
- The comment is built from verified fields only: the candidate diff, the gate-verified
  test ids and the failure output of a fresh run.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repro.baseline.retrieval import DirRepo
from repro.config import EvalConfig
from repro.eval.execute import LLMFactory
from repro.models import TestStatus
from repro.product.local_run import LocalRunResult, RepoConfig, local_instance, run_local
from repro.runner.pytest_runner import run_tests
from repro.sandbox.local import LocalSandbox, local_factory

TRUSTED_AUTHORS = ("OWNER", "MEMBER", "COLLABORATOR")


class ActionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Trigger:
    action: str
    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    added_label: str | None
    author_association: str
    author: str
    sender: str


def parse_event(event: dict[str, Any]) -> Trigger:
    issue = event.get("issue")
    if not isinstance(issue, dict):
        raise ActionError("not an issue event (no `issue` in the payload)")
    added = (event.get("label") or {}).get("name") if event.get("label") else None
    return Trigger(action=str(event.get("action", "")), number=int(issue.get("number", 0)),
                   title=str(issue.get("title") or ""), body=str(issue.get("body") or ""),
                   labels=tuple(str(lab.get("name", "")) for lab in issue.get("labels") or []),
                   added_label=added,
                   author_association=str(issue.get("author_association") or "NONE"),
                   author=str((issue.get("user") or {}).get("login", "")),
                   sender=str((event.get("sender") or {}).get("login", "")))


def trigger_ok(t: Trigger, label: str) -> tuple[bool, str]:
    """GitHub sends `labeled` (as well as `opened`) when an issue is created with labels, so
    only `labeled` starts a run, and it starts exactly one. The label counts if someone other
    than the author applied it (that takes triage rights), or if the author is trusted. An
    issue template that labels an outsider's issue on creation doesn't start a run."""
    if t.action != "labeled":
        return False, f"ignored issue action `{t.action}` (runs start on `labeled`)"
    if t.added_label != label:
        return False, f"the label added was not `{label}`"
    if t.sender and t.sender != t.author:
        return True, ""
    if t.author_association in TRUSTED_AUTHORS:
        return True, ""
    return False, ("the author is not trusted (owner, member or collaborator) and labelled "
                   f"the issue themselves; a maintainer can apply `{label}` to start a run")


@dataclass
class Usage:
    month: str
    tokens: int = 0

    @classmethod
    def load(cls, path: Path, today: dt.date) -> Usage:
        month = today.strftime("%Y-%m")
        if path.is_file():
            data = json.loads(path.read_text())
            if data.get("month") == month:
                return cls(month=month, tokens=int(data.get("tokens", 0)))
        return cls(month=month)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"month": self.month, "tokens": self.tokens}) + "\n")


def capped_config(cfg: EvalConfig, *, budget_tokens: int, used: int,
                  max_minutes: float | None = None) -> EvalConfig:
    """Cap the run by what's left of the monthly budget, and its wall clock by `max_minutes`
    so the agent stops on its own (and records its tokens) before the job timeout."""
    left = max(0, budget_tokens - used)
    upd: dict[str, Any] = {"per_bug_tokens": min(cfg.per_bug_tokens, left)}
    if max_minutes is not None:
        upd["hard_cap_minutes"] = min(cfg.hard_cap_minutes, max_minutes)
        upd["active_minutes"] = min(cfg.active_minutes, max_minutes)
    return cfg.model_copy(update=upd)


@dataclass
class ActionResult:
    comment: bool
    reason: str
    comment_path: Path | None = None
    tokens: int = 0
    run: LocalRunResult | None = None


def _persisted_credentials(repo_dir: Path) -> bool:
    proc = subprocess.run(["git", "config", "--get-regexp", r"^http\..*\.extraheader$"],
                          cwd=repo_dir, capture_output=True, text=True)
    return bool(proc.stdout.strip())


def _failure_output(repo_dir: Path, diff: str, test_ids: list[str], timeout_s: float) -> str:
    """Rerun the candidate on a fresh copy of the current code, for the comment."""
    with LocalSandbox(repo_dir) as sb:
        applied = sb.apply_patch(diff)
        if not applied.ok:
            return f"(could not re-apply the test: {applied.error})"
        res = run_tests(sb, test_ids, timeout_s=timeout_s)
    parts = []
    for tid in test_ids:
        o = res.outcomes.get(tid)
        if o is None or o.status not in (TestStatus.FAILED, TestStatus.ERROR):
            continue
        f = o.failure
        detail = f"{f.exc_type}: {f.message}".strip(": ") if f else o.status.value
        parts.append(f"{tid}\n    {detail[:600]}")
    return "\n".join(parts) or "(no failure captured on the rerun)"


def comment_text(res: LocalRunResult, failure: str, head: str) -> str:
    assert res.candidate is not None
    tests = " ".join(res.candidate.test_ids)
    return (
        "**Repro wrote a test that fails on the current code for the reason in this issue.**\n\n"
        "This is a suggestion: the test was checked to fail for the right reason, the same "
        "way 3 times out of 3, and to run the code under test. It has not been checked "
        "against a fix.\n\n"
        f"Failure on `{head}`:\n\n```\n{failure}\n```\n\n"
        f"<details><summary>The test ({len(res.candidate.test_ids)} test(s))</summary>\n\n"
        f"```diff\n{res.candidate.diff}```\n\n</details>\n\n"
        f"Run it: save the diff as `repro.patch`, then `git apply repro.patch && "
        f"python -m pytest {tests}`\n\n"
        f"Model: {', '.join(res.models) or 'n/a'}. Tokens: {res.tokens_in + res.tokens_out:,}.\n"
    )


def run_action(event: dict[str, Any], repo_dir: Path, *, label: str, budget_tokens: int,
               usage_path: Path, out_dir: Path, cfg: EvalConfig, llm_factory: LLMFactory,
               test_dirs: list[str], today: dt.date, max_minutes: float | None = None,
               prices: dict[str, tuple[float, float] | None] | None = None) -> ActionResult:
    if _persisted_credentials(repo_dir):
        raise ActionError("actions/checkout left a token in .git/config; the agent's commands "
                          "run on this runner, so check out with `persist-credentials: false`")
    trig = parse_event(event)
    ok, why = trigger_ok(trig, label)
    if not ok:
        return ActionResult(False, f"skipped: {why}")
    usage = Usage.load(usage_path, today)
    if usage.tokens >= budget_tokens:
        return ActionResult(False, f"skipped: the monthly budget is spent ({usage.tokens:,} of "
                                   f"{budget_tokens:,} tokens in {usage.month})")
    run_cfg = capped_config(cfg, budget_tokens=budget_tokens, used=usage.tokens,
                            max_minutes=max_minutes)
    issue_text = f"# {trig.title}\n\n{trig.body}"
    inst = local_instance(repo_dir.resolve().name, issue_text,
                          RepoConfig(install=["true"], test_dirs=test_dirs))
    res = run_local(inst, DirRepo(repo_dir), local_factory(repo_dir), run_cfg, llm_factory,
                    out_dir, f"issue-{trig.number}", prices=prices)
    tokens = res.tokens_in + res.tokens_out
    usage.tokens += tokens
    usage.save(usage_path)
    if not (res.gate_passed and res.candidate is not None):
        why = "no test was written" if res.candidate is None else "the gate did not pass"
        return ActionResult(False, f"no comment: {why} ({res.stop_reason})", tokens=tokens,
                            run=res)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo_dir,
                          capture_output=True, text=True).stdout.strip() or "HEAD"
    failure = _failure_output(repo_dir, res.candidate.diff, res.candidate.test_ids,
                              cfg.gate_timeout_s)
    path = out_dir / f"issue-{trig.number}" / "comment.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(comment_text(res, failure, head))
    return ActionResult(True, "gate passed: comment written", path, tokens, res)
