"""Decide what eval.yml runs: prints key=value lines for $GITHUB_OUTPUT.

Manual runs take the workflow inputs. The nightly schedule runs only while
eval/active_run.yaml exists on main, and takes everything from it:

    config: eval/configs/main.yaml
    run_id: test-A
    ref: eval-freeze-v1   # required: the code the shards check out
    shards: 6             # optional, default 6
    phase: run            # optional: run, audit or mutate

`ref` has no default, so an unattended night never runs main by accident.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import yaml

ACTIVE = Path("eval/active_run.yaml")


def main() -> int:
    env = os.environ
    if env.get("EVENT") == "schedule":
        if not ACTIVE.exists():
            print("no eval/active_run.yaml on main: nothing to run tonight", file=sys.stderr)
            print("go=false")
            return 0
        spec = yaml.safe_load(ACTIVE.read_text()) or {}
        missing = [k for k in ("config", "run_id", "ref") if not spec.get(k)]
        if missing:
            print(f"eval/active_run.yaml is missing {', '.join(missing)}", file=sys.stderr)
            return 1
        config, run_id, ref = str(spec["config"]), str(spec["run_id"]), str(spec["ref"])
        shards, phase = int(spec.get("shards", 6)), str(spec.get("phase", "run"))
    else:
        config, run_id = env["IN_CONFIG"], env["IN_RUN_ID"]
        shards, ref = int(env.get("IN_SHARDS") or 6), env.get("IN_REF") or "main"
        phase = env.get("IN_PHASE") or "run"
    if phase not in ("run", "audit", "mutate"):
        print(f"unknown phase {phase!r}", file=sys.stderr)
        return 1
    print("go=true")
    print(f"config={config}")
    print(f"run_id={run_id}")
    print(f"shards={shards}")
    print(f"ref={ref}")
    print(f"phase={phase}")
    print(f"matrix={json.dumps(list(range(1, shards + 1)))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
