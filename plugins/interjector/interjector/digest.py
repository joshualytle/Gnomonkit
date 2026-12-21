"""The report digest: sessions' routine reports to their orchestrator, read in one go instead of one wake each.

A session that has something routine to tell its orchestrator (took over, sub parked, pull request merged, still
throttled) runs `dispatch.py report "<text>"`. The line is appended to $GNOMONKIT_HOME/dispatch/digest.jsonl and
nobody is messaged. The orchestrator's poll wakes it once per dispatch.digest_every_minutes while unread reports
wait (0: never; the orchestrator reads it at its next real turn), and `dispatch.py digest` prints them and marks
them read. The tick's own settled findings (interjector/routine.py) land here too, from "tick".

A report marked --needs-owner or --blocked is urgent: it is also messaged to the orchestrator at once. The poll
wakes for it on its next pass whatever the interval (the row's
`messaged` records whether the message was queued, but it still wakes: a queued note may never reach an idle
session, and a blocked session must not wait on that. A sub's report goes to the primary that started it
(the row's `to`) when that is not the orchestrator, or to its successor, the project's current primary or
the orchestrator when that primary has ended; the orchestrator's digest keeps the line. A routine line with
a `to` never wakes the orchestrator; an urgent one wakes it as any urgent report does.

One JSON object per line: {id, at (epoch), from, project, level (routine|needs-owner|blocked), text}. What was read
is kept in digest-read.json as the number of lines read, so the file is only ever appended to. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

LEVELS = ("routine", "needs-owner", "blocked")
URGENT = ("needs-owner", "blocked")
MAX_TEXT = 2000
KEY = "digest:"
# Senders that are scripts, not sessions: their lines are records of work already done, never a reason to wake.
SCRIPT_SENDERS = ("tick", "drain", "dispatch (script)", "watcher (script)")


def _from_script(row: dict) -> bool:
    return str(row.get("from") or "").lower().startswith(SCRIPT_SENDERS)


def _dir() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch"


def path() -> Path:
    return _dir() / "digest.jsonl"


def read_path() -> Path:
    return _dir() / "digest-read.json"


def _clean(text) -> str:
    s = "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in str(text or ""))
    return s.strip()[:MAX_TEXT]


def add(text: str, sender: str, project: str = "", level: str = "routine", now: float | None = None,
        messaged: bool = False, to: str = "") -> dict:
    """Append one report; returns the row written. Raises ValueError for an empty text or an unknown level."""
    if level not in LEVELS:
        raise ValueError(f"level must be one of {', '.join(LEVELS)}")
    body = _clean(text)
    if not body:
        raise ValueError("a report needs its text")
    row = {"id": "r" + uuid.uuid4().hex[:10], "at": time.time() if now is None else now,
           "from": _clean(sender)[:120] or "a session", "project": _clean(project)[:120], "level": level,
           "text": body}
    if messaged:
        row["messaged"] = True
    if to:
        row["to"] = _clean(to)[:120]          # delivered to the sub's own primary: the orchestrator only reads it
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:       # one short line in append mode: whole even with two writers
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def rows() -> list:
    try:
        lines = path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            r = None
        out.append(r if isinstance(r, dict) else {"id": "", "at": 0, "from": "?", "level": "routine",
                                                   "text": "(an unreadable line)"})
    return out


def _state() -> dict:
    try:
        d = json.loads(read_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(d: dict) -> None:
    p = read_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def unread() -> list:
    all_rows = rows()
    n = int(_state().get("read") or 0)
    return all_rows[n:] if n <= len(all_rows) else all_rows       # a file cut short since: all of it is new


def mark_read() -> int:
    """Mark everything read; returns how many were unread."""
    all_rows = rows()
    n = int(_state().get("read") or 0)
    new = len(all_rows) - n if n <= len(all_rows) else len(all_rows)
    _save_state({"read": len(all_rows), "at": time.time()})
    return max(new, 0)


def poll_findings(now: float, every_min: float, headline=None) -> list:
    """(key, line) for the poll. An urgent report is a finding of its own, at once. Routine ones make one finding
    per interval (the key carries the interval's number, so it wakes once per interval while any wait); none
    when every_min is 0. `headline(texts)` may add a one-line summary (a local agent), never required."""
    new = unread()
    out = []
    for r in new:
        # Messaged or not: a queued note may never reach an idle session. A script's urgent row (the watcher's refused
        # message) is a record, never a wake: it would come back as a finding and be refused again.
        if r.get("level") in URGENT and not _from_script(r):
            out.append((f"{KEY}urgent:{r.get('id')}",
                        f"report ({r.get('level')}) from {r.get('from')}: {str(r.get('text'))[:300]}"))
    # Only a session's own routine report can wake the orchestrator. What a script wrote itself (the tick's settled
    # findings, the drain) is already handled; it waits in the digest and is read with the next one.
    routine = [r for r in new if r.get("level") not in URGENT and not _from_script(r) and not r.get("to")]
    if routine and every_min and every_min > 0:
        # The wait is counted from the oldest report still unread: the digest wakes once that report has waited a
        # whole interval, then once more for each further interval it stays unread; never at the first report.
        interval = float(every_min) * 60
        oldest = min(float(r.get("at") or now) for r in routine)
        slot = int((now - oldest) // interval)
        if slot < 1:
            return out
        line = (f"digest: {len(routine)} routine report{'s' if len(routine) != 1 else ''} wait; read them with "
                "`dispatch.py digest`")
        if headline is not None:
            try:
                h = headline([str(r.get("text")) for r in routine])
            except Exception:  # noqa: BLE001 - the headline is extra
                h = ""
            if h:
                line += f" ({h})"
        out.append((f"{KEY}{int(oldest)}:{slot}", line))
    return out


_CLASS = re.compile(r"^\[(\w+)\]")
TICK_SHOWN = 6           # the tick's own lines shown in full; the rest are counted, so the digest fits one screen


def text(rs: list) -> str:
    if not rs:
        return "the digest is empty: no report since it was last read"
    lines = [f"{len(rs)} report{'s' if len(rs) != 1 else ''} since the digest was last read:"]
    tick = [r for r in rs if str(r.get("from") or "").lower().startswith("tick")]
    hidden = tick[:-TICK_SHOWN] if len(tick) > TICK_SHOWN else []
    if hidden:
        by: dict = {}
        for r in hidden:
            m = _CLASS.match(str(r.get("text") or ""))
            c = m.group(1) if m else "settled"
            by[c] = by.get(c, 0) + 1
        lines.append(f"- {len(hidden)} older line(s) the scripts settled themselves ("
                     + ", ".join(f"{n} {c}" for c, n in sorted(by.items())) + "); the newest follow")
    skip = {id(r) for r in hidden}
    for r in rs:
        if id(r) in skip:
            continue
        when = time.strftime("%m-%d %H:%M", time.localtime(float(r.get("at") or 0)))
        mark = "" if r.get("level") == "routine" else f" [{str(r.get('level')).upper()}]"
        where = f" ({r['project']})" if r.get("project") else ""
        lines.append(f"- {when} {r.get('from')}{where}{mark}: {r.get('text')}")
    return "\n".join(lines)
