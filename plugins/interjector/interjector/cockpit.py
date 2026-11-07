"""Agent view as the cockpit: the pieces session-dispatch adds on top of `claude agents`.

- **Groups.** Claude Code's agent view (`claude agents`) sorts sessions into needs input, working, ready for
  review and completed. group() reads the same thing from one `claude agents --json --all` entry: a
  background job's `state` (blocked, working, done; stopped and failed are completed), and for an
  interactive session its `status` (waiting, busy; an idle tab is "idle").
- **Pins.** Agent view's supervisor parks a background session that has been idle for about an hour; a
  pinned one is kept. Claude Code has no command-line flag for a pin: agent view keeps them in
  <Claude config folder>/jobs/pins.json, a JSON array of job ids, under a `pins.json.lock` folder lock.
  pin() adds a job id the same way (the lock first, then an atomic replace), and only when the file is
  missing or is that array: anything else is left alone and reported, and the user pins it in agent view.
- **Board.** summary() turns the session list, dispatch's roles.json and the handoff ledger into one
  screen: each project's primary, what needs the owner, the subs working, what is ready for review and
  the handoffs waiting. render() prints it.
- **Fallback.** registry_entries() stands in for the session list when `claude agents` cannot be read: the
  sessions roles.json holds that nothing marked stopped, retired or archived, with their state unknown.

Standard library only; nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from interjector import roles as R

NEEDS, WORKING, REVIEW, COMPLETED, IDLE = "needs input", "working", "ready for review", "completed", "idle"
GROUPS = (NEEDS, WORKING, REVIEW, IDLE, COMPLETED)
LOCK_STALE_S = 5.0          # what Claude Code's own lock counts as stale
LOCK_WAIT_S = 3.0
MAX_PINS_BYTES = 1_000_000
SHOW = 4                    # names per line on the board before "+N more"


# ---- groups ------------------------------------------------------------------------------------
def group(entry: dict) -> str:
    """The agent-view group of one `claude agents --json` entry."""
    state, status = entry.get("state"), entry.get("status")
    if state == "blocked" or status == "waiting":
        return NEEDS
    if state == "working" or status == "busy":
        return WORKING
    if state == "done":
        return REVIEW
    if entry.get("kind") == "background" or state in ("stopped", "failed"):
        return COMPLETED
    return IDLE if status == "idle" else COMPLETED


def live(entry: dict) -> bool:
    return group(entry) != COMPLETED or bool(entry.get("pid") or entry.get("status"))


# ---- pins --------------------------------------------------------------------------------------
def pins_path() -> Path:
    return R.config_dir() / "jobs" / "pins.json"


def _read_pins(path: Path):
    """The pinned job ids as a list, [] for no file, None when the file is not what agent view writes."""
    try:
        if path.stat().st_size > MAX_PINS_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return None
    if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
        return None
    return data


def pinned() -> set:
    return set(_read_pins(pins_path()) or ())


def _lock(lock: Path) -> bool:
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            lock.mkdir()
            return True
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S * 2:
                    lock.rmdir()          # a holder that died; Claude Code's own lock does the same
                    continue
            except OSError:
                pass
        except OSError:
            return False
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)


def set_pin(job_id: str, on: bool = True) -> str | None:
    """Pin (or unpin) a background job in agent view. None when done or already so, else why not."""
    jid = str(job_id or "").strip()
    if not jid or not R._SID.match(jid):
        return f"'{jid}' is not a job id agent view would pin"
    path = pins_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"cannot reach {path.parent} ({e.__class__.__name__})"
    lock = path.with_name(path.name + ".lock")
    if not _lock(lock):
        return f"{lock} is held by another process"
    try:
        pins = _read_pins(path)
        if pins is None:
            return f"{path} is not the list agent view writes, so it was left alone"
        if (jid in pins) == on:
            return None
        pins = [*pins, jid] if on else [p for p in pins if p != jid]
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".pins.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(pins, indent=2))
            os.replace(tmp, path)
        except OSError as e:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return f"cannot write {path} ({e.__class__.__name__})"
        return None
    finally:
        try:
            lock.rmdir()
        except OSError:
            pass


# ---- fallback ----------------------------------------------------------------------------------
def registry_entries(store: dict) -> list:
    """Session-list stand-ins from roles.json, for when `claude agents` cannot be read: every record nothing
    marked stopped, retired or archived. Their state is unknown (`unknown` is set)."""
    out = []
    for key, rec in (store or {}).items():
        if not isinstance(rec, dict) or rec.get("stopped") or rec.get("retired") or rec.get("archived"):
            continue
        if rec.get("role") == R.SUB and (rec.get("done") or rec.get("merged")):
            continue
        sid = None if key.startswith(R.PENDING) else key
        out.append({"id": sid, "sessionId": rec.get("sessionId"), "name": rec.get("name"),
                    "cwd": rec.get("project"), "kind": "background" if rec.get("bg") else "interactive",
                    "unknown": True})
    return out


# ---- phone titles ------------------------------------------------------------------------------
def unmarked(entry: dict, rec) -> bool:
    """A running primary dispatch put on Remote Control whose phone title lacks the primary's mark (one
    started before titles led with the role): the phone can't tell it from a sub."""
    rec = rec or {}
    return (rec.get("role") == R.PRIMARY and not rec.get("retired") and bool(rec.get("remote"))
            and (entry or {}).get("kind") == "background" and not R.has_mark(rec.get("title")))


