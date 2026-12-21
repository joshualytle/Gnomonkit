"""One note to another session, through the same grant check `python -m interjector say` makes.

`say` (interjector/__main__.py) and dispatch's announcements (a successor started by an automatic handoff)
both deliver through here, so a note from either needs the same orchestration grant ("message" into the
target's project) and a refusal reads the same. Inside a Claude Code session the grant is asked; at a plain
terminal nothing is checked. A refusal names the missing grant once per session (gk_grants.refusal_once),
and nothing is queued: a missing grant is reported, never worked round.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import ij_store as S  # noqa: E402


def refusal(sid: str, entries=None, once: bool = True) -> str | None:
    """None when this session may message `sid` (the grant allows it, or no grant applies); else the refusal
    text (the full one the first time this session meets that missing grant, a short line after). `once`
    False (a dry run) gives the full text and does not count as having named the grant."""
    import gk_grants as GR
    if GR.is_owner(GR.who()):
        return None
    if entries is None:
        from interjector import board as B
        entries, _error = B.fetch_agents()
    d = GR.authorize("message", GR.session_folder(entries, sid), entries=entries, session=sid, target=sid)
    if d.allowed:
        return None
    return GR.refusal_once(d) if once else GR.refusal_text(d)


def send(sid: str, text: str, sender: str = "user", kind: str = "comment", entries=None,
         match: str | None = None, sender_name: str | None = None) -> str | None:
    """Queue `text` for session `sid` after the grant check. None when queued, else why not (nothing queued)."""
    why = refusal(sid, entries)
    if why:
        return why
    S.write_note(sid, kind, text, sender, match=match, sender_name=sender_name)
    return None
