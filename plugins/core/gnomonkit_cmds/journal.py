"""gnomonkit journal: what each session did, per project and day, with estimates and measured actuals.

    gnomonkit journal start TITLE --estimate 45m [--usage small|medium|large|N%] [--ref R] [--why W]
    gnomonkit journal done [TASK] --text "what changed" [--left-over "..."] [--pr N ...]
    gnomonkit journal note TEXT [--task TASK] [--ref R]
    gnomonkit journal goal open TEXT [--ref R]  |  goal met GOAL|--ref R [--text "..."]
    gnomonkit journal plan [--item "1. ..." ...]      no items: the planning inputs; with items: record them
    gnomonkit journal summary [--accomplished ...] [--goal ...] [--waiting ...] [--next ...]
    gnomonkit journal day [--date D] [--json]  |  goals [--json]  |  feed [--days N] [--json]
    gnomonkit journal accomplished [--days N] [--json]   the major things done, by day and project
    gnomonkit journal import [--dry-run]           the interim Markdown day files under the dispatch folder
    gnomonkit journal record EVENT ...             the script's own records (dispatch and the tick call it)
    gnomonkit journal tick [--json]                import, planning due, who wrote today (the tick calls it)

Every command works on the project of the current folder (a worktree writes to its project) unless --project
names one. A task's estimate is written before it starts; its actual is measured at `done` from the session's own
transcript (time, and plan usage as API-equivalent dollars and percent of the 7-day window), with the commits made
on the branch since the start and the pull requests recorded for the session. docs/JOURNAL.md is the guide.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys

from . import _common as C
from . import _journal as J


def register(sub) -> None:
    p = sub.add_parser("journal", help="what each session did today: tasks with estimates and actuals, notes, goals, "
                                       "planning, the day summary and the feed", description=__doc__.split("\n\n")[0])
    js = p.add_subparsers(dest="journal_cmd", metavar="<start|done|note|goal|plan|summary|day|goals|feed|import|"
                                                       "record|tick>")

    def proj(q):
        q.add_argument("--project", default="", help="the project folder name (default: this folder's project)")
        q.add_argument("--json", action="store_true", help="machine-readable output")

    q = js.add_parser("start", help="a task starts: its title and the estimate made now, before the work")
    q.add_argument("title")
    q.add_argument("--estimate", required=True, help="time it should take: 45m, 1h30m, 2h, 90")
    q.add_argument("--usage", default="", help="plan usage it should take: small, medium, large or a percent (N%%)")
    q.add_argument("--ref", default="", help="the work item, owner/name#N")
    q.add_argument("--why", default="", help="which goal or priority it serves, one line")
    proj(q)
    q.set_defaults(func=cmd_start)

    q = js.add_parser("done", help="a task is finished: what changed; time and usage are measured")
    q.add_argument("task", nargs="?", default="", help="the task id (default: this session's newest running task)")
    q.add_argument("--text", required=True, help="what changed for the user, one or two lines")
    q.add_argument("--left-over", default="", help="what is still open, or nothing")
    q.add_argument("--pr", type=int, action="append", default=[], help="a pull request number (repeat)")
    proj(q)
    q.set_defaults(func=cmd_done)

    q = js.add_parser("note", help="a note: something worth knowing that is not a task")
    q.add_argument("text")
    q.add_argument("--task", default="", help="attach it to a task")
    q.add_argument("--ref", default="")
    proj(q)
    q.set_defaults(func=cmd_note)

    q = js.add_parser("goal", help="open a goal, or mark one met")
    q.add_argument("action", choices=("open", "met"))
    q.add_argument("text", nargs="?", default="", help="open: the goal; met: the goal's id (or use --ref)")
    q.add_argument("--ref", default="", help="the work item the goal is about")
    q.add_argument("--text", dest="note", default="", help="met: how it was met")
    proj(q)
    q.set_defaults(func=cmd_goal)

    q = js.add_parser("plan", help="the planning pass: without --item, what to plan from; with --item, record the "
                                   "ordered list")
    q.add_argument("--item", action="append", default=[], help="one line of the ordered list (repeat, in order)")
    q.add_argument("--title", default="Planning")
    q.add_argument("--text", default="", help="one line: what the order rests on")
    proj(q)
    q.set_defaults(func=cmd_plan)

    q = js.add_parser("summary", help="the day summary (the script builds one when none is written)")
    for opt, h in (("--accomplished", "what was accomplished, most valuable first"),
                   ("--goal", "a goal still open, with its item and what blocks it"),
                   ("--waiting", "a step waiting on the owner, with its item"),
                   ("--next", "a first task for the next day, with its estimate")):
        q.add_argument(opt, action="append", default=[], help=h + " (repeat)")
    proj(q)
    q.set_defaults(func=cmd_summary)

    q = js.add_parser("day", help="read a project's day back: entries, commits, pull requests, the summary")
    q.add_argument("--date", default="", help="YYYY-MM-DD (default: today)")
    proj(q)
    q.set_defaults(func=cmd_day)

    q = js.add_parser("goals", help="the project's open goals")
    proj(q)
    q.set_defaults(func=cmd_goals)

    q = js.add_parser("feed", help="the feed (the board's /journal.json): days, projects, entries, summaries")
    q.add_argument("--days", type=int, default=J.DEFAULT_DAYS, help="the newest N dates with any entry (1 to 60)")
    q.add_argument("--only", action="append", default=[], help="only this project (repeat)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_feed)

    q = js.add_parser("accomplished", help="the major things completed, newest first, by day and project (routine "
                                           "work counted); also writes the file the board and portal read")
    q.add_argument("--days", type=int, default=7, help="how many days back (1 to 31)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_accomplished)

    q = js.add_parser("import", help="import the interim day files (dispatch/journal/<project>/<date>.md)")
    q.add_argument("--dry-run", action="store_true")
    q.add_argument("--from", dest="folder", default="", help=argparse.SUPPRESS)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_import)

    q = js.add_parser("record", help="a record the script writes (dispatch and the tick): merge, pr, spawn, finish, "
                                     "handoff, reply")
    q.add_argument("event", choices=("merge", "pr", "spawn", "finish", "handoff", "reply"))
    q.add_argument("--session", default="", help="the session the record is about (default: this one)")
    q.add_argument("--pr", type=int, default=None)
    q.add_argument("--ref", default="")
    q.add_argument("--name", default="")
    q.add_argument("--title", default="")
    q.add_argument("--from", dest="old", default="")
    q.add_argument("--to", dest="new", default="")
    q.add_argument("--entry", default="", help="reply: the entry id it answers")
    q.add_argument("--date", default="", help="reply: the day it answers")
    q.add_argument("--answer", default="", help="reply: the answer's id in the answer queue")
    q.add_argument("--text-file", default="", help="reply: a file holding the owner's words")
    q.add_argument("--cwd", default="", help="finish: the sub's folder, for its commits")
    proj(q)
    q.set_defaults(func=cmd_record)

    q = js.add_parser("tick", help="for the tick: import the interim files, the projects due a planning pass, and "
                                   "which sessions wrote today")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_tick)
    p.set_defaults(func=lambda a: (p.print_help(), 0)[1])


# ---- helpers ------------------------------------------------------------------------------------
def _project(args) -> str:
    return J.check_project(args.project or J.project_of(os.getcwd()))


def _out(args, data, text: str) -> int:
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    else:
        print(text)
    return 0


def _usage(raw: str) -> str | None:
    raw = (raw or "").strip().lower()
    if not raw:
        return None
    u = J.parse_usage(raw)
    if u is None:
        raise J.JournalError("--usage takes small, medium, large or a percent such as 1.5%")
    return u


def setting_number(key: str, default: float) -> float:
    v, _ = C.setting(key)
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ---- the session's commands -----------------------------------------------------------------------
def cmd_start(args) -> int:
    project = _project(args)
    minutes = J.parse_minutes(args.estimate, bare_minutes=True)
    if minutes is None or minutes <= 0:
        raise J.JournalError("--estimate takes a time such as 45m, 1h30m or 2h (the estimate is made before the "
                             "work starts)")
    usage = _usage(args.usage)
    est = {"text": args.estimate + (", " + usage if usage else ""), "minutes": minutes, "usage": usage,
           "basis": "session"}
    if args.ref:
        led = J.ledger_estimate(args.ref)
        if led:
            est.update(usd=led["usd"], pct=led["pct"], ledger=True)
            if usage is None and led.get("pct") is not None:
                est["usage"] = "%s%%" % J._num(round(led["pct"], 2))
                est["basis"] = "ledger"
    rec = J.append({"event": "task", "project": project, "title": args.title, "ref": args.ref or None,
                    "why": args.why, "estimate": est, "who": J.who(), "by": "session"})
    return _out(args, rec, "task %s started in %s's journal (estimate %s); finish it with `gnomonkit journal done "
                           "--text \"...\"`" % (rec["id"], project, est["text"]))


def cmd_done(args) -> int:
    project = _project(args)
    sid = J.session_id()
    task = J.find_task(project, args.task or None, sid)
    rec = J.finish_task(project, task, args.text, sid, os.getcwd(), args.left_over, args.pr)
    _refresh_accomplished()
    a = rec.get("actual") or {}
    return _out(args, rec, "task %s done: %s; %d commit(s), pull requests %s" % (
        task["id"], a.get("text") or "?", len(rec.get("commits") or []),
        ", ".join("#%d" % n for n in rec.get("prs") or []) or "none"))


def cmd_note(args) -> int:
    project = _project(args)
    rec = J.append({"event": "note", "project": project, "text": args.text, "task": args.task or None,
                    "ref": args.ref or None, "who": J.who(), "by": "session"})
    return _out(args, rec, "noted in %s's journal (%s)" % (project, rec["id"]))


def cmd_goal(args) -> int:
    project = _project(args)
    if args.action == "open":
        if not args.text.strip():
            raise J.JournalError("goal open takes the goal's text")
        rec = J.append({"event": "goal", "project": project, "text": args.text, "ref": args.ref or None,
                        "who": J.who(), "by": "session"})
        return _out(args, rec, "goal %s opened in %s's journal" % (rec["id"], project))
    recs, _ = J.load(project)
    goals = J.open_goals(J.fold(recs)["goals"])
    hit = [g for g in goals if (args.text and g["id"].startswith(args.text)) or (args.ref and g["ref"] == args.ref)]
    if not hit:
        raise J.JournalError("no open goal matches; `gnomonkit journal goals` lists them with their ids")
    out = [J.append({"event": "goal-met", "project": project, "goal": g["id"], "text": args.note, "who": J.who(),
                     "by": "session"}) for g in hit]
    return _out(args, out, "goal%s met: %s" % ("s" if len(hit) > 1 else "", "; ".join(g["text"] for g in hit)))


def planning_inputs(project: str) -> dict:
    """What a planning pass reads: open goals, running tasks, yesterday's next tasks, the share and the week."""
    recs, _ = J.load(project)
    f = J.fold(recs)
    today = J.now().strftime("%Y-%m-%d")
    running = [e for e in f["entries"] if e["kind"] == "task" and e["status"] == "running"]
    days = sorted({e["_date"] for e in f["entries"] if e["_date"] < today})
    last = days[-1] if days else None
    prev = J.day_summary(last, [e for e in f["entries"] if e["_date"] == last], f["goals"], f["summaries"]) \
        if last else None
    week_start = J.now() - _dt.timedelta(days=J.now().weekday())
    week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)
    return {"project": project, "goals_open": J.open_goals(f["goals"]),
            "running": [{"task": e["task"], "title": e["title"], "ref": e["ref"], "estimate": e["estimate"]}
                        for e in running],
            "previous_day": last, "previous_next": (prev or {}).get("tomorrow_first") or [],
            "usage_share": J.usage_shares().get(project), "week": J.week_totals(project, week_start),
            "last_planning": J.iso(J.last_planning(project)) if J.last_planning(project) else None}


