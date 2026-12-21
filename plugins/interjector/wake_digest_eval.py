#!/usr/bin/env python3
"""Is a local agent good enough to sort the poll's wakes? Measure it on synthetic wakes before turning it on.

    python wake_digest_eval.py --command ask-local [--command-arg --agent --command-arg NAME] [--wakes 40]
                               [--seed 7] [--json]

Builds wakes from synthetic findings whose urgency class is known (the owner first, then failures, then stuck
work, then housekeeping), hands each to the command exactly as the poll would (interjector/wakedigest.py),
and scores the replies:

- usable   the reply parsed and its order held every finding exactly once (anything else is ignored by the
           poll, so the wake is no worse, but the digest did nothing);
- top      the first line is from the most urgent class present;
- pairs    of the pairs of findings from different classes, the share in the right order;
- headline a headline came back;
and the same top/pairs for the poll's own order, so the gain over doing nothing is visible.

The verdict is "good enough" when usable >= 95%, top >= 90% and pairs >= 90%; otherwise leave
dispatch.wake_digest_command empty. Write the numbers where your own measurements live, not into this
repository: they describe your machines and models.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from interjector import wakedigest as WD  # noqa: E402

# (class, template). Lower class = more urgent. Every value is invented.
POOL = [
    (0, "owner queue: work#{n} approve the {thing} release (asked by {proj}:main)"),
    (0, "owner queue: work#{n} sign in to the {thing} dashboard so the deploy can finish (asked by {proj}:main)"),
    (0, "owner queue: work#{n} decide between the two {thing} layouts (asked by {proj}:sub-{n})"),
    (1, "queue: #{n} unit tests ({proj}) stopped (exit 137); rerun: gnomonkit queue rerun {n}"),
    (1, "resume line: resuming {proj}:sub-{n} was error: the transcript is missing"),
    (1, "stop enforcement: the pass failed (PermissionError); see the stop-enforce log"),
    (1, "health: {proj}:main was replaced {n} times today"),
    (1, "close-out: step 'archive' failed for {proj}: exit 1"),
    (2, "queue: #{n} build ({proj}) has waited {m} min for a turn"),
    (2, "queue: #{n} integration drive ({proj}) has held a slot {m} min while 3 wait"),
    (2, "resume line: {proj}:sub-{n} is ready to resume and has not been resumed"),
    (3, "close-out: {proj}: {n} merged branch new; `dispatch.py reconcile` lists them"),
    (3, "close-out: {proj}: 1 clean worktree, {n} finished claim new; `dispatch.py reconcile` lists them"),
    (3, "close-out: {n} new Claude app entries to archive by hand"),
]
THINGS = ["synthetic", "sample", "demo", "example", "placeholder"]
PROJS = ["alpha-app", "beta-site", "gamma-tool", "delta-lib"]
# The order the poll builds its findings in (resume, queue, owner, close-out, health, enforce, closeout pass).
POLL_ORDER = {"resume": 0, "queue": 1, "owner": 2, "close-out": 3, "health": 4, "stop": 5}


def make_wakes(count: int, seed: int) -> list[list[tuple[int, str]]]:
    rnd = random.Random(seed)
    wakes = []
    for _ in range(count):
        k = rnd.randint(3, 8)
        picks = rnd.sample(POOL, min(k, len(POOL)))
        wake = [(c, t.format(n=rnd.randint(2, 99), m=rnd.randint(61, 300), thing=rnd.choice(THINGS),
                             proj=rnd.choice(PROJS))) for c, t in picks]
        wake.sort(key=lambda x: POLL_ORDER.get(x[1].split(":")[0].split()[0], 9))
        wakes.append(wake)
    return wakes


def score(classes: list[int]) -> tuple[bool, float]:
    top = classes[0] == min(classes)
    pairs = right = 0
    for i in range(len(classes)):
        for j in range(i + 1, len(classes)):
            if classes[i] != classes[j]:
                pairs += 1
                right += classes[i] < classes[j]
    return top, (right / pairs if pairs else 1.0)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--command", required=True)
    ap.add_argument("--command-arg", action="append", default=[])
    ap.add_argument("--wakes", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--timeout", type=float, default=WD.TIMEOUT_S)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    argv = [a.command] + a.command_arg
    rows = []
    for wake in make_wakes(a.wakes, a.seed):
        lines = [t for _, t in wake]
        cls = {t: c for c, t in wake}
        t0 = time.perf_counter()
        d = WD.digest(lines, argv, timeout=a.timeout)
        secs = time.perf_counter() - t0
        base_top, base_pairs = score([c for c, _ in wake])
        row = {"n": len(lines), "seconds": round(secs, 2), "usable": d["reordered"], "ok": d["ok"],
               "headline": d["ok"] and "no headline" not in d["note"], "base_top": base_top,
               "base_pairs": base_pairs, "note": d["note"][:160]}
        if d["reordered"]:
            row["top"], row["pairs"] = score([cls[t] for t in d["lines"]])
        else:
            row["top"], row["pairs"] = base_top, base_pairs
        rows.append(row)
    n = len(rows)
    agg = {"wakes": n,
           "usable_pct": round(100 * sum(r["usable"] for r in rows) / n, 1),
           "top_pct": round(100 * sum(r["top"] for r in rows) / n, 1),
           "pairs_pct": round(100 * sum(r["pairs"] for r in rows) / n, 1),
           "headline_pct": round(100 * sum(bool(r["headline"]) for r in rows) / n, 1),
           "base_top_pct": round(100 * sum(r["base_top"] for r in rows) / n, 1),
           "base_pairs_pct": round(100 * sum(r["base_pairs"] for r in rows) / n, 1),
           "median_seconds": sorted(r["seconds"] for r in rows)[n // 2]}
    agg["good_enough"] = agg["usable_pct"] >= 95 and agg["top_pct"] >= 90 and agg["pairs_pct"] >= 90
    if a.json:
        print(json.dumps({"summary": agg, "rows": rows}, indent=1))
    else:
        for k, v in agg.items():
            print(f"{k:>16}: {v}")
        for r in rows:
            if not r["usable"]:
                print("  not usable:", r["note"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
