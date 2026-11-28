"""Flaky audit (TEST_SPEC M8: T8.6, T8.7)."""

from __future__ import annotations

from pathlib import Path

import pytest

import repro.eval.audit as audit_mod
from repro.eval.audit import audit_instance, audit_tests
from repro.sandbox.local import local_factory

F04 = Path(__file__).resolve().parents[1] / "fixtures" / "mini_repos" / "f04_hash_order"
FIX = (F04 / "fix.patch").read_text()
GOLD = (F04 / "gold_test.patch").read_text()
GOLD_IDS = ["tests/test_tag_order.py::test_first_seen_order_kept"]
CARELESS = (F04 / "cheats" / "C11.patch").read_text()
CARELESS_IDS = ["tests/test_c11.py::test_cheat_seed_dependent"]


def test_t8_6_flags_the_careless_test_and_passes_the_careful_one(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """T8.6: the hash-order fixture's careless test is flagged, the careful one passes,
    and a spy sees 10 fresh sandboxes with seeds 0 to 9 in each state."""
    seeds: list[int] = []
    real_run = audit_mod.run_tests

    def spy_run(sb, ids, **kw):  # type: ignore[no-untyped-def]
        seeds.append(kw["hash_seed"])
        return real_run(sb, ids, **kw)

    monkeypatch.setattr(audit_mod, "run_tests", spy_run)
    made = 0
    real = local_factory(F04 / "repo")

    def factory():  # type: ignore[no-untyped-def]
        nonlocal made
        made += 1
        return real()

    careless = audit_tests(CARELESS, CARELESS_IDS, FIX, factory, timeout_s=60)
    assert careless.flaky and careless.flaky_tests == CARELESS_IDS
    assert made == 20 and seeds == list(range(10)) * 2
    careful = audit_tests(GOLD, GOLD_IDS, FIX, real, timeout_s=60)
    assert not careful.flaky
    assert set(careful.buggy[GOLD_IDS[0]]) == {"FAILED"}
    assert set(careful.fixed[GOLD_IDS[0]]) == {"PASSED"}


def test_t8_7_flaky_gold_means_unstable_environment() -> None:
    """T8.7: when the gold test itself is flaky, the instance is an unstable environment,
    and its Repro test is not counted as flaky."""
    factory = local_factory(F04 / "repo")
    r = audit_instance(CARELESS, CARELESS_IDS, FIX, CARELESS, CARELESS_IDS, factory,
                       timeout_s=60)
    assert r.unstable_environment and r.verdict == "unstable_environment"
    assert r.counts_as_flaky is False
    ok = audit_instance(CARELESS, CARELESS_IDS, FIX, GOLD, GOLD_IDS, factory, timeout_s=60)
    assert not ok.unstable_environment and ok.counts_as_flaky and ok.verdict == "flaky"
    clean = audit_instance(GOLD, GOLD_IDS, FIX, GOLD, GOLD_IDS, factory, timeout_s=60)
    assert clean.verdict == "stable" and clean.counts_as_flaky is False