def cmd_plan(args) -> int:
    project = _project(args)
    if not args.item:
        info = planning_inputs(project)
        if args.json:
            return _out(args, info, "")
        w = info["week"]
        lines = ["Planning inputs for %s" % project,
                 "Usage share: %s" % ((info["usage_share"] or {}).get("text") or "none set"),
                 "This week: %d done (estimated %s, took %s; %.2f%% estimated, %.2f%% used); %d running (%s "
                 "estimated)" % (w["done"], J.minutes_text(w["estimated_minutes"]), J.minutes_text(w["actual_minutes"]),
                                 w["estimated_pct"], w["actual_pct"], w["running"],
                                 J.minutes_text(w["running_estimated_minutes"])),
                 "Open goals:"] + ["  - %s%s  [%s]" % (g["text"], " (%s)" % g["ref"] if g["ref"] else "", g["id"])
                                   for g in info["goals_open"]] + (["  (none)"] if not info["goals_open"] else [])
        lines += ["Running tasks:"] + ["  - %s (%s)" % (r["title"], r["task"]) for r in info["running"]] \
            + (["  (none)"] if not info["running"] else [])
        if info["previous_next"]:
            lines += ["Next on %s:" % info["previous_day"]] + ["  - " + x for x in info["previous_next"]]
        lines.append("Record the ordered list: gnomonkit journal plan --item \"1. ... (estimate)\" --item \"2. ...\"")
        print("\n".join(lines))
        return 0
    rec = J.append({"event": "planning", "project": project, "title": args.title, "items": args.item,
                    "text": args.text, "who": J.who(), "by": "session"})
    return _out(args, rec, "planning recorded in %s's journal: %d item(s)" % (project, len(args.item)))


