#!/usr/bin/env python3
"""SessionStart: unfinished work handed to this project's primary, and the once-a-day leftovers nudge.

1. Handoffs. When session-dispatch's `close` or `sweep` keeps something unfinished (a dirty or unmerged
   worktree, an open pull request, a sub that stopped mid-task) and no primary of the project was running
   to take it, the handoff waits in $GNOMONKIT_HOME/dispatch/handoffs.json. The project's next session that
   is not a sub gets the brief's path here, once.
2. The nudge. At most once a day, when the last sweep or close counted more SAFE leftovers than
   dispatch.cleanup_threshold (default 3): "N leftovers: run dispatch sweep".

Reads two small JSON files and asks git for the folder's repository; no network. Fails open: any error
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


def build(data: dict) -> str | None:
    from interjector import cleanup as C
    sid = str(data.get("session_id") or "")
    cwd = str(data.get("cwd") or os.getcwd())
    lines = []
    if sid and not _is_sub(sid):
        got = C.pickup(sid, cwd)
        if got:
            lines.append("SESSION DISPATCH: unfinished work from closed sub-sessions was handed to this project's "
                         "primary. Read each brief, then carry it on or ask the user about it:")
            lines += [f"- {g.get('kind')} from {g.get('from') or 'a sub'}: {g.get('brief')}" for g in got]
    script = Path(HERE).parent / "skills" / "session-dispatch" / "dispatch.py"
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
