"""The 10x flaky audit (EVAL H4). Needs the fix; no model calls.

Every emitted test runs 10 times on the buggy code and 10 times on the fixed code, each
run in a fresh sandbox with PYTHONHASHSEED 0 to 9. A test is flaky if its status is not
the same in all 10 runs of either state. The gold tests get the same audit as a control:
if they are flaky, the instance is an unstable environment and its Repro test is reported
in that row instead of counting as flaky (T8.7).

Ten runs catch a test that flips 10% of the time only about 65% of the time, so "0
flaky" means no test above roughly that rate is likely to have slipped through.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from repro.gate.checks import SandboxFactory
from repro.runner.pytest_runner import run_tests

SEEDS = tuple(range(10))
Verdict = Literal["stable", "flaky", "unstable_environment", "infra_error"]


class AuditResult(BaseModel):
    # test id -> status per run, in seed order
    buggy: dict[str, list[str]] = Field(default_factory=dict)
    fixed: dict[str, list[str]] = Field(default_factory=dict)
    flaky_tests: list[str] = Field(default_factory=list)
    infra_error: str = ""

    @property
    def flaky(self) -> bool:
        return bool(self.flaky_tests)


class InstanceAudit(BaseModel):
    repro: AuditResult
    gold: AuditResult
    verdict: Verdict

    @property
    def unstable_environment(self) -> bool:
        return self.verdict == "unstable_environment"

    @property
    def counts_as_flaky(self) -> bool:
        return self.verdict == "flaky"


def _runs(test_diff: str, test_ids: Sequence[str], fix_patch: str | None,
          factory: SandboxFactory, seeds: Sequence[int],
          timeout_s: float) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {t: [] for t in test_ids}
    for seed in seeds:
        sb = factory()
        try:
            if fix_patch is not None and not sb.apply_patch(fix_patch).ok:
                raise RuntimeError("fix does not apply")
            if not sb.apply_patch(test_diff).ok:
                raise RuntimeError("tests do not apply")
            res = run_tests(sb, list(test_ids), timeout_s=timeout_s, hash_seed=seed)
        finally:
            sb.close()
        for t in test_ids:
            o = res.outcomes.get(t)
            out[t].append(o.status.value if o else "missing")
    return out


def audit_tests(test_diff: str, test_ids: Sequence[str], fix_patch: str,
                factory: SandboxFactory, *, seeds: Sequence[int] = SEEDS,
                timeout_s: float = 180.0) -> AuditResult:
    try:
        buggy = _runs(test_diff, test_ids, None, factory, seeds, timeout_s)
        fixed = _runs(test_diff, test_ids, fix_patch, factory, seeds, timeout_s)
    except Exception as exc:  # sandbox trouble: reported, not counted either way
        return AuditResult(infra_error=f"{type(exc).__name__}: {exc}"[:300])
    flaky = [t for t in test_ids if len(set(buggy[t])) > 1 or len(set(fixed[t])) > 1]
    return AuditResult(buggy=buggy, fixed=fixed, flaky_tests=flaky)


def audit_instance(repro_diff: str, repro_ids: Sequence[str], fix_patch: str,
                   gold_diff: str, gold_ids: Sequence[str], factory: SandboxFactory, *,
                   seeds: Sequence[int] = SEEDS, timeout_s: float = 180.0) -> InstanceAudit:
    repro = audit_tests(repro_diff, repro_ids, fix_patch, factory, seeds=seeds,
                        timeout_s=timeout_s)
    gold = audit_tests(gold_diff, gold_ids, fix_patch, factory, seeds=seeds,
                       timeout_s=timeout_s)
    verdict: Verdict
    if repro.infra_error or gold.infra_error:
        verdict = "infra_error"
    elif gold.flaky:
        verdict = "unstable_environment"
    elif repro.flaky:
        verdict = "flaky"
    else:
        verdict = "stable"
    return InstanceAudit(repro=repro, gold=gold, verdict=verdict)