def cmd_summary(args) -> int:
    project = _project(args)
    rec = J.append({"event": "summary", "project": project, "accomplished": args.accomplished,
                    "goals_open": args.goal, "waiting_on_owner": args.waiting, "tomorrow_first": args.next,
                    "who": J.who(), "by": "session"})
    return _out(args, rec, "day summary written for %s" % project)


# ---- reading ---------------------------------------------------------------------------------------
def day_view(project: str, date: str) -> dict:
    per, f, errs = J.project_days(project)
    ents = per.get(date) or []
    pub = [J._public(e, "%s/%s/%d" % (project, date, i)) for i, e in enumerate(ents, 1)]
    return {"project": project, "date": date, "entries": pub, "totals": J.totals(ents),
            "day_summary": J.day_summary(date, ents, f["goals"], f["summaries"]),
            "goals_open": J.open_goals(f["goals"], date), "judge_cost": J.judge_cost(date),
            "replies": [{"at": r.get("at"), "entry": r.get("entry"), "answer": r.get("answer"), "text": r.get("text")}
                        for r in f["replies"] if r["_date"] == date],
            "errors": [{"date": d, "error": e} for d, e in errs]}


def day_text(v: dict) -> str:
    out = ["%s, %s: %d entries (%d done, %d running), %d pull requests; estimated %s, took %s" % (
        v["project"], v["date"], v["totals"]["entries"], v["totals"]["done"], v["totals"]["running"],
        v["totals"]["pull_requests"], J.minutes_text(v["totals"]["estimated_minutes"]),
        J.minutes_text(v["totals"]["actual_minutes"]))]
    if v.get("judge_cost"):
        out.append(v["judge_cost"]["text"])
    for e in v["entries"]:
        out.append("")
        out.append("%s  %s%s  [%s, %s]" % (e["time"] or "--:--", e["title"], "  (%s)" % e["ref"] if e["ref"] else "",
                                           e["status"], e["id"]))
        if e["who"]:
            out.append("  who: " + e["who"])
        if e["estimate"]:
            out.append("  estimate: " + (e["estimate"]["text"] or "?"))
        if e["why"]:
            out.append("  why: " + e["why"])
        if e["done"]:
            out.append("  done %s: %s" % (e["done"]["at"], e["done"]["text"]))
        if e["pull_requests"] or e["commits"]:
            out.append("  commits / pull requests: %s%s" % (
                ", ".join("#%d" % n for n in e["pull_requests"]) + ("; " if e["pull_requests"] and e["commits"] else ""),
                e["commits"]))
        if e["actual"]:
            out.append("  actual: " + (e["actual"]["text"] or "?"))
        if e["left_over"]:
            out.append("  left over: " + e["left_over"])
        for x in e["items"]:
            out.append("  " + x)
        for x in e["other"]:
            out.append("  - " + x)
    s = v["day_summary"]
    if s:
        out += ["", "Day summary (%s)" % ("written" if s.get("source") == "session" else "built by the script")]
        for k, label in (("accomplished", "accomplished"), ("goals_open", "goals still open"),
                         ("waiting_on_owner", "waiting on the owner"), ("tomorrow_first", "next first")):
            if s.get(k):
                out.append("  %s:" % label)
                out += ["    - " + x for x in s[k]]
    if v["replies"]:
        out += ["", "The owner replied %d time(s) this day (answer queue ids: %s)" % (
            len(v["replies"]), ", ".join(str(r.get("answer") or "?") for r in v["replies"]))]
    return "\n".join(out)


