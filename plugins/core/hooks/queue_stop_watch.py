#!/usr/bin/env python3
"""PreToolUse and PostToolUse hook on a session's own call that stops a background task (TaskStop; KillShell and
KillBash in older Claude Code): the heavy-job queue's positive evidence that the session itself ended a job (#939).

Before the call it notes which of the session's running queue jobs have a live process; after it, each noted job
whose process is gone is logged as `stopped by its session`, which the orchestrator's tick does not run again. A call
that fails or is refused (PostToolUseFailure, or no after-call hook at all) marks nothing: its note is dropped, or
counts for a few seconds only. A job lost any other way (a crash, low memory, a shell timeout) stays lost and is
rerun. The evidence is "the session made a stop call while the job ran", not which task it named: the job-to-task
mapping is not known here. See gnomonkit_cmds/jobqueue.py.

FAILURE DIRECTION. Never blocks and prints nothing: a broken hook or an unreadable queue only means no job counts as
stopped by its session, so the tick reruns it, as before this hook existed.
"""
from __future__ import annotations

import json
import os
import sys

TOOLS = ("TaskStop", "KillShell", "KillBash")


def _queue():
    core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if core not in sys.path:
        sys.path.append(core)
    from gnomonkit_cmds import jobqueue
    return jobqueue


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("tool_name") not in TOOLS:
            return 0
        event, sid = payload.get("hook_event_name"), payload.get("session_id")
        call = payload.get("tool_use_id") or "call"
        if not sid:
            return 0
        if event == "PreToolUse":
            _queue().note_stop_call(sid, call)
        elif event == "PostToolUse":
            _queue().settle_stop_call(sid, call)
        elif event == "PostToolUseFailure":         # the call failed or was refused: it stopped nothing
            _queue().drop_stop_call(sid, call)
    except Exception:  # noqa: BLE001 - never in the way of a stop call
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
