"""The six mutation operators (DESIGN 5.8), applied to Python source on the host.

Each mutant replaces exactly one source span and keeps every byte outside it, so the
mutated file is the original with one small edit. A span is re-rendered with
`ast.unparse` only for the node being changed, which keeps the operator's precedence
level: a comparison stays a comparison, `+` becomes `-`, never something that binds
differently. Mutants that don't parse are dropped later (generate.py).

Operators:
- comparison_swap: `<`/`<=`, `>`/`>=`, `==`/`!=`, `is`/`is not`, `in`/`not in`
- boolean_swap: `and`/`or`, `True`/`False`
- negate_condition: the test of an `if` or `while` becomes `not (...)`
- arithmetic_swap: `+`/`-`, `*`/`/`, `//` and `%` to `*`, also in augmented assignment
- constant_change: an int or float literal `k` becomes `k + 1`
- statement_deletion: a simple statement (assignment, call, return, raise, del)
  becomes `pass`; docstrings are left alone
"""

from __future__ import annotations

import ast
import copy
from dataclasses import dataclass

CMP_SWAP: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
}
ARITH_SWAP: dict[type[ast.operator], type[ast.operator]] = {
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
    ast.FloorDiv: ast.Mult, ast.Mod: ast.Mult,
}
DELETABLE = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr, ast.Return, ast.Raise,
             ast.Delete)
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class Mutant:
    path: str
    line: int
    col: int
    op: str
    original: str
    replacement: str
    source: str  # the whole mutated file
    stmt_span: tuple[int, int]  # lines of the innermost enclosing statement
    func_span: tuple[int, int] | None  # lines of the innermost enclosing function

    @property
    def id(self) -> str:
        return f"{self.path}:{self.line}:{self.col}:{self.op}:{self.replacement[:40]}"


class _Offsets:
    """(line, utf-8 byte column) from the AST to character offsets in the source."""

    def __init__(self, source: str):
        self.lines = source.splitlines(keepends=True)
        self.starts = [0]
        for ln in self.lines:
            self.starts.append(self.starts[-1] + len(ln))

    def at(self, line: int, byte_col: int) -> int:
        text = self.lines[line - 1] if line - 1 < len(self.lines) else ""
        chars = len(text.encode("utf-8")[:byte_col].decode("utf-8", errors="ignore"))
        return self.starts[line - 1] + chars


def _is_docstring(stmt: ast.stmt) -> bool:
    return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str))


def mutate_source(source: str, path: str) -> list[Mutant]:
    """Every mutant of `source`, in source order. Parse errors give no mutants."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    off = _Offsets(source)
    out: list[Mutant] = []

    def emit(node: ast.AST, op: str, replacement: str, stmt: ast.stmt,
             func: ast.AST | None) -> None:
        start = off.at(node.lineno, node.col_offset)  # type: ignore[attr-defined]
        end = off.at(node.end_lineno, node.end_col_offset)  # type: ignore[attr-defined]
        original = source[start:end]
        if replacement == original:
            return
        out.append(Mutant(
            path=path, line=node.lineno, col=node.col_offset,  # type: ignore[attr-defined]
            op=op, original=original, replacement=replacement,
            source=source[:start] + replacement + source[end:],
            stmt_span=(stmt.lineno, stmt.end_lineno or stmt.lineno),
            func_span=((func.lineno, func.end_lineno or func.lineno)  # type: ignore[attr-defined]
                       if func is not None else None)))

    def expr_sites(node: ast.AST, stmt: ast.stmt, func: ast.AST | None) -> None:
        if isinstance(node, ast.Compare):
            for i, o in enumerate(node.ops):
                if type(o) in CMP_SWAP:
                    cm = copy.deepcopy(node)
                    cm.ops[i] = CMP_SWAP[type(o)]()
                    emit(node, "comparison_swap", ast.unparse(cm), stmt, func)
        elif isinstance(node, ast.BoolOp):
            bm = copy.deepcopy(node)
            bm.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
            emit(node, "boolean_swap", ast.unparse(bm), stmt, func)
        elif isinstance(node, ast.BinOp) and type(node.op) in ARITH_SWAP:
            am = copy.deepcopy(node)
            am.op = ARITH_SWAP[type(node.op)]()
            emit(node, "arithmetic_swap", ast.unparse(am), stmt, func)
        elif isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, bool):
                emit(node, "boolean_swap", str(not v), stmt, func)
            elif isinstance(v, (int, float)) and not isinstance(v, complex):
                emit(node, "constant_change", repr(v + 1), stmt, func)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                expr_sites(child, stmt, func)

    def stmt_sites(stmt: ast.stmt, func: ast.AST | None) -> None:
        inner = stmt if isinstance(stmt, FUNCS) else func
        if isinstance(stmt, DELETABLE) and not _is_docstring(stmt):
            emit(stmt, "statement_deletion", "pass", stmt, func)
        if isinstance(stmt, ast.AugAssign) and type(stmt.op) in ARITH_SWAP:
            m = copy.deepcopy(stmt)
            m.op = ARITH_SWAP[type(stmt.op)]()
            emit(stmt, "arithmetic_swap", ast.unparse(m), stmt, func)
        if isinstance(stmt, (ast.If, ast.While)):
            t = stmt.test
            s = off.at(t.lineno, t.col_offset)
            e = off.at(t.end_lineno or t.lineno, t.end_col_offset or 0)
            emit(t, "negate_condition", f"not ({source[s:e]})", stmt, func)
        if not _is_docstring(stmt):
            for field_name, value in ast.iter_fields(stmt):
                if field_name in ("body", "orelse", "finalbody", "handlers"):
                    continue
                vals = value if isinstance(value, list) else [value]
                for v in vals:
                    if isinstance(v, ast.expr) and not (
                            isinstance(stmt, ast.AugAssign) and field_name == "target"):
                        expr_sites(v, stmt, func)
        for field_name in ("body", "orelse", "finalbody"):
            for child in getattr(stmt, field_name, []) or []:
                if isinstance(child, ast.stmt):
                    stmt_sites(child, inner)
        for h in getattr(stmt, "handlers", []) or []:
            for child in h.body:
                stmt_sites(child, inner)

    for top in tree.body:
        stmt_sites(top, None)
    out.sort(key=lambda m: (m.line, m.col, m.op, m.replacement))
    return out