def cmd_day(args) -> int:
    project = _project(args)
    date = args.date or J.now().strftime("%Y-%m-%d")
    v = day_view(project, date)
    return _out(args, v, day_text(v))


def cmd_goals(args) -> int:
    project = _project(args)
    recs, _ = J.load(project)
    goals = J.open_goals(J.fold(recs)["goals"])
    return _out(args, goals, "\n".join("%s  %s%s  (opened %s)" % (g["id"], g["text"], " (%s)" % g["ref"]
                                                                  if g["ref"] else "", g["opened"]) for g in goals)
                or "no open goals in %s's journal" % project)


def cmd_feed(args) -> int:
    data = J.feed(args.days, args.only or None)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, default=str))
        return 0
    for d in data["days"]:
        t = d["totals"]
        print("%s: %d entries, %d done, %d running, %d pull requests; estimated %s, took %s" % (
            d["date"], t["entries"], t["done"], t["running"], t["pull_requests"],
            J.minutes_text(t["estimated_minutes"]), J.minutes_text(t["actual_minutes"])))
        if d.get("judge_cost"):
            print("  " + d["judge_cost"]["text"])
        for p in d["projects"]:
            print("  %s: %d entries" % (p["project"], p["totals"]["entries"]))
    if not data["days"]:
        print("the journal is empty")
    return 0


