"""The tick's journal pass (docs/JOURNAL.md): the activity journal kept without a model turn.

Core's `journal tick --json` imports the interim day files and says which projects are due a planning pass and
which sessions wrote to the journal today. From that and the session list this pass:

- sends a due project's running primary one message to plan (once per project per day; journal.planning_every_hours
  sets how often a project is due), naming the planning-sessions skill's daily pass;
- finds each running session dispatch started that has actually worked (been busy: turns and tool use, counted
  across polls, never the hours since midnight or since it started) at least journal.silent_hours today and
  written nothing to its project's journal: one finding per session per day. An idle or waiting session and a
  session of a paused project add no time and are not reported;
- reports an interim day file that could not be imported, once.

Everything is injected (the tick's data, the session list, the records, the clock, send) so it is tested without
sessions. It messages primaries and reads; it starts, stops and changes nothing else.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

KEY = "journal:"

PLAN_MESSAGE = ("Planning is due for {project} (once a working day; the planning-sessions skill's daily pass): run "
                "`{gk} journal plan` to see the open goals, running tasks and the project's usage share, then record "
                "the ordered list with `{gk} journal plan --item \"1. <task> (<estimate>)\" ...` before the next "
                "builder starts.")


def project_name(folder) -> str:
    return Path(str(folder or "")).name


def _live(state: str) -> bool:
    return state in ("busy", "idle", "waiting")


MAX_GAP_S = 900.0     # the most one poll interval adds to a busy session (a long gap between polls is not work)


def _count_busy(memory: dict, today: str, now: float, busy: dict) -> dict:
    """Add the time since the last poll to each session busy now (`busy`: id8 -> True) and return the day's totals
    {id8: seconds worked}. The totals restart each day; the first poll of a day adds nothing."""
    book = memory.get("busy") if isinstance(memory.get("busy"), dict) else {}
    if book.get("date") != today:
        book = {"date": today, "last": None, "secs": {}}
    last = book.get("last")
    step = 0.0
    if isinstance(last, (int, float)) and now > last:
        step = min(now - last, MAX_GAP_S)
    secs = {k: float(v) for k, v in (book.get("secs") or {}).items()}
    for sid8 in busy:
        secs[sid8] = secs.get(sid8, 0.0) + step
    memory["busy"] = {"date": today, "last": now, "secs": secs}
    return secs


def run(tick: dict, entries, store: dict, state_of, record_for, send, now: float, memory: dict,
        gk: str = "gnomonkit", primary_role: str = "primary", is_paused=None) -> list:
    """(key, line) findings. `memory` (the poll's saved state, its "journal" part) remembers the planning prompts
    sent, so one goes out per project per day, and the time each session was busy today. state_of(entry) gives a
    session's state, record_for(store, entry) its (key, record), send(sid, text, entries) None or why it was
    refused, is_paused(folder) whether that project is paused."""
    found = []
    today = str(tick.get("date") or dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d"))
    sent = {k: v for k, v in (memory.get("planning") or {}).items() if v == today}
    rows = []
    for e in entries or ():
        _key, rec = record_for(store, e)
        if not rec:
            continue
        rows.append((e, rec, project_name(rec.get("project") or e.get("cwd"))))

    # planning: a due project's live primary is told once a day
    for project in tick.get("planning_due") or []:
        if sent.get(project) == today:
            continue
        prim = [e for e, rec, p in rows if p.lower() == str(project).lower() and rec.get("role") == primary_role
                and not rec.get("retired") and _live(state_of(e))]
        if not prim:
            continue
        e = max(prim, key=lambda x: x.get("startedAt") or 0)
        sid = str(e.get("sessionId") or e.get("id") or "")
        why = send(sid, PLAN_MESSAGE.format(project=project, gk=gk), entries)
        if why:
            found.append((f"{KEY}plan-refused:{project}:{today}",
                          f"journal: planning is due for {project}, but its primary could not be told ({why})"))
        else:
            sent[project] = today
    memory["planning"] = sent

    # silence: a session that has worked silent_hours today with nothing written. Work is time spent busy, added
    # up poll by poll; a paused project's sessions, and sessions that are idle or waiting, add none.
    hours = float(tick.get("silent_hours") or 0)
    writers = {str(k).lower(): set(v or []) for k, v in (tick.get("writers") or {}).items()}
    paused_of = is_paused or (lambda _folder: False)
    busy, known = {}, {}
    for e, rec, p in rows:
        sid8 = str(e.get("sessionId") or e.get("id") or "")[:8]
        if not p or not sid8 or paused_of(rec.get("project") or e.get("cwd")):
            continue
        known[sid8] = (e, rec, p)
        if state_of(e) == "busy":
            busy[sid8] = True
    secs = _count_busy(memory, today, now, busy)
    if hours > 0:
        for sid8, (e, rec, p) in known.items():
            worked = secs.get(sid8, 0.0)
            if not _live(state_of(e)) or worked < hours * 3600 or sid8 in writers.get(p.lower(), set()):
                continue
            name = e.get("name") or rec.get("name") or sid8
            found.append((f"{KEY}silent:{sid8}:{today}",
                          f"journal: {name} ({p}) has worked {worked / 3600:.0f} h today and written nothing to the "
                          f"journal; remind it (`journal start` before a task, `journal done` after)"))

    for err in tick.get("import_errors") or []:
        found.append((f"{KEY}import:{err.get('project')}:{err.get('date')}",
                      f"journal: the interim day file {err.get('project')}/{err.get('date')}.md could not be "
                      f"imported ({err.get('error')})"))
    return found
