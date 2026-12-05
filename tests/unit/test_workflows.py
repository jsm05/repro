"""Static safety check over the GitHub workflows (T6.10)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import check_workflows  # noqa: E402

WF = ROOT / ".github" / "workflows"


def test_t6_10_repo_workflows_pass() -> None:
    """T6.10: no pull_request_target, allowed triggers only, secrets only in model steps,
    the nightly job exits unless eval/active_run.yaml exists."""
    problems = [p for f in sorted(WF.glob("*.yml")) for p in check_workflows.check(f)]
    assert problems == []
    eval_wf = (WF / "eval.yml").read_text()
    assert "schedule" in eval_wf and "eval/active_run.yaml" in eval_wf
    assert "scripts/plan_eval.py" in eval_wf  # prints go=false without an active run


def test_t6_10_checker_catches_violations(tmp_path: Path) -> None:
    """T6.10: the checker flags each kind of unsafe workflow."""
    cases = {
        "prt.yml": "on: pull_request_target\nconcurrency: x\njobs: {}\n",
        "pr.yml": "on: [push, pull_request]\nconcurrency: x\njobs: {}\n",
        "jobenv.yml": ("on: push\nconcurrency: x\njobs:\n  a:\n    env:\n"
                       "      K: ${{ secrets.NVIDIA_API_KEY }}\n    steps: []\n"),
        "wrongstep.yml": ("on: push\nconcurrency: x\njobs:\n  a:\n    steps:\n"
                          "      - run: echo hi\n        env:\n"
                          "          K: ${{ secrets.NVIDIA_API_KEY }}\n"),
        "inline.yml": ("on: push\nconcurrency: x\njobs:\n  a:\n    steps:\n"
                       "      - run: echo ${{ secrets.NVIDIA_API_KEY }}\n"),
        "sched.yml": ("on:\n  schedule:\n    - cron: '0 0 * * *'\nconcurrency: x\n"
                      "jobs: {}\n"),
        "noconc.yml": "on: push\njobs: {}\n",
    }
    for name, text in cases.items():
        (tmp_path / name).write_text(text)
    found = {name: check_workflows.check(tmp_path / name) for name in cases}
    assert all(found[n] for n in cases), {n: p for n, p in found.items() if not p}
    assert "pull_request_target" in found["prt.yml"][0]
    assert "pull_request" in found["pr.yml"][0]
    assert "job-level" in found["jobenv.yml"][0]
    assert "does not call models" in found["wrongstep.yml"][0]
    assert "outside the step env" in found["inline.yml"][0]
    assert "active_run" in found["sched.yml"][0]
    assert "concurrency" in found["noconc.yml"][0]
    ok = ("on: push\nconcurrency: x\njobs:\n  a:\n    steps:\n"
          "      - run: repro eval --config c\n        env:\n"
          "          K: ${{ secrets.NVIDIA_API_KEY }}\n")
    (tmp_path / "ok.yml").write_text(ok)
    assert check_workflows.check(tmp_path / "ok.yml") == []


def test_harness_ref_is_pinned_everywhere() -> None:
    """T6.10: every workflow uses the same pinned SWT-bench commit as the code."""
    from repro.datasets.swt_harness import SWT_BENCH_REF

    refs = set()
    for f in WF.glob("*.yml"):
        refs |= set(re.findall(r"checkout -q ([0-9a-f]{40})", f.read_text()))
        refs |= set(re.findall(r"SWT_BENCH_REF: ([0-9a-f]{40})", f.read_text()))
    assert refs == {SWT_BENCH_REF}


def _plan(tmp_path: Path, env: dict[str, str], active: str | None = None) -> dict[str, str]:
    import subprocess
    import sys

    if active is not None:
        (tmp_path / "eval").mkdir(exist_ok=True)
        (tmp_path / "eval" / "active_run.yaml").write_text(active)
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "plan_eval.py")],
                         cwd=tmp_path, env={**env, "PATH": "/usr/bin:/bin"},
                         capture_output=True, text=True, check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def test_schedule_takes_ref_and_phase_from_active_run(tmp_path: Path) -> None:
    """M9: the nightly run checks out the ref in eval/active_run.yaml (the freeze tag), not
    main, and can run an audit or mutate pass too."""
    p = _plan(tmp_path, {"EVENT": "schedule"},
              "config: eval/configs/main.yaml\nrun_id: test-A\nref: eval-freeze-v1\n")
    assert (p["go"], p["ref"], p["phase"], p["shards"]) == ("true", "eval-freeze-v1", "run", "6")
    assert p["matrix"] == "[1, 2, 3, 4, 5, 6]"
    p = _plan(tmp_path, {"EVENT": "schedule"}, "config: c.yaml\nrun_id: r\nref: t\n"
              "phase: audit\nshards: 3\n")
    assert (p["phase"], p["matrix"]) == ("audit", "[1, 2, 3]")


def test_schedule_without_active_run_does_nothing(tmp_path: Path) -> None:
    assert _plan(tmp_path, {"EVENT": "schedule"}) == {"go": "false"}


def test_schedule_refuses_an_active_run_without_a_ref(tmp_path: Path) -> None:
    """No silent fallback to main for unattended runs: a missing ref is an error."""
    import subprocess

    with pytest.raises(subprocess.CalledProcessError):
        _plan(tmp_path, {"EVENT": "schedule"}, "config: c.yaml\nrun_id: r\n")


def test_dispatch_uses_the_inputs(tmp_path: Path) -> None:
    p = _plan(tmp_path, {"EVENT": "workflow_dispatch", "IN_CONFIG": "c.yaml", "IN_RUN_ID": "r",
                         "IN_SHARDS": "2", "IN_REF": "eval-freeze-v1", "IN_PHASE": "mutate"})
    assert (p["config"], p["run_id"], p["ref"], p["phase"], p["matrix"]) == (
        "c.yaml", "r", "eval-freeze-v1", "mutate", "[1, 2]")


def test_report_workflow_runs_the_checks_with_sealed_records() -> None:
    """M9: the leak canary and memorisation checks need the sealed SWT-bench records, which
    only Actions can download. report.yml is manual, holds no secrets, exports the records
    for the Test config and runs `repro report --check` over the given runs."""
    import yaml

    text = (WF / "report.yml").read_text()
    wf = yaml.safe_load(text)
    triggers = wf.get("on", wf.get(True))
    assert list(triggers) == ["workflow_dispatch"]
    assert "secrets." not in text
    assert "scripts/export_instances.py --config eval/configs/main.yaml" in text
    assert "repro report" in text and "--check" in text
    assert "GITHUB_STEP_SUMMARY" in text  # the checks are readable without downloading
    # Turning records into instances needs the pinned harness checkout (first run failed
    # without it).
    assert "REPRO_SWT_BENCH" in text
    assert "git clone -q https://github.com/logic-star-ai/swt-bench" in text


def test_run_workflow_is_manual_and_injection_safe() -> None:
    """M10: run.yml runs `repro run` on one public repo's issue. Manual only; inputs and the
    issue text reach shell commands only through env vars, never `${{ }}` inside `run:`; the
    model key is only in the `repro run` step."""
    import yaml

    text = (WF / "run.yml").read_text()
    wf = yaml.safe_load(text)
    assert list(wf.get("on", wf.get(True))) == ["workflow_dispatch"]
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), step.get("name")
            if "secrets." in yaml.safe_dump(step.get("env") or {}):
                assert "repro run" in step["run"], step.get("name")
    assert "gh api" in text and "repro run" in text and "--fix" in text


def test_checker_allows_the_model_key_in_a_repro_run_step(tmp_path: Path) -> None:
    ok = ("on: push\nconcurrency: x\njobs:\n  a:\n    steps:\n"
          "      - run: repro run --repo r --issue i\n        env:\n"
          "          K: ${{ secrets.NVIDIA_API_KEY }}\n")
    (tmp_path / "ok.yml").write_text(ok)
    assert check_workflows.check(tmp_path / "ok.yml") == []


def test_demo_workflow_records_a_real_run_and_says_waits_are_compressed() -> None:
    """M10: the demo is a real terminal recording of a live `repro run`, made in Actions.
    Waiting is compressed (asciinema --idle-time-limit) and the recording says so."""
    import yaml

    text = (WF / "demo.yml").read_text()
    wf = yaml.safe_load(text)
    assert list(wf.get("on", wf.get(True))) == ["workflow_dispatch"]
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), step.get("name")
            if "secrets." in yaml.safe_dump(step.get("env") or {}):
                assert "scripts/demo.sh" in step["run"], step.get("name")
    assert "asciinema rec" in text and "--idle-time-limit" in text
    script = (WF.parent.parent / "scripts" / "demo.sh").read_text()
    assert "repro run" in script and "repro show" in script
    assert "compressed" in script  # the viewer is told
    # The verdict on screen comes from the test runs' exit codes. The second recording
    # printed "it passes" over a test that still failed with the fix.
    assert "it passes" not in script and "it fails" not in script
    assert '"$after" -eq 0' in script
    assert check_workflows.check(WF / "demo.yml") == []


def test_action_is_injection_safe_and_keeps_tokens_away_from_the_agent() -> None:
    """T11.3 (injection): action.yml never puts `${{ }}`, so never issue text, inside `run:`.
    The step that runs the agent gets no GitHub token, and the example workflow checks out
    without persisted credentials."""
    import yaml

    root = WF.parent.parent
    action = yaml.safe_load((root / "action.yml").read_text())
    steps = action["runs"]["steps"]
    for step in steps:
        assert "${{" not in step.get("run", ""), step.get("name")
    agent = next(s for s in steps if "repro action" in s.get("run", ""))
    assert "github-token" not in yaml.safe_dump(agent.get("env") or {})
    assert "GH_TOKEN" not in (agent.get("env") or {})
    example = (root / "examples" / "action-toy" / ".github" / "workflows" / "repro.yml")
    wf = yaml.safe_load(example.read_text())
    assert wf.get("on", wf.get(True)) == {"issues": {"types": ["labeled"]}}
    job = next(iter(wf["jobs"].values()))
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith(
        "actions/checkout"))
    assert checkout["with"]["persist-credentials"] is False
    assert any(str(s.get("uses", "")).startswith("jsm05/repro@") for s in job["steps"])
    # The agent's cap (the Action's max-minutes, default 40) sits inside the job timeout.
    assert action["inputs"]["max-minutes"]["default"] == "40"
    assert int(job["timeout-minutes"]) >= 40 + 15
