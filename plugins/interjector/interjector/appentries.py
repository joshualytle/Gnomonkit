"""The Claude app's own session list: entries a removed session leaves there.

A background session started with Remote Control (`claude --bg --remote-control`) registers an entry in the
Claude app's session list (claude.ai/code, the mobile app). `claude rm` removes the local row only: the app
entry stays, shown as offline, and each resume or revive registers one more. Claude Code documents no command
or API that archives such an entry, and none of its documented archiving cases (a `claude remote-control` server
started with --no-create-session-in-dir and then stopped, a reconnect after compaction or /resume, a policy
disconnect) covers a background session dispatch ends. So dispatch keeps the list itself: every session it
removes that had Remote Control is recorded here, `list` and the board name them, and the user archives them in
the app (each entry's menu, Archive). `app-entries --cleared` marks them done.

The file is $GNOMONKIT_HOME/dispatch/app_entries.json: {session id: {name, title, project, at, cleared}}.
Standard library only; nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import gk_grants as GR  # noqa: E402

SHOWN_DAYS = 30          # an entry recorded longer ago than this is no longer named (the user has seen it)
NAMES_SHOWN = 5
# Where Claude Code documents archiving a session: only from the app (the entry's menu, Archive). Its CLI
# reference, Remote Control and agent view pages name no command, flag, setting or API for it.
SOURCE = "code.claude.com/docs/en/claude-code-on-the-web (Archive sessions)"


def path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "app_entries.json"


def load() -> dict:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> bool:
    p = path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except OSError:
        return False


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def left_behind(rec: dict, sid: str, name: str | None) -> bool:
    """Record that removing session `sid` left its app entry: only when its record says it had Remote Control.
    True when something was recorded. Never raises."""
    try:
        if not isinstance(rec, dict) or not rec.get("remote") or not sid:
            return False
        data = load()
        if str(sid) in data:
            return False
        data[str(sid)] = {"name": name or rec.get("name"), "title": rec.get("title"),
                          "project": os.path.basename(str(rec.get("project") or "").rstrip("/\\")) or None,
                          "at": _now_iso(), "cleared": None}
        return _save(data)
    except Exception:  # noqa: BLE001 - bookkeeping never fails a removal
        return False


def _epoch(iso) -> float | None:
    try:
        import calendar
        return float(calendar.timegm(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S")))
    except (TypeError, ValueError, OverflowError):
        return None


def pending(now: float | None = None, days: float = SHOWN_DAYS) -> list:
    """[(sid, row)] not cleared and recorded within `days`, newest first."""
    now = time.time() if now is None else now
    out = []
    for sid, row in load().items():
        if not isinstance(row, dict) or row.get("cleared"):
            continue
        t = _epoch(row.get("at"))
        if t is not None and now - t > days * 86400:
            continue
        out.append((sid, row))
    out.sort(key=lambda x: str(x[1].get("at") or ""), reverse=True)
    return out


def clear(ids=None) -> int:
    """Mark these entries (all pending ones when `ids` is empty) as archived by the user. Returns how many."""
    data, n, stamp = load(), 0, _now_iso()
    want = {str(x) for x in ids or ()}
    for sid, row in data.items():
        if isinstance(row, dict) and not row.get("cleared") and (not want or sid in want):
            row["cleared"] = stamp
            n += 1
    if n:
        _save(data)
    return n


def label(row: dict) -> str:
    return str(row.get("title") or row.get("name") or "?")


def line(now: float | None = None) -> str | None:
    """One line for `list`, the board and the reports, or None when nothing is pending: the count only, never
    one line per entry (there can be hundreds), with the source that says no supported route archives them."""
    rows = pending(now)
    if not rows:
        return None
    n = len(rows)
    try:
        from interjector import roles as R
        subs_off = R.setting("sub_remote_control") == "off"
    except Exception:  # noqa: BLE001 - not known: say nothing about new ones
        subs_off = None
    new = ("" if subs_off is None else
           " New subs make none (dispatch.sub_remote_control is off)." if subs_off else
           " New subs still make one each while dispatch.sub_remote_control is `follow`; `off` stops that.")
    return (f"Claude app: {n} offline entr{'y is' if n == 1 else 'ies are'} left from sessions dispatch removed. "
            "Only a person can archive them, in the Claude app (each entry's menu, Archive): Claude Code has no "
            f"command for it ({SOURCE}). Then `dispatch.py app-entries --cleared` stops this line; "
            f"`app-entries --list` names them.{new}")
