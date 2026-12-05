"""Checks on the eval itself (EVAL section 6), the targets table (section 9) and the
seeded pick of failures to hand-read (section 8). Results only: no model calls.

Each check returns a Check with passed True, False, or None when it couldn't run (for
example the official report or the sealed records aren't there yet). None is reported
as "not run", never as a pass.
"""

from __future__ import annotations

import random
import re
import statistics
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from repro.eval.metrics import mcnemar_exact
from repro.eval.rows import ResultRow
from repro.models import InstanceOutcome, SealedView

R = InstanceOutcome.REPRODUCED
MEMO_THRESHOLD = 0.8


@dataclass
class Check:
    name: str
    passed: bool | None
    detail: str = ""
    info: bool = False  # a number to report, not a pass/fail check


def _ids(xs: Sequence[str], n: int = 8) -> str:
    return ", ".join(xs[:n]) + (f" (+{len(xs) - n} more)" if len(xs) > n else "")


def completeness(rows_by_config: Mapping[str, Sequence[ResultRow]],
                 expected: Sequence[str], max_deferrals: int = 3) -> Check:
    """Every (instance, config) unit has exactly one row; no unit deferred more than
    `max_deferrals` times without ending as INFRA_ERROR."""
    problems = []
    for cid, rows in sorted(rows_by_config.items()):
        counts = Counter(r.instance_id for r in rows)
        missing = [i for i in expected if i not in counts]
        dup = sorted(i for i, n in counts.items() if n > 1)
        extra = sorted(i for i in counts if i not in set(expected))
        deferred = sorted(r.instance_id for r in rows if r.deferrals > max_deferrals
                          and r.outcome is not InstanceOutcome.INFRA_ERROR)
        parts = [f"missing {_ids(missing)}" if missing else "",
                 f"duplicate {_ids(dup)}" if dup else "",
                 f"not in the sample {_ids(extra)}" if extra else "",
                 f"over {max_deferrals} deferrals {_ids(deferred)}" if deferred else ""]
        if any(parts):
            problems.append(f"{cid}: " + "; ".join(p for p in parts if p))
    return Check("Completeness", not problems, "; ".join(problems) or "; ".join(
        f"{cid}: {len(expected)} of {len(expected)}" for cid in sorted(rows_by_config)))


def model_purity(rows: Sequence[ResultRow]) -> Check:
    """No mixed rows and one model per config (pinned headline configs)."""
    mixed = sorted(f"{r.config_id}/{r.instance_id}" for r in rows if r.mixed)
    by_cfg: dict[str, set[str]] = {}
    for r in rows:
        if r.model:
            by_cfg.setdefault(r.config_id, set()).update(r.model.split("+"))
    multi = {c: sorted(m) for c, m in by_cfg.items() if len(m) > 1}
    parts = [f"mixed rows: {_ids(mixed)}" if mixed else "",
             "; ".join(f"{c} answered by {', '.join(m)}" for c, m in sorted(multi.items()))]
    bad = [p for p in parts if p]
    models = sorted({m for ms in by_cfg.values() for m in ms})
    return Check("Model purity", not bad, "; ".join(bad) or f"one model: {', '.join(models)}")


def budget_invariants(rows: Sequence[ResultRow], per_bug: int, run_total: int) -> Check:
    over = sorted(f"{r.config_id}/{r.instance_id} ({r.tokens:,})" for r in rows
                  if r.tokens > per_bug)
    total = sum(r.tokens for r in rows)
    bad = [f"over the per-bug ceiling: {_ids(over)}" if over else "",
           f"total {total:,} over the run ceiling {run_total:,}" if total > run_total else ""]
    bad = [b for b in bad if b]
    return Check("Budget invariants", not bad,
                 "; ".join(bad) or f"max {max((r.tokens for r in rows), default=0):,} per "
                 f"bug (ceiling {per_bug:,}); total {total:,}")


@dataclass
class Agreement:
    check: Check
    agree: int
    scored: int
    disagreements: list[str] = field(default_factory=list)
    explained: list[str] = field(default_factory=list)
    not_scored: list[str] = field(default_factory=list)


