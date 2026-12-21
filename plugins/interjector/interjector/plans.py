"""The scheduler for plans: what to start, check or rescue, decided here and not by an agent.

A plan lives on GitHub (milestones, work items, a gate issue per milestone; see core's `gnomonkit work
plan`). This module reads one plan as JSON (`gnomonkit work plan show SLUG --json`) and decides, with no
side effects of its own:

- decide(): the actions a tick takes. Autonomy `step` starts nothing by itself (every ready item is an ask for
  the owner). `check-ins` starts a session for each ready item up to a cap and a checker for a finished
  milestone, and leaves passing each milestone to the owner. `autopilot` does the same and the checker's
  pass closes the milestone (a failed check opens fix tasks, which the next tick starts).
- stalled(): the milestones where the plan's own work is left but nothing runs and nothing waits on the
  owner, with the rescue rung to try: 1 send it on (the tick's action), 2 a fresh session on the item, 3 the
  owner, told what was tried. A rung is recorded on the plan's gate, so a restart carries on from there, and
  the ladder starts over as soon as the milestone moves.

Blockers, `touches` overlap and the cap are enforced here and again by `dispatch spawn` through `gnomonkit
work plan ready`, so a hand-typed spawn is held to the same rules. Standard library only.
"""
from __future__ import annotations

import json
import time

DEFAULT_CAP = 3
RESCUE_GAP_S = 10 * 60      # rungs are at least this far apart: one `revive` after a restart tries one rung


def parse(out: str):
    try:
        data = json.loads(out)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def decide(plan: dict, cap: int = DEFAULT_CAP, hold: dict | None = None) -> dict:
    """{"start": [item], "check": [milestone title], "asks": [text], "waiting": [{item, why}]}.

    `hold` (interjector/limits.py) is set while a plan limit window runs hot: a ready item then waits with the
    reason instead of starting, unless it is urgent (a work item labelled `urgent`). Nothing running is touched."""
    mode = plan.get("autonomy") or "check-ins"
    running = sum(1 for m in plan["milestones"] for i in m["items"] if i["state"] == "active" and not i.get("stale"))
    room = max(0, cap - running)
    held = list((hold or {}).get("reasons") or []) if (hold or {}).get("hold") else []
    out = {"start": [], "check": [], "asks": [a["text"] for a in plan.get("asks") or []], "waiting": [],
           "mode": mode, "running": running, "cap": cap}
    for m in plan["milestones"]:
        for i in m["items"]:
            if i["state"] != "closed" and not i.get("ready") and i.get("waiting"):
                out["waiting"].append({"item": i["number"], "title": i["title"], "why": list(i["waiting"])})
        if mode == "step":
            continue
        if m["state"] == "ready-to-check":
            out["check"].append(m["title"])
        elif m["state"] == "open":
            for i in m["items"]:
                if i.get("ready") and room > 0 and held and not i.get("urgent"):
                    out["waiting"].append({"item": i["number"], "title": i["title"],
                                           "why": ["held while the plan limit runs hot: " + r for r in held]})
                elif i.get("ready") and room > 0:
                    out["start"].append({"number": i["number"], "title": i["title"], "touches": i["touches"]})
                    room -= 1
    # two items started in one tick must not overlap either: the scheduler holds back the later one
    kept, taken = [], []
    for s in out["start"]:
        clash = next((k for k in taken if _overlap(s["touches"], k["touches"])), None)
        if clash:
            out["waiting"].append({"item": s["number"], "title": s["title"],
                                   "why": ["touches the same files as #%d, started in this tick" % clash["number"]]})
            continue
        kept.append(s)
        taken.append(s)
    out["start"] = kept
    return out


def _overlap(a, b) -> bool:
    def norm(p):
        p = str(p).strip().replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        return p.rstrip("/").lower()
    for x in a or []:
        for y in b or []:
            nx, ny = norm(x), norm(y)
            if nx and ny and (nx == ny or nx.startswith(ny + "/") or ny.startswith(nx + "/")):
                return True
    return False


def stalled(plan: dict, live_names, now: float | None = None) -> list:
    """[{milestone, kind, item?, rung, wait}]: milestones with work left that nothing is doing. `live_names` are
    the names of sessions that are running now. rung is None when all three were tried; wait is the seconds
    until the next rung may be tried (0 when it may be now)."""
    now = time.time() if now is None else now
    mode = plan.get("autonomy") or "check-ins"
    live = {str(n).lower() for n in live_names or []}
    out = []
    for m in plan["milestones"]:
        if m["state"] in ("later", "passed", "check-passed", "check-failed", "checking"):
            continue
        dead = [i for i in m["items"] if i["state"] == "active" and not i.get("stale")
                and (i.get("claimed_by") or "").lower() not in live]
        found = None
        if dead:
            found = {"kind": "dead-session", "item": dead[0]["number"]}
        elif m["state"] == "open" and mode != "step" and not any(i["state"] == "active" for i in m["items"]):
            ready = [i for i in m["items"] if i.get("ready")]
            if ready:
                found = {"kind": "ready-unstarted", "item": ready[0]["number"]}
        elif m["state"] == "ready-to-check" and mode != "step":
            found = {"kind": "unchecked"}
        if not found:
            continue
        done = len(m.get("rescue_steps") or [])
        rung = None if done >= 3 else done + 1
        last = m.get("rescue_last")
        wait = max(0.0, RESCUE_GAP_S - (now - last)) if (last and rung) else 0.0
        out.append(dict(found, milestone=m["title"], rung=rung, wait=wait, tried=list(m.get("rescue_steps") or [])))
    return out


def board_lines(plan: dict, cap: int = DEFAULT_CAP, hold: dict | None = None) -> list:
    """The plan for `dispatch board`: each milestone, then every item that waits, and why."""
    d = decide(plan, cap, hold)
    lines = ["plan %s: %s, %d of %d running" % (plan["plan"], plan.get("autonomy"), d["running"], cap)]
    for m in plan["milestones"]:
        done = sum(1 for i in m["items"] if i["state"] == "closed")
        lines.append("  %s [%s] %d/%d done" % (m["name"] or m["title"], m["state"], done, len(m["items"])))
    for w in d["waiting"]:
        lines.append("  waits: #%d %s: %s" % (w["item"], w["title"], "; ".join(w["why"])))
    for a in d["asks"]:
        lines.append("  needs you: " + a)
    return lines
