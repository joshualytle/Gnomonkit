"""The activity journal: what each session did, per project and day, with estimates and measured actuals.

One JSON record per line, appended and never rewritten, in $GNOMONKIT_HOME/journal/<project>/<YYYY-MM-DD>.jsonl
(local date). <project> is the folder name of the main checkout, so a worktree writes to its project; it is the
board's project name. docs/JOURNAL.md is the user guide; the design is docs/design/activity-journal.md.

Records are folded into entries (a task's start and end become one entry, a note or a planning list its own) and
the entries into the feed: the activity feed shape an app reads, version 1 (docs/WHAT-NEEDS-YOU.md, "Journal JSON"). An entry
id is <project>/<date>/<position>, stable because records only append.

Interim day files (Markdown, $GNOMONKIT_HOME/dispatch/journal/<project>/<date>.md) are parsed by parse_interim()
and imported as records with ids derived from the file and position, so importing again adds only what is new.

Standard library only. Nothing here calls GitHub; git is read only for the commits a task made.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid

from . import _common as C

VERSION = 1
FEED_VERSION = 1
SESSION_EVENTS = ("task", "done", "note", "goal", "goal-met", "planning", "summary")
SCRIPT_EVENTS = ("merge", "pr", "spawn", "finish", "handoff", "reply", "item-closed", "day")
EVENTS = SESSION_EVENTS + SCRIPT_EVENTS
USAGES = ("small", "medium", "large")
SMALL_PCT, LARGE_PCT = 0.5, 2.0       # plan percent of the 7-day window: under SMALL small, under LARGE medium
RIGHT_BAND = 0.15                      # an actual within 15% of the estimate is "right"
MAX_LINE = 400
MAX_ITEMS = 30
DEFAULT_DAYS, MAX_DAYS = 14, 60
_PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,99}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID = re.compile(r"^[0-9a-f]{12}$")
_REF = re.compile(r"^(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|[A-Za-z0-9_.-]+)?#\d+$")


class JournalError(C.CommandError):
    pass


# ---- where ----------------------------------------------------------------------------------------
def journal_dir() -> str:
    return os.path.join(C.gnomonkit_home(), "journal")


def interim_dir() -> str:
    return os.path.join(C.gnomonkit_home(), "dispatch", "journal")


def state_path() -> str:
    return os.path.join(journal_dir(), "state.json")


def main_checkout(cwd: str) -> str:
    """The main checkout when `cwd` is in a linked git worktree, else the repository root, else `cwd`."""
    d = os.path.abspath(cwd or os.getcwd())
    start = d
    while True:
        dot = os.path.join(d, ".git")
        if os.path.isdir(dot):
            return d
        if os.path.isfile(dot):
            try:
                with open(dot, encoding="utf-8") as fh:
                    m = re.match(r"gitdir:\s*(.+)", fh.read().strip())
            except OSError:
                return d
            gitdir = os.path.normpath(os.path.join(d, m.group(1).strip())) if m else ""
            parts = gitdir.replace("\\", "/").split("/")
            if len(parts) > 3 and parts[-2] == "worktrees" and parts[-3] == ".git":
                main = os.path.dirname(os.path.dirname(os.path.dirname(gitdir)))
                if os.path.isdir(main):
                    return main
            return d
        up = os.path.dirname(d)
        if up == d:
            return start
        d = up


def project_of(cwd: str | None = None) -> str:
    return os.path.basename(main_checkout(cwd or os.getcwd()).rstrip("\\/")) or "unknown"


def check_project(name: str) -> str:
    name = (name or "").strip()
    if not _PROJECT.match(name) or name in (".", ".."):
        raise JournalError("'%s' is not a project name (a folder name, letters, digits, . _ - and spaces)" % name)
    return name


def day_path(project: str, date: str) -> str:
    return os.path.join(journal_dir(), check_project(project), date + ".jsonl")


# ---- time ---------------------------------------------------------------------------------------
def now() -> _dt.datetime:
    return _dt.datetime.now().astimezone()


def iso(t: _dt.datetime) -> str:
    return t.replace(microsecond=0).isoformat()


def parse_iso(s) -> _dt.datetime | None:
    try:
        t = _dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.astimezone()


def hhmm(s) -> str:
    t = parse_iso(s)
    return t.astimezone().strftime("%H:%M") if t else ""


# ---- text parsing (shared by the command and the importer) ----------------------------------------
_NUM = r"(\d+(?:[.,]\d+)?)"
_HOURS = re.compile(_NUM + r"\s*(?:to|-|–)?\s*(?:" + _NUM + r")?\s*(?:h\b|hrs?\b|hours?\b)", re.I)
_MINS = re.compile(_NUM + r"\s*(?:to|-|–)?\s*(?:" + _NUM + r")?\s*(?:m\b|mins?\b|minutes?\b)", re.I)
_COMPACT = re.compile(r"^\s*(?:(\d+(?:\.\d+)?)h)?\s*(?:(\d+)m)?\s*$", re.I)


def _f(s: str | None) -> float:
    return float(s.replace(",", ".")) if s else 0.0


def parse_minutes(text, bare_minutes: bool = False) -> int | None:
    """Minutes in a time phrase ("49 minutes", "1 hour 30 minutes", "1 h 40 min", "about 2 hours", "2 to 3 h" (the
    larger), "~20 minutes", "1h30m", "1.5h"); a bare number counts as minutes only with bare_minutes. None when
    there is no time in it."""
    if not isinstance(text, str) or not text.strip():
        return None
    s = text.strip()
    if bare_minutes and re.fullmatch(r"\d+", s):
        return int(s)
    m = _COMPACT.match(s)
    if m and (m.group(1) or m.group(2)):
        return int(round(_f(m.group(1)) * 60 + _f(m.group(2))))
    total, found = 0.0, False
    h = _HOURS.search(s)
    if h:
        total += max(_f(h.group(1)), _f(h.group(2))) * 60
        found = True
        s = s[:h.start()] + " " + s[h.end():]
    mm = _MINS.search(s)
    if mm:
        total += max(_f(mm.group(1)), _f(mm.group(2)))
        found = True
    if not found and re.search(r"\bhalf an hour\b", text, re.I):
        return 30
    if not found and re.search(r"\ban hour\b", text, re.I):
        return 60
    return int(round(total)) if found else None


def parse_usage(text) -> str | None:
    """small, medium, large or "<n>%", from an estimate or actual's text; None when it names none."""
    if not isinstance(text, str):
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if m:
        return "%s%%" % (m.group(1).rstrip("0").rstrip(".") if "." in m.group(1) else m.group(1))
    m = re.search(r"\b(small|medium|large)\b", text, re.I)
    return m.group(1).lower() if m else None


