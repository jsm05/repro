"""`repro run`: one issue on one repo outside the benchmark (M10).

The repo describes its test environment in a `.repro.yml`: the Python version, any system
packages, the install commands and the test folders. Repro builds a Docker image from it
(installs run at build time, the only time the network is on), replaces `.git` with a
single commit, then runs the same agent and online gate as the benchmark. Given the real
fix, it also runs the oracle: the test must fail before the fix and pass after it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from repro.baseline.retrieval import RepoFiles
from repro.config import EvalConfig
from repro.eval.execute import Executor, LLMFactory, LoadedInstance, MeteredLLM
from repro.eval.trace import TraceRecorder
from repro.gate.checks import GateConfig, SandboxFactory
from repro.llm.budget import list_price_usd
from repro.llm.clock import RealClock
from repro.models import AgentView, Candidate, Instance, SealedView, TestCmdSpec
from repro.oracle.oracle import run_oracle
from repro.sandbox import docker as dk


class RepoConfigError(ValueError):
    pass


class RepoConfig(BaseModel):
    """`.repro.yml`: how to build the repo's test environment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    python: str = "3.11"
    system_packages: list[str] = Field(default_factory=list)
    install: list[str] = Field(min_length=1)
    test_dirs: list[str] = Field(default_factory=lambda: ["tests"])
    framework: Literal["pytest"] = "pytest"


def load_repo_config(path: Path) -> RepoConfig:
    if not path.is_file():
        raise RepoConfigError(f"{path} not found: the repo needs a .repro.yml (see README)")
    try:
        return RepoConfig.model_validate(yaml.safe_load(path.read_text()) or {})
    except ValidationError as exc:
        raise RepoConfigError(f"{path}: {exc}") from exc


def dockerfile(cfg: RepoConfig) -> str:
    pkgs = " ".join(["git", *cfg.system_packages])
    return (f"FROM python:{cfg.python}-slim\n"
            f"RUN apt-get update && apt-get install -y --no-install-recommends {pkgs} "
            "&& rm -rf /var/lib/apt/lists/*\n"
            "COPY . /testbed\n"
            "WORKDIR /testbed\n"
            f"RUN {' && '.join(cfg.install)}\n")


def docker_settings(run_id: str) -> dk.DockerSettings:
    return dk.DockerSettings(run_id=run_id)  # network none, capped, no host mounts


def build_image(repo_dir: Path, cfg: RepoConfig, name: str, run_id: str) -> str:
    """Build the environment image (network on, for installs only), then harden it: `.git`
    becomes one fresh commit. Returns the hardened tag."""
    from repro.datasets.swtbench import harden

    key = hashlib.sha256(dockerfile(cfg).encode()).hexdigest()[:12]
    env_tag = f"repro-local-{name}:{key}"
    dk._docker("build", "--file", "-", "--tag", env_tag, str(repo_dir),
               input=dockerfile(cfg).encode(), timeout=3600, check=True)
    return harden(env_tag, f"repro-local-{name}:hardened-{key}", run_id)


def local_instance(name: str, issue_text: str, cfg: RepoConfig,
                   fix_patch: str = "") -> Instance:
    return Instance(
        public=AgentView(instance_id=f"{name}__local", repo=name, base_commit="local",
                         issue_text=issue_text,
                         test_cmd_spec=TestCmdSpec(framework=cfg.framework,
                                                   test_dirs=cfg.test_dirs)),
        sealed=SealedView(gold_fix_patch=fix_patch, gold_test_patch="", fail_to_pass=[],
                          pass_to_pass=[]))


@dataclass
class LocalRunResult:
    instance_id: str
    run_dir: Path
    candidate: Candidate | None
    gate_passed: bool | None
    stop_reason: str
    oracle: dict[str, str] | None  # candidate test id -> "F→P"; None without a fix
    oracle_reason: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    requests: int = 0
    models: list[str] = field(default_factory=list)
    list_price_usd: float | None = None


class _One:
    def __init__(self, loaded: LoadedInstance):
        self.loaded = loaded

    def ids(self) -> list[str]:
        return [self.loaded.instance.public.instance_id]

    def load(self, instance_id: str) -> LoadedInstance:
        return self.loaded