def harness_agreement(rows: Sequence[ResultRow], official: Mapping[str, str],
                      exceptions: Mapping[str, Mapping[str, str]],
                      target: float = 0.95) -> Agreement:
    """Our always-emit REPRODUCED vs the official harness's resolved, over the instances it
    scored. A disagreement covered by a listed exception (same official verdict, and our
    oracle reproduced it) counts as explained, and is listed as such."""
    agree = scored = 0
    dis: list[str] = []
    explained: list[str] = []
    not_scored: list[str] = []
    for r in sorted(rows, key=lambda r: r.instance_id):
        verdict = official.get(r.instance_id, "not scored")
        if verdict not in ("resolved", "unresolved"):
            not_scored.append(r.instance_id)
            continue
        scored += 1
        ours = r.outcome is R
        if ours == (verdict == "resolved"):
            agree += 1
            continue
        exc = exceptions.get(r.instance_id)
        if ours and exc and exc.get("official") == verdict:
            agree += 1
            explained.append(r.instance_id)
        else:
            dis.append(r.instance_id)
    rate = agree / scored if scored else None
    detail = (f"{agree} of {scored} scored ({100 * rate:.1f}%)" if rate is not None
              else "nothing scored")
    if explained:
        detail += f"; explained exceptions: {_ids(explained)}"
    if dis:
        detail += f"; disagreements: {_ids(dis, 50)}"
    if not_scored:
        detail += f"; not scored: {len(not_scored)}"
    passed = None if rate is None else rate >= target
    return Agreement(Check("Harness agreement", passed, detail), agree, scored, dis,
                     explained, not_scored)


_WORD = re.compile(r"\w+")


def _added_tokens(diff: str) -> Counter[str]:
    words: Counter[str] = Counter()
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            words.update(_WORD.findall(line[1:]))
    return words


def overlap(candidate_diff: str, gold_diff: str) -> float:
    """Normalised token overlap on added lines: shared word tokens (as a multiset) over the
    larger side. 1.0 means the same words; names and literals dominate."""
    a, b = _added_tokens(candidate_diff), _added_tokens(gold_diff)
    if not a or not b:
        return 0.0
    return sum((a & b).values()) / max(sum(a.values()), sum(b.values()))


@dataclass
class Memorisation:
    scores: dict[str, float]
    high: list[str]
    share: float | None
    s_without: int
    n_without: int


def memorisation(rows: Sequence[ResultRow], candidate_diffs: Mapping[str, str],
                 gold_diffs: Mapping[str, str], threshold: float = MEMO_THRESHOLD
                 ) -> Memorisation:
    scores = {i: overlap(d, gold_diffs[i]) for i, d in sorted(candidate_diffs.items())
              if i in gold_diffs}
    high = sorted(i for i, s in scores.items() if s > threshold)
    rest = [r for r in rows if r.instance_id not in set(high)]
    return Memorisation(scores, high, len(high) / len(scores) if scores else None,
                        sum(1 for r in rest if r.outcome is R), len(rest))


def determinism(build: Callable[[], str]) -> Check:
    same = build() == build()
    return Check("Determinism of scoring", same,
                 "two builds byte-identical" if same else "two builds differ")


def _hit(value: float | None, ok: Callable[[float], bool]) -> bool | None:
    return None if value is None else ok(value)


