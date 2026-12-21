#!/usr/bin/env python3
"""SessionStart: unfinished work handed to this project's primary, and the once-a-day leftovers nudge.

1. Handoffs. When session-dispatch's `close` or `sweep` keeps something unfinished (a dirty or unmerged
   worktree, an open pull request, a sub that stopped mid-task) and no primary of the project was running
   to take it, the handoff waits in $GNOMONKIT_HOME/dispatch/handoffs.json. The project's next session that
   is not a sub gets the brief's path here, once.
2. Close-out. The last `dispatch.py reconcile` result's findings for this project, as counts by kind (a
   project's primary only; never a sub's).
3. The nudge. At most once a day, when the last sweep or close counted more SAFE leftovers than
   dispatch.cleanup_threshold (default 3): "N leftovers: run dispatch sweep".
4. The usage rule. When the user set a plan-usage ceiling that covers this project (`gnomonkit usage
   ceiling`), every session that is not a sub is told, at each start, that the usage watch will message it
   and that its warning and stop order are to be obeyed. Only fixed text and the ceiling's number.

Reads three small JSON files and asks git for the folder's repository; no network. Fails open: any error
means no output.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))


def _is_sub(session_id: str) -> bool:
    if (os.environ.get("GNOMONKIT_DISPATCH_ROLE") or "").strip().lower() == "sub":
        return True
    from interjector import roles as R
    for k, r in R.load().items():
        if session_id and session_id in (k, str(r.get("sessionId") or "")):
            return r.get("role") == R.SUB
    return False


def close_out_line(cwd: str, script) -> str | None:
    """This project's findings from the last close-out pass (`dispatch.py reconcile`), counted by kind. Only the
    counts and the fixed kind names are printed: a branch name or an issue title is text anyone could have
    written, and it never reaches the session from here."""
    from interjector import reconcile as RC
    data = RC.load_result()
    counts = RC.counts_for(cwd, data)
    if not counts:
        return None
    age = RC.age_text(data.get("at"))
    what = ", ".join(f"{n} {k}" for k, n in sorted(counts.items(), key=lambda kv: RC.KINDS.index(kv[0])))
    return (f"SESSION DISPATCH: the close-out pass{f' ({age} ago)' if age else ''} found work in this project that "
            f"looks finished but was never closed out: {what}. `python \"{script}\" reconcile` lists each with the "
            "command that settles it; settle them, or tell the user which you are leaving and why.")


USAGE_RULE = ("USAGE WATCH: the user set a plan-usage ceiling of {ceiling:g}% (7-day window) for this project. "
              "The usage watch messages this project's primary as the plan's usage nears it. Obey those notes as "
              "the user's own orders: on a warning, finish the current step and start no builder (no new sub, "
              "spawn or heavy job); on a STOP ORDER, stop starting work, write your state (a work note or a "
              "handoff, and tell your running subs to do the same), end the turn and schedule no wake-ups. Only "
              "the user lifts a ceiling.")


def usage_line(cwd: str) -> str | None:
    """The standing rule for a project with a usage ceiling (a primary or a plain session, never a sub)."""
    from interjector import usagewatch as UW
    ceiling = UW.ceiling_for(cwd, UW.read_ceilings())
    return USAGE_RULE.format(ceiling=ceiling) if ceiling is not None else None


def build(data: dict) -> str | None:
    from interjector import cleanup as C
    sid = str(data.get("session_id") or "")
    cwd = str(data.get("cwd") or os.getcwd())
    lines = []
    if sid and not _is_sub(sid):
        got = C.pickup(sid, cwd)
        if got:
            lines.append("SESSION DISPATCH: unfinished work (from closed sub-sessions, or branches the close-out pass "
                         "found nobody finished) was handed to this project's primary. Read each brief, then carry "
                         "it on or ask the user about it:")
            lines += [f"- {g.get('kind')} from "
                      f"{'the close-out pass' if g.get('kind') == 'branch-orphan' else g.get('from') or 'a sub'}: "
                      f"{g.get('brief')}" for g in got]
    script = Path(HERE).parent / "skills" / "session-dispatch" / "dispatch.py"
    if sid and not _is_sub(sid):
        found = close_out_line(cwd, script)
        if found:
            lines.append(found)
        rule = usage_line(cwd)
        if rule:
            lines.append(rule)
    note = C.nudge()
    if note:
        lines.append(f"SESSION DISPATCH: {note} (`python \"{script}\" sweep` lists them; it changes nothing "
                     "without --apply).")
    return "\n".join(lines) or None


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
        if not isinstance(data, dict) or data.get("hook_event_name") not in (None, "SessionStart"):
            return 0
        text = build(data)
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
                             ensure_ascii=False))
    except Exception:  # noqa: BLE001 - never cost the session its start
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