def run_local(instance: Instance, repo: RepoFiles, factory: SandboxFactory, cfg: EvalConfig,
              llm_factory: LLMFactory, out_dir: Path, run_id: str, *,
              prices: dict[str, tuple[float, float] | None] | None = None) -> LocalRunResult:
    """The agent and online gate on one local issue; the oracle too when a fix is given.
    Writes `<out_dir>/<run_id>/` in the results layout, so `repro show` reads the trace."""
    iid = instance.public.instance_id
    loaded = LoadedInstance(instance, repo, factory)
    clock = RealClock()
    executor = Executor(cfg, run_id, _One(loaded), llm_factory, prices=prices)
    trace = TraceRecorder(run_id, iid, clock)
    handle = llm_factory(iid)
    llm = MeteredLLM(handle.llm, trace, handle.ledger, run_id, iid, clock,
                     handle.rate_limit_wait_s)
    m = executor.run_agent(loaded, llm, trace, handle)
    cand = m.always
    oracle: dict[str, str] | None = None
    reason = ""
    if cand is not None:
        trace.add("freeze", {"candidate_sha256": cand.sha256, "test_ids": cand.test_ids})
    if instance.sealed.gold_fix_patch and cand is not None:
        verdict = run_oracle(cand, instance.sealed.gold_fix_patch, factory,
                             GateConfig(timeout_s=cfg.gate_timeout_s))
        trace.add("oracle", {"outcome": verdict.outcome.value, "reason": verdict.reason,
                             "transitions": {t: tr.label for t, tr in
                                             verdict.transitions.items()}})
        oracle = {t: verdict.transitions[t].label for t in cand.test_ids
                  if t in verdict.transitions}
        reason = verdict.reason
    from repro.eval.execute import entry_of

    entries = [entry_of(r, run_id, iid, 0.0) for r in llm.responses]
    res = LocalRunResult(
        instance_id=iid, run_dir=out_dir / run_id, candidate=cand, gate_passed=m.gate_passed,
        stop_reason=m.stop_reason, oracle=oracle, oracle_reason=reason,
        tokens_in=sum(r.prompt_tokens for r in llm.responses),
        tokens_out=sum(r.completion_tokens for r in llm.responses),
        requests=len(llm.responses),
        models=sorted({r.model for r in llm.responses if r.model}),
        list_price_usd=list_price_usd(entries, prices or {}) if entries else 0.0)
    run_dir = res.run_dir
    (run_dir / "traces").mkdir(parents=True, exist_ok=True)
    (run_dir / "traces" / f"{iid}.jsonl").write_text(trace.jsonl())
    if cand is not None:
        (run_dir / "candidates").mkdir(exist_ok=True)
        (run_dir / "candidates" / f"{iid}.diff").write_text(cand.diff)
        (run_dir / "candidates" / f"{iid}.json").write_text(json.dumps(
            {"test_ids": cand.test_ids, "origin": cand.origin}, sort_keys=True) + "\n")
    (run_dir / "summary.md").write_text(summary_text(res))
    return res


def summary_text(res: LocalRunResult) -> str:
    def usd(x: float | None) -> str:
        return "n/a" if x is None else f"${x:,.4f}"

    lines = [f"repro run: {res.instance_id}"]
    if res.candidate is None:
        lines.append(f"  no test written ({res.stop_reason})")
    else:
        gate = {True: "passed", False: "rejected", None: "not run"}[res.gate_passed]
        lines.append(f"  test: {', '.join(res.candidate.test_ids)}")
        lines.append(f"  gate: {gate} (fails on the buggy code for the issue's reason, "
                     f"3 of 3 runs); stop: {res.stop_reason}")
    if res.oracle is None:
        lines.append("  oracle: no fix given, so not run (pass --fix PATCH to check the test "
                     "passes once the bug is fixed)")
    else:
        moves = ", ".join(f"{t.split('::')[-1]} {lab}" for t, lab in res.oracle.items())
        lines.append(f"  oracle (with the fix): {moves or res.oracle_reason}")
    lines.append(f"  model: {', '.join(res.models) or 'none'}; requests: {res.requests}; "
                 f"tokens: {res.tokens_in + res.tokens_out:,} ({res.tokens_in:,} in, "
                 f"{res.tokens_out:,} out)")
    lines.append(f"  paid list-price equivalent: {usd(res.list_price_usd)}; "
                 "actual spend: $0.00")
    lines.append(f"  trace: repro show {res.run_dir.name} {res.instance_id} "
                 f"--results-dir {res.run_dir.parent}")
    return "\n".join(lines) + "\n"
