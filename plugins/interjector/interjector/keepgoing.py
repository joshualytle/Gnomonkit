"""Keep idle background sessions working, from the tick, with no orchestrator turn.

A background session dispatch started ends a turn and idles (agent state `done`, its process still up) until
someone types into it. Nothing in Claude Code prompts it again on its own: a queued interjector note is only
read at the session's next tool call, and an idle session makes none. The one route a script has is the one
`limit-resume` already uses: stop the idle session (`claude stop`) and resume it in the background under the
same id (`claude --bg --resume <id>`) with a short brief. The old row a resume can leave behind is removed by
the tick's close-out pass. So this module decides whom to prompt and with what, and dispatch
(`keep_working_pass`) carries it out through that route.

Who is prompted (select(), decide()):
- a recorded primary that dispatch started in the background, alive by its record (not done, stopped, retired,
  merged or a tab), idle for at least `keep_working_idle_minutes`, whose last reply does not ask the owner
  something, whose last assistant entry is not a usage-limit message (that is limit-resume's), not in a paused
  project and not under a usage stop, and that has startable work: the open items it holds, the items its own
  subs handed back for review, then its project's plan-ready items. It gets one "carry on" brief naming the
  next item, at most once per item and at most once an hour;
- a sub idle for `keep_working_sub_idle_minutes` with no `done` and no question gets one nudge ("carry on, or
  report and run done"); still idle that long after the nudge, it is reported to its parent once, and the
  report is a finding for the tick.

Never: a session that is busy or `blocked` (a permission prompt or a limit stop: a prompt is never answered),
a session whose last reply asks the owner something, a tab. Every prompt and report is logged in
$GNOMONKIT_HOME/dispatch/keep-working.json (the last LOG_MAX entries). Standard library only.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

HOUR_S = 3600.0
LOG_MAX = 200
IDLE_STATE = "done"            # what `claude agents` says of a session that ended its turn and waits
LIMIT_ERROR = "usage_limit_reached"
FINDING = "keep:"


# ---- state -----------------------------------------------------------------------------------------------
def state_path() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "keep-working.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    p = state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        state["log"] = list(state.get("log") or [])[-LOG_MAX:]
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                    # a lost record means one more prompt an hour later, never a missed stop


# ---- startable work, for the turn-end nudge ----------------------------------------------------------------
# The turn-end nudge (hooks/ij_turn_end.py) holds a primary's turn end only when it has work it can start. A Stop
# hook has seconds and no network, so it cannot read the work list itself: the tick writes what it found for each
# primary whose subs still run, and the hook reads it. An entry older than STARTABLE_MAX_AGE_S is not known.
STARTABLE_MAX_AGE_S = 2 * HOUR_S


def startable_path() -> Path:
    return state_path().with_name("keep-working-startable.json")


def save_startable(found: dict, now: float) -> None:
    """Record {primary name or session id: [refs]} as read at `now`; earlier entries the pass did not read again
    are kept until they age out. Never raises: a lost record only means no hold, never a wrong one."""
    p = startable_path()
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
        old = old if isinstance(old, dict) else {}
    except (OSError, ValueError):
        old = {}
    keep = {k: v for k, v in old.items() if isinstance(v, dict) and isinstance(v.get("t"), (int, float))
            and now - v["t"] < STARTABLE_MAX_AGE_S}
    for k, refs in found.items():
        if k:
            keep[str(k)] = {"t": now, "refs": [str(r) for r in refs if r]}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def startable_key(project, name) -> str:
    """The fallback key of a primary's entry: its project and name together (a name alone is not unique)."""
    return f"{project}|{name}" if project and name else ""


def startable_for(keys, now: float | None = None, max_age_s: float = STARTABLE_MAX_AGE_S) -> list | None:
    """The refs the tick last found startable for the first of `keys` (name, session id) it has a fresh entry
    for; None when it has none (not known: the nudge then never holds)."""
    now = time.time() if now is None else now
    try:
        data = json.loads(startable_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for k in keys:
        v = data.get(str(k)) if k else None
        if isinstance(v, dict) and isinstance(v.get("t"), (int, float)) and now - v["t"] < max_age_s \
                and isinstance(v.get("refs"), list):
            return [str(r) for r in v["refs"]]
    return None


def log(state: dict, now: float, **event) -> None:
    state.setdefault("log", []).append(dict(event, at=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))))


# ---- the transcript ----------------------------------------------------------------------------------------
def _texts(rec: dict) -> list:
    msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
    c = msg.get("content")
    if isinstance(c, str):
        return [c] if c.strip() else []
    return [b.get("text") for b in c or () if isinstance(b, dict) and b.get("type") == "text"
            and isinstance(b.get("text"), str) and b["text"].strip()]