def targets(a_rows: Sequence[ResultRow], b0_rows: Sequence[ResultRow], *,
            gate_precision: float | None, flaky_rate: float | None,
            mutation_gap: float | None, harness_rate: float | None,
            routes_free: bool) -> list[tuple[str, str, bool | None]]:
    """EVAL section 9. Each target: (name, measured value as text, hit). None: not measured."""
    out: list[tuple[str, str, bool | None]] = []
    b0 = {r.instance_id: r.outcome is R for r in b0_rows}
    a = {r.instance_id: r.outcome is R for r in a_rows}
    common = sorted(set(a) & set(b0))
    a_only = sum(1 for i in common if a[i] and not b0[i])
    b_only = sum(1 for i in common if b0[i] and not a[i])
    p = mcnemar_exact(a_only, b_only) if common else None
    out.append(("A-main beats B0-main (McNemar)",
                "n/a" if p is None else f"p = {p:.3g} ({a_only} vs {b_only})",
                None if p is None else (p < 0.05 and a_only > b_only)))
    s = sum(a.values()) / len(a) if a else None
    out.append(("A-main always-emit S on Test", "n/a" if s is None else f"{100 * s:.1f}%",
                _hit(s, lambda v: v >= 0.35)))
    out.append(("Gate precision", "n/a" if gate_precision is None
                else f"{100 * gate_precision:.1f}%", _hit(gate_precision, lambda v: v >= 0.85)))
    out.append(("Audit flaky rate", "n/a" if flaky_rate is None
                else f"{100 * flaky_rate:.1f}%", _hit(flaky_rate, lambda v: v <= 0.02)))
    med = statistics.median([r.tokens for r in a_rows]) if a_rows else None
    out.append(("Median tokens per bug (A-main)", "n/a" if med is None else f"{med:,.0f}",
                _hit(med, lambda v: v <= 300_000)))
    out.append(("Mutation score gap to gold tests", "n/a" if mutation_gap is None
                else f"{100 * mutation_gap:+.1f} pts",
                _hit(mutation_gap, lambda v: abs(v) <= 0.15)))
    out.append(("Harness agreement", "n/a" if harness_rate is None
                else f"{100 * harness_rate:.1f}%", _hit(harness_rate, lambda v: v >= 0.95)))
    out.append(("Actual spend", "$0.00" if routes_free else "paid route used", routes_free))
    return out


def failure_sample(rows: Sequence[ResultRow], n: int = 15, seed: int = 0) -> list[str]:
    """A seeded random pick of non-reproduced instances (always-emit) to hand-read, so the
    failure notes aren't cherry-picked. Sorted, so the list reads the same every time."""
    pool = sorted(r.instance_id for r in rows if r.outcome is not R)
    if len(pool) <= n:
        return pool
    return sorted(random.Random(seed).sample(pool, n))


def render(checks: Sequence[Check], target_rows: Sequence[tuple[str, str, bool | None]]
           ) -> list[str]:
    def mark(c: Check) -> str:
        if c.passed is None:
            return "not run"
        return "reported" if c.info else ("pass" if c.passed else "FAIL")

    lines = ["## Checks on the eval (EVAL section 6)", "", "| Check | Result | Detail |",
             "|---|---|---|"]
    lines += [f"| {c.name} | {mark(c)} | {c.detail.replace('|', '/')} |" for c in checks]
    lines += ["", "## Targets (EVAL section 9)", "",
              "Set before any Test run; reported as hit or miss, never adjusted.", "",
              "| Target | Measured | Hit |", "|---|---|---|"]
    lines += [f"| {n} | {v} | {'n/a' if h is None else ('hit' if h else 'miss')} |"
              for n, v, h in target_rows]
    return lines + [""]


# Written after the agent finished; the model never sees them, so they can't leak to it.
POST_RUN_EVENTS = frozenset({"freeze", "oracle", "disk"})


def base_text(sealed: SealedView) -> str:
    """Lines the gold patches keep or remove: in the repo at the base commit by definition."""
    out = []
    for patch in (sealed.gold_fix_patch, sealed.gold_test_patch):
        for line in patch.splitlines():
            if line[:1] in (" ", "-") and not line.startswith("---"):
                out.append(line[1:].strip())
    return "\n".join(out)


def repo_texts(records: Mapping[str, Mapping[str, Any]], ids: Sequence[str],
               fetch: Callable[[str, str, str], str]) -> dict[str, str]:
    """Per instance, the issue text plus the base-commit text of every file either gold
    patch touches, from `fetch(repo, commit, path)`. Neither is sealed (D-M9-4)."""
    from repro.gate.scope import parse_diff

    out: dict[str, str] = {}
    for iid in ids:
        rec = records.get(iid)
        if rec is None:
            continue
        paths = sorted({f.path for p in (rec["patch"], rec["test_patch"])
                        for f in parse_diff(str(p))})
        files = [fetch(str(rec["repo"]), str(rec["base_commit"]), p) for p in paths]
        out[iid] = "\n".join([str(rec.get("problem_statement", "")), *files])
    return out