def unmarked_warning(entry: dict, rec) -> str:
    shown = (rec or {}).get("title") or (entry or {}).get("name") or (entry or {}).get("id") or "?"
    return (f'primary "{shown}" has no {R.PRIMARY_MARK} in its phone title, so the phone shows it like any other '
            "session; it gets one at its next handoff")


# ---- board -------------------------------------------------------------------------------------
def _label(e: dict) -> str:
    return str(e.get("name") or e.get("id") or str(e.get("sessionId") or "")[:8] or "?")


def summary(entries: list, store: dict, ledger: dict, error: str | None = None, pins: set | None = None) -> dict:
    """One screen of state per project. `entries`: `claude agents --json --all`; `store`: roles.json;
    `ledger`: dispatch/handoffs.json; `pins`: pinned job ids."""
    pins = set(pins or ())
    cache: dict = {}
    projects: dict = {}
    warnings: list = []

    def proj(label: str) -> dict:
        return projects.setdefault(label or "(no folder)", {"primary": None, NEEDS: [], WORKING: [], REVIEW: [],
                                                             "handoffs": []})

    for e in entries or ():
        if not isinstance(e, dict):
            continue
        key, rec = R.record_for(store, e)
        g = "unknown" if e.get("unknown") else group(e)
        if g == COMPLETED:        # stopped, failed or ended: agent view's "completed", not on the board
            continue
        p = proj(R.project_label(str(e.get("cwd") or ""), rec, cache))
        role = R.role_of(e, rec)
        item = {"name": _label(e), "id": str(e.get("id") or e.get("sessionId") or ""), "group": g,
                "pinned": str(e.get("id") or "") in pins, "pr": (rec or {}).get("pr")}
        if unmarked(e, rec) and g != "unknown":
            warnings.append(unmarked_warning(e, rec))
        if role == R.PRIMARY and not (rec or {}).get("retired") and g != COMPLETED:
            if p["primary"] is None or g == NEEDS:
                p["primary"] = item
        if g == NEEDS:
            p[NEEDS].append(item)
        elif role == R.SUB and g == WORKING:
            p[WORKING].append(item)
        elif role == R.SUB and (g == REVIEW or (rec or {}).get("done") or (rec and rec.get("pr")
                                                                             and not rec.get("merged"))):
            p[REVIEW].append(item)
    for k, v in (ledger or {}).items():
        if isinstance(v, dict) and v.get("status") == "pending":
            proj(R.project_label("", {"project": v.get("project")}, cache))["handoffs"].append(
                {"name": v.get("name") or k, "brief": v.get("brief")})
    projects = {k: p for k, p in projects.items()
                if p["primary"] or any(p[x] for x in (NEEDS, WORKING, REVIEW, "handoffs"))}
    ranked = sorted(projects.items(), key=lambda kv: (-len(kv[1][NEEDS]), -len(kv[1][REVIEW]), kv[0].casefold()))
    totals = {g: sum(len(p[g]) for _, p in ranked) for g in (NEEDS, WORKING, REVIEW)}
    totals["handoffs"] = sum(len(p["handoffs"]) for _, p in ranked)
    return {"error": error, "projects": [dict(p, project=name) for name, p in ranked], "totals": totals,
            "warnings": warnings}


def _names(items: list, show: int = SHOW) -> str:
    out = []
    for it in items[:show]:
        tag = f" ({it['pr']})" if it.get("pr") else ""
        out.append(f"{it['name']}{tag}")
    if len(items) > show:
        out.append(f"+{len(items) - show} more")
    return ", ".join(out)


def render(board: dict) -> str:
    t = board["totals"]
    lines = [f"needs you {t[NEEDS]} · working {t[WORKING]} · ready for review {t[REVIEW]} · "
             f"handoffs waiting {t['handoffs']}"]
    if board.get("error"):
        lines.append(f"session state unknown ({board['error']}): read from dispatch's own records")
    if not board["projects"]:
        lines.append("no open sessions")
    for p in board["projects"]:
        prim = p["primary"]
        head = (f"{prim['name']} [{prim['group']}{', pinned' if prim['pinned'] else ''}]" if prim
                else "no primary running")
        lines.append(f"{p['project']}: {head}")
        for label, key in (("needs you", NEEDS), ("working", WORKING), ("review", REVIEW)):
            if p[key]:
                lines.append(f"  {label}: {_names(p[key])}")
        if p["handoffs"]:
            lines.append(f"  handoffs waiting: {_names(p['handoffs'])}")
    lines.extend("warning: " + w for w in board.get("warnings") or ())
    lines.append("open agent view with `claude agents`; attach to one with `claude attach <id>`")
    return "\n".join(lines)