def parse_verdict(text) -> str | None:
    if not isinstance(text, str):
        return None
    m = re.search(r"\b(?:estimate|it)\s+(?:was\s+)?(?:about\s+|roughly\s+)?(right|low|high|accurate|on target)\b", text,
                  re.I) or re.search(r"\((right|low|high)\)", text, re.I)
    if not m:
        return None
    v = m.group(1).lower()
    return "right" if v in ("accurate", "on target") else v


def prs_in(text) -> list:
    """Pull request numbers a line names: "#130", "PR 130", "pull request 130", "pull requests 130 and 131"."""
    if not isinstance(text, str):
        return []
    out = []
    for m in re.finditer(r"(?:pull requests?|PRs?)\s*#?(\d+(?:\s*(?:,|and|&)\s*#?\d+)*)|#(\d+)|/pull/(\d+)", text, re.I):
        if m.group(1):
            out += [int(n) for n in re.findall(r"\d+", m.group(1))]
        else:
            out.append(int(m.group(2) or m.group(3)))
    seen, res = set(), []
    for n in out:
        if n not in seen:
            seen.add(n)
            res.append(n)
    return res


def usage_of_pct(pct) -> str | None:
    if not isinstance(pct, (int, float)):
        return None
    return "small" if pct < SMALL_PCT else "medium" if pct < LARGE_PCT else "large"


def verdict(est_min, act_min) -> str | None:
    if not est_min or act_min is None or est_min <= 0:
        return None
    r = act_min / est_min
    return "right" if abs(r - 1) <= RIGHT_BAND else "low" if r > 1 else "high"


def _line(s, limit: int = MAX_LINE) -> str:
    return " ".join(str(s or "").split())[:limit]


def _scrub(s: str) -> str:
    try:
        from . import _scrub as S
        return S.scrub(s) if hasattr(S, "scrub") else s
    except Exception:  # noqa: BLE001 - scrubbing is a safety net; the text stays as written
        return s


# ---- writing --------------------------------------------------------------------------------------
def new_id() -> str:
    return uuid.uuid4().hex[:12]


def stable_id(*parts) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12]