def _epoch(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str) or not v:
        return None
    import datetime as dt
    try:
        return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def last_turn(records: list) -> dict:
    """{"at", "reply", "limit"} of a transcript's tail: when its last record was written, the text of its last
    real assistant reply (outside subagent side chains), and whether its last assistant entry is the usage-limit
    message."""
    at, reply, limit = None, None, False
    for r in reversed(records or []):
        if at is None:
            at = _epoch(r.get("timestamp"))
        if r.get("type") != "assistant" or r.get("isSidechain"):
            continue
        if reply is None and not limit and r.get("apiError") == LIMIT_ERROR:
            limit = True
            continue
        if reply is None and not r.get("apiError"):
            texts = _texts(r)
            if texts:
                reply = "\n\n".join(texts)
        if reply is not None and at is not None:
            break
    return {"at": at, "reply": reply, "limit": limit}


# ---- which sessions -----------------------------------------------------------------------------------------
def select(store: dict, entries, why_not_live, entry_for, tail_for, asks_user, paused, stop_for, now: float,
           idle_s: float, sub_idle_s: float, is_paused=None, leave=None) -> list:
    """One row per live dispatch record: {key, id, sessionId, name, role, folder, project, parent_id, action,
    reason, idle_s}. action "candidate" (idle long enough, nothing to stop it) or "skip" with the reason.
    `why_not_live(rec)`, `entry_for(entries, key, rec)`, `tail_for(entry) -> records`, `asks_user(text)`,
    `stop_for(project) -> stop or None` and `is_paused(folder, paused)` are the callers'. `leave`: {session id:
    why} for sessions the caller leaves alone (the orchestrator, the session running this pass)."""
    leave = leave or {}
    rows, by_sid = [], {}
    for key, rec in (store or {}).items():
        if not isinstance(rec, dict) or rec.get("role") not in ("primary", "sub"):
            continue
        e = entry_for(entries, key, rec)
        sid = str((e or {}).get("sessionId") or rec.get("sessionId") or "")
        folder = str((e or {}).get("cwd") or rec.get("project") or "")
        row = {"key": key, "id": str((e or {}).get("id") or key), "sessionId": sid, "role": rec.get("role"),
               "name": rec.get("name") or (e or {}).get("name"), "folder": folder, "project": rec.get("project"),
               "parent_id": rec.get("parent_id"), "work": rec.get("work"), "action": "skip"}
        why = why_not_live(rec)
        if why is None:
            why = next((w for k, w in leave.items() if k and k in (key, sid, row["id"])), None)
        if why is None and e is None:
            why = "not in the session list"
        if why is None and e.get("kind") != "background":
            why = "not a background session"
        if why is None and not (e.get("status") or e.get("pid")):
            why = "not running"
        if why is None and str(e.get("status") or "").lower() == "busy":
            why = "busy"
        if why is None and (str(e.get("status") or "").lower() == "waiting" or e.get("waitingFor")):
            why = "it is waiting on someone (a prompt is never answered)"
        if why is None and str(e.get("state") or "").lower() != IDLE_STATE:
            why = f"its state is {e.get('state') or 'unknown'}, not idle (a prompt is never answered)"
        if why is None and is_paused is not None:
            hit = is_paused(rec.get("project") or folder, paused) or is_paused(folder, paused)
            if hit:
                why = f"its project is paused (paused_projects: {hit})"
        if why is None and stop_for is not None:
            stop = stop_for(rec.get("project") or folder)
            if stop:
                why = "a usage stop is in force: " + str(stop.get("why") or stop.get("id") or "stop")
        turn = None
        if why is None:
            turn = last_turn(tail_for(e))
            if turn["limit"]:
                why = "the usage limit stopped it (limit-resume resumes it)"
            elif turn["at"] is None:
                why = "its transcript could not be read"
            elif turn["reply"] and asks_user(turn["reply"]):
                why = "its last reply asks the owner something"
        if why is None:
            idle = now - turn["at"]
            row["idle_s"] = idle
            need = idle_s if rec.get("role") == "primary" else sub_idle_s
            if idle < need:
                why = f"idle {int(idle // 60)} min, under {int(need // 60)}"
        if why is not None:
            row["reason"] = why
        else:
            row["action"] = "candidate"
        k = sid or key            # one session can hold two records: any record that says no wins
        if k not in by_sid or (by_sid[k]["action"] == "candidate" and row["action"] != "candidate"):
            by_sid[k] = row
    rows = list(by_sid.values())
    rows.sort(key=lambda r: (r["action"] != "candidate", r.get("role") != "primary", r["key"]))
    return rows


def _mine(state: dict, row: dict) -> dict:
    """This session's history. Keyed by its name (a resume can give it a new id, never a new name)."""
    return state.setdefault("sessions", {}).setdefault(str(row.get("name") or row["sessionId"] or row["key"]), {})


