"""Owner-queue asks nobody waits on any more, marked stale so they stop showing as "needs you".

The owner queue (core's `gnomonkit work owner`) already hides an ask whose linked pull requests and items have
all merged or closed ("settled"). Two more kinds outlive their reason and keep showing on the board:

- the work item of every session that asked is closed: the work the ask was for is finished;
- every session that asked is gone: none of them runs any more (dispatch's record says it finished, was stopped
  or was retired, and the session list does not show it alive), and no primary of its project runs either. Work a
  sub leaves behind (`done --leaving`) and a primary's open steps pass to the project's primary, so while one runs
  the step is still someone's and it stays.

The tick (`dispatch.py poll`) marks them after each whole read of the queue (mark(), saved to
$GNOMONKIT_HOME/dispatch/owner-stale.json) and reports the count; the board and `dispatch list` fold them out
of "Needs you" (split()). Nothing is closed: a stale ask stays open in the queue, `needs-owner list` still shows
it, and asking again (a newer ask) makes it live again. An ask younger than MIN_AGE_S is never marked, and a
session whose name dispatch does not know is never taken as gone. Standard library only.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

MIN_AGE_S = 3600.0
WHY_WORK = "the work item it was asked for is closed"
WHY_GONE = "every session that asked is gone"
DEAD = {"failed", "stopped", "killed", "error", "cancelled", "canceled", "exited", "completed"}


def state_path() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "owner-stale.json"


def load() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("stale") if isinstance(data, dict) and isinstance(data.get("stale"), dict) else {}


def save(stale: dict, now: float) -> None:
    p = state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": now, "stale": stale}, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                    # the board then shows every ask, as before


def _alive_entry(e: dict) -> bool:
    return str(e.get("state") or "").lower() not in DEAD


def _matches(name: str, rec_name, e: dict | None = None) -> bool:
    """Whether the asking name `name` is this record's or this session-list entry's. A name ending in ':' and
    eight characters is `<repo>:<first 8 of the session id>`, what core writes when no name was given."""
    if not name:
        return False
    if rec_name and str(rec_name) == name:
        return True
    if e is not None:
        if str(e.get("name") or "") == name:
            return True
        tail = name.rsplit(":", 1)[-1]
        if len(tail) == 8 and (str(e.get("sessionId") or "").startswith(tail) or str(e.get("id") or "") == tail):
            return True
    return False


def gone(name: str, store: dict, entries: list, why_not_live) -> bool | None:
    """True when the session that asked under `name` is gone; False when it (or, for a primary, its project's
    primary) still runs; None when dispatch does not know the name (then nothing is decided)."""
    for e in entries or []:
        if isinstance(e, dict) and _matches(name, None, e) and _alive_entry(e):
            return False
    recs = [r for r in (store or {}).values() if isinstance(r, dict) and _matches(name, r.get("name"))]
    if not recs:
        return None
    for r in recs:
        if why_not_live(r) is None:
            return False
        if r.get("project"):
            proj = os.path.normcase(str(r["project"]))
            if any(isinstance(o, dict) and o.get("role") == "primary" and why_not_live(o) is None
                   and os.path.normcase(str(o.get("project") or "")) == proj for o in store.values()):
                return False
        else:
            return None           # no project on record: who inherited the step is not known
    return True


def _repo_of(ref: str) -> str:
    return ref.rsplit("#", 1)[0].lower()


def why_stale(item: dict, store: dict, entries: list, why_not_live, open_work, now: float,
              read_repos=None) -> str | None:
    """Why this ask is stale, else None. `open_work`: the refs of open work items (lower case), or None when
    they could not be read (then the work-item rule decides nothing). `read_repos`: the repositories whose open
    items `open_work` holds in full; a work item in any other repository is not taken as closed."""
    asked = item.get("last_asked")
    if not isinstance(asked, (int, float)) or now - asked < MIN_AGE_S:
        return None
    names = [str(s) for s in item.get("sessions") or [] if str(s).strip()]
    if not names:
        return None
    if open_work is not None:
        works = []
        for n in names:
            recs = [r for r in (store or {}).values() if isinstance(r, dict) and _matches(n, r.get("name"))]
            works.append({str(r.get("work")).lower() for r in recs if r.get("work")})
        known = {r.lower() for r in read_repos or ()}
        if all(works) and all(_repo_of(x) in known for w in works for x in w) \
                and all(not (w & open_work) for w in works):
            return WHY_WORK
    verdicts = [gone(n, store, entries, why_not_live) for n in names]
    if verdicts and all(v is True for v in verdicts):
        return WHY_GONE
    return None


def mark(items: list, store: dict, entries, why_not_live, open_work=None, now: float | None = None,
         persist: bool = True, read_repos=None) -> dict:
    """Mark the stale asks among `items` (a whole read of the open queue). Returns {"open", "stale", "marked":
    {ref: {why, last_asked}}}. With `entries` None (the session list could not be read) nothing is marked gone,
    and the marks of the last pass are kept."""
    now = time.time() if now is None else now
    if entries is None:
        old = load()
        return {"open": len(items or []), "stale": len(old), "marked": old}
    marked = {}
    for it in items or []:
        if not isinstance(it, dict) or not it.get("ref"):
            continue
        why = why_stale(it, store, entries, why_not_live, open_work, now, read_repos)
        if why:
            marked[str(it["ref"])] = {"why": why, "last_asked": it.get("last_asked")}
    if persist:
        save(marked, now)
    return {"open": len(items or []) - len(marked), "stale": len(marked), "marked": marked}


def split(items: list, marked: dict | None = None) -> tuple:
    """(live, stale) of the owner rows: an ask is stale while the last pass marked it and nobody asked again
    since (its last_asked is the one marked)."""
    marked = load() if marked is None else marked
    live, stale = [], []
    for it in items or []:
        m = marked.get(str((it or {}).get("ref") or "")) if isinstance(it, dict) else None
        if m and m.get("last_asked") == it.get("last_asked"):
            stale.append(dict(it, stale=m.get("why")))
        else:
            live.append(it)
    return live, stale