def session_id() -> str:
    return (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_ID") or "").strip()


def session_name(sid: str) -> str:
    """The session's dispatch name from the session records, or ""."""
    if not sid:
        return ""
    try:
        with open(os.path.join(C.gnomonkit_home(), "dispatch", "roles.json"), encoding="utf-8") as fh:
            store = json.load(fh)
    except (OSError, ValueError):
        return ""
    for key, rec in (store.items() if isinstance(store, dict) else ()):
        if not isinstance(rec, dict):
            continue
        if str(key).startswith(sid[:8]) or str(rec.get("sessionId") or "").startswith(sid[:8]):
            return str(rec.get("name") or "")
    return ""


def who(sid: str | None = None, model: str = "") -> dict:
    sid = session_id() if sid is None else sid
    return {"session": sid[:8], "name": session_name(sid), "model": model}


def append(rec: dict, at: _dt.datetime | None = None) -> dict:
    """Write one record to its project's day file (the day of its time) and return it as written."""
    if rec.get("event") not in EVENTS:
        raise JournalError("unknown journal event: %s" % rec.get("event"))
    t = at or parse_iso(rec.get("at")) or now()
    out = {"v": VERSION, "id": rec.get("id") or new_id(), "at": iso(t)}
    out.update({k: v for k, v in rec.items() if k not in ("v", "id", "at") and v not in (None, "", [], {})})
    out["project"] = check_project(out.get("project") or "")
    for k in ("title", "text", "why", "left_over"):
        if isinstance(out.get(k), str):
            out[k] = _scrub(out[k])[:4000]
    path = day_path(out["project"], t.astimezone().strftime("%Y-%m-%d"))
    C.ensure_dir(os.path.dirname(path))
    line = json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(line)
    return out


# ---- reading --------------------------------------------------------------------------------------
def projects() -> list:
    try:
        return sorted((e.name for e in os.scandir(journal_dir()) if e.is_dir() and _PROJECT.match(e.name)),
                      key=str.lower)
    except OSError:
        return []


def dates(project: str) -> list:
    try:
        names = os.listdir(os.path.join(journal_dir(), check_project(project)))
    except OSError:
        return []
    return sorted(n[:-6] for n in names if n.endswith(".jsonl") and _DATE.match(n[:-6]))


def read_day(project: str, date: str) -> tuple:
    """(records in written order, error or None). A line that is not a record is skipped, never an error."""
    path = day_path(project, date)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return [], None
    except OSError as e:
        return [], "cannot be read (%s)" % e.__class__.__name__
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return [], "not UTF-8"
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("event") in EVENTS and isinstance(r.get("id"), str):
            r["_date"] = date
            out.append(r)
    return out, None


def load(project: str, since: str | None = None) -> tuple:
    """(records of every day from `since` on, in day and written order; [(date, error)])."""
    recs, errs = [], []
    for d in dates(project):
        if since and d < since:
            continue
        rs, err = read_day(project, d)
        recs += rs
        if err:
            errs.append((d, err))
    return recs, errs


def ids(project: str) -> set:
    recs, _ = load(project)
    return {r["id"] for r in recs}


# ---- folding --------------------------------------------------------------------------------------
def _who_text(w) -> str:
    if isinstance(w, str):
        return w
    if not isinstance(w, dict):
        return ""
    if w.get("text"):
        return str(w["text"])
    name = w.get("name") or ("session %s" % w["session"] if w.get("session") else "")
    return ", ".join(x for x in (name, w.get("model") or "") if x)


def _time_of(rec: dict) -> str:
    """HH:MM of a record: an imported one keeps the time its file gave ("" when it gave none)."""
    imp = rec.get("imported")
    if isinstance(imp, dict):
        return str(imp.get("time") or "")
    return hhmm(rec.get("at"))


def _blank_entry(rec: dict, kind: str, status: str, title: str) -> dict:
    return {"id": "", "time": _time_of(rec), "title": _line(title, 300),
            "ref": rec.get("ref") if isinstance(rec.get("ref"), str) and _REF.match(rec["ref"]) else None,
            "kind": kind, "status": status, "who": _who_text(rec.get("who")), "estimate": None,
            "why": _line(rec.get("why")), "done": None, "commits": "", "pull_requests": [], "actual": None,
            "left_over": "", "items": [], "other": [],
            # extras an app may ignore
            "task": rec["id"], "by": rec.get("by") or "session", "session": (rec.get("who") or {}).get("session", "")
            if isinstance(rec.get("who"), dict) else "", "_date": rec["_date"], "_at": rec.get("at")}


def _estimate_view(e) -> dict | None:
    if not isinstance(e, dict):
        return None
    out = {"text": _line(e.get("text")), "minutes": e.get("minutes") if isinstance(e.get("minutes"), int) else None,
           "usage": e.get("usage") if e.get("usage") in USAGES or (isinstance(e.get("usage"), str)
                                                                   and e["usage"].endswith("%")) else None}
    for k in ("usd", "pct", "basis"):
        if e.get(k) is not None:
            out[k] = e[k]
    return out


def _actual_view(a) -> dict | None:
    if not isinstance(a, dict):
        return None
    out = {"text": _line(a.get("text")), "minutes": a.get("minutes") if isinstance(a.get("minutes"), int) else None,
           "usage": a.get("usage") if a.get("usage") in USAGES or (isinstance(a.get("usage"), str)
                                                                   and a["usage"].endswith("%")) else None,
           "verdict": a.get("verdict") if a.get("verdict") in ("right", "low", "high") else None}
    for k in ("usd", "pct", "active_minutes", "source"):
        if a.get(k) is not None:
            out[k] = a[k]
    return out


def _add_prs(entry: dict, prs) -> None:
    for n in prs or []:
        if isinstance(n, int) and n not in entry["pull_requests"]:
            entry["pull_requests"].append(n)


def fold(records: list) -> dict:
    """{"entries": [entry, ...] in first-written order, "goals": {id: goal}, "summaries": {date: rec},
    "days": {date: {"heading", "intro"}}, "replies": [rec]}. An entry's day is the day of its first record."""
    entries, by_task, goals, summaries, days, replies = [], {}, {}, {}, {}, []
    running_of: dict = {}            # session -> its newest running task entry

    def note(rec, title, attach=True):
        task = by_task.get(rec.get("task") or "")
        if attach and task is not None:
            task["other"].append(_line(title))
            return task
        e = _blank_entry(rec, "note", "done", title)
        if rec.get("text") and _line(rec["text"]) != _line(title):
            e["done"] = {"at": e["time"], "text": _line(rec["text"], 1000)}
        entries.append(e)
        return e

    for rec in records:
        ev = rec.get("event")
        if ev == "task":
            e = _blank_entry(rec, "task", "running", rec.get("title") or "(untitled task)")
            e["estimate"] = _estimate_view(rec.get("estimate"))
            _add_prs(e, rec.get("prs"))
            entries.append(e)
            by_task[rec["id"]] = e
            if e["session"]:
                running_of[e["session"]] = e
        elif ev == "planning":
            e = _blank_entry(rec, "planning", "planning", rec.get("title") or "Planning")
            e["items"] = [_line(x, 500) for x in rec.get("items") or [] if str(x).strip()][:MAX_ITEMS]
            if rec.get("text"):
                e["other"].append(_line(rec["text"], 1000))
            entries.append(e)
            by_task[rec["id"]] = e
        elif ev == "done":
            e = by_task.get(rec.get("task") or "")
            if e is None:
                continue
            e["status"] = "done" if e["kind"] == "task" else e["status"]
            e["done"] = {"at": _time_of(rec), "text": _line(rec.get("text"), 1000)}
            if rec.get("left_over"):
                e["left_over"] = _line(rec["left_over"], 1000)
            commits = rec.get("commits")
            if isinstance(commits, list):
                e["commits"] = "; ".join(_line(c, 200) for c in commits[:20])
                e["commit_list"] = [_line(c, 200) for c in commits[:50]]
            elif isinstance(commits, str):
                e["commits"] = _line(commits, 1000)
            _add_prs(e, rec.get("prs"))
            e["actual"] = _actual_view(rec.get("actual"))
            if not e["who"] and rec.get("who"):
                e["who"] = _who_text(rec["who"])
            elif isinstance(rec.get("who"), dict) and rec["who"].get("model") and rec["who"]["model"] not in e["who"]:
                e["who"] = ", ".join(x for x in (e["who"], rec["who"]["model"]) if x)
            for o in rec.get("other") or []:
                e["other"].append(_line(o, 1000))
        elif ev == "note":
            note(rec, rec.get("title") or rec.get("text") or "")
        elif ev == "goal":
            goals[rec["id"]] = {"id": rec["id"], "text": _line(rec.get("text") or rec.get("title")),
                                "ref": rec.get("ref") if isinstance(rec.get("ref"), str) else None,
                                "opened": rec["_date"], "met": None}
            note(rec, "Goal: " + goals[rec["id"]]["text"], attach=False)
        elif ev == "goal-met":
            g = goals.get(rec.get("goal") or "")
            if g is not None and g["met"] is None:
                g["met"] = rec["_date"]
                note(rec, "Goal met: " + g["text"] + (" (%s)" % _line(rec["text"]) if rec.get("text") else ""),
                     attach=False)
        elif ev == "item-closed":
            ref = rec.get("ref")
            met = [g for g in goals.values() if g["met"] is None and ref and g["ref"] == ref]
            for g in met:
                g["met"] = rec["_date"]
            if met:
                note(rec, "Work item %s closed; goal met: %s" % (ref, "; ".join(g["text"] for g in met)), attach=False)
        elif ev == "summary":
            summaries[rec["_date"]] = rec
        elif ev == "day":
            days[rec["_date"]] = {"heading": _line(rec.get("title"), 300), "intro": str(rec.get("text") or "")[:4000]}
        elif ev == "reply":
            replies.append(rec)
        elif ev in ("merge", "pr"):
            n = rec.get("pr")
            task = by_task.get(rec.get("task") or "")
            if task is None and isinstance(rec.get("who"), dict):
                cand = running_of.get(rec["who"].get("session") or "")
                task = cand if cand is not None and cand["status"] == "running" else None
            if task is not None:
                _add_prs(task, [n] if isinstance(n, int) else [])
                if ev == "merge":
                    task["other"].append("pull request %s merged" % n)
                continue
            word = "merged" if ev == "merge" else "opened"
            note(rec, "Pull request #%s %s%s" % (n, word, ": " + _line(rec["title"]) if rec.get("title") else ""),
                 attach=False)
            _add_prs(entries[-1], [n] if isinstance(n, int) else [])
        elif ev == "spawn":
            note(rec, "Started %s%s%s" % (rec.get("name") or "a session", " for " + rec["ref"] if rec.get("ref") else "",
                                          ": " + _line(rec["title"], 200) if rec.get("title") else ""), attach=False)
        elif ev == "finish":
            e = note(rec, "%s reported done%s" % (rec.get("name") or "A session",
                                                   " (pull request #%s)" % rec["pr"] if rec.get("pr") else ""),
                     attach=False)
            _add_prs(e, [rec["pr"]] if isinstance(rec.get("pr"), int) else [])
        elif ev == "handoff":
            note(rec, "Handed over from %s to %s" % (rec.get("from") or "the old session", rec.get("to") or "a new one"),
                 attach=False)
    return {"entries": entries, "goals": goals, "summaries": summaries, "days": days, "replies": replies}


def open_goals(goals: dict, by_date: str | None = None) -> list:
    """Goals open at the end of `by_date` (all days when None), oldest first."""
    out = []
    for g in goals.values():
        if by_date and g["opened"] > by_date:
            continue
        if g["met"] is None or (by_date and g["met"] > by_date):
            out.append(g)
    return sorted(out, key=lambda g: g["opened"])


def totals(entries: list) -> dict:
    prs = set()
    t = {"entries": len(entries), "done": 0, "running": 0, "planning": 0, "pull_requests": 0,
         "estimated_minutes": 0, "actual_minutes": 0}
    for e in entries:
        if e["status"] in ("done", "running", "planning"):
            t[e["status"]] += 1
        prs.update(e["pull_requests"])
        if e["estimate"] and isinstance(e["estimate"].get("minutes"), int):
            t["estimated_minutes"] += e["estimate"]["minutes"]
        if e["actual"] and isinstance(e["actual"].get("minutes"), int):
            t["actual_minutes"] += e["actual"]["minutes"]
    t["pull_requests"] = len(prs)
    return t


def _goal_text(g: dict) -> str:
    return g["text"] + (" (%s)" % g["ref"] if g.get("ref") else "")


def day_summary(date: str, entries: list, goals: dict, summaries: dict, all_entries: list | None = None) -> dict | None:
    """The day summary a session wrote for the day, else one the script builds from the day (done tasks, open
    goals, unfinished tasks and the day's last planning list), else None when the day had no task or goal."""
    rec = summaries.get(date)
    if rec:
        return {"accomplished": [_line(x, 500) for x in rec.get("accomplished") or []][:MAX_ITEMS],
                "goals_open": [_line(x, 500) for x in rec.get("goals_open") or []][:MAX_ITEMS]
                or [_goal_text(g) for g in open_goals(goals, date)][:MAX_ITEMS],
                "waiting_on_owner": [_line(x, 500) for x in rec.get("waiting_on_owner") or []][:MAX_ITEMS],
                "tomorrow_first": [_line(x, 500) for x in rec.get("tomorrow_first") or []][:MAX_ITEMS],
                "source": "session"}
    tasks = [e for e in entries if e["kind"] == "task"]
    still = open_goals(goals, date)
    if not tasks and not still:
        return None
    done = [e["title"] + (" (%s)" % ", ".join("#%d" % n for n in e["pull_requests"]) if e["pull_requests"] else "")
            for e in tasks if e["status"] == "done"]
    nxt = [e["title"] for e in tasks if e["status"] == "running"]
    plans = [e for e in entries if e["kind"] == "planning" and e["items"]]
    if plans:
        nxt += [x for x in plans[-1]["items"] if x not in nxt]
    return {"accomplished": done[:MAX_ITEMS], "goals_open": [_goal_text(g) for g in still][:MAX_ITEMS],
            "waiting_on_owner": [], "tomorrow_first": nxt[:3], "source": "script"}


def usage_shares() -> dict:
    """{project folder name: {"percent", "text"}} from the usage allocation; {} when there is none."""
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    try:
        import gk_usage as U
        alloc = U.load()
    except Exception:  # noqa: BLE001 - no allocation is an answer: no share
        return {}
    if not alloc.ok:
        return {}
    what = "of the 7-day window" if alloc.unit == "plan" else "of the weekly budget"
    out = {}
    for p in alloc.projects:
        try:
            share = float(p["share"])
        except (KeyError, TypeError, ValueError):
            continue
        out[U.label(p["folder"])] = {"percent": int(share) if share == int(share) else share,
                                     "text": "%g%% %s" % (share, what)}
    return out


def judge_cost(date: str) -> dict | None:
    """The day's one cost line for the judge, from its per-day counter (hooks/gk_planstatus.py): {"calls",
    "input_tokens", "output_tokens", "estimated_usd", "text"}; None when it kept no counter that day."""
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    try:
        import gk_planstatus as PS
        c = PS.day_cost(date)
        if c is None:
            return None
        return {"calls": c["calls"], "input_tokens": c["input_tokens"], "output_tokens": c["output_tokens"],
                "estimated_usd": round(c["usd"], 4), "text": PS.cost_line(date)}
    except Exception:  # noqa: BLE001 - no counter is an answer: no line
        return None


def _public(e: dict, pid: str) -> dict:
    out = {k: v for k, v in e.items() if not k.startswith("_")}
    out["id"] = pid
    return out


def project_days(project: str, since: str | None = None) -> tuple:
    """({date: {"entries", "heading", "intro"}}, fold result, errors) for one project."""
    recs, errs = load(project, since)
    f = fold(recs)
    per: dict = {}
    for e in f["entries"]:
        per.setdefault(e["_date"], []).append(e)
    return per, f, errs


def feed(days: int = DEFAULT_DAYS, only: list | None = None, clock=None) -> dict:
    """The feed: the activity feed shape, version 1. `days`: the newest N dates that have any entry."""
    days = max(1, min(MAX_DAYS, int(days or DEFAULT_DAYS)))
    t = clock() if clock else now()
    names = [p for p in projects() if not only or p in only]
    all_dates = sorted({d for p in names for d in dates(p)}, reverse=True)
    out = {"version": FEED_VERSION, "source": "journal", "generated_at": iso(t), "days": [], "replies": [],
           "errors": []}
    if not all_dates:
        return out
    shares = usage_shares()
    per_project = {}
    for p in names:
        per, f, errs = project_days(p)
        per_project[p] = (per, f)
        for d, err in errs:
            out["errors"].append({"project": p, "date": d, "error": err})
    chosen = [d for d in all_dates if any(d in per_project[p][0] for p in names)][:days]
    for d in chosen:
        projs = []
        for p in names:
            per, f = per_project[p]
            ents = per.get(d) or []
            if not ents:
                continue
            meta = f["days"].get(d) or {}
            pub = [_public(e, "%s/%s/%d" % (p, d, i)) for i, e in enumerate(ents, 1)]
            projs.append({"project": p, "heading": meta.get("heading") or "%s: %s" % (p, d),
                          "intro": meta.get("intro") or "", "usage_share": shares.get(p), "totals": totals(ents),
                          "entries": pub, "day_summary": day_summary(d, ents, f["goals"], f["summaries"]),
                          "goals_open": [dict(g) for g in open_goals(f["goals"], d)]})
        all_ents = [e for pr in projs for e in pr["entries"]]
        out["days"].append({"date": d, "totals": totals(all_ents), "projects": projs, "judge_cost": judge_cost(d)})
    return out


def entry_index(project: str, date: str) -> list:
    """The day's entries of one project with their feed ids (for replies and `journal day`)."""
    per, _f, _e = project_days(project)
    return [_public(e, "%s/%s/%d" % (project, date, i)) for i, e in enumerate(per.get(date) or [], 1)]


# ---- what the script measures ---------------------------------------------------------------------
def rate() -> dict:
    try:
        from . import _work_estimate as WE
        return WE.rate() or {}
    except Exception:  # noqa: BLE001 - no rate: dollars only
        return {}


def measure(sid: str, start: float, end: float, transcript: str | None = None) -> dict | None:
    """What the session (and its subagents) used between two times, from its transcript: {"usd", "active_minutes",
    "turns", "model"}; None when the transcript cannot be found."""
    if not sid and not transcript:
        return None
    try:
        from . import _work_cost as WC
        path = transcript or WC.find_transcript(sid)
        if not path:
            return None
        s = WC.read_session(path)
    except Exception:  # noqa: BLE001 - an unreadable transcript is "not measured"
        return None
    turns = [x for x in s["turns"] if start <= x[0] <= end]
    by: dict = {}
    for _at, model, usd in turns:
        by[model] = by.get(model, 0.0) + usd
    top = max(by.items(), key=lambda kv: kv[1])[0] if by else ""
    try:
        from . import _work_cost as WC
        active = WC.active_seconds([x[0] for x in turns]) / 60.0
    except Exception:  # noqa: BLE001
        active = 0.0
    return {"usd": round(sum(by.values()), 4), "active_minutes": int(round(active)), "turns": len(turns),
            "model": top}


def actual_for(task: dict, end: _dt.datetime, sid: str, transcript: str | None = None, rate_info=None) -> dict:
    """The measured actual of a task ending at `end`: wall minutes, and usage from the transcript when found."""
    start = parse_iso(task.get("at")) or end
    minutes = max(0, int(round((end - start).total_seconds() / 60)))
    out = {"minutes": minutes, "source": "transcript"}
    m = measure(sid, start.timestamp(), end.timestamp() + 1, transcript)
    if m is None:
        out["source"] = "not measured"
    else:
        out["usd"] = m["usd"]
        out["active_minutes"] = m["active_minutes"]
        out["model"] = m["model"]
        r = (rate_info if rate_info is not None else rate()).get("usd_per_pct")
        if r and r > 0:
            out["pct"] = round(m["usd"] / r, 3)
            out["usage"] = usage_of_pct(out["pct"])
    est = (task.get("estimate") or {}).get("minutes")
    out["verdict"] = verdict(est, minutes)
    parts = [minutes_text(minutes)]
    if "usd" in out:
        parts.append(("%s%% of the 7-day window, " % _num(out["pct"]) if "pct" in out else "") + "$%.2f" % out["usd"])
    else:
        parts.append("usage not measured (no transcript)")
    if out["verdict"]:
        parts.append("estimate was %s" % out["verdict"])
    out["text"] = "; ".join(parts)
    return out


def _num(v) -> str:
    return ("%.2f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def minutes_text(m) -> str:
    if not isinstance(m, int):
        return "?"
    if m < 60:
        return "%d min" % m
    return "%d h" % (m // 60) + (" %d min" % (m % 60) if m % 60 else "")


def commits_since(cwd: str, since: _dt.datetime, limit: int = 30) -> list:
    """`<short sha> <subject>` of the commits on the current branch since `since`, leaving out the default
    branch's own (so a rebase does not pull other work in). [] when git cannot say."""
    def git(*a):
        try:
            r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=20, stdin=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            return 1, ""
        return r.returncode, r.stdout
    rc, head = git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    base = head.strip() if rc == 0 and head.strip() else ""
    rc, branch = git("rev-parse", "--abbrev-ref", "HEAD")
    args = ["log", "--since=" + iso(since), "--format=%h %s", "-n", str(limit), "HEAD"]
    if base and branch.strip() not in ("", "HEAD", base.split("/", 1)[-1]):
        args.append("^" + base)
    rc, out = git(*args)
    return [_line(x, 200) for x in out.splitlines() if x.strip()] if rc == 0 else []


# ---- estimates from the cost ledger ---------------------------------------------------------------
def ledger_estimate(ref: str) -> dict | None:
    """The cost ledger's estimate for a work item (`work estimate`): {"usd", "pct"} medians, or None."""
    try:
        from . import _work_cost as WC
        from . import _work_estimate as WE
        parsed = WC.parse_ref(ref)
        if not parsed or not parsed[0]:
            return None
        repo = parsed[0]
        pool = WE.finished(WC.read_ledger())
        e = WE.estimate(pool, repo, None, rate())
    except Exception:  # noqa: BLE001 - no ledger estimate is fine
        return None
    if e.get("state") != "measured":
        return None
    return {"usd": round(e["usd"]["median"], 2), "pct": round(e["pct"]["median"], 2) if e.get("pct") else None}


# ---- tasks of a session ---------------------------------------------------------------------------
def open_tasks(project: str, sid: str | None = None, days_back: int = 7) -> list:
    """Task records still running (no done record), of one session (8-character prefix) or all, newest last."""
    since = (now() - _dt.timedelta(days=days_back)).strftime("%Y-%m-%d")
    recs, _ = load(project, since)
    done = {r.get("task") for r in recs if r.get("event") == "done"}
    out = [r for r in recs if r.get("event") == "task" and r["id"] not in done]
    if sid:
        out = [r for r in out if ((r.get("who") or {}).get("session") or "") == sid[:8]]
    return out


def find_task(project: str, task_id: str | None, sid: str | None) -> dict:
    if task_id:
        recs, _ = load(project)
        for r in recs:
            if r.get("event") in ("task", "planning") and r["id"].startswith(task_id):
                return r
        raise JournalError("no task %s in %s's journal" % (task_id, project))
    mine = open_tasks(project, sid)
    if not mine:
        raise JournalError("this session has no running task in %s's journal; give the task id (journal day shows "
                           "them)" % project)
    return mine[-1]


def session_prs(project: str, sid: str, since: str) -> list:
    recs, _ = load(project, since[:10])
    t0 = parse_iso(since)
    out = []
    for r in recs:
        if r.get("event") in ("pr", "merge") and ((r.get("who") or {}).get("session") or "") == sid[:8] \
                and isinstance(r.get("pr"), int) and (t0 is None or (parse_iso(r.get("at")) or t0) >= t0):
            out.append(r["pr"])
    return out


def finish_task(project: str, task: dict, text: str, sid: str, cwd: str | None = None, left_over: str = "",
                prs=(), by: str = "session", other=(), transcript: str | None = None) -> dict:
    end = now()
    actual = actual_for(task, end, sid, transcript)
    start = parse_iso(task.get("at")) or end
    commits = commits_since(cwd, start) if cwd else []
    allp = list(dict.fromkeys([int(p) for p in prs] + session_prs(project, sid, task.get("at") or iso(end))))
    w = who(sid, actual.pop("model", "") or "")
    return append({"event": "done", "project": project, "task": task["id"], "text": text, "left_over": left_over,
                   "commits": commits, "prs": allp, "actual": actual, "who": w, "by": by,
                   "other": list(other)}, at=end)


def item_closed(ref: str) -> list:
    """Write `item-closed` in every project with an open goal naming the item; returns those projects."""
    out = []
    for p in projects():
        recs, _ = load(p)
        if any(g["ref"] == ref for g in open_goals(fold(recs)["goals"])):
            append({"event": "item-closed", "project": p, "ref": ref, "by": "script", "who": who()})
            out.append(p)
    return out


# ---- the interim day files ------------------------------------------------------------------------
_H2 = re.compile(r"^##\s+(?:(~?\d{1,2}:\d{2})\s+)?(.*?)\s*$")
_KEY = re.compile(r"^-\s+([A-Za-z][A-Za-z /]*?)\s*:\s*(.*)$")
_DONE = re.compile(r"^-\s+done\b(.*?):\s+(.*)$|^-\s+done\b(.*?):\s*$", re.I)
_SUMMARY_KEYS = (("accomplished", "accomplished"), ("goals", "goals_open"), ("waiting", "waiting_on_owner"),
                 ("tomorrow", "tomorrow_first"))


def _ref_of(title: str) -> tuple:
    m = re.search(r"\(([^()]*#\d+[^()]*)\)\s*$", title)
    if not m:
        return title.strip(), None
    parts = [p.strip() for p in m.group(1).split(",") if p.strip()]
    ref = parts[0] if parts and _REF.match(parts[0]) else None
    if not ref:
        return title.strip(), None
    rest = title[:m.start()].rstrip()
    if parts[1:]:
        rest += " (%s)" % ", ".join(parts[1:])
    return rest, ref


def _key_name(k: str) -> str | None:
    k = k.strip().lower()
    if k.startswith("who"):
        return "who"
    if k.startswith("estimate"):
        return "estimate"
    if k.startswith("why"):
        return "why"
    if k.startswith("commit") or k.startswith("pull request"):
        return "commits"
    if k.startswith("actual"):
        return "actual"
    if k.startswith("left") or k.startswith("leftover"):
        return "left_over"
    return None


def parse_interim(text: str) -> dict:
    """An interim day file: {"heading", "intro", "entries": [{"time", "title", "ref", "kind", "fields": {...},
    "done_at", "items", "other"}], "summary": {...} or None}. Tolerant: an unknown line goes to `other`."""
    lines = text.replace("\r\n", "\n").split("\n")
    heading, intro, entries, summary = "", [], [], None
    cur, section, last = None, "top", None
    for raw in lines:
        line = raw.rstrip()
        if line.startswith("## "):
            m = _H2.match(line)
            title, ref = _ref_of(m.group(2) or "")
            cur = {"time": (m.group(1) or "").lstrip("~"), "title": title, "ref": ref, "fields": {}, "done_at": "",
                   "items": [], "other": [], "has_done": False}
            entries.append(cur)
            section, last = "entry", None
            continue
        if line.startswith("# "):
            if re.match(r"#\s+day summary", line, re.I):
                summary = {k: [] for _, k in _SUMMARY_KEYS}
                section, last, cur = "summary", None, None
            elif section == "top" and not heading:
                heading = line[2:].strip()
            continue
        if section == "top":
            if line.strip() or intro:
                intro.append(line.strip())
            continue
        if section == "summary":
            m = _KEY.match(line)
            if m:
                key = next((k for w, k in _SUMMARY_KEYS if m.group(1).strip().lower().startswith(w)), None)
                last = key
                if key and m.group(2).strip():
                    summary[key].append(m.group(2).strip())
                continue
            s = line.strip()
            if s and last:
                if re.match(r"^(?:[-*]|\d+[.)])\s+", s):
                    summary[last].append(re.sub(r"^(?:[-*]|\d+[.)])\s+", "", s))
                elif summary[last]:
                    summary[last][-1] += " " + s
            continue
        # an entry's body
        if cur is None or not line.strip():
            continue
        d = _DONE.match(line)
        if d:
            head = (d.group(1) if d.group(1) is not None else d.group(3)) or ""
            tm = re.search(r"~?(\d{1,2}:\d{2})", head)
            cur["done_at"] = tm.group(1) if tm else ""
            cur["has_done"] = "ongoing" not in head.lower()
            cur["fields"]["done"] = (d.group(2) or "").strip()
            last = "done"
            continue
        m = _KEY.match(line)
        if m and _key_name(m.group(1)):
            last = _key_name(m.group(1))
            cur["fields"][last] = m.group(2).strip()
            continue
        s = line.strip()
        if raw[:1] in (" ", "\t") and last and not re.match(r"^\d+[.)]\s+", s):
            cur["fields"][last] = (cur["fields"].get(last, "") + " " + s).strip()
            continue
        if re.match(r"^(?:\d+[.)]|[-*])\s+", s):
            cur["items"].append(s)
            last = None
            continue
        if last:
            cur["fields"][last] = (cur["fields"].get(last, "") + " " + s).strip()
        else:
            cur["other"].append(s)
    for e in entries:
        f = e["fields"]
        planning = e["title"].lower().startswith("planning") or (
            bool(e["items"]) and any(re.match(r"^\d+[.)]\s", x) for x in e["items"]) and not f.get("actual"))
        e["kind"] = "planning" if planning else ("task" if f else "note")
        if e["kind"] != "planning":
            e["other"] += e["items"]
            e["items"] = []
    return {"heading": heading, "intro": "\n".join(intro).strip(), "entries": entries, "summary": summary}


def _interim_records(project: str, date: str, parsed: dict) -> list:
    """The records an interim file stands for, each with an id from the file, position and what it holds."""
    out = []
    tz = now().tzinfo

    def at(hm: str) -> str:
        try:
            h, m = (int(x) for x in hm.split(":"))
            y, mo, dd = (int(x) for x in date.split("-"))
            return iso(_dt.datetime(y, mo, dd, min(h, 23), min(m, 59), tzinfo=tz))
        except (ValueError, AttributeError):
            y, mo, dd = (int(x) for x in date.split("-"))
            return iso(_dt.datetime(y, mo, dd, 0, 0, tzinfo=tz))

    base = ("interim", project, date)
    if parsed["heading"] or parsed["intro"]:
        out.append({"id": stable_id(*base, "day", parsed["heading"], parsed["intro"]), "event": "day",
                    "project": project, "at": at("00:00"), "title": parsed["heading"], "text": parsed["intro"],
                    "by": "import"})
    for i, e in enumerate(parsed["entries"], 1):
        f = e["fields"]
        start_id = stable_id(*base, i, "start")
        when = at(e["time"]) if e["time"] else at("00:00")
        rec = {"id": start_id, "project": project, "at": when, "title": e["title"], "ref": e["ref"],
               "who": {"text": _line(f.get("who"))} if f.get("who") else None, "why": f.get("why"), "by": "import",
               "imported": {"date": date, "position": i, "time": e["time"]}}
        if e["kind"] == "planning":
            rec.update(event="planning", items=e["items"], text=" ".join(e["other"]) or None)
        elif e["kind"] == "note":
            rec.update(event="note", text=" ".join(e["other"]) or None)
            out.append(rec)
            continue
        else:
            est = f.get("estimate")
            rec.update(event="task", estimate={"text": est, "minutes": parse_minutes(est), "usage": parse_usage(est),
                                               "basis": "session"} if est else None)
        out.append(rec)
        finished = e["has_done"] or bool(f.get("actual")) or (e["kind"] == "planning" and bool(f.get("done")))
        if e["kind"] == "note":
            finished = True
        if finished:
            act = f.get("actual")
            out.append({"id": stable_id(*base, i, "done"), "event": "done", "project": project,
                        "at": at(e["done_at"]) if e["done_at"] else when, "task": start_id,
                        "imported": {"date": date, "position": i, "time": e["done_at"]},
                        "text": f.get("done") or ("; ".join(e["other"]) if e["kind"] == "note" else ""),
                        "left_over": f.get("left_over"), "commits": f.get("commits"), "prs": prs_in(f.get("commits")),
                        "actual": {"text": act, "minutes": parse_minutes(act), "usage": parse_usage(act),
                                   "verdict": parse_verdict(act), "source": "written"} if act else None,
                        "other": e["other"] if e["kind"] != "note" else [], "by": "import"})
    s = parsed["summary"]
    if s and any(s.values()):
        out.append({"id": stable_id(*base, "summary", json.dumps(s, sort_keys=True)), "event": "summary",
                    "project": project, "at": at("23:59"), "by": "import", **s})
    return out


def import_interim(apply: bool = True, folder: str | None = None) -> dict:
    """Import every interim day file: {"files", "added", "skipped", "errors": [{project, date, error}]}. A record
    already in the journal (same id) is skipped, so a file read again adds only what changed: a new entry, or the
    done record of an entry finished since."""
    root = folder or interim_dir()
    out = {"files": 0, "added": 0, "skipped": 0, "errors": [], "projects": []}
    try:
        names = sorted(e.name for e in os.scandir(root) if e.is_dir() and _PROJECT.match(e.name))
    except OSError:
        return out
    for p in names:
        have = ids(p)
        try:
            files = sorted(n for n in os.listdir(os.path.join(root, p)) if n.endswith(".md") and _DATE.match(n[:-3]))
        except OSError:
            continue
        added = 0
        for n in files:
            date = n[:-3]
            out["files"] += 1
            try:
                with open(os.path.join(root, p, n), "rb") as fh:
                    text = fh.read().decode("utf-8")
            except UnicodeDecodeError:
                out["errors"].append({"project": p, "date": date, "error": "not UTF-8"})
                continue
            except OSError as e:
                out["errors"].append({"project": p, "date": date, "error": "cannot be read (%s)" % e.__class__.__name__})
                continue
            for rec in _interim_records(p, date, parse_interim(text)):
                if rec["id"] in have:
                    out["skipped"] += 1
                    continue
                if apply:
                    t = parse_iso(rec["at"])
                    rec = {k: v for k, v in rec.items() if v is not None}
                    _append_on(rec, date, t)
                    have.add(rec["id"])
                added += 1
        if added:
            out["projects"].append(p)
        out["added"] += added
    return out


def _append_on(rec: dict, date: str, t) -> dict:
    """append() into the file of `date` whatever the record's time says (an imported done time past midnight)."""
    rec = dict(rec)
    rec.setdefault("at", iso(t or now()))
    out = {"v": VERSION, "id": rec["id"], "at": rec["at"]}
    out.update({k: v for k, v in rec.items() if k not in ("v", "id", "at") and v not in (None, "", [], {})})
    out["project"] = check_project(out.get("project") or "")
    path = day_path(out["project"], date)
    C.ensure_dir(os.path.dirname(path))
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(out, ensure_ascii=False, sort_keys=True) + "\n")
    return out


# ---- the week, for the allocation view -------------------------------------------------------------
def week_totals(project: str, week_start: _dt.datetime) -> dict:
    """This week's tasks of one project: done count, estimated and actual minutes and plan percent, and the
    estimates of tasks still running."""
    recs, _ = load(project, week_start.strftime("%Y-%m-%d"))
    f = fold(recs)
    out = {"done": 0, "running": 0, "estimated_minutes": 0, "actual_minutes": 0, "estimated_pct": 0.0,
           "actual_pct": 0.0, "actual_usd": 0.0, "running_estimated_minutes": 0, "running_estimated_pct": 0.0}
    for e in f["entries"]:
        if e["kind"] != "task":
            continue
        est = e["estimate"] or {}
        est_pct = est.get("pct") if isinstance(est.get("pct"), (int, float)) else _pct_of(est.get("usage"))
        if e["status"] == "done":
            out["done"] += 1
            out["estimated_minutes"] += est.get("minutes") or 0
            out["estimated_pct"] += est_pct or 0.0
            a = e["actual"] or {}
            out["actual_minutes"] += a.get("minutes") or 0
            out["actual_pct"] += a.get("pct") or 0.0
            out["actual_usd"] += a.get("usd") or 0.0
        else:
            out["running"] += 1
            out["running_estimated_minutes"] += est.get("minutes") or 0
            out["running_estimated_pct"] += est_pct or 0.0
    for k in ("estimated_pct", "actual_pct", "actual_usd", "running_estimated_pct"):
        out[k] = round(out[k], 2)
    return out


def _pct_of(usage) -> float | None:
    """A written usage as a plan percent: "N%" itself; small, medium and large as the middle of their band."""
    if isinstance(usage, str) and usage.endswith("%"):
        try:
            return float(usage[:-1])
        except ValueError:
            return None
    return {"small": SMALL_PCT / 2, "medium": (SMALL_PCT + LARGE_PCT) / 2, "large": LARGE_PCT * 1.5}.get(usage)


# ---- the tick's state -------------------------------------------------------------------------------
def load_state() -> dict:
    try:
        with open(state_path(), encoding="utf-8") as fh:
            s = json.load(fh)
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(s: dict) -> None:
    C.ensure_dir(journal_dir())
    C.atomic_write(state_path(), json.dumps(s, indent=1, sort_keys=True))


def last_planning(project: str, days_back: int = 14) -> _dt.datetime | None:
    since = (now() - _dt.timedelta(days=days_back)).strftime("%Y-%m-%d")
    recs, _ = load(project, since)
    ts = [parse_iso(r.get("at")) for r in recs if r.get("event") == "planning"]
    ts = [t for t in ts if t]
    return max(ts) if ts else None


def recent_projects(days_back: int = 7) -> list:
    cut = (now() - _dt.timedelta(days=days_back)).strftime("%Y-%m-%d")
    return [p for p in projects() if any(d >= cut for d in dates(p))]


def planning_due(every_hours: float, candidates: list, clock=None) -> list:
    """The projects whose last planning record is older than `every_hours` (or that have none)."""
    t = clock() if clock else now()
    out = []
    for p in candidates:
        last = last_planning(p)
        if last is None or (t - last).total_seconds() >= every_hours * 3600:
            out.append(p)
    return out


def wrote_today(project: str, sid: str, date: str | None = None) -> bool:
    date = date or now().strftime("%Y-%m-%d")
    recs, _ = read_day(project, date)
    return any(((r.get("who") or {}).get("session") or "") == sid[:8] and r.get("by") != "script" for r in recs)
