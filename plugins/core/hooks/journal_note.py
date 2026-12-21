#!/usr/bin/env python3
"""SessionStart hook: tell the session to keep the project's activity journal (docs/JOURNAL.md).

One short paragraph: the commands, and what today's journal for this folder's project already holds (entries,
running tasks, whether a planning pass was recorded today). Off with GNOMONKIT_JOURNAL_NOTE=off. Never blocks.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)


def note(cwd: str) -> str:
    if CORE not in sys.path:
        sys.path.insert(0, CORE)
    from gnomonkit_cmds import _journal as J
    project = J.project_of(cwd)
    today = J.now().strftime("%Y-%m-%d")
    ents = J.entry_index(project, today) if project in J.projects() else []
    running = [e for e in ents if e["kind"] == "task" and e["status"] == "running"]
    planned = any(e["kind"] == "planning" for e in ents)
    gk = '"%s" "%s"' % (sys.executable, os.path.join(CORE, "gnomonkit.py"))
    state = ("Today %s's journal has %d entr%s, %d running%s." % (
        project, len(ents), "y" if len(ents) == 1 else "ies", len(running),
        "" if planned else ", and no planning pass yet") if ents else
        "Nothing is in %s's journal today yet." % project)
    return ("JOURNAL. Keep the project's journal as you work, so the owner can read the day: `%s journal start "
            "\"<task>\" --estimate <45m> --usage <small|medium|large> [--ref owner/name#N] --why \"<goal>\"` before each "
            "task (estimate first, never back-filled), `journal done --text \"<what changed>\" --left-over \"...\"` when "
            "it ends (time, usage, commits and pull requests are measured for you), `journal note` for the rest. A "
            "project's primary also plans once a day (`journal plan`) and writes `journal summary` at the end of the "
            "day. %s" % (gk, state))


def main() -> int:
    if (os.environ.get("GNOMONKIT_JOURNAL_NOTE") or "").strip().lower() in ("off", "0", "false", "no"):
        return 0
    try:
        try:
            data = json.load(sys.stdin)
        except Exception:  # noqa: BLE001 - no input: this folder
            data = {}
        cwd = str((data or {}).get("cwd") or os.getcwd())
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note(cwd)}}))
    except Exception:  # noqa: BLE001 - a hook must never break session start
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
