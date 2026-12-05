"""Command line entry point: `repro ...`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from repro.datasets.fixtures import FixtureSource, check_fixture
from repro.gate.checks import GateConfig, OnlineGate
from repro.models import Candidate, InstanceOutcome
from repro.oracle.oracle import run_oracle
from repro.sandbox.local import local_factory

DEFAULT_FIXTURES = Path("tests/fixtures/mini_repos")


@click.group()
def main() -> None:
    """Repro: turn a GitHub issue into a verified failing test."""


@main.group()
def fixtures() -> None:
    """Fixture repos used by the hermetic test suite."""


@fixtures.command("check")
@click.option(
    "--root",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=DEFAULT_FIXTURES,
    show_default=True,
)
def fixtures_check(root: Path) -> None:
    """Run each gold test before and after its fix; expect F→P everywhere."""
    source = FixtureSource(root)
    failures = 0
    for name in source.names():
        result = check_fixture(source.load(name))
        status = "ok" if result.ok else "FAIL"
        detail = f"  {result.error}" if result.error else ""
        click.echo(f"{name:<24} {result.transition:<8} {status}{detail}")
        if not result.ok:
            failures += 1
            for tid, st in {**result.before, **result.after, **result.p2p_after}.items():
                click.echo(f"    {tid}: {st.value}")
    if failures:
        raise SystemExit(1)


@main.command()
@click.option("--fixture", "fixture_name", required=True, help="Fixture name, e.g. f01_off_by_one")
@click.option(
    "--root",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=DEFAULT_FIXTURES,
    show_default=True,
)
@click.option(
    "--patch",
    "patch_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Candidate diff. Default: the fixture's gold test.",
)
@click.option("--test", "test_ids", multiple=True, help="Test id the candidate adds (repeatable).")
@click.option("--oracle/--no-oracle", default=True, show_default=True)
@click.option("--timeout", default=60.0, show_default=True, help="Seconds per test run.")
@click.option("--json", "as_json", is_flag=True, help="Print verdicts as JSON.")
def verify(
    fixture_name: str,
    root: Path,
    patch_path: Path | None,
    test_ids: tuple[str, ...],
    oracle: bool,
    timeout: float,
    as_json: bool,
) -> None:
    """Run the online gate (and the oracle) on a candidate for a fixture."""
    fx = FixtureSource(root).load(fixture_name)
    sealed = fx.instance.sealed
    if patch_path is None:
        cand = Candidate(diff=sealed.gold_test_patch, test_ids=sealed.fail_to_pass, origin="gold")
    else:
        if not test_ids:
            raise click.UsageError("--test is required with --patch")
        cand = Candidate(diff=patch_path.read_text(), test_ids=list(test_ids), origin="file")
    factory = local_factory(fx.repo_dir)
    cfg = GateConfig(timeout_s=timeout)
    gate = OnlineGate(factory, cfg).verify(cand)
    ok = gate.passed
    if as_json:
        click.echo(gate.model_dump_json(indent=2))
    else:
        click.echo(f"gate: {'PASS' if gate.passed else 'FAIL at ' + str(gate.failed_check)}")
        click.echo(f"  {gate.reason}")
        for tid, statuses in gate.test_status.items():
            click.echo(f"  {tid}: {' '.join(s.value for s in statuses)}")
        for tid, sig in gate.signatures.items():
            click.echo(f"  signature {tid}: {sig}")
    if oracle:
        verdict = run_oracle(cand, sealed.gold_fix_patch, factory, cfg)
        ok = ok and verdict.outcome is InstanceOutcome.REPRODUCED
        if as_json:
            click.echo(verdict.model_dump_json(indent=2))
        else:
            click.echo(f"oracle: {verdict.outcome.value}")
            click.echo(f"  {verdict.reason}")
            for tid, tr in verdict.transitions.items():
                click.echo(f"  {tr.label}  {tid}")
    if not ok:
        raise SystemExit(1)


@main.group()
def llm() -> None:
    """Free-tier model routes: inspect, check live, measure."""


ROUTES_OPT = click.option(
    "--config", "config_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=Path("config/routes.yaml"), show_default=True,
)


@llm.command("routes")
@ROUTES_OPT
def llm_routes(config_path: Path) -> None:
    """List routes, logical models and chains, with validation warnings."""
    from repro.llm.registry import ConfigError, Registry

    reg = Registry.from_yaml(config_path)
    for r in reg.routes.values():
        state = "on " if r.enabled else "off"
        lim = ", ".join(f"{k}={v}" for k, v in r.limits.model_dump().items() if v is not None)
        click.echo(f"{state} {r.id:<26} {r.model:<40} {lim} verified={r.verified_on}")
    for name, ids in reg.data.logical_models.items():
        click.echo(f"logical {name}: {', '.join(ids)}")
        try:
            for w in reg.validate_for_eval(name):
                click.echo(f"  warning: {w}")
        except ConfigError as exc:
            click.echo(f"  not usable in evals: {exc}")
    for name, members in reg.data.chains.items():
        click.echo(f"chain {name}: {' -> '.join(members)}")


@llm.command("quota")
@click.option("--state", type=click.Path(path_type=Path), default=Path("runs/quota_state.json"),
              show_default=True)
def llm_quota(state: Path) -> None:
    """Show persisted daily and monthly quota counters."""
    if not state.exists():
        click.echo(f"no quota state at {state}")
        return
    import json

    for route_id, entry in json.loads(state.read_text()).items():
        click.echo(f"{route_id}: {entry}")


@llm.command("ping")
@ROUTES_OPT
@click.option("--route", "route_id", default=None, help="Only this route (default: all enabled).")
def llm_ping(config_path: Path, route_id: str | None) -> None:
    """One tiny live call per enabled route (needs API keys)."""
    import os

    from repro.llm.client import OpenAICompatClient
    from repro.llm.errors import LLMError
    from repro.llm.registry import Registry
    from repro.llm.secrets import known_secrets, redact

    reg = Registry.from_yaml(config_path)
    failed = 0
    for r in reg.routes.values():
        if not r.enabled or (route_id and r.id != route_id):
            continue
        prov = reg.provider(r)
        key = os.environ.get(prov.api_key_env, "").strip()
        if not key:
            click.echo(f"{r.id}: skipped ({prov.api_key_env} not set)")
            continue
        try:
            resp = OpenAICompatClient(r, prov.base_url, key).complete(
                [{"role": "user", "content": "Reply with OK."}], max_tokens=256)
            click.echo(f"{r.id}: ok in {resp.latency_s:.1f}s, {resp.total_tokens} tokens")
        except LLMError as exc:
            failed += 1
            click.echo(f"{r.id}: FAILED {redact(str(exc), known_secrets(reg, os.environ))}")
    if failed:
        raise SystemExit(1)


@llm.command("smoke")
@ROUTES_OPT
@click.option("--out", type=click.Path(path_type=Path), default=Path("eval/live-smoke.md"),
              show_default=True)
@click.option("--ledger", "ledger_path", type=click.Path(path_type=Path),
              default=Path("runs/smoke-ledger.jsonl"), show_default=True)
def llm_smoke(config_path: Path, out: Path, ledger_path: Path) -> None:
    """Live smoke test of every enabled route; writes a markdown report (T3.L1)."""
    import datetime as dt
    import os

    from repro.llm.budget import Ledger
    from repro.llm.live import smoke, smoke_markdown, write_report
    from repro.llm.registry import Registry
    from repro.llm.secrets import known_secrets

    reg = Registry.from_yaml(config_path)
    report = smoke(reg, Ledger(ledger_path))
    when = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")
    click.echo(write_report(out, smoke_markdown(report, when), known_secrets(reg, os.environ)))
    if not report.all_ok:
        raise SystemExit(1)


@llm.command("redact")
@ROUTES_OPT
@click.argument("paths", nargs=-1, type=click.Path(path_type=Path))
def llm_redact(config_path: Path, paths: tuple[Path, ...]) -> None:
    """Remove every configured API key from files before a workflow commits them."""
    import os

    from repro.llm.registry import Registry
    from repro.llm.secrets import known_secrets, redact

    secrets = known_secrets(Registry.from_yaml(config_path), os.environ)
    files = [f for p in paths if p.exists()
             for f in ([p] if p.is_file() else sorted(p.rglob("*"))) if f.is_file()]
    changed = 0
    for f in files:
        text = f.read_text(errors="replace")
        clean = redact(text, secrets)
        if clean != text:
            f.write_text(clean)
            changed += 1
    click.echo(f"checked {len(files)} files, redacted {changed}")


@llm.command("speed")
@ROUTES_OPT
@click.option("--route", "route_id", default="nvidia/mistral-large-4", show_default=True)
@click.option("--rounds", default=3, show_default=True, help="Each round: one plain, one streamed.")
@click.option("--max-tokens", default=1000, show_default=True)
@click.option("--context-chars", default=70_000, show_default=True,
              help="Code context in the prompt; 70K chars is about the 18K-token B1 prompts.")
@click.option("--out", type=click.Path(path_type=Path), default=Path("eval/stream-speed.md"),
              show_default=True)
def llm_speed(config_path: Path, route_id: str, rounds: int, max_tokens: int,
              context_chars: int, out: Path) -> None:
    """Same long prompt, plain and streamed in turn: compare generation speed (D-M7-18)."""
    import datetime as dt
    import os

    import repro.llm.live as live
    from repro.baseline.single_prompt import SYSTEM
    from repro.llm.registry import Registry
    from repro.llm.secrets import known_secrets, read_key
    from repro.llm.speed import speed_check, speed_markdown

    reg = Registry.from_yaml(config_path)
    route = reg.routes[route_id]
    prov = reg.provider(route)
    key = read_key(os.environ, prov.api_key_env)
    if not key:
        raise click.UsageError(f"{prov.api_key_env} is not set")
    files = sorted(Path("src/repro").rglob("*.py"))
    context, size = [], 0
    for f in files:
        text = f.read_text()
        if size + len(text) > context_chars:
            continue  # too big for what's left: try the next file
        context.append(f"\n### {f}\n```\n{text}\n```\n")
        size += len(text)
    issue = ("Issue: when a run is resumed, `Runner` sometimes writes a second row for a unit "
             "that already finished, so `repro status` shows the unit twice.")
    msgs = [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Repository: repro\n\n{issue}\n\nRelevant files:\n"
                                        + "".join(context)}]
    rows = speed_check(route, prov.base_url, key, msgs, max_tokens=max_tokens, rounds=rounds)
    when = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")
    note = (f"Route `{route_id}`, prompt about {size // 4:,} tokens of code plus the B0/B1 "
            f"system prompt, max_tokens {max_tokens}, temperature 0, calls alternating.")
    live.write_report(out, speed_markdown(rows, when, note), known_secrets(reg, os.environ))
    click.echo(f"wrote {out}")


@llm.command("soak")
@ROUTES_OPT
@click.option("--route", "route_id", default="nvidia/mistral-large-4", show_default=True)
@click.option("--requests", "n", default=500, show_default=True)
@click.option("--hours", default=5.0, show_default=True,
              help="Time limit; no new request starts after it. Keep under 5.5 in CI.")
@click.option("--out", type=click.Path(path_type=Path), default=Path("eval/soak.md"),
              show_default=True)
def llm_soak(config_path: Path, route_id: str, n: int, hours: float, out: Path) -> None:
    """Send up to N requests to one route within H hours and report what happened (T3.L2).

    The report is rewritten after every request, so a run that gets cut off keeps
    everything it collected."""
    import datetime as dt
    import os

    import repro.llm.live as live
    from repro.llm.registry import Registry
    from repro.llm.secrets import known_secrets

    reg = Registry.from_yaml(config_path)
    secrets = known_secrets(reg, os.environ)
    when = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")

    def save(samples: list[live.SoakSample]) -> None:
        live.write_report(out, live.soak_markdown(route_id, samples, when, status="running",
                                                  planned=n, hours=hours), secrets)

    samples = live.soak(reg, route_id, n, hours, on_sample=save)
    status = ("finished: all requests sent" if len(samples) >= n
              else "finished: stopped at time limit")
    click.echo(live.write_report(out, live.soak_markdown(route_id, samples, when,
                                                         status=status, planned=n,
                                                         hours=hours), secrets))


# -- eval runner, status, report, export, show (M4) ----------------------------------

RESULTS_OPT = click.option("--results-dir", type=click.Path(path_type=Path),
                           default=Path("results"), show_default=True,
                           help="Local results root (holds one directory per run id).")


def _git_commit() -> str:
    import subprocess

    res = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], capture_output=True,
                         text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else ""


def _deadline_at(deadline: str | None, minutes: float | None) -> float | None:
    import datetime as dt
    import time

    if minutes is not None:
        return time.time() + minutes * 60
    if deadline is None:
        return None
    hh, _, mm = deadline.partition(":")
    now = dt.datetime.now(dt.UTC)
    at = now.replace(hour=int(hh), minute=int(mm or 0), second=0, microsecond=0)
    if at <= now:
        at += dt.timedelta(days=1)
    return at.timestamp()


DEFAULT_SWT_RECORDS = Path("eval/data/swt_records.jsonl")


def _dataset(cfg_dataset: str, fixtures_root: Path, swt_records: Path = DEFAULT_SWT_RECORDS,
             run_id: str = "adhoc") -> Any:
    from repro.eval.execute import FixtureDataset

    if cfg_dataset == "fixtures":
        return FixtureDataset(str(fixtures_root))
    from repro.datasets.swtbench import SWTBenchDataset

    if not swt_records.exists():
        raise click.UsageError(f"SWT-bench records not found at {swt_records}; export them "
                               "with scripts/export_instances.py (needs network)")
    return SWTBenchDataset(swt_records, run_id)


@main.command("eval")
@click.option("--config", "config_path", required=True,
              type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--run-id", required=True, help="Results go to <results>/<run-id>/.")
@RESULTS_OPT
@click.option("--results-branch", "remote", default=None,
              help="Git remote URL: commit each row to its `results` branch instead.")
@click.option("--workdir", type=click.Path(path_type=Path),
              default=Path(".repro/results-branch"), show_default=True,
              help="Local clone used with --results-branch.")
@click.option("--fixtures-root", type=click.Path(exists=True, file_okay=False, path_type=Path),
              default=DEFAULT_FIXTURES, show_default=True)
@click.option("--routes", "routes_path", type=click.Path(path_type=Path),
              default=Path("config/routes.yaml"), show_default=True)
@click.option("--swt-records", type=click.Path(path_type=Path), default=DEFAULT_SWT_RECORDS,
              show_default=True, help="SWT-bench dataset rows (JSONL) for dataset: swtbench.")
@click.option("--max-units", type=int, default=None, help="Stop after N units.")
@click.option("--deadline", default=None, help="HH:MM UTC; no unit starts that would end later.")
@click.option("--deadline-minutes", type=float, default=None,
              help="Like --deadline, counted from now.")
@click.option("--shard", "shard_text", default="1/1", show_default=True, help="k/N")
@click.option("--stop-when-exhausted", is_flag=True,
              help="Exit cleanly when no route of the logical model has quota left.")
@click.option("--final", is_flag=True,
              help="Allow Test instances. Needs a clean checkout of an eval-freeze-* tag.")
@click.option("--test-sample", type=click.Path(path_type=Path),
              default=Path("eval/samples/test_50.txt"), show_default=True)
def eval_cmd(config_path: Path, run_id: str, results_dir: Path, remote: str | None,
             workdir: Path, fixtures_root: Path, routes_path: Path, swt_records: Path,
             max_units: int | None,
             deadline: str | None, deadline_minutes: float | None, shard_text: str,
             stop_when_exhausted: bool, final: bool, test_sample: Path) -> None:
    """Run a benchmark config in resumable batches."""
    from repro.config import EvalConfig
    from repro.eval.execute import Executor
    from repro.eval.llm_setup import cassette_factory, chain_logicals, live_factory, recording
    from repro.eval.run import BatchOptions, ConfigMismatch, LockHeld, Runner
    from repro.eval.store import GitStore, LocalStore, ResultsStore
    from repro.llm.budget import Ledger, load_list_prices
    from repro.llm.limiter import parse_shard
    from repro.llm.registry import Registry

    cfg = EvalConfig.from_yaml(config_path)
    from repro.eval.guards import GuardError, check_access, load_test_sample

    try:  # before anything loads or runs (T7.3, T7.4)
        check_access(cfg, cfg.instance_ids(), final=final,
                     test_sample=load_test_sample(test_sample))
    except GuardError as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(2) from exc
    shard, shards = parse_shard(shard_text)
    dataset = _dataset(cfg.dataset, fixtures_root, swt_records, run_id)
    ids = cfg.instance_ids() or dataset.ids()
    store: ResultsStore = (GitStore(remote, run_id, workdir) if remote
                           else LocalStore(results_dir, run_id))
    verified = ""
    windows: list[int] = []
    if cfg.llm == "cassette":
        if not cfg.cassette_dir:
            raise click.UsageError("llm: cassette needs cassette_dir")
        factory = cassette_factory(Path(cfg.cassette_dir),
                                   Ledger(store.run_dir / f"ledger-{shard}.jsonl"),
                                   cfg.cassette_match)

        def quota_ok() -> bool:
            return True
    else:
        reg = Registry.from_yaml(routes_path)
        factory, quota_ok = live_factory(cfg, reg, store.run_dir, run_id, shard, shards)
        if cfg.llm == "record":
            if not cfg.cassette_dir:
                raise click.UsageError("llm: record needs cassette_dir")
            factory = recording(factory, Path(cfg.cassette_dir))
        routes = [r for m in chain_logicals(cfg, reg) for r in reg.enabled_routes(m)]
        dates = [r.verified_on for r in routes if r.verified_on]
        verified = max(dates).isoformat() if dates else ""
        windows = [r.context_window for r in routes]
    executor = Executor(cfg, run_id, dataset, factory, prices=load_list_prices(),
                        git_commit=_git_commit(), routes_verified_on=verified,
                        route_windows=windows)
    options = BatchOptions(shard=shard, shards=shards, max_units=max_units,
                           deadline_at=_deadline_at(deadline, deadline_minutes),
                           stop_when_exhausted=stop_when_exhausted)
    on_stop = None
    if cfg.dataset == "swtbench":
        from repro.sandbox.docker import reap

        reap(run_id)  # leftovers from a crashed batch

        def on_stop() -> None:
            reap(run_id)
    try:
        summary = Runner(cfg, run_id, ids, store, executor, options=options,
                         quota_ok=quota_ok, on_stop=on_stop).run()
    except (LockHeld, ConfigMismatch) as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(2) from exc
    click.echo(f"run {run_id} shard {shard}/{shards}: stopped ({summary.stop_reason}); "
               f"{len(summary.written)} written, {len(summary.deferred)} deferred, "
               f"{len(summary.infra_errors)} infra errors, {summary.skipped_done} already done, "
               f"{summary.remaining} remaining")


def _run_ids(run_dir: Path, fixtures_root: Path) -> list[str]:
    from repro.config import EvalConfig

    frozen = run_dir / "config.yaml"
    if not frozen.exists():
        raise click.UsageError(f"{run_dir} has no config.yaml; is the run id right?")
    cfg = EvalConfig.from_yaml(frozen)
    return cfg.instance_ids() or _dataset(cfg.dataset, fixtures_root).ids()


@main.command("status")
@click.argument("run_id")
@RESULTS_OPT
@click.option("--fixtures-root", type=click.Path(exists=True, file_okay=False, path_type=Path),
              default=DEFAULT_FIXTURES, show_default=True)
@click.option("--shards", default=6, show_default=True, help="Shards per night, for the ETA.")
def status_cmd(run_id: str, results_dir: Path, fixtures_root: Path, shards: int) -> None:
    """Progress of a run: done, remaining, deferred, tokens, quota, nights left."""
    from repro.eval.status import compute_status, render_status

    run_dir = results_dir / run_id
    st = compute_status(run_dir, _run_ids(run_dir, fixtures_root), shards=shards)
    click.echo(render_status(run_id, st))


@main.command("report")
@click.option("--run", "run_ids", multiple=True, required=True, help="Run id (repeatable).")
@RESULTS_OPT
@click.option("--out", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Write the markdown here (plots go to plots/ beside it). Default: stdout.")
@click.option("--title", default="Results", show_default=True)
@click.option("--check", "do_check", is_flag=True,
              help="Add the EVAL section 6 checks and section 9 targets; exit 1 on a failure.")
@click.option("--a-config", default="A-main", show_default=True)
@click.option("--b0-config", default="B0-main", show_default=True)
@click.option("--fixtures-root", type=click.Path(exists=True, file_okay=False, path_type=Path),
              default=DEFAULT_FIXTURES, show_default=True)
@click.option("--swt-records", type=click.Path(path_type=Path), default=DEFAULT_SWT_RECORDS,
              show_default=True, help="Sealed records for the leak and memorisation checks.")
@click.option("--routes", "routes_path", type=click.Path(path_type=Path),
              default=Path("config/routes.yaml"), show_default=True)
@click.option("--b1-config", default="B1-main", show_default=True)
@click.option("--readme", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              default=None, help="Fill this README's generated blocks (RESULTS, FAILURES, COST).")
@click.option("--failures", "failures_path",
              type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None,
              help="Filled-in `repro failures` sheet, for the README's failure counts.")
@click.option("--fetch-repo-files", is_flag=True,
              help="For the leak canary: fetch each instance's base files from GitHub, so "
                   "markers already in the repo are left out (D-M9-4).")
@click.option("--spread-run", "spread_runs", multiple=True,
              help="A rerun of the A config, for the README's run-to-run spread (repeatable).")
def report_cmd(run_ids: tuple[str, ...], results_dir: Path, out: Path | None, title: str,
               do_check: bool, a_config: str, b0_config: str, fixtures_root: Path,
               swt_records: Path, routes_path: Path, b1_config: str, readme: Path | None,
               failures_path: Path | None, fetch_repo_files: bool,
               spread_runs: tuple[str, ...]) -> None:
    """Results tables and plots from result rows only."""
    from repro.eval.checks import github_fetch
    from repro.eval.metrics import success
    from repro.eval.quality import load_quality
    from repro.eval.report import (
        ReportError,
        build_report,
        fill_list_prices,
        fill_readme,
        readme_blocks,
    )
    from repro.eval.rows import read_rows
    from repro.eval.store import shard_files
    from repro.llm.budget import load_list_prices

    prices = load_list_prices()
    rows = fill_list_prices(
        [r for rid in run_ids for r in read_rows(shard_files(results_dir / rid))], prices)
    quality: dict[str, Any] = {}
    for rid in run_ids:
        q = load_quality(results_dir / rid)
        cids = {r.config_id for r in read_rows(shard_files(results_dir / rid))}
        if (q["audit"] or q["mutation"]) and cids:
            quality[sorted(cids)[0]] = q
    try:
        text, plots = build_report(rows, title, quality=quality or None)
    except ReportError as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(2) from exc
    failed = False
    if do_check:
        import yaml

        from repro.eval.checks import render, run_checks
        from repro.llm.registry import Registry

        exc_path = Path("eval/gold-exceptions.yaml")
        exceptions = yaml.safe_load(exc_path.read_text()) or {} if exc_path.exists() else {}
        free = {r.id for r in Registry.from_yaml(routes_path).routes.values() if r.free}
        checks, target_rows = run_checks(
            results_dir, run_ids, rows, quality,
            lambda: build_report(rows, title, quality=quality or None)[0],
            a_config=a_config, b0_config=b0_config, fixtures_root=str(fixtures_root),
            swt_records=str(swt_records), exceptions=exceptions, free_routes=free,
            fetch=github_fetch(Path(".repro-cache/base-files")) if fetch_repo_files else None)
        text = text.rstrip("\n") + "\n\n" + "\n".join(render(checks, target_rows))
        failed = any(c.passed is False for c in checks)
        for c in checks:
            if c.passed is False:
                click.echo(f"check failed: {c.name}: {c.detail}", err=True)
    if readme is not None:
        spread = []
        for rid in spread_runs:
            extra = [r for r in read_rows(shard_files(results_dir / rid))
                     if r.config_id == a_config]
            spread.append((rid, *success(extra, "always")))
        from repro.llm.budget import LedgerEntry, list_price_usd

        def ledger(rid: str) -> tuple[int, int, float | None] | None:
            entries = [LedgerEntry.model_validate_json(line)
                       for f in sorted((results_dir / rid).glob("ledger-*.jsonl"))
                       for line in f.read_text().splitlines() if line.strip()]
            if not entries:
                return None
            return (sum(e.prompt_tokens + e.completion_tokens for e in entries), len(entries),
                    list_price_usd(entries, prices))

        spend: dict[str, tuple[int, int, float | None]] = {}
        for rid in run_ids:
            cids = {r.config_id for r in read_rows(shard_files(results_dir / rid))}
            got = ledger(rid)
            if len(cids) == 1 and got is not None:
                spend[cids.pop()] = got
        rerun_spend = [(f"Agent rerun (`{rid}`)", *got) for rid in spread_runs
                 if (got := ledger(rid)) is not None]
        try:
            blocks = readme_blocks(
                rows, quality or None, a=a_config, b0=b0_config, b1=b1_config,
                failures_md=failures_path.read_text() if failures_path else None,
                spread=spread, spend=spend or None, extra_spend=rerun_spend)
            readme.write_text(fill_readme(readme.read_text(), blocks))
        except ReportError as exc:
            click.echo(f"error: {exc}", err=True)
            raise SystemExit(2) from exc
        click.echo(f"filled {readme}")
        if out is None:
            raise SystemExit(1 if failed else 0)
    if out is None:
        click.echo(text, nl=False)
        if failed:
            raise SystemExit(1)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    (out.parent / "plots").mkdir(exist_ok=True)
    for name, svg in plots.items():
        (out.parent / "plots" / name).write_text(svg)
    click.echo(f"wrote {out}")
    if failed:
        raise SystemExit(1)


from repro.eval.report import FAILURE_LABELS  # noqa: E402


@main.command("failures")
@click.option("--run", "run_id", required=True)
@RESULTS_OPT
@click.option("--n", type=int, default=15, show_default=True)
@click.option("--seed", type=int, default=0, show_default=True)
@click.option("--out", type=click.Path(dir_okay=False, path_type=Path), required=True)
def failures_cmd(run_id: str, results_dir: Path, n: int, seed: int, out: Path) -> None:
    """Seeded pick of non-reproduced instances to hand-read and label (EVAL section 8),
    plus every gate-passing WRONG_TEST. Writes a sheet to fill in."""
    from repro.eval.checks import failure_sample
    from repro.eval.rows import read_rows
    from repro.eval.store import shard_files
    from repro.models import InstanceOutcome

    rows = read_rows(shard_files(results_dir / run_id))
    by_id = {r.instance_id: r for r in rows}
    pick = failure_sample(rows, n=n, seed=seed)
    lines = [f"# Failure notes: `{run_id}` (EVAL section 8)", "",
             f"Seeded pick (seed {seed}) of {len(pick)} non-reproduced instances out of "
             f"{sum(1 for r in rows if r.outcome is not InstanceOutcome.REPRODUCED)}. "
             "Read each trace (`repro show`) and give it one label from the list.", "",
             "Labels:", *[f"- {lb}" for lb in FAILURE_LABELS], "",
             "| Instance | Outcome | Stop reason | Label | Note |", "|---|---|---|---|---|"]
    for i in pick:
        r = by_id[i]
        lines.append(f"| `{i}` | {r.outcome.value} | {r.stop_reason[:60]} |  |  |")
    wrong = sorted(r.instance_id for r in rows
                   if r.outcome is InstanceOutcome.WRONG_TEST and r.gate_passed)
    lines += ["", "## WRONG_TEST that passed the gate", "",
              "These would embarrass the product; each needs a sentence on why the gate "
              "let it through.", ""]
    lines += [f"- `{i}`: " for i in wrong] or ["- none"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n")
    click.echo(f"wrote {out}: {len(pick)} to label, {len(wrong)} gate-passing WRONG_TEST")


def _quality_cmd(phase: str, run_id: str, results_dir: Path, fixtures_root: Path,
                 swt_records: Path, shard_text: str, only: tuple[str, ...],
                 timeout: float) -> None:
    from repro.config import EvalConfig
    from repro.eval.quality import run_phase
    from repro.llm.limiter import parse_shard

    run_dir = results_dir / run_id
    cfg_path = run_dir / "config.yaml"
    if not cfg_path.exists():
        raise click.UsageError(f"no finished run at {run_dir} (config.yaml missing)")
    cfg = EvalConfig.from_yaml(cfg_path)
    shard, shards = parse_shard(shard_text)
    dataset = _dataset(cfg.dataset, fixtures_root, swt_records, f"{run_id}-{phase}")
    docker = cfg.dataset == "swtbench"
    if docker:
        from repro.sandbox.docker import reap

        reap(f"{run_id}-{phase}")  # leftovers from a killed pass
    try:
        s = run_phase(phase, run_dir, dataset, shard=shard, shards=shards,  # type: ignore[arg-type]
                      only=list(only) or None, timeout_s=timeout)
    finally:
        if docker:
            reap(f"{run_id}-{phase}")
    click.echo(f"{phase} {run_id} shard {shard}/{shards}: {len(s.written)} written, "
               f"{len(s.done)} already done, {len(s.failed)} failed")


def _quality_options(f: Any) -> Any:
    f = click.option("--timeout", type=float, default=300.0, show_default=True,
                     help="Seconds per test run.")(f)
    f = click.option("--instance", "only", multiple=True,
                     help="Only these instances (repeatable).")(f)
    f = click.option("--shard", "shard_text", default="1/1", show_default=True)(f)
    f = click.option("--swt-records", type=click.Path(path_type=Path),
                     default=DEFAULT_SWT_RECORDS, show_default=True)(f)
    f = click.option("--fixtures-root", type=click.Path(exists=True, file_okay=False,
                     path_type=Path), default=DEFAULT_FIXTURES, show_default=True)(f)
    f = RESULTS_OPT(f)
    return click.option("--run", "run_id", required=True)(f)


@main.command("audit")
@_quality_options
def audit_cmd(run_id: str, results_dir: Path, fixtures_root: Path, swt_records: Path,
              shard_text: str, only: tuple[str, ...], timeout: float) -> None:
    """10x flaky audit of a run's emitted tests, gold tests as control (EVAL H4)."""
    _quality_cmd("audit", run_id, results_dir, fixtures_root, swt_records, shard_text, only,
                 timeout)