def decide(rows: list, state: dict, now: float, work_for, sub_idle_s: float) -> list:
    """Mark candidates: a primary "nudge" with `item` (the first startable item not prompted for before), or
    "wait"/"skip" with the reason; a sub "nudge" (first time), "report" (idle that long after its nudge), or
    "skip". `work_for(row) -> [{"ref", "title"}]` gives a primary's startable work, in order (None: unreadable)."""
    for row in rows:
        if row["action"] != "candidate":
            continue
        mine = _mine(state, row)
        last = mine.get("last")
        tried = mine.get("tried")
        if isinstance(tried, (int, float)) and now - tried < HOUR_S:
            row.update(action="wait", reason=f"prompting it failed {int((now - tried) // 60)} min ago; tried again "
                       "after an hour")
            continue
        if row["role"] == "primary":
            if isinstance(last, (int, float)) and now - last < HOUR_S:
                row.update(action="wait", reason=f"prompted {int((now - last) // 60)} min ago; at most once an hour")
                continue
            items = work_for(row)
            if items is None:
                row.update(action="skip", reason="its work could not be read")
                continue
            done = set(mine.get("items") or {})
            nxt = next((it for it in items if str(it.get("ref")) not in done), None)
            if not items:
                row.update(action="skip", reason="no startable work")
            elif nxt is None:
                row.update(action="skip", reason="prompted once already for every startable item")
            else:
                row.update(action="nudge", item=nxt, more=len(items) - 1)
            continue
        nudged = mine.get("last")
        if not isinstance(nudged, (int, float)):
            row["action"] = "nudge"
        elif mine.get("reported"):
            row.update(action="skip", reason="nudged once and reported to its parent already")
        elif now - nudged >= sub_idle_s:
            row["action"] = "report"
        else:
            row.update(action="wait", reason=f"nudged {int((now - nudged) // 60)} min ago")
    return rows


def record(state: dict, row: dict, now: float, result: str) -> None:
    """Note what was done for this session (so it is not done again too soon) and log it."""
    mine = _mine(state, row)
    if row["action"] == "nudge" and result == "resumed":
        mine["last"] = now
        if row.get("item"):
            mine.setdefault("items", {})[str(row["item"].get("ref"))] = now
    if row["action"] == "report" and result == "reported":
        mine["reported"] = now
    if result in ("error", "refused"):
        mine["tried"] = now
    log(state, now, session=row.get("id"), name=row.get("name"), role=row.get("role"), action=row["action"],
        item=(row.get("item") or {}).get("ref"), result=result, reason=row.get("reason"))


# ---- what they read ---------------------------------------------------------------------------------------
def primary_brief(item: dict, more: int) -> str:
    rest = f" ({more} more startable item{'s' if more != 1 else ''} after it)" if more else ""
    return ("# Carry on: your project has startable work\n\n"
            "Your last turn ended while work you can start is waiting. The tick (`dispatch.py poll`) prompts an idle "
            "primary at most once an hour, and once per item; this is not the owner typing.\n\n"
            f"Next: {item.get('ref')} {str(item.get('title') or '').strip()}{rest}.\n\n"
            "Pick it up (or the item you judge more urgent), through subs as usual. If it cannot start, say why on "
            "the item and move to the next. If everything left waits on the owner, file it with `dispatch.py "
            "needs-owner` and end the turn.\n\n"
            "To prompt you the session was stopped and started again, so anything you had running (background "
            "shells, monitors, watchers) is gone: start again what you still need.\n")


def sub_brief() -> str:
    return ("# Carry on with your brief\n\n"
            "Your last turn ended without `done` and without a question for anyone, and you have been idle a while. "
            "The tick (`dispatch.py poll`) sends this once; this is not the owner typing.\n\n"
            "If your task is not finished, carry on with it. If it is, report as your brief asks and run `done` "
            "(`done --leaving \"<why>\"` if something must stay). If you are blocked, say on what, file an owner "
            "step with `dispatch.py needs-owner` if only the owner can take it, and run `done --leaving`.\n\n"
            "To prompt you the session was stopped and started again, so anything you had running (background "
            "shells, monitors, watchers) is gone: start again what you still need.\n")


def report_text(row: dict) -> str:
    mins = int((row.get("idle_s") or 0) // 60)
    return (f"Your sub {row.get('name') or row.get('id')} ({row.get('id')}) has been idle {mins} min without `done` "
            "or a question, and a nudge from the tick did not move it. Look at it (`dispatch.py list`), then close "
            "it (`dispatch.py close`) or send it on.")


def finding(row: dict) -> tuple:
    """The tick's finding for a sub reported to its parent, or a prompt that failed."""
    if row["action"] == "report":
        return (f"{FINDING}sub-idle:{row['sessionId'] or row['key']}",
                f"keep working: sub {row.get('name') or row['id']} stays idle after its nudge; its parent was told")
    return (f"{FINDING}{row.get('result')}:{row['sessionId'] or row['key']}",
            f"keep working: prompting {row.get('name') or row['id']} was {row.get('result')}: "
            f"{row.get('reason') or ''}".rstrip(": "))


def summary(rows: list) -> str:
    acted = [r for r in rows if r.get("result") in ("resumed", "reported")]
    bad = [r for r in rows if r.get("result") in ("error", "refused")]
    cand = sum(1 for r in rows if r.get("action") in ("nudge", "report", "wait") or r.get("result"))
    s = f"keep working: {len(rows)} sessions looked at, {cand} idle with something to do, {len(acted)} prompted"
    if bad:
        s += f", {len(bad)} failed"
    return s
