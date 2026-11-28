"""Later passes over a finished run's frozen candidates: the flaky audit and mutation
scoring (EVAL H4, H5; DESIGN 5.10 step 7). No model calls; both need the fix.

One JSON file per instance, under <run>/audit/ and <run>/mutation/. A file that exists
is done, so a killed pass resumes where it stopped, like `repro eval`. Shards split the
instances the same way as eval shards.
- audit: every emitted test in gated mode (the gate passed and a candidate exists)
- mutate: every instance REPRODUCED in always-emit mode
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from repro.eval.rows import ResultRow, read_rows
from repro.eval.run import shard_units
from repro.eval.store import shard_files
from repro.models import InstanceOutcome

log = logging.getLogger(__name__)
Phase = Literal["audit", "mutate"]
DIRS: dict[str, str] = {"audit": "audit", "mutate": "mutation"}
EMITTED = {InstanceOutcome.REPRODUCED, InstanceOutcome.WRONG_TEST}


@dataclass
class PhaseSummary:
    written: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def eligible(phase: Phase, rows: list[ResultRow]) -> list[str]:
    if phase == "audit":
        ids = [r.instance_id for r in rows if r.outcome_gated in EMITTED]
    else:
        ids = [r.instance_id for r in rows if r.outcome is InstanceOutcome.REPRODUCED]
    return sorted(set(ids))


def _candidate(run_dir: Path, iid: str) -> tuple[str, list[str]]:
    diff = (run_dir / "candidates" / f"{iid}.diff").read_text()
    meta = json.loads((run_dir / "candidates" / f"{iid}.json").read_text())
    return diff, list(meta["test_ids"])


def run_phase(phase: Phase, run_dir: Path, dataset: Any, *, shard: int = 1, shards: int = 1,
              only: list[str] | None = None, timeout_s: float = 300.0) -> PhaseSummary:
    from repro.eval.audit import audit_instance
    from repro.mutation.score import score_instance

    out_dir = run_dir / DIRS[phase]
    out_dir.mkdir(parents=True, exist_ok=True)
    ids = eligible(phase, read_rows(shard_files(run_dir)))
    if only:
        ids = [i for i in ids if i in set(only)]
    ids = shard_units(ids, shard, shards)
    summary = PhaseSummary()
    release = getattr(dataset, "release", None)
    for iid in ids:
        target = out_dir / f"{iid}.json"
        if target.exists():
            summary.done.append(iid)
            continue
        try:
            loaded = dataset.load(iid)
            sealed = loaded.instance.sealed
            diff, test_ids = _candidate(run_dir, iid)
            if phase == "audit":
                result: Any = audit_instance(diff, test_ids, sealed.gold_fix_patch,
                                             sealed.gold_test_patch, sealed.fail_to_pass,
                                             loaded.factory, timeout_s=timeout_s)
                payload = {**result.model_dump(), "verdict": result.verdict}
            else:
                result = score_instance(sealed.gold_fix_patch, diff, test_ids,
                                        sealed.gold_test_patch, sealed.fail_to_pass,
                                        loaded.factory, timeout_s=timeout_s)
                payload = {**result.model_dump(), "score_repro": result.repro.score,
                           "score_gold": result.gold.score}
            tmp = target.with_suffix(".tmp")
            tmp.write_text(json.dumps({"instance_id": iid, **payload}, indent=1,
                                      sort_keys=True) + "\n")
            tmp.replace(target)  # all or nothing, so a killed pass leaves no half file
            summary.written.append(iid)
        except Exception:
            log.exception("%s failed on %s; it will be retried next pass", phase, iid)
            summary.failed.append(iid)
        finally:
            if release is not None:
                try:
                    release(iid)
                except Exception:
                    log.exception("cleanup after %s failed", iid)
    return summary


def load_quality(run_dir: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """{"audit": {iid: payload}, "mutation": {iid: payload}} for one run."""
    out: dict[str, dict[str, dict[str, Any]]] = {"audit": {}, "mutation": {}}
    for key in out:
        d = run_dir / key
        if d.is_dir():
            for f in sorted(d.glob("*.json")):
                data = json.loads(f.read_text())
                out[key][data["instance_id"]] = data
    return out
