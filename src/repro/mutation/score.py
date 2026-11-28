"""Run tests against mutants (DESIGN 5.8, EVAL H5). Sandbox-side execution.

Each mutant runs in its own fresh sandbox: the fix is applied, the one mutated file
replaces the fixed one, the tests under scoring are added, and they run once. Killed:
any of those tests fails, errors, times out or is missing from the log. Survived: all
pass. An infra error (sandbox trouble) is retried once, then the mutant is left out of
the denominator and listed (T8.5). Repro's tests and the gold tests are scored on the
identical mutant list (T8.8), so the paired difference cancels equivalent mutants.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import BaseModel, Field

from repro.gate.checks import SandboxFactory
from repro.models import TestStatus
from repro.mutation.generate import CAP, SEED, changed_lines, select_mutants
from repro.mutation.operators import Mutant
from repro.runner.pytest_runner import TestRunResult, run_tests
from repro.sandbox.base import SandboxError

Outcome = Literal["killed", "survived", "infra"]


class InfraError(Exception):
    pass


class Scores(BaseModel):
    outcomes: dict[str, Outcome] = Field(default_factory=dict)
    killed: int = 0
    valid: int = 0  # killed + survived; infra errors are excluded
    excluded: list[str] = Field(default_factory=list)

    @property
    def score(self) -> float | None:
        return self.killed / self.valid if self.valid else None


class MutationResult(BaseModel):
    mutant_ids: list[str]
    repro: Scores
    gold: Scores
    seed: int = SEED
    cap: int = CAP
    note: str = ""


def classify(result: TestRunResult, test_ids: Sequence[str]) -> Outcome:
    if result.timed_out:
        return "killed"
    for t in test_ids:
        o = result.outcomes.get(t)
        if o is None or o.status is not TestStatus.PASSED:
            return "killed"
    return "survived"


def score_mutants(mutant_ids: Sequence[str], run_one: Callable[[str], Outcome],
                  retries: int = 1) -> Scores:
    s = Scores()
    for mid in mutant_ids:
        outcome: Outcome = "infra"
        for _ in range(retries + 1):
            try:
                outcome = run_one(mid)
                break
            except InfraError:
                continue
        s.outcomes[mid] = outcome
        if outcome == "infra":
            s.excluded.append(mid)
        else:
            s.valid += 1
            s.killed += outcome == "killed"
    return s


def fixed_sources(fix_patch: str, factory: SandboxFactory) -> dict[str, str]:
    """The fixed versions of the Python files the fix changes."""
    sb = factory()
    try:
        res = sb.apply_patch(fix_patch)
        if not res.ok:
            raise InfraError(f"fix does not apply: {res.error}")
        out = {}
        for path in changed_lines(fix_patch):
            try:
                out[path] = sb.get_file(path).decode("utf-8")
            except (FileNotFoundError, UnicodeDecodeError):
                continue
        return out
    finally:
        sb.close()


def _runner(by_id: dict[str, Mutant], fix_patch: str, test_diff: str, test_ids: list[str],
            factory: SandboxFactory, timeout_s: float) -> Callable[[str], Outcome]:
    def run_one(mid: str) -> Outcome:
        m = by_id[mid]
        try:
            sb = factory()
        except SandboxError as exc:
            raise InfraError(str(exc)) from exc
        try:
            if not sb.apply_patch(fix_patch).ok:
                raise InfraError("fix does not apply")
            sb.put_file(m.path, m.source)
            if not sb.apply_patch(test_diff).ok:
                raise InfraError("tests do not apply on the mutant")
            return classify(run_tests(sb, test_ids, timeout_s=timeout_s), test_ids)
        except SandboxError as exc:
            raise InfraError(str(exc)) from exc
        finally:
            sb.close()

    return run_one


def score_instance(fix_patch: str, repro_diff: str, repro_ids: list[str],
                   gold_diff: str, gold_ids: list[str], factory: SandboxFactory, *,
                   timeout_s: float = 180.0, seed: int = SEED, cap: int = CAP) -> MutationResult:
    mutants = select_mutants(fixed_sources(fix_patch, factory), changed_lines(fix_patch),
                             seed=seed, cap=cap)
    by_id = {m.id: m for m in mutants}
    ids = [m.id for m in mutants]
    repro = score_mutants(ids, _runner(by_id, fix_patch, repro_diff, repro_ids, factory,
                                       timeout_s))
    gold = score_mutants(ids, _runner(by_id, fix_patch, gold_diff, gold_ids, factory,
                                      timeout_s))
    return MutationResult(mutant_ids=ids, repro=repro, gold=gold, seed=seed, cap=cap,
                          note="" if ids else "no mutants on the fix-changed lines")
