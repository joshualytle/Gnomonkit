#!/usr/bin/env python3
"""How much advisory text the hooks may add to one session's tool calls (#965).

Text a hook adds as `additionalContext` stays in the context and is read again on every later turn, so a
note that rides on every tool call costs far more than its length. Two rules keep it down, for ADVISORY
notes only (the skill router's rule lines, the lessons that name a file):

  - the same note is shown once per session: a repeat with the same content is dropped, a changed one
    is shown again;
  - at most `notices.tool_notes_max` advisory notes are added to tool calls in one session (0: no cap).
    The last one admitted says so, so the session knows more were held back.

Refusals, guard blocks and guard warnings never pass through here: they are not advisory, and the
dispatcher only sends the hooks it lists in dispatch.CAPPED. Any error admits the note (fails open: a
budget is never worth hiding a note by accident).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time

KEY = "notices.tool_notes_max"
DEFAULT = 12
STATE_DAYS = 7
CAP_NOTE = ("(Gnomonkit: that was the last of %d rule notes for tool calls this session; further ones are "
            "held back. Refusals and guard notes still show. The cap is the setting %s, 0 for none.)")


def _home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def cap() -> int:
    """The per-session cap: the personal profile's notices.tool_notes_max, DEFAULT when unset or invalid."""
    try:
        core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if core not in sys.path:
            sys.path.insert(0, core)
        from gnomonkit_cmds import _common as C
        v = C.checked_profile_value(KEY)
    except Exception:  # noqa: BLE001
        v = None
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else DEFAULT


def _safe(sid: str) -> str:
    return "".join(ch for ch in str(sid) if ch.isalnum() or ch in "-_")[:80] or "s-" + _digest(sid)


def state_dir() -> str:
    """GNOMONKIT_NOTICE_STATE_DIR; else beside the router's state when that is redirected (a test run);
    else <gnomonkit home>/notices."""
    own = (os.environ.get("GNOMONKIT_NOTICE_STATE_DIR") or "").strip()
    if own:
        return own
    router = (os.environ.get("GNOMONKIT_ROUTER_STATE_DIR") or "").strip()
    return os.path.join(router, "notices") if router else os.path.join(_home(), "notices")


def _path(sid: str) -> str:
    return os.path.join(state_dir(), _safe(sid) + ".json")


def _load(sid: str) -> dict:
    try:
        with open(_path(sid), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(sid: str, st: dict) -> None:
    p = _path(sid)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh)
        os.replace(tmp, p)
        if hash(sid) % 50 == 0:                   # now and then, drop the state of old sessions
            cutoff = time.time() - STATE_DAYS * 86400
            for f in os.listdir(os.path.dirname(p)):
                q = os.path.join(os.path.dirname(p), f)
                if os.path.getmtime(q) < cutoff:
                    os.unlink(q)
    except OSError:
        pass


def _digest(text: str) -> str:
    return hashlib.sha1(" ".join(str(text).split()).encode("utf-8", "replace")).hexdigest()[:16]


def seen_before(sid: str, unit: str) -> bool:
    """True when this exact note unit was already shown in the session; records it otherwise.

    For a hook that builds one note from several units (the router's per-skill lines), so a unit shown
    before the tool call is not repeated after it."""
    if not sid or not unit:
        return False
    try:
        st = _load(sid)
        units = [x for x in st.get("units") or [] if isinstance(x, str)]
        d = _digest(unit)
        if d in units:
            return True
        st["units"] = (units + [d])[-1000:]
        _save(sid, st)
    except Exception:  # noqa: BLE001
        pass
    return False


def admit(sid: str, text: str, limit: int | None = None):
    """The note to show for this advisory text, or None when it is a repeat or the session's cap is spent."""
    if not text or not sid:
        return text or None
    try:
        st = _load(sid)
        seen = [x for x in st.get("seen") or [] if isinstance(x, str)]
        d = _digest(text)
        if d in seen:
            return None
        n = st.get("n") if isinstance(st.get("n"), int) and not isinstance(st.get("n"), bool) else 0
        limit = cap() if limit is None else limit
        if limit and n >= limit:
            st["held"] = int(st.get("held") or 0) + 1
            _save(sid, st)
            return None
        st["seen"] = (seen + [d])[-1000:]
        st["n"] = n + 1
        _save(sid, st)
        if limit and n + 1 == limit:
            return text + "\n" + CAP_NOTE % (limit, KEY)
        return text
    except Exception:  # noqa: BLE001 - fail open
        return text