@main.command("mutate")
@_quality_options
def mutate_cmd(run_id: str, results_dir: Path, fixtures_root: Path, swt_records: Path,
               shard_text: str, only: tuple[str, ...], timeout: float) -> None:
    """Mutation scores of a run's reproducing tests and the gold tests (EVAL H5)."""
    _quality_cmd("mutate", run_id, results_dir, fixtures_root, swt_records, shard_text, only,
                 timeout)


@main.command("export")
@click.option("--run", "run_id", required=True)
@RESULTS_OPT
def export_cmd(run_id: str, results_dir: Path) -> None:
    """Write predictions.jsonl in SWT-bench format into the run directory."""
    from repro.eval.export import predictions_jsonl
    from repro.eval.rows import read_rows
    from repro.eval.store import shard_files

    run_dir = results_dir / run_id
    rows = read_rows(shard_files(run_dir))
    if not rows:
        raise click.UsageError(f"no rows in {run_dir}")
    name = f"repro-{rows[0].config_id}"
    (run_dir / "predictions.jsonl").write_text(predictions_jsonl(rows, run_dir, name))
    click.echo(f"wrote {run_dir / 'predictions.jsonl'} ({len(rows)} instances)")


def shipped_file(rel: str) -> Path:
    """`rel` in the current folder if it exists, else the copy shipped with Repro."""
    here = Path(rel)
    return here if here.exists() else Path(__file__).resolve().parents[2] / rel