def github_fetch(cache_dir: object) -> Callable[[str, str, str], str]:
    """Fetch a file at a commit from raw.githubusercontent.com, cached on disk. A file
    missing at the base commit (added by the patch) reads as empty."""
    import hashlib
    import urllib.error
    import urllib.request
    from pathlib import Path

    cache = Path(str(cache_dir))

    def fetch(repo: str, commit: str, path: str) -> str:
        key = cache / hashlib.sha256(f"{repo}@{commit}:{path}".encode()).hexdigest()
        if key.exists():
            return key.read_text(errors="replace")
        url = f"https://raw.githubusercontent.com/{repo}/{commit}/{path}"
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                text = str(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            text = ""
        cache.mkdir(parents=True, exist_ok=True)
        key.write_text(text)
        return text

    return fetch


def leak_scan(run_dir: object, sealed: Mapping[str, SealedView],
              repo_texts: Mapping[str, str] | None = None) -> tuple[list[str], list[str]]:
    """(leaks, model-authored) hits of sealed markers in a run's traces. Post-run events are
    skipped. A marker that also appears in the instance's own candidate diff is something
    the model wrote (a test named like the gold one, say): listed apart, not a leak.
    Markers already in the repo are left out: lines the gold patches keep or remove always,
    and the fetched base files when `repo_texts` has them (D-M9-4)."""
    import json
    from pathlib import Path

    from repro.eval.canary import decoded, markers

    root = Path(str(run_dir))
    leaks: list[str] = []
    authored: list[str] = []
    for iid, s in sorted(sealed.items()):
        trace = root / "traces" / f"{iid}.jsonl"
        if not trace.exists():
            continue
        cand = root / "candidates" / f"{iid}.diff"
        own = cand.read_text(errors="replace") if cand.exists() else ""
        marks = markers(s, base_text(s) + "\n" + (repo_texts or {}).get(iid, ""))
        seen: set[str] = set()
        for line in trace.read_text(errors="replace").splitlines():
            event = json.loads(line)
            if event.get("type") in POST_RUN_EVENTS:
                continue
            text = decoded(json.dumps(event.get("payload", {})))
            for kind, marker in marks:
                key = f"{iid}: {kind} in {event.get('type')}"
                if marker in text and key not in seen:
                    seen.add(key)
                    (authored if marker in own else leaks).append(key)
    return leaks, authored


def sealed_views(dataset: str, ids: Sequence[str], fixtures_root: str,
                 swt_records: str) -> dict[str, SealedView] | None:
    """SealedView per instance, from fixture files or SWT-bench records, without building
    anything. None when the records aren't available here (those checks then don't run)."""
    from pathlib import Path

    if dataset == "fixtures":
        from repro.datasets.fixtures import FixtureSource

        src = FixtureSource(fixtures_root)
        by_id: dict[str, SealedView] = {}
        for name in src.names():
            inst = src.load(name).instance
            if inst.public.instance_id in set(ids):
                by_id[inst.public.instance_id] = inst.sealed
        return by_id
    if not Path(swt_records).exists():
        return None
    from repro.datasets.swtbench import SWTBenchDataset, record_to_instance

    ds = SWTBenchDataset(swt_records)
    return {i: record_to_instance(ds.records[i])[0].sealed for i in ids if i in ds.records}


def run_checks(results_dir: object, run_ids: Sequence[str], rows: Sequence[ResultRow],
               quality: Mapping[str, Mapping[str, Mapping[str, dict[str, object]]]],
               build_text: Callable[[], str], *, a_config: str, b0_config: str,
               fixtures_root: str, swt_records: str,
               exceptions: Mapping[str, Mapping[str, str]], free_routes: set[str],
               fetch: Callable[[str, str, str], str] | None = None,
               ) -> tuple[list[Check], list[tuple[str, str, bool | None]]]:
    """Every EVAL section 6 check and the section 9 targets for these runs."""
    import json
    from pathlib import Path

    from repro.config import EvalConfig
    from repro.eval.metrics import gate_stats
    from repro.eval.rows import read_rows
    from repro.eval.store import shard_files

    root = Path(str(results_dir))
    checks: list[Check] = []
    comp_parts: list[Check] = []
    budget_parts: list[Check] = []
    leak_hits: list[str] = []
    leak_authored: list[str] = []
    leak_ran = False
    memo: Memorisation | None = None
    agreement: Agreement | None = None
    for rid in run_ids:
        run_dir = root / rid
        cfg = EvalConfig.from_yaml(run_dir / "config.yaml")
        run_rows = read_rows(shard_files(run_dir))
        expected = cfg.instance_ids() or sorted({r.instance_id for r in run_rows})
        comp_parts.append(completeness({cfg.config_id: run_rows}, expected,
                                       cfg.max_deferrals))
        budget_parts.append(budget_invariants(run_rows, cfg.per_bug_tokens, cfg.run_tokens))
        sealed = sealed_views(cfg.dataset, expected, fixtures_root, swt_records)
        if sealed is not None:
            leak_ran = True
            texts: dict[str, str] | None = None
            if fetch is not None and cfg.dataset == "swtbench":
                from repro.datasets.swtbench import SWTBenchDataset

                texts = repo_texts(SWTBenchDataset(swt_records).records, expected, fetch)
            leaks, authored = leak_scan(run_dir, sealed, texts)
            leak_hits += [f"{rid}/{h}" for h in leaks]
            leak_authored += [f"{rid}/{h}" for h in authored]
        if cfg.config_id == a_config:
            off = run_dir / "official_report.json"
            if off.exists():
                per = json.loads(off.read_text()).get("per_instance", {})
                agreement = harness_agreement(run_rows, per, exceptions)
            if sealed is not None:
                diffs = {r.instance_id: (run_dir / "candidates" / f"{r.instance_id}.diff"
                                         ).read_text()
                         for r in run_rows
                         if (run_dir / "candidates" / f"{r.instance_id}.diff").exists()}
                gold = {i: s.gold_test_patch for i, s in sealed.items()}
                memo = memorisation(run_rows, diffs, gold)

    def merge(name: str, parts: list[Check]) -> Check:
        bad = [p.detail for p in parts if p.passed is False]
        return Check(name, not bad, "; ".join(bad) or "; ".join(p.detail for p in parts))

    checks.append(merge("Completeness", comp_parts))
    checks.append(model_purity(rows))
    checks.append(merge("Budget invariants", budget_parts))
    checks.append(agreement.check if agreement else
                  Check("Harness agreement", None, "no official_report.json for the A config"))
    leak_detail = "; ".join(leak_hits[:10]) or "no sealed content the model didn't write"
    if leak_authored:
        leak_detail += (f"; model-authored matches (named like the gold test, not a leak): "
                        f"{len(leak_authored)}")
    checks.append(Check("Leak canary", (not leak_hits) if leak_ran else None,
                        leak_detail if leak_ran else "sealed records not available here"))
    if memo is not None:
        checks.append(Check(
            "Memorisation check", None if memo.share is None else True, info=True, detail=
            f"share above {MEMO_THRESHOLD}: "
            + ("n/a" if memo.share is None else f"{100 * memo.share:.1f}%")
            + f" ({_ids(memo.high) or 'none'}); S without them: {memo.s_without} of "
            f"{memo.n_without}"))
    else:
        checks.append(Check("Memorisation check", None,
                            "sealed records or the A config's candidates not available"))
    checks.append(determinism(build_text))

    a_rows = [r for r in rows if r.config_id == a_config]
    b0_rows = [r for r in rows if r.config_id == b0_config]
    gs = gate_stats(a_rows) if a_rows else None
    q = quality.get(a_config, {})
    audit = [p for p in q.get("audit", {}).values()
             if p.get("verdict") not in ("unstable_environment", "infra_error")]
    flaky = (sum(1 for p in audit if p.get("verdict") == "flaky") / len(audit)
             if audit else None)
    muts = [p for p in q.get("mutation", {}).values()
            if p.get("score_repro") is not None and p.get("score_gold") is not None]
    gap = (statistics.mean(float(str(p["score_repro"])) - float(str(p["score_gold"]))
                           for p in muts) if muts else None)
    # $0 spend: every route that answered is marked free in routes.yaml (fixtures: fake).
    free = all(rt in free_routes or rt.startswith("fake")
               for r in rows for rt in r.route_calls)
    target_rows = targets(a_rows, b0_rows, gate_precision=gs.precision if gs else None,
                          flaky_rate=flaky, mutation_gap=gap,
                          harness_rate=(agreement.agree / agreement.scored
                                        if agreement and agreement.scored else None),
                          routes_free=free)
    return checks, target_rows
