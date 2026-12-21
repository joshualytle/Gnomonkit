"""The orchestrator's work log: every thread an orchestrating session owes something on.

One file per project, $GNOMONKIT_HOME/orchlog/<project>.jsonl, append-only events folded on read:

    {"v":1, "event":"add",   "id":"O-3", "at":ISO, "what":..., "ball":..., "next":..., "check":ISO, "link":...}
    {"v":1, "event":"note",  "id":"O-3", "at":ISO, "text":..., and any of ball/next/check/link that changed}
    {"v":1, "event":"close", "id":"O-3", "at":ISO, "proof":...}

A line is an index entry, not a work item: real work gets a work item and the line links to it. "check" is
when the line is next due a look; the tick lists lines past it. docs/ORCH-LOG.md is the guide.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re

from . import _common as C
from . import _journal as J

VERSION = 1
EVENTS = ("add", "note", "close")
FIELDS = ("what", "ball", "next", "check", "link")
TEXT_MAX = 500
MAX_CHECK_DAYS = 366
_ID = re.compile(r"O-(\d{1,6})")
_REL = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(m|min|h|d)\s*$", re.I)
_HHMM = re.compile(r"^\s*(\d{1,2}):(\d\d)\s*$")


class OrchLogError(C.CommandError):
    pass


def log_dir() -> str:
    return os.path.join(C.gnomonkit_home(), "orchlog")


def log_path(project: str) -> str:
    return os.path.join(log_dir(), J.check_project(project) + ".jsonl")


def projects() -> list:
    try:
        return sorted((n[:-6] for n in os.listdir(log_dir()) if n.endswith(".jsonl")), key=str.lower)
    except OSError:
        return []


def check_hours() -> float:
    v, _ = C.setting("orch.check_hours")
    try:
        return max(0.0, float(v))
    except (TypeError, ValueError):
        return 24.0


def parse_check(raw: str, now: _dt.datetime | None = None) -> str | None:
    """--check: 30m, 2h, 1d (from now), HH:MM (the next such time today or tomorrow) or an ISO time."""
    raw = (raw or "").strip()
    if not raw:
        return None
    now = now or J.now()
    m = _REL.match(raw)
    if m:
        n, unit = float(m.group(1)), m.group(2).lower()
        mins = n * {"m": 1, "min": 1, "h": 60, "d": 1440}[unit]
        if mins > MAX_CHECK_DAYS * 1440:
            raise OrchLogError("--check is at most %d days ahead" % MAX_CHECK_DAYS)
        return J.iso(now + _dt.timedelta(minutes=mins))
    m = _HHMM.match(raw)
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        # Built as a wall-clock time and localised after, so the offset is the one in force at that time (a
        # check across a daylight-saving change is not an hour off).
        wall = now.astimezone().replace(tzinfo=None)
        t = wall.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        t = t if t > wall else t + _dt.timedelta(days=1)
        return J.iso(t.astimezone())
    t = J.parse_iso(raw)
    if t is None:
        raise OrchLogError("--check takes 30m, 2h, 1d, HH:MM or an ISO time, not '%s'" % raw)
    return J.iso(t)


def _clean(v, n: int = TEXT_MAX) -> str:
    if not isinstance(v, str):
        return ""
    v = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", v).strip()
    return J._scrub(v)[:n]


def read_events(project: str) -> list:
    """Every well-formed event. A bad byte (a write cut mid-character, a file saved in another encoding) or a
    bad line costs that line only, never the read: the tick reads every project's log on every poll."""
    out = []
    try:
        with open(log_path(project), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("event") in EVENTS and _ID.fullmatch(str(r.get("id") or "")):
                    out.append(r)
    except OSError:
        pass
    return out


def _s(v) -> str:
    """A field as text: a hand-edited line may hold a number or a list where a string belongs."""
    return v if isinstance(v, str) else ""


def fold(events: list) -> list:
    """The lines, oldest first: each {id, opened, what, ball, next, check, link, notes:[{at,text}], closed?, proof?}."""
    lines: dict = {}
    for r in events:
        i = r["id"]
        if r["event"] == "add":
            if i in lines:
                continue
            lines[i] = {"id": i, "opened": _s(r.get("at")), "notes": [],
                        **{k: _s(r.get(k)) for k in FIELDS}}
        elif i in lines:
            ln = lines[i]
            if r["event"] == "note":
                for k in FIELDS:
                    if _s(r.get(k)):
                        ln[k] = _s(r[k])
                if _s(r.get("text")):
                    ln["notes"].append({"at": _s(r.get("at")), "text": _s(r["text"])})
            elif r["event"] == "close":
                ln["closed"], ln["proof"] = _s(r.get("at")) or "closed", _s(r.get("proof"))
    return sorted(lines.values(), key=lambda x: int(x["id"][2:]))


def lines(project: str) -> list:
    return fold(read_events(project))


def is_overdue(ln: dict, now: _dt.datetime | None = None) -> bool:
    if ln.get("closed"):
        return False
    t = J.parse_iso(ln.get("check"))
    return bool(t and t <= (now or J.now()))


def _append(project: str, rec: dict, at: _dt.datetime | None = None) -> dict:
    out = {"v": VERSION, "at": J.iso(at or J.now())}
    out.update({k: v for k, v in rec.items() if v not in (None, "", [], {})})
    path = log_path(project)
    C.ensure_dir(os.path.dirname(path))
    line = json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n"
    # A last line left without its newline (a write cut short, a hand edit) would swallow this event into an
    # invalid line: start on a fresh line instead.
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell():
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    line = "\n" + line
    except OSError:
        pass
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
    return out


def next_id(project: str) -> str:
    nums = [int(_ID.fullmatch(r["id"]).group(1)) for r in read_events(project)]
    return "O-%d" % (max(nums) + 1 if nums else 1)


def find(project: str, ident: str) -> dict:
    ident = (ident or "").strip().upper()
    if re.fullmatch(r"\d+", ident):
        ident = "O-" + ident
    for ln in lines(project):
        if ln["id"] == ident:
            return ln
    raise OrchLogError("no line %s in %s's work log (gnomonkit orch list --all shows them)" % (ident, project))


def add(project: str, what: str, ball: str = "", next_step: str = "", check: str = "", link: str = "",
        now: _dt.datetime | None = None, opened: str = "", default_check: bool = True) -> dict:
    what = _clean(what)
    if not what:
        raise OrchLogError("a line needs its what: one line on the thread")
    now = now or J.now()
    due = parse_check(check, now) if check else (J.iso(now + _dt.timedelta(hours=check_hours()))
                                                 if default_check and check_hours() > 0 else None)
    rec = {"event": "add", "what": what, "ball": _clean(ball, 120),
           "next": _clean(next_step, 200), "check": due, "link": _clean(link, 200)}
    at = J.parse_iso(opened) if opened else None
    with _id_lock(project):           # two sessions adding at once must not both take the next id
        rec["id"] = next_id(project)
        return _append(project, rec, at or now)


class _id_lock:
    """A lock file beside the log, made with O_EXCL and holding this holder's token. One left behind by a
    crash is taken over after STALE_S by renaming it to a name of the taker's own (only one rename of a
    file can succeed, so two waiters cannot both take it over), and a holder removes the lock only while it
    still holds its own token."""

    STALE_S = 30

    def __init__(self, project: str):
        import uuid
        self.path = log_path(project) + ".lock"
        self.token = uuid.uuid4().hex

    def __enter__(self):
        import time
        C.ensure_dir(os.path.dirname(self.path))
        for _ in range(200):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, self.token.encode("ascii"))
                finally:
                    os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.STALE_S:
                        aside = "%s.stale-%s" % (self.path, self.token)
                        os.rename(self.path, aside)      # fails for every waiter but one
                        os.remove(aside)
                        continue
                except OSError:
                    continue
                time.sleep(0.05)
        raise OrchLogError("the work log is locked by another command (%s); try again" % self.path)

    def __exit__(self, *exc):
        try:
            with open(self.path, encoding="ascii", errors="replace") as fh:
                mine = fh.read().strip() == self.token
            if mine:
                os.remove(self.path)
        except OSError:
            pass
        return False


