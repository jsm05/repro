"""Which mutants to run (DESIGN 5.8): only on lines the fix changed.

A mutant is in scope when its innermost enclosing statement touches a fix-changed line
(so `x = a + b` counts as a whole if the fix touched it). If that gives fewer than
`min_mutants` valid mutants, the scope widens to the functions that contain changed
lines. Test files are never mutated. Mutants that don't compile are dropped before
counting (T8.4). More than `cap` valid mutants: a seeded sample, so reruns pick the same.
"""

from __future__ import annotations

import random
from collections.abc import Iterable

from repro.gate.scope import parse_diff
from repro.mutation.operators import Mutant, mutate_source
from repro.sandbox.treehash import is_test_path

CAP = 30
MIN_MUTANTS = 3
SEED = 0


def changed_lines(fix_patch: str) -> dict[str, set[int]]:
    """Line numbers in the FIXED files that the fix added or changed. A hunk that only
    deletes lines marks the line where the deletion happened."""
    out: dict[str, set[int]] = {}
    for f in parse_diff(fix_patch):
        if f.is_deleted or f.new_path is None or not f.new_path.endswith(".py"):
            continue
        lines = out.setdefault(f.new_path, set())
        for h in f.hunks:
            n = h.new_start
            added = False
            deleted_at: int | None = None
            for raw in h.lines:
                tag = raw[:1]
                if tag == "+":
                    lines.add(n)
                    added = True
                    n += 1
                elif tag == "-":
                    deleted_at = deleted_at or n
                elif tag == " ":
                    n += 1
            if not added and deleted_at is not None:
                lines.add(deleted_at)
    return {p: s for p, s in out.items() if s}


def compiles(source: str) -> bool:
    try:
        compile(source, "<mutant>", "exec")
    except (SyntaxError, ValueError):
        return False
    return True


def _touches(span: tuple[int, int] | None, lines: Iterable[int]) -> bool:
    return span is not None and any(span[0] <= n <= span[1] for n in lines)


def select_mutants(fixed: dict[str, str], changed: dict[str, set[int]], *, seed: int = SEED,
                   cap: int = CAP, min_mutants: int = MIN_MUTANTS) -> list[Mutant]:
    """`fixed`: path -> source of the fixed file. Returns the mutants to run, by id."""
    scoped: list[Mutant] = []
    widened: list[Mutant] = []
    for path in sorted(changed):
        if is_test_path(path) or path not in fixed:
            continue
        lines = changed[path]
        valid = [m for m in mutate_source(fixed[path], path) if compiles(m.source)]
        scoped += [m for m in valid if _touches(m.stmt_span, lines)]
        funcs = {m.func_span for m in valid if m.func_span and _touches(m.func_span, lines)}
        widened += [m for m in valid if m.func_span in funcs or _touches(m.stmt_span, lines)]
    chosen = scoped if len(scoped) >= min_mutants else widened
    chosen = sorted({m.id: m for m in chosen}.values(), key=lambda m: m.id)
    if len(chosen) > cap:
        chosen = sorted(random.Random(seed).sample(chosen, cap), key=lambda m: m.id)
    return chosen