@main.command("run")
@click.option("--repo", "repo_dir", required=True,
              type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--issue", "issue_path", required=True,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="The bug report as text or markdown.")
@click.option("--config", "repo_config", type=click.Path(path_type=Path), default=None,
              help="Test environment config. Default: <repo>/.repro.yml.")
@click.option("--fix", "fix_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              default=None, help="The real fix as a diff: also run the oracle.")
@click.option("--agent-config", type=click.Path(dir_okay=False, path_type=Path), default=None,
              help="Default: config/run.yaml here, else the one shipped with Repro.")
@click.option("--routes", "routes_path", type=click.Path(path_type=Path), default=None,
              help="Default: config/routes.yaml here, else the one shipped with Repro.")
@click.option("--out", "out_dir", type=click.Path(file_okay=False, path_type=Path),
              default=Path("runs"), show_default=True)
@click.option("--run-id", default=None, help="Default: the repo folder name.")
@click.option("--local", "use_local", is_flag=True,
              help="Run tests on this machine instead of Docker (toy repos only).")
def run_cmd(repo_dir: Path, issue_path: Path, repo_config: Path | None, fix_path: Path | None,
            agent_config: Path | None, routes_path: Path | None, out_dir: Path,
            run_id: str | None, use_local: bool) -> None:
    """Write a failing test for one issue on one repo outside the benchmark."""
    agent_config = agent_config or shipped_file("config/run.yaml")
    routes_path = routes_path or shipped_file("config/routes.yaml")
    from repro.baseline.retrieval import DirRepo
    from repro.config import EvalConfig
    from repro.eval.llm_setup import live_factory
    from repro.llm.budget import load_list_prices
    from repro.llm.registry import Registry
    from repro.product.local_run import (
        RepoConfigError,
        build_image,
        docker_settings,
        load_repo_config,
        local_instance,
        run_local,
    )

    name = repo_dir.resolve().name
    try:
        rcfg = load_repo_config(repo_config or repo_dir / ".repro.yml")
    except RepoConfigError as exc:
        click.echo(f"error: {exc}", err=True)
        raise SystemExit(2) from exc
    rid = run_id or name
    inst = local_instance(name, issue_path.read_text(), rcfg,
                          fix_path.read_text() if fix_path else "")
    if use_local:
        from repro.sandbox.local import local_factory

        factory: Any = local_factory(repo_dir)
        repo: Any = DirRepo(repo_dir)
    else:
        from repro.datasets.swtbench import ContainerRepo
        from repro.sandbox import docker as dk

        click.echo(f"building the test environment for {name} from .repro.yml ...")
        image = build_image(repo_dir, rcfg, name.lower(), rid)
        factory = dk.docker_factory(image, docker_settings(rid))
        repo = ContainerRepo(factory)
    cfg = EvalConfig.from_yaml(agent_config)
    run_dir = out_dir / rid
    run_dir.mkdir(parents=True, exist_ok=True)
    llm_factory, _ = live_factory(cfg, Registry.from_yaml(routes_path), run_dir, rid, 1, 1)
    try:
        res = run_local(inst, repo, factory, cfg, llm_factory, out_dir, rid,
                        prices=load_list_prices())
    finally:
        close = getattr(repo, "close", None)
        if close is not None:
            close()
    click.echo((res.run_dir / "summary.md").read_text(), nl=False)
    if res.candidate is not None:
        click.echo(f"\n{res.candidate.diff}", nl=False)


@main.command("action")
@click.option("--event", "event_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              required=True, help="The webhook payload ($GITHUB_EVENT_PATH).")
@click.option("--repo", "repo_dir", type=click.Path(exists=True, file_okay=False, path_type=Path),
              default=Path("."), show_default=True)
@click.option("--label", default="bug", show_default=True)
@click.option("--budget-tokens", type=int, default=1_000_000, show_default=True,
              help="Monthly token budget for this repository.")
@click.option("--usage", "usage_path", type=click.Path(dir_okay=False, path_type=Path),
              required=True, help="JSON file holding this month's token use.")
@click.option("--test-dirs", default="tests", show_default=True,
              help="Space-separated test folders.")
@click.option("--max-minutes", type=float, default=40.0, show_default=True,
              help="Wall-clock cap for the agent; keep it inside the job's timeout.")
@click.option("--out", "out_dir", type=click.Path(file_okay=False, path_type=Path),
              default=Path("repro-out"), show_default=True)
@click.option("--agent-config", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--routes", "routes_path", type=click.Path(path_type=Path), default=None)
@click.option("--github-output", type=click.Path(dir_okay=False, path_type=Path), default=None,
              envvar="GITHUB_OUTPUT", help="Where to write `comment=` and `comment_path=`.")
def action_cmd(event_path: Path, repo_dir: Path, label: str, budget_tokens: int,
               usage_path: Path, test_dirs: str, max_minutes: float, out_dir: Path,
               agent_config: Path | None,
               routes_path: Path | None, github_output: Path | None) -> None:
    """GitHub Action step: on a trusted bug issue, write a test; comment only if the gate passed."""
    import datetime as dt
    import json

    from repro.config import EvalConfig
    from repro.eval.execute import LLMHandle
    from repro.llm.budget import load_list_prices
    from repro.product.action import ActionError, run_action

    def emit(comment: bool, path: Path | None) -> None:
        if github_output is not None:
            with github_output.open("a") as f:
                f.write(f"comment={'true' if comment else 'false'}\n")
                f.write(f"comment_path={path or ''}\n")

    cfg = EvalConfig.from_yaml(agent_config or shipped_file("config/run.yaml"))
    routes = routes_path or shipped_file("config/routes.yaml")

    def llm_factory(iid: str) -> LLMHandle:
        from repro.eval.llm_setup import live_factory
        from repro.llm.registry import Registry

        out_dir.mkdir(parents=True, exist_ok=True)
        make, _ = live_factory(cfg, Registry.from_yaml(routes), out_dir, "action", 1, 1)
        return make(iid)

    try:
        res = run_action(json.loads(event_path.read_text()), repo_dir, label=label,
                         budget_tokens=budget_tokens, usage_path=usage_path, out_dir=out_dir,
                         cfg=cfg, llm_factory=llm_factory, test_dirs=test_dirs.split(),
                         today=dt.datetime.now(dt.UTC).date(), max_minutes=max_minutes,
                         prices=load_list_prices())
    except ActionError as exc:
        click.echo(f"error: {exc}", err=True)
        emit(False, None)
        raise SystemExit(2) from exc
    click.echo(f"repro action: {res.reason}; tokens this run: {res.tokens:,}")
    emit(res.comment, res.comment_path)


@main.command("show")
@click.argument("run_id")
@click.argument("instance_id")
@RESULTS_OPT
def show_cmd(run_id: str, instance_id: str, results_dir: Path) -> None:
    """Readable timeline of one unit's trace."""
    from repro.eval.rows import read_trace
    from repro.eval.show import render_trace

    path = results_dir / run_id / "traces" / f"{instance_id}.jsonl"
    if not path.exists():
        raise click.UsageError(f"no trace at {path}")
    click.echo(render_trace(read_trace(path)))


if __name__ == "__main__":
    main()
