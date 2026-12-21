"""Which primaries orchestrate: the one rule the health check, the budget tuner and context_watch share.

A primary orchestrates when another project's primary names it in its record as orchestrator (orchestrator_id,
or orchestrator by title for a record with no id), or when it started a session in another project (a record
whose parent_id is that primary, in a different project folder). The role belongs to the project's primary
line, so every primary recorded in the same project folder as one that orchestrates orchestrates too: its
predecessors and its successors.

The records are session-dispatch's roles.json ($GNOMONKIT_HOME/dispatch/roles.json), read as plain data:
nothing here imports interjector code, so core hooks can call it with the interjector plugin absent, and
then every answer is "not orchestrating" (the caller keeps the ordinary budget).

ORCH_KEY is the orchestrator's own budget (env.GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET in a project's
.claude/settings); honoured() says whether the context_watch hook next to this file reads it yet, so a caller
reports the budget actually in force. Standard library only; nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ORCH_KEY = "GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET"
MAX_BYTES = 8 * 1024 * 1024


def home() -> Path:
    return Path(os.environ.get("GNOMONKIT_HOME") or Path.home() / ".gnomonkit")


def load_store(base: Path | None = None) -> dict:
    """roles.json as a dict; {} when it is missing, too big or not a JSON object."""
    p = (base or home()) / "dispatch" / "roles.json"
    try:
        if p.stat().st_size > MAX_BYTES:
            return {}
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _norm(p) -> str:
    return os.path.normcase(os.path.normpath(str(p))).rstrip("\\/") if p else ""


def _sid(key, rec: dict) -> str:
    return str(rec.get("sessionId") or ("" if str(key).startswith("name:") else key))


def orchestrator_keys(store: dict) -> set:
    """The record keys of every primary that orchestrates."""
    by_id, by_name = {}, {}
    for k, r in store.items():
        if isinstance(r, dict) and r.get("role") == "primary":
            for i in {str(k), _sid(k, r)} - {""}:
                by_id[i] = k
            if r.get("name"):
                by_name.setdefault(r["name"], k)
    out = set()
    for k, r in store.items():
        if not isinstance(r, dict):
            continue
        oid, oname = str(r.get("orchestrator_id") or ""), r.get("orchestrator")
        hit = by_id.get(oid) if oid else by_name.get(oname) if oname else None
        if hit and hit != k:
            out.add(hit)
        pk = by_id.get(str(r.get("parent_id") or ""))
        if pk and pk != k and r.get("project") and store[pk].get("project") \
                and _norm(r["project"]) != _norm(store[pk]["project"]):
            out.add(pk)
    hubs = {_norm(store[k].get("project")) for k in out} - {""}
    out |= {k for k, r in store.items() if isinstance(r, dict) and r.get("role") == "primary"
            and _norm(r.get("project")) in hubs}
    return out


def orchestrator_ids(store: dict) -> set:
    """The session ids of every primary that orchestrates."""
    return {_sid(k, store[k]) for k in orchestrator_keys(store)} - {""}


def is_orchestrating(session_id, store: dict | None = None) -> bool:
    """True when the session with this id is a primary that orchestrates."""
    sid = str(session_id or "")
    if not sid:
        return False
    try:
        return sid in orchestrator_ids(load_store() if store is None else store)
    except Exception:  # noqa: BLE001 - an unreadable record is "not orchestrating": the ordinary budget holds
        return False


def honoured(hooks_dir: Path | None = None) -> bool:
    """Whether the context_watch hook beside this file reads ORCH_KEY (so the orchestrator budget is in force)."""
    p = (hooks_dir or Path(__file__).resolve().parent) / "context_watch.py"
    try:
        return ORCH_KEY in p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def _live(r: dict) -> bool:
    return isinstance(r, dict) and r.get("role") == "primary" and not r.get("retired") and not r.get("stopped")


def _own_record(store: dict, session_id, cwd) -> tuple:
    """(key, record) of the session's own record, else of the live primary of the project folder `cwd` is in."""
    sid = str(session_id or "")
    for k, r in store.items():
        if sid and isinstance(r, dict) and sid in (str(k), _sid(k, r)):
            return k, r
    here = _norm(cwd)
    best = (None, {})
    for k, r in store.items():
        proj = _norm(r.get("project")) if _live(r) else ""
        if proj and here and (here == proj or here.startswith(proj + os.sep)) \
                and (best[0] is None or len(proj) > len(_norm(best[1].get("project")))):
            best = (k, r)
    return best


def orchestrator_for(store: dict, session_id=None, cwd=None) -> dict | None:
    """The orchestrator a session reports to: {"name", "folder", "source"}, or None when none is recorded.
    First the orchestrator its own record names (orchestrator_id, else orchestrator); else the pinned one: the
    live primary, in another project, that other primaries name as their orchestrator (the newest when several)."""
    _, rec = _own_record(store, session_id, cwd)
    rec = rec or {}
    oid, oname = str(rec.get("orchestrator_id") or ""), rec.get("orchestrator")
    found, source = None, "its record"
    for k, r in store.items():
        if _live(r) and ((oid and oid in (str(k), _sid(k, r))) or (not oid and oname and r.get("name") == oname)):
            found = (k, r)
    if not found and (oid or oname):
        return {"name": oname or oid, "folder": "", "source": source}
    if not found:
        source = "pinned"
        own = _norm(rec.get("project") or cwd)
        cands = [(k, store[k]) for k in orchestrator_keys(store)
                 if _live(store[k]) and _norm(store[k].get("project")) != own]
        cands.sort(key=lambda kr: str(kr[1].get("started") or kr[1].get("created") or ""))
        found = cands[-1] if cands else None
    if not found:
        return None
    proj = found[1].get("project")
    return {"name": found[1].get("name") or str(found[0]), "folder": os.path.basename(_norm(proj)) if proj else "",
            "source": source}


def report_line(store: dict, session_id=None, cwd=None) -> str:
    """One line for a low-memory notice or a queue refusal: whom to message, and how, so the session reports
    there and carries on; or that this project has no orchestrator recorded."""
    o = orchestrator_for(store, session_id, cwd)
    if o is None:
        return ("no orchestrator is recorded for this project (none in roles.json, none pinned): say so in your "
                "reply to whoever started you, and carry on with work that needs no heavy job")
    how = ('`python -m interjector say --session %s "..."` or SendMessage to %s' % (o["folder"], o["name"])
           if o["folder"] else "SendMessage to %s" % o["name"])
    return "report to the orchestrator %s (%s) and carry on instead of waiting on the owner" % (o["name"], how)