def note(project: str, ident: str, text: str = "", ball: str = "", next_step: str = "", check: str = "",
         link: str = "", now: _dt.datetime | None = None) -> dict:
    rec = {"event": "note", "text": _clean(text), "ball": _clean(ball, 120),
           "next": _clean(next_step, 200), "check": parse_check(check, now) if check else None,
           "link": _clean(link, 200)}
    if not any(rec[k] for k in ("text", "ball", "next", "check", "link")):
        raise OrchLogError("a note needs text or one of --ball, --next, --check, --link")
    with _id_lock(project):
        ln = find(project, ident)
        if ln.get("closed"):
            raise OrchLogError("%s is closed; add a new line for a new thread" % ln["id"])
        rec["id"] = ln["id"]
        return _append(project, rec, now)


def close(project: str, ident: str, proof: str, now: _dt.datetime | None = None, at: str = "") -> dict:
    proof = _clean(proof)
    if not proof:
        raise OrchLogError("close needs --proof: what shows it is done (a merged PR, a closed item, a check)")
    with _id_lock(project):           # two closes at once: the second is refused, not written twice
        ln = find(project, ident)
        if ln.get("closed"):
            raise OrchLogError("%s is already closed" % ln["id"])
        return _append(project, {"event": "close", "id": ln["id"], "proof": proof},
                       (J.parse_iso(at) if at else None) or now)


