"""What the orchestrating primary is given at session start: the lean start, a setting.

The orchestrator is the primary of the orchestrator project (the board's pick, else the one project the
orchestration grants name: gk_grants.orchestrator_project). It routes work rather than building it and is
replaced whenever its context fills, so every token of start text is paid again at each replacement. With
`context.orchestrator_start = "lean"` (the default; GNOMONKIT_ORCHESTRATOR_START wins) the SessionStart hooks
leave out what that role does not use: the skill routing map (session_skill_map) and the always-load lessons
other than pinned ones (lessons_inject). "full" gives it everything an ordinary session gets.

`gnomonkit start-load` measures what a session's start context is made of, from its own transcript.

Standard library only; never raises (any doubt means "not the orchestrator", so nothing is left out).
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CHOICES = ("lean", "full")


def setting() -> str:
    raw = (os.environ.get("GNOMONKIT_ORCHESTRATOR_START") or "").strip().lower()
    if raw in CHOICES:
        return raw
    try:
        core = os.path.dirname(HERE)
        if core not in sys.path:
            sys.path.append(core)
        from gnomonkit_cmds import _common
        v = _common.checked_profile_value("context.orchestrator_start")
    except Exception:  # noqa: BLE001 - the profile is optional
        v = None
    return v if v in CHOICES else "lean"


def is_orchestrator(data: dict) -> bool:
    """This session is a primary (dispatch's record, or GNOMONKIT_DISPATCH_ROLE) of the orchestrator project."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import gk_grants as GR
        sid = str(data.get("session_id") or "")
        cwd = str(data.get("cwd") or os.getcwd())
        store = GR.roles_store()
        rec = next((r for k, r in store.items() if isinstance(r, dict) and sid
                    and (k == sid or r.get("sessionId") == sid)), None)
        role = (rec or {}).get("role") or (os.environ.get("GNOMONKIT_DISPATCH_ROLE") or "").strip().lower()
        if role != "primary" or (rec or {}).get("retired"):
            return False
        project, _src = GR.orchestrator_project(store)
        return bool(project) and GR._same_project(str((rec or {}).get("project") or cwd), project)
    except Exception:  # noqa: BLE001 - in doubt, the full start
        return False


def lean(data: dict) -> bool:
    """Leave the orchestrator's unused start text out: the setting is lean and this is the orchestrator."""
    return setting() == "lean" and is_orchestrator(data)


def read_payload() -> dict:
    """The hook payload from stdin (the core dispatcher hands each module its own copy), or {}."""
    try:
        data = json.loads(sys.stdin.read() or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}
