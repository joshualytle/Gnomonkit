"""gnomonkit orch: the orchestrator's work log, one line per thread it owes something on.

    gnomonkit orch add WHAT [--ball B] [--next TEXT] [--check 2h|HH:MM|ISO] [--link owner/name#N]
    gnomonkit orch list [--all | --overdue] [--md] [--json]
    gnomonkit orch note ID [TEXT] [--ball B] [--next TEXT] [--check WHEN] [--link L]
    gnomonkit orch close ID --proof "what shows it is done"
    gnomonkit orch due [--all-projects] [--json]       open lines past their check (the tick calls it)
    gnomonkit orch import FILE [--apply]               a hand-kept Markdown table (dry run without --apply)

A line is added in the same turn a thread starts: an ask from the user, a relay owed, a follow-up promised,
something noticed and not yet filed. Real work also gets a work item; the line links to it. The log belongs to
a project's primary (the orchestrator's above all): a sub-session is refused `add`. Every command works on the
project of the current folder unless --project names one. docs/ORCH-LOG.md is the guide.
"""
from __future__ import annotations

import json
import os

from . import _common as C
from . import _journal as J
from . import _orchlog as L


def register(sub) -> None:
    p = sub.add_parser("orch", help="the orchestrator's work log: threads it owes something on, with the next check",
                       description=__doc__.split("\n\n")[0])
    os_ = p.add_subparsers(dest="orch_cmd", metavar="<add|list|note|close|due|import>")

    def proj(q):
        q.add_argument("--project", default="", help="the project folder name (default: this folder's project)")
        q.add_argument("--json", action="store_true", help="machine-readable output")

    q = os_.add_parser("add", help="a thread starts: what it is, who has the ball, when to look again")
    q.add_argument("what")
    q.add_argument("--ball", default="", help="who has the ball: me, the user, a session's name, nobody")
    q.add_argument("--next", default="", dest="next_step", help="the next step, a few words")
    q.add_argument("--check", default="", help="when to look again: 30m, 2h, 1d, HH:MM or an ISO time "
                                               "(default: the orch.check_hours setting)")
    q.add_argument("--link", default="", help="the work item (owner/name#N) or other reference")
    proj(q)
    q.set_defaults(func=cmd_add)

    q = os_.add_parser("list", help="the open lines, newest first (--all adds the closed ones)")
    q.add_argument("--all", action="store_true", help="the closed lines too")
    q.add_argument("--overdue", action="store_true", help="only lines past their check")
    q.add_argument("--md", action="store_true", help="as Markdown tables")
    proj(q)
    q.set_defaults(func=cmd_list)

    q = os_.add_parser("note", help="progress on a line; any of --ball/--next/--check/--link replaces the old value")
    q.add_argument("id")
    q.add_argument("text", nargs="?", default="")
    q.add_argument("--ball", default="")
    q.add_argument("--next", default="", dest="next_step")
    q.add_argument("--check", default="")
    q.add_argument("--link", default="")
    proj(q)
    q.set_defaults(func=cmd_note)

    q = os_.add_parser("close", help="a thread is done: the proof (a merged PR, a closed item, a check that passed)")
    q.add_argument("id")
    q.add_argument("--proof", required=True)
    proj(q)
    q.set_defaults(func=cmd_close)

    q = os_.add_parser("due", help="open lines past their check (the dispatch tick calls it)")
    q.add_argument("--all-projects", action="store_true", help="every project that keeps a log")
    proj(q)
    q.set_defaults(func=cmd_due)

    q = os_.add_parser("import", help="import a hand-kept Markdown log (tables with id/opened/what/ball/next/link and "
                                      "id/closed/what/proof); a dry run unless --apply")
    q.add_argument("file")
    q.add_argument("--apply", action="store_true")
    proj(q)
    q.set_defaults(func=cmd_import)

    p.set_defaults(func=cmd_list, all=False, overdue=False, md=False, project="", json=False)   # bare `orch`


def _project(args) -> str:
    return J.check_project(args.project or J.project_of(os.getcwd()))


def _out(args, data, text: str) -> int:
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=1, default=str))
    else:
        print(text)
    return 0


def _line_text(x: dict) -> str:
    bits = [x["id"], x["what"]]
    tail = []
    if x.get("ball"):
        tail.append("ball: " + x["ball"])
    if x.get("next"):
        tail.append("next: " + x["next"])
    if x.get("check") and not x.get("closed"):
        tail.append(("OVERDUE since " if L.is_overdue(x) else "check ") + L._short(x["check"]))
    if x.get("link"):
        tail.append(x["link"])
    if x.get("closed"):
        tail.append("closed %s: %s" % (L._short(x["closed"]), x.get("proof") or ""))
    return "  %s  %s%s" % (bits[0], bits[1], ("\n      " + "; ".join(tail)) if tail else "")


def cmd_add(args) -> int:
    project = _project(args)
    L.require_not_sub(J.session_id(), "add a line")
    rec = L.add(project, args.what, args.ball, args.next_step, args.check, args.link)
    return _out(args, rec, "added %s to %s's work log (check %s)" % (rec["id"], project, L._short(rec.get("check")) or "none"))


def cmd_list(args) -> int:
    project = _project(args)
    ls = L.lines(project)
    if args.md:
        print(L.to_markdown(ls, project), end="")
        return 0
    shown = [x for x in ls if args.all or not x.get("closed")]
    if args.overdue:
        shown = [x for x in shown if L.is_overdue(x)]
    shown.reverse()
    s = L.summary(project)
    head = "%s's work log: %d open, %d overdue, %d closed (%s)" % (project, s["open"], s["overdue"], s["closed"],
                                                                     s["path"])
    return _out(args, {"summary": s, "lines": shown},
                head + ("\n" + "\n".join(_line_text(x) for x in shown) if shown else "\n  (nothing to show)"))


def cmd_note(args) -> int:
    project = _project(args)
    L.require_not_sub(J.session_id(), "note on a line")
    rec = L.note(project, args.id, args.text, args.ball, args.next_step, args.check, args.link)
    return _out(args, rec, "noted on %s" % rec["id"])


def cmd_close(args) -> int:
    project = _project(args)
    L.require_not_sub(J.session_id(), "close a line")
    rec = L.close(project, args.id, args.proof)
    return _out(args, rec, "closed %s" % rec["id"])


def cmd_due(args) -> int:
    ps = None if args.all_projects else [_project(args)]
    d = L.due(ps)
    return _out(args, {"due": d}, "\n".join("%s %s" % (x["project"], _line_text(x).strip()) for x in d)
                or "no work-log line is past its check")


def cmd_import(args) -> int:
    project = _project(args)
    if args.apply:
        L.require_not_sub(J.session_id(), "import lines")
    try:
        with open(args.file, encoding="utf-8-sig", errors="replace") as fh:
            text = fh.read()
    except OSError as e:
        raise L.OrchLogError("cannot read %s (%s)" % (args.file, e.__class__.__name__)) from None
    r = L.import_rows(project, L.parse_markdown(text), args.apply)
    verb = "imported" if args.apply else "would import (dry run; --apply to write)"
    skipped = ("; %d row(s) skipped because their cell count differs from the header's (a | inside a cell? write "
               "it as \\|)" % r["misaligned"]) if r.get("misaligned") else ""
    return _out(args, r, "%s %d line(s) into %s's work log: %d open, %d closed; %d already there%s" % (
        verb, r["added"], project, r["open"], r["closed"], r["skipped"], skipped))
