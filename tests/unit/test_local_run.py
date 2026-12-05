"""M10: `repro run` on a repo outside the benchmark, configured by a `.repro.yml`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repro.baseline.retrieval import DirRepo
from repro.config import EvalConfig
from repro.eval.execute import LLMHandle
from repro.eval.rows import read_trace
from repro.llm.budget import Ledger
from repro.llm.fake import FakeLLM
from repro.product.local_run import (
    RepoConfig,
    RepoConfigError,
    docker_settings,
    dockerfile,
    load_repo_config,
    local_instance,
    run_local,
    summary_text,
)
from repro.sandbox.local import local_factory
from tests.helpers import FIXTURES_ROOT
from tests.unit.test_agent import act, write

F01 = FIXTURES_ROOT / "f01_off_by_one"
CFG = EvalConfig(config_id="run", kind="agent", llm="live", gate_timeout_s=30)


def test_repo_config_is_strict(tmp_path: Path) -> None:
    """T10.2: `.repro.yml` is validated; unknown keys and a missing install are clear errors."""
    p = tmp_path / ".repro.yml"
    p.write_text("python: '3.12'\ninstall:\n  - pip install -e '.[test]'\ntest_dirs: [tests]\n")
    cfg = load_repo_config(p)
    assert cfg.python == "3.12" and cfg.install == ["pip install -e '.[test]'"]
    p.write_text("install: [pip install .]\nnetwork_at_test_time: true\n")
    with pytest.raises(RepoConfigError, match="network_at_test_time"):
        load_repo_config(p)
    p.write_text("python: '3.12'\n")
    with pytest.raises(RepoConfigError, match="install"):
        load_repo_config(p)
    with pytest.raises(RepoConfigError, match="not found"):
        load_repo_config(tmp_path / "missing.yml")


def test_dockerfile_installs_at_build_and_the_sandbox_has_no_network() -> None:
    cfg = RepoConfig(python="3.11", system_packages=["libxml2-dev"],
                     install=["pip install -e .", "pip install pytest"])
    text = dockerfile(cfg)
    assert text.startswith("FROM python:3.11-slim\n")
    assert "git" in text and "libxml2-dev" in text
    assert "COPY . /testbed" in text and "WORKDIR /testbed" in text
    assert "RUN pip install -e . && pip install pytest" in text
    assert docker_settings("r").network == "none"  # installs need the network; tests don't


def test_run_local_with_the_fix_reports_the_oracle(tmp_path: Path) -> None:
    cfg = RepoConfig(install=["true"], test_dirs=["tests"])
    inst = local_instance("pager", (F01 / "issue.md").read_text(), cfg,
                          fix_patch=(F01 / "fix.patch").read_text())
    ledger = Ledger(tmp_path / "ledger.jsonl")
    script = [act("view", path="pager/pages.py"), write(), act("check"), act("submit")]
    res = run_local(inst, DirRepo(F01 / "repo"), local_factory(F01 / "repo"), CFG,
                    lambda iid: LLMHandle(FakeLLM(list(script)), ledger=ledger),
                    tmp_path / "out", "demo")
    assert res.candidate is not None and res.gate_passed is True
    assert res.oracle == {"tests/test_paginate_size.py::test_full_page_has_size_items": "F→P"}
    run_dir = tmp_path / "out" / "demo"
    trace = read_trace(run_dir / "traces" / f"{inst.public.instance_id}.jsonl")
    assert [e.type for e in trace][-2:] == ["freeze", "oracle"]
    assert (run_dir / "candidates" / f"{inst.public.instance_id}.diff").read_text() == \
        res.candidate.diff
    text = summary_text(res)
    assert "gate: passed" in text and "F→P" in text and "actual spend: $0.00" in text
    assert (run_dir / "summary.md").read_text() == text


def test_run_local_without_a_fix_stops_at_the_gate(tmp_path: Path) -> None:
    cfg = RepoConfig(install=["true"])
    inst = local_instance("pager", (F01 / "issue.md").read_text(), cfg)
    script: list[Any] = [write(), act("check"), act("submit")]
    res = run_local(inst, DirRepo(F01 / "repo"), local_factory(F01 / "repo"), CFG,
                    lambda iid: LLMHandle(FakeLLM(list(script))), tmp_path / "out", "nofix")
    assert res.gate_passed is True and res.oracle is None
    types = [e.type for e in read_trace(tmp_path / "out" / "nofix" / "traces"
                                        / f"{inst.public.instance_id}.jsonl")]
    assert "oracle" not in types
    assert "no fix given" in summary_text(res)


def test_run_cli_needs_a_repro_yml(tmp_path: Path) -> None:
    from repro.cli import main

    (tmp_path / "repo").mkdir()
    (tmp_path / "issue.md").write_text("bug")
    out = CliRunner().invoke(main, ["run", "--repo", str(tmp_path / "repo"),
                                    "--issue", str(tmp_path / "issue.md")])
    assert out.exit_code == 2 and ".repro.yml" in out.output


def test_the_shipped_run_config_resolves_against_the_shipped_routes() -> None:
    """The first real `repro run` died here: config/run.yaml named a chain that didn't exist.
    The product config must resolve to the primary model first, then its fallbacks."""
    from repro.eval.llm_setup import chain_logicals
    from repro.llm.registry import Registry
    from tests.helpers import ROOT

    cfg = EvalConfig.from_yaml(ROOT / "config" / "run.yaml")
    logicals = chain_logicals(cfg, Registry.from_yaml(ROOT / "config" / "routes.yaml"))
    assert logicals[0] == "primary" and len(logicals) > 1


def test_run_finds_its_own_configs_from_any_folder(tmp_path: Path, monkeypatch: Any) -> None:
    """`repro run` is used from the target's folder, not Repro's, so its default configs
    fall back to the ones shipped with Repro."""
    from repro.cli import shipped_file

    monkeypatch.chdir(tmp_path)
    assert shipped_file("config/run.yaml").is_file()
    assert shipped_file("config/routes.yaml").is_file()
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "run.yaml").write_text("x")
    assert shipped_file("config/run.yaml") == Path("config/run.yaml")  # a local one wins