def due(project_list: list | None = None, now: _dt.datetime | None = None) -> list:
    """Open lines past their check, across the given projects (default: every project with a log)."""
    now = now or J.now()
    out = []
    for p in project_list if project_list is not None else projects():
        for ln in lines(p):
            if is_overdue(ln, now):
                out.append(dict(ln, project=p))
    return out


def summary(project: str, now: _dt.datetime | None = None) -> dict:
    ls = lines(project)
    op = [x for x in ls if not x.get("closed")]
    return {"project": project, "open": len(op), "overdue": sum(1 for x in op if is_overdue(x, now)),
            "closed": len(ls) - len(op), "path": log_path(project)}


# ---- import: a hand-kept Markdown log ------------------------------------------------------------
_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
_SEP = re.compile(r"^\s*\|?\s*:?-{3,}")


def _cells(line: str) -> list:
    r"""The cells of a table row; a pipe written as \| (Markdown's escape, and what to_markdown writes) stays
    inside its cell."""
    body = _ROW.match(line).group(1)
    return [c.strip().replace("\x00", "|") for c in body.replace("\\|", "\x00").split("|")]


def _when(s: str, year: int, now: _dt.datetime | None = None, ahead: bool = False) -> str:
    """'12-04 23:50', '12-04', '2026-12-04T23:50' -> ISO; '' when it cannot be read. A month-day with no
    year that would land more than a day ahead is last year's (a December table imported in January),
    unless `ahead` (a check time, which is meant to be ahead)."""
    s = (s or "").strip()
    t = J.parse_iso(s)
    if t:
        return J.iso(t)
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})(?:\s+(\d{1,2}):(\d\d))?", s)
    if not m:
        return ""
    parts = (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), int(m.group(4) or 0))
    try:
        t = _dt.datetime(year, *parts).astimezone()
        if not ahead and t > (now or J.now()) + _dt.timedelta(days=1):
            t = _dt.datetime(year - 1, *parts).astimezone()
    except ValueError:
        return ""
    return J.iso(t)


def parse_markdown(text: str, year: int | None = None, now: _dt.datetime | None = None) -> dict:
    """Tables with a header row: an open table (id, opened, what, ball, next, check, link) and a closed table
    (id, closed, what, proof). Columns are matched by header name, so order does not matter. A row with a
    different number of cells from its header is skipped and counted (a pipe in a cell shifts every column
    after it), never imported with its fields in the wrong places."""
    now = now or J.now()
    year = year or now.year
    open_rows, closed_rows = [], []
    misaligned = 0
    head = None
    for line in text.lstrip("﻿").splitlines():          # a byte-order mark would rename the first column
        if not _ROW.match(line):
            head = None
            continue
        if _SEP.match(line):
            continue
        cells = _cells(line)
        if head is None:
            head = [c.lower() for c in cells]
            continue
        if len(cells) != len(head):
            misaligned += 1
            continue
        row = dict(zip(head, cells))
        what = row.get("what", "")
        if not what:
            continue
        if "proof" in head or "closed" in head:
            closed_rows.append({"what": what, "closed": _when(row.get("closed", ""), year, now),
                                "proof": row.get("proof", "") or "closed (imported)"})
        else:
            dash = lambda v: "" if v.strip() in ("-", "—") else v   # noqa: E731
            open_rows.append({"what": what, "opened": _when(row.get("opened", ""), year, now),
                              "check": _when(dash(row.get("check", "")), year, now, ahead=True),
                              "ball": dash(row.get("ball", "")), "next": dash(row.get("next", "")),
                              "link": dash(row.get("link", ""))})
    return {"open": open_rows, "closed": closed_rows, "misaligned": misaligned}


