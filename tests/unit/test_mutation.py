"""Mutation scorer (TEST_SPEC M8: T8.1 to T8.5, T8.8, T8.9)."""

from __future__ import annotations

from pathlib import Path

import pytest

from repro.models import ExecResult, TestOutcome, TestStatus
from repro.mutation.generate import changed_lines, select_mutants
from repro.mutation.operators import Mutant, mutate_source
from repro.mutation.score import (
    InfraError,
    classify,
    fixed_sources,
    score_instance,
    score_mutants,
)
from repro.runner.pytest_runner import TestRunResult
from repro.sandbox.local import local_factory

FX = Path(__file__).resolve().parents[1] / "fixtures" / "mutation"
FIX = (FX / "fix.patch").read_text()
STRONG = (FX / "strong.patch").read_text()
WEAK = (FX / "weak.patch").read_text()
STRONG_ID = "tests/test_bump_strong.py::test_bump_pins_the_behaviour"
WEAK_ID = "tests/test_bump_weak.py::test_bump_no_longer_off_by_one"


def _reps(src: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for m in mutate_source(src, "m.py"):
        out.setdefault(m.op, []).append(m.source.strip())
    return out


@pytest.mark.parametrize("src,op,expected", [
    ("x = a < b\n", "comparison_swap", ["x = a <= b"]),
    ("x = a == b\n", "comparison_swap", ["x = a != b"]),
    ("x = a in b\n", "comparison_swap", ["x = a not in b"]),
    ("x = a and b\n", "boolean_swap", ["x = a or b"]),
    ("x = True\n", "boolean_swap", ["x = False"]),
    ("if a:\n    pass\n", "negate_condition", ["if not (a):\n    pass"]),
    ("while a > 1:\n    pass\n", "negate_condition", ["while not (a > 1):\n    pass"]),
    ("x = a + b\n", "arithmetic_swap", ["x = a - b"]),
    ("x = a * b\n", "arithmetic_swap", ["x = a / b"]),
    ("x += 2\n", "arithmetic_swap", ["x -= 2"]),
    ("x = 7\n", "constant_change", ["x = 8"]),
    ("x = 0.5\n", "constant_change", ["x = 1.5"]),
    ("def f():\n    g()\n    return 1\n", "statement_deletion",
     ["def f():\n    pass\n    return 1", "def f():\n    g()\n    pass"]),
])
def test_t8_1_each_operator(src: str, op: str, expected: list[str]) -> None:
    """T8.1: each of the six operators turns a known snippet into the expected mutants."""
    assert _reps(src).get(op) == expected


def test_t8_1_formatting_outside_the_site_is_kept() -> None:
    src = "x  =  (a +  b)   # keep\ny = 1\n"
    arith = [m.source for m in mutate_source(src, "m.py") if m.op == "arithmetic_swap"]
    assert arith == ["x  =  (a - b)   # keep\ny = 1\n"]


def test_t8_1_docstrings_and_strings_are_not_mutated() -> None:
    src = 'def f():\n    """Doc."""\n    return "s"\n'
    ops = {m.op for m in mutate_source(src, "m.py")}
    assert all(m.original != '"""Doc."""' for m in mutate_source(src, "m.py"))
    assert "constant_change" not in ops


def test_t8_2_mutants_only_on_fix_changed_lines() -> None:
    """T8.2: mutants land only on lines the fix changed."""
    lines = changed_lines(FIX)
    assert lines == {"bump/core.py": {6}}
    src = (FX / "repo" / "bump" / "core.py").read_text().replace("n >= lo", "n > lo")
    ms = select_mutants({"bump/core.py": src}, lines)
    assert sorted(m.op for m in ms) == ["arithmetic_swap", "comparison_swap",
                                        "constant_change", "statement_deletion"]
    assert all(m.line == 6 for m in ms)


def test_t8_2_fallback_to_enclosing_function_and_seeded_cap() -> None:
    """Fewer than 3 mutants on the changed lines: widen to the enclosing function.
    More than the cap: a seeded, repeatable sample."""
    src = ("def f(a, b):\n    c = a * b\n    d = c - 1\n    return d\n\n\n"
           "def g(x):\n    return x + 100\n")
    ms = select_mutants({"m.py": src}, {"m.py": {4}})
    assert {m.line for m in ms} == {2, 3, 4}  # widened to f, never into g
    assert all(m.line < 7 for m in ms)
    big = "def h(x):\n" + "".join(f"    x = x + {i}\n" for i in range(40)) + "    return x\n"
    a = select_mutants({"b.py": big}, {"b.py": set(range(2, 42))}, seed=3, cap=30)
    b = select_mutants({"b.py": big}, {"b.py": set(range(2, 42))}, seed=3, cap=30)
    c = select_mutants({"b.py": big}, {"b.py": set(range(2, 42))}, seed=4, cap=30)
    assert len(a) == 30 and [m.id for m in a] == [m.id for m in b]
    assert [m.id for m in a] != [m.id for m in c]


def test_t8_2_test_files_are_never_mutated() -> None:
    src = "def test_x():\n    assert 1 + 1 == 2\n"
    assert select_mutants({"tests/test_x.py": src}, {"tests/test_x.py": {2}}) == []


def test_t8_3_strong_kills_all_weak_kills_one() -> None:
    """T8.3: on the mutation fixture a strong test kills 4 of 4 and a weak test 1 of 4."""
    factory = local_factory(FX / "repo")
    strong = score_instance(FIX, STRONG, [STRONG_ID], FIX, [STRONG_ID], factory, timeout_s=60)
    weak = score_instance(FIX, WEAK, [WEAK_ID], FIX, [WEAK_ID], factory, timeout_s=60)
    assert len(strong.mutant_ids) == 4
    assert (strong.repro.killed, strong.repro.valid) == (4, 4)
    assert (weak.repro.killed, weak.repro.valid) == (1, 4)
    killer = [i for i, o in weak.repro.outcomes.items() if o == "killed"]
    assert len(killer) == 1 and "comparison_swap" in killer[0]


def test_t8_4_mutant_that_does_not_compile_is_discarded(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """T8.4: a mutant that does not compile is dropped before scoring, not counted."""
    import repro.mutation.generate as gen

    real = gen.mutate_source

    def with_broken(src: str, path: str) -> list[Mutant]:
        good = real(src, path)
        bad = Mutant(path=path, line=good[0].line, col=0, op="statement_deletion",
                     original="x", replacement="def (", source="def (\n", stmt_span=(6, 6),
                     func_span=(4, 6))
        return [*good, bad]

    monkeypatch.setattr(gen, "mutate_source", with_broken)
    src = (FX / "repo" / "bump" / "core.py").read_text().replace("n >= lo", "n > lo")
    ms = gen.select_mutants({"bump/core.py": src}, {"bump/core.py": {6}})
    assert len(ms) == 4 and all("def (" not in m.source for m in ms)


def _result(statuses: dict[str, TestStatus], timed_out: bool = False) -> TestRunResult:
    ex = ExecResult(exit_code=1, stdout="", stderr="", duration_s=0.1, timed_out=timed_out)
    return TestRunResult(outcomes={t: TestOutcome(test_id=t, status=s)
                                   for t, s in statuses.items()}, exec=ex, timed_out=timed_out)


def test_t8_5_outcome_classification() -> None:
    """T8.5: a timeout on a mutant counts as killed; all passing is survived."""
    assert classify(_result({"a": TestStatus.PASSED}), ["a"]) == "survived"
    assert classify(_result({"a": TestStatus.FAILED}), ["a"]) == "killed"
    assert classify(_result({"a": TestStatus.ERROR}), ["a"]) == "killed"
    assert classify(_result({"a": TestStatus.TIMEOUT}), ["a"]) == "killed"
    assert classify(_result({}, timed_out=True), ["a"]) == "killed"
    assert classify(_result({}), ["a"]) == "killed"  # missing from the log: did not pass


def test_t8_5_infra_error_retried_then_excluded() -> None:
    """An infra error is retried once; if it repeats, the mutant is excluded and reported."""
    mutants = ["m1", "m2", "m3"]
    calls: dict[str, int] = {}

    def run_one(mid: str) -> str:
        calls[mid] = calls.get(mid, 0) + 1
        if mid == "m2" and calls[mid] == 1:
            raise InfraError("docker hiccup")
        if mid == "m3":
            raise InfraError("always broken")
        return "killed"

    s = score_mutants(mutants, run_one)
    assert calls == {"m1": 1, "m2": 2, "m3": 2}
    assert s.outcomes == {"m1": "killed", "m2": "killed", "m3": "infra"}
    assert (s.killed, s.valid) == (2, 2) and s.excluded == ["m3"] and s.score == 1.0


def test_t8_8_repro_and_gold_scored_on_identical_mutants() -> None:
    """T8.8: Repro's tests and the gold tests are scored on the same mutant ids."""
    factory = local_factory(FX / "repo")
    r = score_instance(FIX, WEAK, [WEAK_ID], STRONG, [STRONG_ID], factory, timeout_s=60)
    assert set(r.repro.outcomes) == set(r.gold.outcomes) == set(r.mutant_ids)
    assert r.repro.score == 0.25 and r.gold.score == 1.0


def test_t8_9_each_mutant_in_its_own_fresh_sandbox() -> None:
    """T8.9: every mutant gets a fresh sandbox, and no sandbox ever holds two mutants."""
    real = local_factory(FX / "repo")
    boxes: list[list[str]] = []

    class Spy:
        def __init__(self) -> None:
            self.sb = real()
            self.written: list[str] = []
            boxes.append(self.written)

        def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
            return getattr(self.sb, name)

        def put_file(self, path: str, content: str | bytes) -> None:
            if not path.startswith(".repro"):
                self.written.append(path)
            self.sb.put_file(path, content)

    r = score_instance(FIX, STRONG, [STRONG_ID], STRONG, [STRONG_ID], Spy, timeout_s=60)
    mutant_boxes = [b for b in boxes if b]
    assert len(mutant_boxes) == 2 * len(r.mutant_ids)  # repro and gold, one box each
    assert all(len(b) == 1 for b in mutant_boxes)


def test_fixed_sources_come_from_the_fixed_tree() -> None:
    src = fixed_sources(FIX, local_factory(FX / "repo"))
    assert "n > lo" in src["bump/core.py"] and "n >= lo" not in src["bump/core.py"]
