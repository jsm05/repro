"""The README results table and plots, built from result rows only (DESIGN 5.9).

Output is deterministic: no timestamps, no wall-clock numbers, fixed ordering and
number formatting, so two runs on the same rows give byte-identical files.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import combinations
from typing import Any

from repro.eval.metrics import (
    CEILINGS,
    ceiling_curve,
    flaky_rate,
    gate_stats,
    mutation_summary,
    paired,
    paired_bootstrap,
    route_mix,
    success,
    token_stats,
    wilson,
)
from repro.eval.rows import GATE_CHECKS, ResultRow
from repro.models import InstanceOutcome

LETTER = {InstanceOutcome.REPRODUCED: "R", InstanceOutcome.WRONG_TEST: "W",
          InstanceOutcome.NO_TEST: "-", InstanceOutcome.INFRA_ERROR: "X"}


class ReportError(ValueError):
    pass


def group_rows(rows: Sequence[ResultRow]) -> dict[str, list[ResultRow]]:
    """Rows by config id. Refuses mixed config hashes and duplicate units."""
    by: dict[str, list[ResultRow]] = {}
    for r in rows:
        by.setdefault(r.config_id, []).append(r)
    for cid, group in by.items():
        hashes = sorted({r.config_hash for r in group})
        if len(hashes) > 1:
            raise ReportError(f"config {cid} has rows from different config hashes: "
                              f"{', '.join(hashes)}; results from different setups cannot "
                              "be blended")
        ids = [r.instance_id for r in group]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ReportError(f"config {cid} has more than one row for {', '.join(dupes)}")
        group.sort(key=lambda r: r.instance_id)
    return dict(sorted(by.items()))


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _ci(ci: tuple[float, float] | None) -> str:
    return "n/a" if ci is None else f"[{100 * ci[0]:.1f}%, {100 * ci[1]:.1f}%]"


def _num(x: float | int | None, digits: int = 0) -> str:
    if x is None:
        return "n/a"
    return f"{x:,.{digits}f}"


def _usd(x: float | None) -> str:
    return "n/a" if x is None else f"${x:.4f}"


def _p(x: float) -> str:
    return f"{x:.4f}"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def ceiling_svg(curves: dict[str, list[tuple[int, int, int]]]) -> str:
    """A small, dependency-free line chart of S against the per-bug token ceiling."""
    w, h, left, bottom, top, right = 560, 300, 60, 40, 20, 150
    pw, ph = w - left - right, h - top - bottom
    n = len(CEILINGS)
    palette = ["#2563eb", "#dc2626", "#16a34a", "#9333ea", "#ea580c", "#0891b2"]

    def x(i: int) -> float:
        return left + (pw * i / (n - 1) if n > 1 else 0)

    def y(s: float) -> float:
        return top + ph * (1 - s)

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
             f'viewBox="0 0 {w} {h}" font-family="sans-serif" font-size="11">',
             f'<rect width="{w}" height="{h}" fill="white"/>']
    for k in range(0, 101, 25):
        yy = y(k / 100)
        parts.append(f'<line x1="{left}" y1="{yy:.1f}" x2="{left + pw}" y2="{yy:.1f}" '
                     'stroke="#e5e7eb"/>')
        parts.append(f'<text x="{left - 6}" y="{yy + 4:.1f}" text-anchor="end">{k}%</text>')
    for i, c in enumerate(CEILINGS):
        parts.append(f'<text x="{x(i):.1f}" y="{h - bottom + 16}" text-anchor="middle">'
                     f'{c // 1000}K</text>')
    parts.append(f'<text x="{left + pw / 2:.1f}" y="{h - 6}" text-anchor="middle">'
                 'per-bug token ceiling</text>')
    for j, (cid, curve) in enumerate(curves.items()):
        color = palette[j % len(palette)]
        pts = " ".join(f"{x(i):.1f},{y(k / nn if nn else 0):.1f}"
                       for i, (_, k, nn) in enumerate(curve))
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" '
                     'stroke-width="2"/>')
        ly = top + 14 * j + 6
        parts.append(f'<line x1="{left + pw + 12}" y1="{ly}" x2="{left + pw + 28}" y2="{ly}" '
                     f'stroke="{color}" stroke-width="2"/>')
        parts.append(f'<text x="{left + pw + 32}" y="{ly + 4}">{cid}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def quality_sections(quality: dict[str, dict[str, dict[str, Any]]]) -> list[str]:
    """Flaky audit (H4) and mutation score (H5), from `repro audit` and `repro mutate`.
    `quality`: config id -> {"audit": {iid: payload}, "mutation": {iid: payload}}."""
    lines = ["## Flaky audit (H4)", "",
             "Each emitted test (gated mode) run 10 times on buggy and 10 times on fixed code, "
             "fresh sandbox each, hash seeds 0 to 9. Flaky: not the same status in all 10 runs "
             "of either state. Gold tests get the same audit; when they are flaky the instance "
             "is an unstable environment, listed separately. Ten runs catch a test that flips "
             "10% of the time only about 65% of the time.", ""]
    body = []
    for cid, q in sorted(quality.items()):
        a = q.get("audit", {})
        if not a:
            continue
        counted = [p for p in a.values()
                   if p["verdict"] not in ("unstable_environment", "infra_error")]
        k, n, rate = flaky_rate([p["verdict"] == "flaky" for p in counted])
        unstable = sorted(i for i, p in a.items() if p["verdict"] == "unstable_environment")
        infra = sum(1 for p in a.values() if p["verdict"] == "infra_error")
        body.append([f"`{cid}`", str(n), str(k), _pct(rate),
                     ", ".join(f"`{i}`" for i in unstable) or "0", str(infra)])
    lines += _table(["Config", "Audited", "Flaky", "Flaky rate", "Unstable environment",
                     "Infra errors"], body)
    lines += ["", "## Mutation score (H5)", "",
              "Mutants on the fixed code, fix-changed lines only (widened to the enclosing "
              "function when fewer than 3), at most 30 per instance, seeded. Killed / valid "
              "mutants per instance; the gold tests are scored on the same mutants, and the "
              "paired difference (Repro minus gold) cancels equivalent mutants, which are not "
              "removed. Infra errors are left out of the denominator.", ""]
    body = []
    for cid, q in sorted(quality.items()):
        m = {i: p for i, p in q.get("mutation", {}).items()
             if p.get("score_repro") is not None and p.get("score_gold") is not None}
        if not q.get("mutation"):
            continue
        rm, rmed = mutation_summary([p["score_repro"] for p in m.values()])
        gm, gmed = mutation_summary([p["score_gold"] for p in m.values()])
        diff, ci = paired_bootstrap([p["score_repro"] - p["score_gold"] for p in m.values()])
        mutants = sum(len(p["mutant_ids"]) for p in q["mutation"].values())
        body.append([f"`{cid}`", str(len(m)), str(mutants), _pct(rm), _pct(rmed), _pct(gm),
                     _pct(gmed), f"{_signed(diff)} [{_signed(ci[0] if ci else None)}, "
                     f"{_signed(ci[1] if ci else None)}]"])
    lines += _table(["Config", "Instances", "Mutants", "Repro mean", "Repro median",
                     "Gold mean", "Gold median", "Paired diff [95% CI]"], body)
    lines.append("")
    return lines


def _signed(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:+.1f} pts"


def build_report(rows: Sequence[ResultRow], title: str = "Results",
                 quality: dict[str, dict[str, dict[str, Any]]] | None = None,
                 ) -> tuple[str, dict[str, str]]:
    """Markdown report and plots (name -> SVG text)."""
    groups = group_rows(rows)
    lines = [f"# {title}", "",
             "Generated by `repro report` from result rows only. Always-emit scores the best "
             "candidate whatever the gate said; gated emits only candidates that passed the "
             "online gate. N counts every instance: NO_TEST and INFRA_ERROR are failures.", ""]

    lines += ["## Success rate", ""]
    body = []
    for cid, g in groups.items():
        k, n = success(g, "always")
        kg, _ = success(g, "gated")
        counts = {o: sum(1 for r in g if r.outcome is o) for o in InstanceOutcome}
        first = g[0]
        body.append([
            f"`{cid}`", first.kind, first.logical_model, f"`{first.config_hash}`", str(n),
            str(k), f"{_pct(k / n if n else None)} {_ci(wilson(k, n))}",
            str(kg), f"{_pct(kg / n if n else None)} {_ci(wilson(kg, n))}",
            str(counts[InstanceOutcome.WRONG_TEST]), str(counts[InstanceOutcome.NO_TEST]),
            str(counts[InstanceOutcome.INFRA_ERROR]),
        ])
    lines += _table(["Config", "Kind", "Logical model", "Config hash", "N", "Reproduced",
                     "S always-emit [95% CI]", "Reproduced (gated)", "S gated [95% CI]",
                     "WRONG_TEST", "NO_TEST", "INFRA_ERROR"], body)
    lines.append("")

    pairs = []
    for a, b in combinations(groups, 2):
        p = paired(groups[a], groups[b])
        common = p.a_only + p.b_only + p.both + p.neither
        if common:
            pairs.append([f"`{a}`", f"`{b}`", str(common), str(p.a_only), str(p.b_only),
                          _p(p.p_value)])
    if pairs:
        lines += ["## Paired comparison (always-emit, exact McNemar)", ""]
        lines += _table(["A", "B", "Common instances", "A only", "B only", "p"], pairs)
        lines.append("")

    lines += ["## Gate (gated mode)", "",
              "B0 has no gate, so its gated numbers equal always-emit. Claimed = a test was "
              "emitted in gated mode.", ""]
    body = []
    for cid, g in groups.items():
        s = gate_stats(g)
        body.append([f"`{cid}`", str(s.claimed),
                     f"{_pct(s.precision)} {_ci(s.precision_ci)}", _pct(s.precision_no_gate),
                     _pct(s.recall), _pct(s.abstain_rate), _pct(s.gate_recall_cost),
                     " ".join(f"{c}:{s.rejections[c]}" for c in GATE_CHECKS)])
    lines += _table(["Config", "Claimed", "Precision [95% CI]", "Precision without gate",
                     "Recall", "Abstain rate", "Gate recall cost", "Rejections"], body)
    lines.append("")

    lines += ["## Compute", ""]
    body = []
    for cid, g in groups.items():
        t = token_stats(g)
        body.append([f"`{cid}`", _num(t.mean), _num(t.median), _num(t.p90), _num(t.max),
                     _num(t.total), _num(t.per_reproduced), _num(t.requests_mean, 1),
                     _num(t.rate_limit_wait_mean_s, 1), _usd(t.list_price_per_bug_usd),
                     _usd(t.list_price_per_reproduced_usd)])
    lines += _table(["Config", "Tokens mean", "Median", "p90", "Max", "Total",
                     "Tokens per reproduced", "Requests per bug", "Rate-limit wait per bug (s)",
                     "List price per bug", "List price per reproduced"], body)
    lines += ["", "Actual spend: $0.00 (free tiers only).", ""]

    curves = {cid: ceiling_curve(g) for cid, g in groups.items()}
    lines += ["## Token ceiling curve (always-emit)", "",
              "S if the per-bug token ceiling had been lower. A reproduction counts only if its "
              "candidate existed before cumulative tokens crossed the ceiling.", ""]
    body = [[f"`{cid}`"] + [f"{k}/{n} ({_pct(k / n if n else None)})" for _, k, n in curve]
            for cid, curve in curves.items()]
    lines += _table(["Config"] + [f"{c // 1000}K" for c in CEILINGS], body)
    lines += ["", "![Token ceiling curve](plots/token_ceiling.svg)", ""]

    lines += ["## Route mix", ""]
    body = []
    for cid, g in groups.items():
        m = route_mix(g)
        for route, calls in m.calls.items():
            body.append([f"`{cid}`", f"`{route}`", str(calls), _pct(m.share[route])])
        body.append([f"`{cid}`", "retries / deferrals / mixed rows", "",
                     f"{m.retries} / {m.deferrals} / {m.mixed_rows}"])
    lines += _table(["Config", "Route", "Calls", "Share"], body)
    lines.append("")

    if quality:
        lines += quality_sections(quality)

    lines += ["## Per instance", "",
              "R reproduced, W wrong test, - no test, X infra error; always-emit / gated.", ""]
    instances = sorted({r.instance_id for g in groups.values() for r in g})
    by_key = {(r.config_id, r.instance_id): r for g in groups.values() for r in g}
    body = []
    for iid in instances:
        cells = [f"`{iid}`"]
        for cid in groups:
            r = by_key.get((cid, iid))
            cells.append(f"{LETTER[r.outcome]} / {LETTER[r.outcome_gated]}" if r else "")
        body.append(cells)
    lines += _table(["Instance"] + [f"`{c}`" for c in groups], body)
    lines.append("")
    return "\n".join(lines), {"token_ceiling.svg": ceiling_svg(curves)}


# -- README blocks (M10): every number in the README comes from here ------------------

FAILURE_LABELS = (
    "could not find the relevant code",
    "reproduced the wrong behaviour (misread the issue)",
    "test fails for the wrong reason and the gate passed it (gate miss)",
    "right idea, gate rejected it (gate false reject)",
    "test placement or runner problem (wrong file, wrong framework conventions)",
    "ran out of token or step budget while converging",
    "lost track after context trimming (repeated work, forgot an earlier finding)",
    "slowed by rate limits until the hard cap ran out",
    "issue needs something the sandbox does not have (network, GPU, external service)",
    "infra error",
)


def fill_list_prices(rows: Sequence[ResultRow],
                     prices: dict[str, tuple[float, float] | None]) -> list[ResultRow]:
    """Rows whose paid list-price equivalent wasn't recorded get one from their token counts
    and the price table (USD per million input and output tokens). A recorded price is kept;
    a row whose model has no known price stays None."""
    out = []
    for r in rows:
        price = prices.get(r.model)
        if r.list_price_usd is None and r.tokens_in == 0 and r.tokens_out == 0:
            r = r.model_copy(update={"list_price_usd": 0.0})  # no model calls, nothing spent
        elif r.list_price_usd is None and price is not None:
            r = r.model_copy(update={"list_price_usd": r.tokens_in / 1e6 * price[0]
                                     + r.tokens_out / 1e6 * price[1]})
        out.append(r)
    return out


def failure_counts(failures_md: str) -> dict[str, int]:
    """Label counts from a filled-in `repro failures` sheet (its first table)."""
    counts = dict.fromkeys(FAILURE_LABELS, 0)
    for line in failures_md.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0].startswith("`") or not cells[3]:
            continue
        label = cells[3]
        match = [k for k in FAILURE_LABELS if k == label or k.startswith(label + " (")]
        if len(match) != 1:
            raise ReportError(f"unknown failure label {label!r} for {cells[0]}")
        counts[match[0]] += 1
    return counts


def _audit_rate(q: dict[str, Any] | None) -> float | None:
    a = (q or {}).get("audit") or {}
    counted = [p for p in a.values() if p["verdict"] not in ("unstable_environment",
                                                              "infra_error")]
    return flaky_rate([p["verdict"] == "flaky" for p in counted])[2] if counted else None


def _mutation(q: dict[str, Any] | None) -> tuple[float | None, float | None]:
    m = [p for p in ((q or {}).get("mutation") or {}).values()
         if p.get("score_repro") is not None and p.get("score_gold") is not None]
    if not m:
        return None, None
    return (mutation_summary([p["score_repro"] for p in m])[0],
            mutation_summary([p["score_gold"] for p in m])[0])


def readme_blocks(rows: Sequence[ResultRow], quality: dict[str, dict[str, Any]] | None, *,
                  a: str, b0: str, b1: str, failures_md: str | None = None,
                  spread: Sequence[tuple[str, int, int]] = (),
                  spend: dict[str, tuple[int, int, float | None]] | None = None,
                  extra_spend: Sequence[tuple[str, int, int, float | None]] = (),
                  ) -> dict[str, str]:
    """The README's generated blocks (name -> markdown): RESULTS, FAILURES, COST.
    `spread`: (run id, reproduced, N) for reruns of config `a`. `spend`: config id ->
    (tokens, requests, list price) over every call in its ledgers; without it the cost block
    falls back to the result rows."""

    def usd(x: float | None) -> str:
        return "n/a" if x is None else f"${x:,.2f}"

    groups = group_rows(rows)
    for cid in (a, b0, b1):
        if cid not in groups:
            raise ReportError(f"no rows for config {cid!r}")
    quality = quality or {}
    names = {b0: "Single prompt (B0)", b1: "Sample 5 + gate (B1)", a: "Repro agent"}
    order = [b0, b1, a] + sorted(c for c in groups if c not in names)
    for c in order[3:]:
        names[c] = f"`{c}`"

    def s_of(cid: str, mode: Any = "always") -> tuple[int, int]:
        return success(groups[cid], mode)

    ka, na = s_of(a)
    kb, nb = s_of(b0)
    ga = gate_stats(groups[a])
    ta = token_stats(groups[a])
    lo_hi = wilson(ka, na)
    flaky = _audit_rate(quality.get(a))
    mut_r, mut_g = _mutation(quality.get(a))
    head = (f"> On a free-tier model at $0, Repro reproduces **{_pct(ka / na)}** (95% CI "
            f"{_pct(lo_hi[0] if lo_hi else None)} to {_pct(lo_hi[1] if lo_hi else None)}) of "
            f"**{na}** real bugs from SWT-bench Verified using a median **{_num(ta.median)}** "
            f"tokens per bug, against **{_pct(kb / nb)}** for a single prompt with the same "
            f"model. When it says \"reproduced\", it is right **{_pct(ga.precision)}** of the "
            f"time. **{_pct(flaky)}** of its tests are flaky. Its tests kill "
            f"**{_pct(mut_r)}** of mutants in the fixed lines (human-written tests: "
            f"**{_pct(mut_g)}**). On a paid tier the same run would have cost about "
            f"**{usd(ta.list_price_per_bug_usd)}** per bug.")

    def cells(f: Any) -> list[str]:
        return [f(c) for c in order]

    def s_cell(cid: str, mode: str) -> str:
        k, n = s_of(cid, mode)
        return f"{_pct(k / n if n else None)} ({k}/{n})"

    def ci_cell(cid: str) -> str:
        k, n = s_of(cid)
        return _ci(wilson(k, n))

    def gated_cell(cid: str) -> str:
        return "n/a" if groups[cid][0].kind == "B0" else s_cell(cid, "gated")

    def prec_cell(cid: str) -> str:
        return "n/a" if groups[cid][0].kind == "B0" else _pct(gate_stats(groups[cid]).precision)

    def models(cid: str) -> str:
        return ", ".join(f"`{m}`" for m in sorted({r.model for r in groups[cid] if r.model}))

    def flaky_cell(cid: str) -> str:
        rate = _audit_rate(quality.get(cid))
        return _pct(rate) if rate is not None else "not audited"

    def mut_cell(cid: str) -> str:
        r, g = _mutation(quality.get(cid))
        return f"{_pct(r)} (gold {_pct(g)})" if r is not None else "not run"

    table = _table([""] + [names[c] for c in order], [
        ["Model"] + cells(models),
        ["Success rate S, always-emit"] + cells(lambda c: s_cell(c, "always")),
        ["95% CI"] + cells(ci_cell),
        ["Success rate S, gated"] + cells(gated_cell),
        ["Gate precision"] + cells(prec_cell),
        ["Median tokens per bug"] + cells(lambda c: _num(token_stats(groups[c]).median)),
        ["Tokens per reproduced bug"] + cells(
            lambda c: _num(token_stats(groups[c]).per_reproduced)),
        ["Paid list-price equivalent per bug"] + cells(
            lambda c: usd(token_stats(groups[c]).list_price_per_bug_usd)),
        ["Actual spend"] + cells(lambda c: usd(0.0)),
        ["Flaky rate (10x audit)"] + cells(flaky_cell),
        ["Mutation score, mean"] + cells(mut_cell),
    ])
    p = paired(groups[a], groups[b0])
    common = p.a_only + p.b_only + p.both + p.neither
    lines = [head, "", *table, "",
             f"Agent vs single prompt, paired on the same {common}"
             f" bugs and the same model: agent-only wins {p.a_only}, baseline-only wins "
             f"{p.b_only}, exact McNemar p = {_p(p.p_value)}."]
    if spread:
        all_s = sorted([ka / na] + [k / n for _, k, n in spread if n])
        listed = ", ".join(_pct(s) for s in all_s[:-1]) + f" and {_pct(all_s[-1])}"
        lines += ["", f"Run-to-run spread: the agent config was run {len(all_s)} times on the "
                  f"same bugs and frozen code, scoring {listed}. The headline is the "
                  "pre-registered first run."]
    blocks = {"RESULTS": "\n".join(lines)}

    wrong_passed = sum(1 for r in groups[a] if r.outcome_gated is InstanceOutcome.WRONG_TEST)
    fl = [f"{wrong_passed} WRONG_TEST passed the gate in `{a}` (gated mode)."]
    if failures_md is not None:
        counts = failure_counts(failures_md)
        fl = (_table(["Cause (hand-labelled)", "Count"],
                     [[k, str(v)] for k, v in counts.items()])
              + ["", f"{sum(counts.values())} hand-read failures from `{a}`. " + fl[0]])
    blocks["FAILURES"] = "\n".join(fl)

    cost: list[tuple[str, int, int, float | None]] = []
    for cid in order:
        if spend is not None and cid in spend:
            cost.append((names[cid], *spend[cid]))
        else:
            t = token_stats(groups[cid])
            cost.append((names[cid], t.total, sum(r.requests for r in groups[cid]),
                         t.list_price_total_usd))
    cost += list(extra_spend)
    prices = [c[3] for c in cost]
    total_price = None if any(x is None for x in prices) else sum(x or 0.0 for x in prices)
    body = [[n, _num(t), _num(q), usd(pr)] for n, t, q, pr in cost]
    body.append(["Total", _num(sum(c[1] for c in cost)), _num(sum(c[2] for c in cost)),
                 usd(total_price)])
    source = ("every call in the run ledgers, including attempts that crashed or were rerun"
              if spend is not None else "the result rows")
    blocks["COST"] = "\n".join(
        _table(["Config", "Model tokens", "Model requests", "Paid list-price equivalent"], body)
        + ["", f"Counted from {source}. Actual spend: {usd(0.0)}. Every call went to a free "
           "tier."])
    return blocks


def fill_readme(text: str, blocks: dict[str, str]) -> str:
    """Replace what sits between `<!-- NAME:START ... -->` and `<!-- NAME:END -->` for each
    block. A block without its markers is an error."""
    import re

    for name, body in blocks.items():
        pat = re.compile(rf"(<!-- {name}:START[^>]*-->\n)(.*?)(<!-- {name}:END -->)", re.S)
        if not pat.search(text):
            raise ReportError(f"README has no {name}:START / {name}:END markers")
        new = body.rstrip("\n") + "\n"
        m = pat.search(text)
        assert m is not None
        text = text[:m.start(2)] + new + text[m.end(2):]
    return text