def import_rows(project: str, parsed: dict, apply: bool, now: _dt.datetime | None = None) -> dict:
    """Add the rows not already in the log (matched by their what). Open rows oldest id first, so the
    numbering follows the table's; closed rows are added and closed at once with their proof."""
    have = {x["what"] for x in lines(project)}
    added, skipped = [], 0
    for row in list(reversed(parsed["open"])) + list(reversed(parsed["closed"])):
        what = _clean(row["what"])
        if what in have:
            skipped += 1
            continue
        have.add(what)
        added.append(row)
        if not apply:
            continue
        if "proof" in row:
            rec = add(project, what, now=now, opened=row.get("closed") or "", default_check=False)
            close(project, rec["id"], row["proof"], now=now, at=row.get("closed") or "")
        else:
            add(project, what, row.get("ball", ""), row.get("next", ""), row.get("check") or "",
                row.get("link", ""), now=now, opened=row.get("opened") or "")
    return {"added": len(added), "skipped": skipped, "applied": bool(apply), "misaligned": parsed.get("misaligned", 0),
            "open": sum(1 for r in added if "proof" not in r), "closed": sum(1 for r in added if "proof" in r)}


# ---- who may keep one ----------------------------------------------------------------------------
def session_role(sid: str) -> str:
    """'primary', 'sub' or '' from dispatch's session records, else from GNOMONKIT_DISPATCH_ROLE."""
    if sid:
        try:
            with open(os.path.join(C.gnomonkit_home(), "dispatch", "roles.json"), encoding="utf-8") as fh:
                store = json.load(fh)
        except (OSError, ValueError):
            store = {}
        recs = [(str(k), r) for k, r in (store.items() if isinstance(store, dict) else ()) if isinstance(r, dict)]
        # An exact match first (the record key or its session id), then the 8-character prefix the list shows.
        for exact in (True, False):
            for key, rec in recs:
                ids = (key, str(rec.get("sessionId") or ""))
                if any((x == sid) if exact else (x and x.startswith(sid[:8])) for x in ids):
                    role = str(rec.get("role") or "").strip().lower()
                    if role:
                        return role
    return (os.environ.get("GNOMONKIT_DISPATCH_ROLE") or "").strip().lower()


def require_not_sub(sid: str, what: str) -> None:
    """A sub-session keeps no work log: it may not add, import, note or close lines (its parent does)."""
    if session_role(sid) == "sub":
        raise OrchLogError("a sub-session keeps no work log, so it cannot %s: report to the session that started "
                           "you, which keeps the thread in its own log" % what)


def to_markdown(ls: list, project: str) -> str:
    def cell(v):
        return (v or "-").replace("|", "\\|").replace("\n", " ")
    op = [x for x in ls if not x.get("closed")]
    cl = [x for x in ls if x.get("closed")]
    out = ["# %s work log" % project, "", "## Open (newest first)", "",
           "| id | opened | what | ball | next | check | link |", "|---|---|---|---|---|---|---|"]
    for x in reversed(op):
        out.append("| %s |" % " | ".join(cell(v) for v in (x["id"], _short(x["opened"]), x["what"], x["ball"],
                                                             x["next"], _short(x["check"]), x["link"])))
    out += ["", "## Closed", "", "| id | closed | what | proof |", "|---|---|---|---|"]
    for x in reversed(cl):
        out.append("| %s |" % " | ".join(cell(v) for v in (x["id"], _short(x["closed"]), x["what"], x["proof"])))
    return "\n".join(out) + "\n"


def _short(s) -> str:
    t = J.parse_iso(s)
    return t.astimezone().strftime("%m-%d %H:%M") if t else ""