def cmd_import(args) -> int:
    res = J.import_interim(apply=not args.dry_run, folder=args.folder or None)
    return _out(args, res, "%s %d record(s) from %d interim file(s)%s" % (
        "would import" if args.dry_run else "imported", res["added"], res["files"],
        "; " + "; ".join("%s %s: %s" % (e["project"], e["date"], e["error"]) for e in res["errors"])
        if res["errors"] else ""))


# ---- the script's records --------------------------------------------------------------------------
def cmd_record(args) -> int:
    project = _project(args)
    sid = args.session or J.session_id()
    w = J.who(sid)
    base = {"project": project, "who": w, "by": "script"}
    if args.event in ("merge", "pr"):
        if args.pr is None:
            raise J.JournalError("%s takes --pr N" % args.event)
        mine = J.open_tasks(project, sid) if sid else []
        rec = J.append(dict(base, event=args.event, pr=args.pr, title=args.title, ref=args.ref or None,
                            task=mine[-1]["id"] if mine else None))
        return _out(args, rec, "recorded %s of pull request #%d in %s's journal" % (args.event, args.pr, project))
    if args.event == "spawn":
        rec = J.append(dict(base, event="spawn", name=args.name, ref=args.ref or None, title=args.title))
        return _out(args, rec, "recorded the start of %s" % (args.name or "a session"))
    if args.event == "handoff":
        rec = J.append(dict(base, event="handoff", **{"from": args.old, "to": args.new}))
        return _out(args, rec, "recorded the handoff")
    if args.event == "finish":
        # The sub reported done: every task it left running is closed with its measured actual, then the finish.
        closed = []
        for t in J.open_tasks(project, sid) if sid else []:
            closed.append(J.finish_task(project, t, "closed when the session reported done", sid,
                                        args.cwd or None, "", [args.pr] if args.pr else [], by="script"))
        rec = J.append(dict(base, event="finish", name=args.name or J.session_name(sid), pr=args.pr))
        return _out(args, {"finish": rec, "closed": closed}, "recorded that %s reported done (%d running task(s) "
                    "closed)" % (rec.get("name") or "the session", len(closed)))
    # reply: the owner's words, from the board's child (the answer itself went through the answer queue)
    text = ""
    if args.text_file:
        try:
            with open(args.text_file, encoding="utf-8") as fh:
                text = fh.read()[:4000]
        except OSError as e:
            raise J.JournalError("the reply's text file cannot be read (%s)" % e.__class__.__name__) from None
    rec = J.append({"event": "reply", "project": project, "entry": args.entry or None, "date": args.date or None,
                    "answer": args.answer or None, "text": text, "by": "script", "who": {"name": "the owner"}})
    return _out(args, rec, "recorded the owner's reply in %s's journal" % project)


def cmd_accomplished(args) -> int:
    from . import _accomplished as A
    v = A.write(args.days)
    return _out(args, v, A.text(v))


def _refresh_accomplished() -> None:
    """Rewrite the accomplishments file the board and portal read; a failure never stops the journal."""
    try:
        from . import _accomplished as A
        A.write()
    except Exception:  # noqa: BLE001 - a convenience file; `journal accomplished` says what is wrong
        pass


def cmd_tick(args) -> int:
    imp = J.import_interim(apply=True)
    _refresh_accomplished()
    every = setting_number("journal.planning_every_hours", 24.0)
    cands = sorted(set(J.usage_shares()) | set(J.recent_projects(7)), key=str.lower)
    due = J.planning_due(every, cands) if every > 0 else []
    today = J.now().strftime("%Y-%m-%d")
    writers = {}
    for p in J.projects():
        recs, _ = J.read_day(p, today)
        ws = sorted({(r.get("who") or {}).get("session") for r in recs
                     if isinstance(r.get("who"), dict) and r.get("by") not in ("script", "import")} - {None, ""})
        if ws:
            writers[p] = ws
    out = {"imported": imp["added"], "import_errors": imp["errors"], "planning_due": due,
           "planning_every_hours": every, "silent_hours": setting_number("journal.silent_hours", 3.0),
           "date": today, "writers": writers}
    return _out(args, out, "imported %d; planning due: %s" % (imp["added"], ", ".join(due) or "none"))
