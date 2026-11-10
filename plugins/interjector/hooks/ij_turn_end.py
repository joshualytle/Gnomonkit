"""Turn-end nudge: a background primary's last reply ends its turn, and nothing prompts it again.

A primary dispatch started in the background that ends its turn while subs it started still run goes idle
(agent state `done`) until a sub messages it, `dispatch plan tick` runs or the owner types. This runs at Stop
and holds that turn once, with a note: finish the open work items it can do, or schedule a wake-up, or
hand off, or say plainly that it waits for its subs.

The smallest mechanism that works: a local read of the dispatch records (no network), one hold per turn
(the Stop hook's own marker), and nothing for a tab primary, a sub, or a session dispatch did not start.
`dispatch.turn_end_nudge = false` (or GNOMONKIT_DISPATCH_TURN_END_NUDGE=off) turns it off. Fails open.
"""
from __future__ import annotations

import os
import re
import sys

LABEL = "INTERJECTOR (turn end, automatic): "
# A turn that already set up its own wake-up has nothing to be nudged about.
_WAKE_TOOL = re.compile(r"^(?:ScheduleWakeup|CronCreate|RemoteTrigger)$")


def _roles():
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    if root not in sys.path:
        sys.path.insert(0, root)
    from interjector import roles as R
    return R


def running_subs(store: dict, key: str, rec: dict, sid: str) -> list:
    """Names of the subs this primary started that have not reported done, merged or stopped."""
    ids = {x for x in (key, sid, str(rec.get("sessionId") or "")) if x}
    names = []
    for r in store.values():
        if not isinstance(r, dict) or r.get("role") != "sub" or not r.get("bg"):
            continue
        if r.get("done") or r.get("merged") or r.get("stopped"):
            continue
        if str(r.get("parent_id") or "") in ids or (rec.get("name") and r.get("parent") == rec.get("name")):
            names.append(str(r.get("name") or r.get("task") or "a sub"))
    return sorted(names)


def check(sid: str, prompt_id: str, tools=()) -> str | None:
    """The hold text for this turn end, or None."""
    R = _roles()
    if not sid or not R.setting("turn_end_nudge"):
        return None
    if any(_WAKE_TOOL.match(t) for t in tools):
        return None
    store = R.load()
    key = next((k for k, r in store.items() if isinstance(r, dict)
                and sid in (k, str(r.get("sessionId") or ""))), None)
    rec = store.get(key) if key else None
    if not rec or rec.get("role") != R.PRIMARY or rec.get("retired") or not rec.get("bg") \
            or rec.get("client") in ("tab", "vscode"):
        return None                       # a tab primary is reopened by its client; a sub reports done
    subs = running_subs(store, key, rec, sid)
    if not subs:
        return None
    return (LABEL + f"this session is a background primary and {len(subs)} sub-session(s) it started still run "
            f"({', '.join(subs[:5])}). Ending the turn now leaves nothing to prompt you except a sub's message "
            "or the owner, and your queue may stall. Before you end it: do the open work items you can do "
            "(`work next`), or schedule a wake-up (ScheduleWakeup or a cron), or hand off with "
            "`dispatch.py handoff`. If you really are only waiting on the subs' messages, say so in one line "
            "and end the turn.")
