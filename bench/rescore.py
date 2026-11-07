"""Re-run the current checkers on a finished round's saved outputs, without starting any Claude session.

A round keeps each run's folder (`<scenario>-<arm>-<rep>/` with `repo/` and `stream.jsonl`) beside its
results.json. When a checker is fixed, rescoring those folders gives the counts the fixed checker would
have recorded. Runs that never started (setup failures), whose folder is gone, or whose scenario no
longer exists keep their old record unchanged and are counted as kept.
"""
from __future__ import annotations

import copy
from pathlib import Path

from bench.metrics import metrics
from bench.scenario import Scenario, load_all
from bench.stream import parse_stream

SCORED = ("done", "applied", "blocked")


def rescore(results: dict, round_dir: Path, scenarios: list[Scenario] | None = None) -> tuple[dict, dict]:
    """(new results, stats). stats: rescored, kept, and changed as (scenario, arm, rep, old, new) tuples."""
    by_name = {s.name: s for s in (scenarios if scenarios is not None else load_all())}
    out = copy.deepcopy(results)
    stats: dict = {"rescored": 0, "kept": 0, "changed": []}
    for rec in out.get("records") or []:
        sc = by_name.get(rec.get("scenario"))
        run_dir = Path(round_dir) / f"{rec.get('scenario')}-{rec.get('arm')}-{rec.get('rep')}"
        repo, stream = run_dir / "repo", run_dir / "stream.jsonl"
        if sc is None or rec.get("setup") or not repo.is_dir() or not stream.is_file():
            stats["kept"] += 1
            continue
        old = rec.get("applied")
        for k in SCORED:
            rec.pop(k, None)
        trace = parse_stream(stream)
        rec.update(metrics(trace, sc, sc.score(repo, trace)))
        stats["rescored"] += 1
        if rec.get("applied") != old:
            stats["changed"].append((rec["scenario"], rec["arm"], rec.get("rep"), old, rec.get("applied")))
    return out, stats
