"""gnomonkit usage: each project's share of the weekly usage budget, and what it has used.

    gnomonkit usage [show] [--json]            budget, week, each project's share, use and state
    gnomonkit usage budget AMOUNT usd|tokens|plan   set the weekly budget
    gnomonkit usage allow FOLDER PERCENT        set a project's share; PERCENT `none` removes it
    gnomonkit usage lift FOLDER                 let FOLDER go past its share for the rest of this week
    gnomonkit usage ceiling FOLDER|all PERCENT  the plan percent where FOLDER's (or every project's) work stops;
                                                PERCENT `none` removes it
        each of the four: the owner's board or terminal, or the orchestrator with --order "<the owner's words>"
    gnomonkit usage undo ID                     put back the value a logged change replaced (the owner's)
    gnomonkit usage seen ID|all                 stop flagging a loosening the orchestrator made (the owner's)

A ceiling is a percent of the plan's 7-day window. The interjector's usage watch (`dispatch.py usage-watch`)
reads the ceilings and messages each project's running primary: a warning a few points before
(`[ceilings] warn_points`, default 5) and a stop order at the ceiling. A project with its own ceiling and
`all` stops at the lower one.

The file is ~/.gnomonkit/usage-allocation.toml (GNOMONKIT_HOME moves it). The core hook usage_allocation.py
warns at 80% of a project's share and stops new prompts there at 100%; projects with no share are not
limited. Use is counted from the transcripts per UTC ISO week, in API-equivalent dollars or tokens; or,
with unit `plan`, as a percent of the plan's 7-day limit, read from the plan's meter (a Claude Code mod
saves it to ~/.gnomonkit/plan-meter.json) and shared out by each project's part of the use counted in that window.
Where there is no reading, a plan budget is estimated from the transcripts at the last reading's rate.

`budget`, `allow`, `lift` and `ceiling` change the file for three callers: the owner's phone board (its
token), the owner at a terminal (stdin and stdout a terminal, and the word shown on screen typed), and the
session holding the orchestrator role, carrying out the owner's order. That role is the primary session of the
orchestrator project (gk_usage.orchestrator_project: the project picked on the board, else the one project the
orchestration grants let start and message other projects' sessions; both are files only the owner writes),
found by role and folder in session-dispatch's records, so a replaced primary keeps it. It needs no step from
the owner; the board switch "The orchestrator may change usage limits on my order" turns it off. The
orchestrator must quote the owner's words with `--order "..."`, and may then set, lower, raise or remove any
limit. Which session runs the command comes from process ancestry (gk_grants.caller): the nearest ancestor
the runtime's session list names, matched by pid and start time; the session variables are hints only, and one
that disagrees with the ancestry refuses the call. A process with a Claude ancestor is never the terminal. Every other session (a sub, another project's primary) gets exit 2 and a
refusal that names the orchestrator. The core guard hook blocks agents from editing the file.

Each change keeps the previous file as usage-allocation.toml.bak and is logged to ~/.gnomonkit/usage/audit.jsonl
with an id, the old and new value, who asked and, for the orchestrator, its session, the owner's words and
whether the change loosened a limit. The board shows each change with Undo (`usage undo ID`) and flags it,
a loosening in its own words, until the owner marks it seen (`usage seen ID|all`); both are the owner's.
`show` only reads.
"""
from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import sys
import time
import uuid

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_grants as G  # noqa: E402
import gk_usage as U  # noqa: E402

HEADER = ("Gnomonkit usage allocation: each project's share of a weekly usage budget.\n"
          "Change it on the board, or have the orchestrator change it on your order.\n"
          "Comments are not kept; the previous version is saved beside this file as usage-allocation.toml.bak.")
LAYOUT = [("", ["version"]), ("budget", ["weekly", "unit"]), ("project", ["folder", "share"]),
          ("lift", ["folder", "week"]), ("ceilings", ["all", "warn_points"]), ("ceiling", ["folder", "at"])]
LIMIT_CMDS = ("budget", "allow", "lift", "ceiling")


def cmd_breakdown(args) -> int:
    """`usage breakdown`: per project, role and wake source, from the transcripts (_usage_breakdown.py)."""
    from gnomonkit_cmds import _usage_breakdown as UB
    if args.days <= 0:
        print("--days needs a number above 0")
        return 2
    rep = UB.run(args.days)
    if args.project:
        rep["projects"] = [x for x in rep["projects"] if x["project"].lower() == args.project.lower()]
    print(json.dumps(rep, indent=1) if args.json else UB.text(rep, args.days, args.top))
    return 0


def register(sub) -> None:
    p = sub.add_parser("usage", help="per-project shares of the weekly usage budget, and what each has used",
                       description=__doc__.split("\n\n")[0])
    us = p.add_subparsers(dest="usage_cmd", metavar="<show|breakdown|budget|allow|lift|ceiling|undo|seen>")
    q = us.add_parser("show", help="budget, week, each project's share, use and state (reads only)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_show)
    q = us.add_parser("breakdown", help="where the use went (reads only, from the transcripts): per project, per "
                      "session role (primary, sub, subagent) and per wake source (owner, tick, notification, relayed "
                      "message), with turns, cache-read share and average context")
    q.add_argument("--days", type=float, default=7.0, help="how far back (7)")
    q.add_argument("--project", default="", help="only this project (its folder name)")
    q.add_argument("--top", type=int, default=0, help="only the N projects that used most")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_breakdown)
    made = {}
    q = made["budget"] = us.add_parser("budget", help="set the weekly budget")
    q.add_argument("amount", type=float)
    q.add_argument("unit", choices=U.UNITS)
    q.set_defaults(func=cmd_budget)
    q = made["allow"] = us.add_parser("allow", help="set a project's share in percent; `none` removes it")
    q.add_argument("folder")
    q.add_argument("percent")
    q.set_defaults(func=cmd_allow)
    q = made["lift"] = us.add_parser("lift", help="let a project go past its share for the rest of this week")
    q.add_argument("folder")
    q.set_defaults(func=cmd_lift)
    q = made["ceiling"] = us.add_parser(
        "ceiling", help="the plan percent (7-day window) where a project's work stops, or `all` for every "
        "project; `none` removes it. The interjector's usage watch warns before it and sends the project's "
        "primary a stop order at it")
    q.add_argument("folder", help="a project folder, or `all`")
    q.add_argument("percent")
    q.set_defaults(func=cmd_ceiling)
    for name in LIMIT_CMDS:
        made[name].add_argument("--order", default="", help="the owner's words this change carries out (required "
                                "for the orchestrator session; logged with the change)")
        made[name].add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q = us.add_parser("undo", help="put back the value a logged limit change replaced (the owner's, on the "
                      "board)")
    q.add_argument("id", help="the change's id, as the board and the usage log show it")
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q.set_defaults(func=cmd_undo)
    q = us.add_parser("seen", help="stop flagging a change the orchestrator made (the owner's, on the board)")
    q.add_argument("id", help="the change's id, or `all`")
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q.set_defaults(func=cmd_seen)
    q = us.add_parser("orders", help="the owner's switch: may the orchestrator change limits on the owner's "
                      "order? Yes unless the owner said no; `on PROJECT` also names the orchestrator project "
                      "(phone board only)")
    q.add_argument("state", choices=("on", "off"))
    q.add_argument("project", nargs="?", default="")
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q.set_defaults(func=cmd_orders)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_show)


# ---- reading -------------------------------------------------------------------------------------
def report(force: bool = True) -> dict:
    alloc = U.load()
    meter = U.read_meter()
    out = {"path": alloc.path, "status": alloc.status, "problems": alloc.problems, "week": U.week_id(),
           "ends": U.WEEK_ENDS, "budget": alloc.budget, "unit": alloc.unit, "meter": meter, "projects": [],
           "ceilings": ceiling_rows(alloc, meter)}
    if not alloc.ok or not alloc.projects:
        return out
    state = U.refresh(force=force, limit=None, alloc=alloc, meter=meter)
    out["week"] = state["week"]
    out["ends"] = U.ends_text(state)
    out["complete"] = bool(state.get("complete"))
    out["source"] = state.get("source")
    if alloc.unit == "plan":
        out["plan_pct"] = state.get("plan_pct")
    used = U.totals(state, alloc)
    out["projects"] = [U.status(alloc, p, used.get(p["folder"], 0.0), state["week"]) for p in alloc.projects]
    for p in out["projects"]:
        p["journal"] = journal_week(p["label"])
    return out


def journal_week(project: str) -> dict | None:
    """The activity journal's tasks this week (docs/JOURNAL.md): estimated against actual, and what is running."""
    try:
        import datetime as dt
        from . import _journal as J
        start = dt.datetime.fromtimestamp(U.week_start(), dt.timezone.utc).astimezone()
        return J.week_totals(project, start) if project in J.projects() else None
    except Exception:  # noqa: BLE001 - the allocation view never fails on the journal
        return None


def journal_line(j: dict | None) -> str:
    if not j or not (j["done"] or j["running"]):
        return ""
    from . import _journal as J
    return ("      journal this week: %d done, estimated %s and %.2f%%, took %s and %.2f%%; %d running, estimated %s "
            "and %.2f%%" % (j["done"], J.minutes_text(j["estimated_minutes"]), j["estimated_pct"],
                            J.minutes_text(j["actual_minutes"]), j["actual_pct"], j["running"],
                            J.minutes_text(j["running_estimated_minutes"]), j["running_estimated_pct"]))


def meter_lines(meter: dict) -> list:
    names = {"five_hour": "5-hour", "seven_day": "7-day"}
    out = []
    for k, v in sorted(meter.items(), key=lambda kv: kv[0] != "five_hour"):
        out.append("Plan meter: %s limit %.1f%% used, resets %s." % (names[k], v["pct"], U.utc_text(v["resets"])))
        if v.get("untrusted"):
            out.append("  UNTRUSTED: %s. Nothing warns, stops or holds work on it; ask the orchestrator to check "
                       "the plan's usage page with the owner." % v["untrusted"])
    return out


def ceiling_rows(alloc, meter: dict) -> list:
    """The usage watch's ceilings, each with its level against the 7-day reading (None with no reading):
    [{"folder" ("all" for every project), "at", "level"}]."""
    c = U.ceilings(alloc)
    seven = meter.get("seven_day") or {}
    pct = seven.get("pct")
    rows = [{"folder": x["folder"], "at": x["at"]} for x in c["projects"]]
    if c["all"] is not None:
        rows.append({"folder": "all", "at": c["all"]})
    for r in rows:
        r["level"] = None if pct is None else "untrusted" if seven.get("untrusted") \
            else U.ceiling_level(pct, r["at"], c["warn_points"])
    return rows


CEILING_NOTE = {"stop": "  STOP: at or over it", "warn": "  close: warning", "ok": "", None: "  (no reading yet)",
                "untrusted": "  (the reading is untrusted: no warning or stop)"}


def ceiling_lines(rows: list) -> list:
    if not rows:
        return ["No ceiling is set: nothing stops work at a plan percent (`usage ceiling all N` sets one)."]
    out = ["Ceilings (a percent of the plan's 7-day window; the usage watch messages each project's primary):"]
    for r in rows:
        name = "every project" if r["folder"] == "all" else r["folder"]
        out.append("  %5g%%  %s%s" % (r["at"], name, CEILING_NOTE[r["level"]]))
    return out


def orders_line() -> str:
    """Who may change limits, and why, in one line."""
    o = U.orders()
    if not o["on"]:
        return ("Who may change limits: the owner only, on the board, because the owner switched the "
                "orchestrator's limit orders off there.")
    project, source = U.orchestrator_project()
    if not project:
        cands = U.orchestrator_candidates()
        how = ("the board offers %s as one-tap picks (Usage limits)" % ", ".join(cands) if cands else
               "the owner can pick the orchestrator project there (Usage limits)")
        return "Who may change limits: the owner only, on the board, because %s; %s." % (U.orchestrator_unknown(),
                                                                                         how)
    name = U.orchestrator_name(project)
    who = "%s, the primary of %s" % (name, project) if name else "the primary of %s" % project
    return ("Who may change limits: the owner on the board, and on the owner's order %s, raising or lowering "
            "them, each change logged and shown on the board, because %s." % (who, U.SOURCE_WHY.get(source, "")))


def cmd_show(args) -> int:
    r = report()
    if getattr(args, "json", False):
        print(json.dumps(r, indent=2))
        return 0
    for line in meter_lines(r["meter"]) + ceiling_lines(r["ceilings"]):
        print(line)
    print(orders_line())
    if r["status"] == "missing":
        print("No usage allocation: no project is limited. The owner sets limits on the board (Usage limits); "
              "the orchestrator sets them on the owner's order with --order.")
        return 0
    if r["status"] != "ok":
        print("%s is %s, so no project is limited: %s" % (r["path"], r["status"], "; ".join(r["problems"])))
        return 1
    if r["unit"] == "plan":
        print("Week %s (it ends when %s). Budget: %s of the plan's 7-day limit." % (
            r["week"], r["ends"], U.fmt(r["budget"], "plan")))
        if r.get("source") == "estimate":
            print("No plan meter reading for this window, so use is estimated from the transcripts%s." % (
                "" if r.get("plan_pct") is not None else
                "; with no earlier reading to price it, no project is limited until one arrives"))
    else:
        print("Week %s (UTC; it ends %s). Budget: %s a week." % (r["week"], r["ends"], U.fmt(r["budget"], r["unit"])))
    if r["budget"] <= 0:
        print("The budget is 0, so no project is limited.")
    if not r["projects"]:
        print("No project has a share, so none is limited.")
    for p in r["projects"]:
        print("  %-24s %5g%%  %s of %s  (%d%%)  %s\n      %s" % (
            p["label"], p["share"], U.fmt(p["used"], r["unit"]), U.fmt(p["cap"], r["unit"]),
            int(p["fraction"] * 100), p["state"], p["folder"]))
        line = journal_line(p.get("journal"))
        if line:
            print(line)
    return 0


# ---- writing -------------------------------------------------------------------------------------
ORDER_MAX = 500           # characters of the owner's words an agent caller quotes with --order


def _caller() -> dict:
    """Who runs this process, by process ancestry (gk_grants.caller): the session id comes from the nearest
    ancestor the runtime's session list names, never from a variable a script can set."""
    return G.caller(terminal=C.is_terminal())


def _terminal() -> bool:
    """The owner typing: a real terminal and no Claude session among this process's ancestors. A process an
    agent starts, under a pseudo-terminal or not, always has one."""
    return _caller()["via"] == "terminal"


def _proven_via(claimed) -> str:
    """The route this process can prove, whatever the caller says it is: "board" only with the board server's
    token in the environment, "terminal" only with no Claude session among its ancestors and a real terminal,
    else "order", which only the orchestrator session may make."""
    if claimed == "board" and _board_proof():
        return "board"
    if claimed == "terminal" and _terminal():
        return "terminal"
    return "order"


NO_CALLER = ("refused: `usage %s` changes a usage limit, and the session running this can't be told (%s). The "
             "owner sets limits on the board (Usage limits, on the phone); the orchestrator session sets them on "
             "the owner's order, so report the order to it (session-dispatch's `say`). Nothing was changed.")


def _orchestrator_caller(what: str) -> dict:
    """The caller, when it is the session holding the orchestrator role; refuses otherwise."""
    c = _caller()
    if not c["session"]:
        raise C.CommandError(NO_CALLER % (what, c["problem"] or "no session started it"))
    o = U.orchestrator(c["session"])
    if not o["ok"]:
        raise C.CommandError("refused: `usage %s` changes a usage limit. %s Nothing was changed."
                             % (what, U.refusal(o)))
    return c


def _how(args, what: str) -> dict:
    """Who is asking, as the audit log records it: {"via": "board"} (the owner's phone, with the board server's
    token), {"via": "terminal"} (the owner typing it), or {"via": "order", "session", "order"} (the session
    holding the orchestrator role, found by process ancestry, carrying out the owner's order, quoted with
    --order). Refuses otherwise. Every route ends in the same save() and the same audit entry."""
    if getattr(args, "from_board", False):
        if not _board_proof():
            raise C.CommandError("refused: `usage %s --from-board` needs the board server's token. Nothing was "
                                 "changed." % what)
        return {"via": "board"}
    if _terminal():
        return {"via": "terminal"}
    c = _orchestrator_caller(what)
    order = " ".join(str(getattr(args, "order", "") or "").split())
    if not order:
        raise C.CommandError("refused: the orchestrator changes a usage limit only on the owner's order. Quote "
                             "the owner's words with --order \"...\" so the change is logged with them. Nothing "
                             "was changed.")
    if len(order) > ORDER_MAX:
        raise C.CommandError("--order is at most %d characters; quote the part that orders the change"
                             % ORDER_MAX)
    return {"via": "order", "session": c["session"], "order": order}


def _writable() -> dict:
    alloc = U.load()
    if alloc.status == "missing":
        return {"version": U.VERSION}
    if not alloc.ok:
        raise C.CommandError("%s is %s, so it is left as it is: %s. Fix it in an editor, or move it aside."
                             % (alloc.path, alloc.status, "; ".join(alloc.problems)))
    return dict(alloc.data)


class Lock:
    """An exclusive operating-system lock beside the allocation (usage-allocation.toml.lock), held around each
    read-compare-write, so the board, a terminal and the orchestrator can't overwrite each other's change. The
    system drops it when the holder dies."""

    def __init__(self, timeout: float = 10.0):
        self.timeout, self.fh = timeout, None

    def __enter__(self):
        path = U.alloc_path() + ".lock"
        C.ensure_dir(os.path.dirname(path))
        self.fh = open(path, "a+b")
        end = time.monotonic() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > end:
                    self.fh.close()
                    raise C.CommandError("another limit change holds the allocation's lock; try again. Nothing "
                                         "was changed.")
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.fh.close()


# The routes whose loosenings the board flags until the owner has seen them: the orchestrator's orders, and the
# terminal route, since same-user code launched under the desktop shell can look like a person at a terminal.
FLAGGED = ("order", "terminal")


def apply(op: str, folder, old, new, event: dict) -> str:
    """The one change every limit command and undo makes: under the lock, read the file again, refuse when the
    limit no longer holds `old` (someone changed it since), then put `new` and save."""
    with Lock():
        data = _writable()
        now = _get(data, op, folder)
        if now != old:
            raise C.CommandError("%s %s changed while this ran (it is now %s), so nothing was changed; look again "
                                 "and repeat if it is still wanted" % (op, folder or "", json.dumps(now)))
        event = _with_proven_via(event)
        if event["via"] in FLAGGED:
            event["loosened"] = bool(event.get("loosened")) or U.change_kind(op, old, new) == "loosen"
        _put(data, op, folder, new)
        return save(data, event)


def _with_proven_via(event: dict) -> dict:
    """The event with `via` replaced by what this process can prove (see _proven_via). A label that is not
    proven is recorded as claimed_via; the change is then an order, made only by the session holding the
    orchestrator role (found by process ancestry, whatever session the event names) and only with the owner's
    words, so a direct call of apply or save is held to the same rule as the command."""
    claimed = event.get("via")
    via = _proven_via(claimed)
    out = dict(event, via=via)
    if via != claimed:
        out["claimed_via"] = claimed
    if via == "order":
        what = str(event.get("event") or "usage").replace("usage-", "", 1)
        c = _orchestrator_caller(what)
        if out.get("session") and out["session"] != c["session"]:
            out["claimed_session"] = out["session"]
        out["session"] = c["session"]
        order = " ".join(str(out.get("order") or "").split())
        if not order or len(order) > ORDER_MAX:
            raise C.CommandError("refused: the orchestrator changes a usage limit only on the owner's order, "
                                 "quoted (at most %d characters). Nothing was changed." % ORDER_MAX)
        out["order"] = order
        out.setdefault("loosened", False)
    return out


def _folders_of(data: dict, key: str, field: str) -> dict:
    return {U.norm(r.get("folder") or ""): r.get(field) for r in data.get(key) or [] if isinstance(r, dict)}


def loosens(before: dict, after: dict, week: str) -> bool:
    """Whether `after` loosens any limit `before` held: a stop line or share raised or removed, a lift added, a
    budget raised, removed or changed in unit. The same test change_kind applies to one change, over the file."""
    b_all = (before.get("ceilings") or {}).get("all")
    a_all = (after.get("ceilings") or {}).get("all")
    if U.change_kind("ceiling", b_all, a_all) == "loosen" and b_all != a_all:
        return True
    for key, field, op in (("ceiling", "at", "ceiling"), ("project", "share", "allow")):
        b, a = _folders_of(before, key, field), _folders_of(after, key, field)
        if any(b.get(f) != a.get(f) and U.change_kind(op, b.get(f), a.get(f)) == "loosen" for f in set(b) | set(a)):
            return True
    bb, ab = before.get("budget"), after.get("budget")
    bb = {"weekly": bb.get("weekly"), "unit": bb.get("unit")} if isinstance(bb, dict) else None
    ab = {"weekly": ab.get("weekly"), "unit": ab.get("unit")} if isinstance(ab, dict) else None
    if bb != ab and U.change_kind("budget", bb, ab) == "loosen":
        return True
    b_l = {U.norm(x.get("folder") or "") for x in before.get("lift") or [] if x.get("week") == week}
    a_l = {U.norm(x.get("folder") or "") for x in after.get("lift") or [] if x.get("week") == week}
    return bool(a_l - b_l)


def save(data: dict, event: dict) -> str:
    """Drop lifts for past weeks, check, log the change, back up the old file, write the new one (0600). The log
    row comes first: an orchestrator's change that can't be logged is refused, since the owner sees, undoes and
    marks changes from that log; the owner's own change goes on with a warning. A row whose write then fails is
    followed by a usage-failed row naming it."""
    event = _with_proven_via(event)
    week = U.week_id()
    if event["via"] in FLAGGED:                  # a loosening is flagged on the board until the owner has seen it
        before = _writable()
        before["lift"] = [x for x in before.get("lift") or [] if x.get("week") == week]
        event["loosened"] = bool(event.get("loosened")) or loosens(before, data, week)
    data["lift"] = [x for x in data.get("lift") or [] if x.get("week") == week]
    out = {k: v for k, v in data.items() if not (k in ("project", "lift", "ceiling", "ceilings") and not v)}
    out["version"] = U.VERSION
    problems = U.check(out)
    if problems:
        raise C.CommandError("the change would leave the file with a problem (%s); nothing was changed"
                             % "; ".join(problems))
    path = U.alloc_path()
    text = C.dumps(out, LAYOUT, HEADER)
    logged = G.audit_append(event, G.audit_path("usage"))
    if not logged:
        if event.get("via") == "order":
            raise C.CommandError("refused: the change could not be logged to %s, and an order the owner can't "
                                 "see or undo is not made. Nothing was changed." % G.audit_path("usage"))
        print("gnomonkit: the change could not be logged to %s" % G.audit_path("usage"), file=sys.stderr)
    try:
        try:
            with open(path, "rb") as fh:
                old = fh.read()
        except FileNotFoundError:
            old = None
        if old is not None:
            C.atomic_write(path + ".bak", old)
        C.atomic_write(path, text)
    except Exception:
        if logged and event.get("id"):
            G.audit_append({"event": "usage-failed", "of": event["id"], "via": event.get("via")},
                           G.audit_path("usage"))
        raise
    return path


def _confirm(kind: str) -> None:
    from . import grants as GC
    C.require_tty(GC.confirm_word(kind))


def _folder(raw: str) -> str:
    return os.path.abspath(os.path.expanduser(raw))


# One read and one write per limit, shared by the commands and by undo: a ceiling's percent (None: none), a
# share's percent (None: none), the budget ({"weekly", "unit"}, None: none) and this week's lift (True/False).
def _current_week() -> str:
    alloc = U.load()
    return U.current_window(alloc)[0] if alloc.ok else U.week_id()


def _get(data: dict, op: str, folder):
    if op == "ceiling":
        if folder == "all":
            return (data.get("ceilings") or {}).get("all")
        return next((c.get("at") for c in data.get("ceiling") or []
                     if U.norm(c.get("folder") or "") == U.norm(folder)), None)
    if op == "allow":
        return next((p.get("share") for p in data.get("project") or [] if U.norm(p["folder"]) == U.norm(folder)), None)
    if op == "budget":
        b = data.get("budget")
        return {"weekly": b.get("weekly"), "unit": b.get("unit")} if isinstance(b, dict) else None
    if op == "lift":
        week = _current_week()
        return any(U.norm(x.get("folder") or "") == U.norm(folder) and x.get("week") == week
                   for x in data.get("lift") or [])
    raise C.CommandError("unknown limit: %s" % op)


def _put(data: dict, op: str, folder, value) -> None:
    if op == "ceiling":
        if folder == "all":
            table = dict(data.get("ceilings") or {})
            if value is None:
                table.pop("all", None)
            else:
                table["all"] = value
            data["ceilings"] = table
        else:
            data["ceiling"] = [c for c in data.get("ceiling") or [] if U.norm(c.get("folder") or "") != U.norm(folder)]
            if value is not None:
                data["ceiling"].append({"folder": folder, "at": value})
    elif op == "allow":
        data["project"] = [p for p in data.get("project") or [] if U.norm(p["folder"]) != U.norm(folder)]
        if value is not None:
            data["project"].append({"folder": folder, "share": value})
    elif op == "budget":
        if value is None:
            data.pop("budget", None)
        else:
            data["budget"] = {"weekly": value["weekly"], "unit": value["unit"]}
    elif op == "lift":
        week = _current_week()
        data["lift"] = [x for x in data.get("lift") or [] if U.norm(x.get("folder") or "") != U.norm(folder)]
        if value:
            data["lift"].append({"folder": folder, "week": week})


def _event(op: str, who: dict, folder, old, new, **extra) -> dict:
    """The audit entry: what changed (old and new value), who asked and, for the orchestrator, the owner's words
    it acted on and whether the change loosened a limit (the board flags those until the owner has seen them)."""
    ev = {"event": "usage-" + op, "id": uuid.uuid4().hex[:12], "via": who["via"], "old": old, "new": new}
    if folder is not None:
        ev["folder"] = folder
    ev.update(extra)
    if who["via"] == "order":
        ev["session"], ev["order"] = who["session"], who["order"]
    if who["via"] in FLAGGED:
        ev["loosened"] = U.change_kind(op, old, new) == "loosen"
    return ev


def _done(ev: dict) -> None:
    if ev.get("via") == "order":
        print("Logged as %s%s; the owner can undo it from the board." % (
            ev["id"], ", flagged on the board as loosened by the orchestrator" if ev.get("loosened") else ""))


def cmd_budget(args) -> int:
    who = _how(args, "budget")
    if not math.isfinite(args.amount):
        raise C.CommandError("the budget must be a finite number (0 turns the limits off). Nothing was changed.")
    if args.amount < 0:
        raise C.CommandError("the budget can't be below 0 (0 turns the limits off)")
    if args.unit == "plan" and args.amount > 100:
        raise C.CommandError("a plan budget is a percent of the plan's 7-day limit, at most 100")
    data = _writable()
    amount = int(args.amount) if args.amount == int(args.amount) else args.amount
    print("The weekly budget becomes %s." % U.fmt(amount, args.unit))
    if who["via"] == "terminal":
        _confirm("confirm")
    old, new = _get(data, "budget", None), {"weekly": amount, "unit": args.unit}
    ev = _event("budget", who, None, old, new, weekly=amount, unit=args.unit)
    path = apply("budget", None, old, new, ev)
    print("Saved in %s." % path)
    _done(ev)
    return 0


def cmd_allow(args) -> int:
    who = _how(args, "allow")
    folder = _folder(args.folder)
    data = _writable()
    if args.percent.strip().lower() == "none":
        print("%s will have no share: it is not limited." % folder)
        share = None
    else:
        try:
            share = float(args.percent.rstrip("%"))
        except ValueError:
            raise C.CommandError("PERCENT must be a number above 0, at most 100, or none") from None
        if not 0 < share <= 100:
            raise C.CommandError("PERCENT must be above 0 and at most 100 (or none to remove the share)")
        share = int(share) if share == int(share) else share
        print("%s gets %g%% of the weekly budget." % (folder, share))
    if who["via"] == "terminal":
        _confirm("allow")
    old = _get(data, "allow", folder)
    ev = _event("allow", who, folder, old, share, share=share)
    apply("allow", folder, old, share, ev)
    print("Saved.")
    _done(ev)
    return 0


def cmd_lift(args) -> int:
    who = _how(args, "lift")
    folder = _folder(args.folder)
    data = _writable()
    if not any(U.norm(p["folder"]) == U.norm(folder) for p in data.get("project") or []):
        raise C.CommandError("%s has no share, so it isn't limited; nothing to lift" % folder)
    alloc = U.load()
    week, _start, end, _source = U.current_window(alloc) if alloc.ok else (U.week_id(), 0, 0, None)
    ends = U.ends_text({"week": week, "end": end})
    print("%s may go past its share until the week ends (%s, %s)." % (folder, week, ends))
    if who["via"] == "terminal":
        _confirm("permit")
    old = _get(data, "lift", folder)
    ev = _event("lift", who, folder, old, True, week=week)
    apply("lift", folder, old, True, ev)
    print("Lifted for %s." % week)
    _done(ev)
    return 0


def _board_proof() -> bool:
    """True only with the board server's token (kept from the entry point): the proof that the owner's paired
    phone (not a session) asked. The token never appears on a command line."""
    return G.board_proven()


def cmd_ceiling(args) -> int:
    who = _how(args, "ceiling")
    every = args.folder.strip().lower() == "all"
    folder = "all" if every else _folder(args.folder)
    raw = args.percent.strip().lower()
    if raw == "none":
        at = None
    else:
        try:
            at = float(raw.rstrip("%"))
        except ValueError:
            raise C.CommandError("PERCENT must be a number above 0, at most 100, or none") from None
        if not 0 < at <= 100:
            raise C.CommandError("PERCENT must be above 0 and at most 100 (or none to remove the ceiling)")
        at = int(at) if at == int(at) else at
    data = _writable()
    old = _get(data, "ceiling", folder)
    warn = (data.get("ceilings") or {}).get("warn_points", U.CEILING_WARN_POINTS)
    name = "every project" if every else folder
    print("%s: %s" % (name, "no ceiling" if at is None else "work stops at %g%% of the plan's 7-day window, with a "
                      "warning %g points before" % (at, warn)))
    if who["via"] == "terminal":
        _confirm("permit")
    ev = _event("ceiling", who, folder, old, at, at=at)
    apply("ceiling", folder, old, at, ev)
    print("Saved. The interjector's usage watch reads it on its next pass.")
    _done(ev)
    return 0


def _audit_rows() -> list:
    try:
        with open(G.audit_path("usage"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


UNDOABLE = ("usage-ceiling", "usage-allow", "usage-budget", "usage-lift")


def cmd_undo(args) -> int:
    """Put one logged limit change back: the value it replaced. The owner's act (board or terminal), like the
    change itself; a session's undo is refused by the same check as any limit command it is not ordered to run."""
    who = _owner_only(args, "undo")
    want = args.id.strip()
    row = next((r for r in reversed(_audit_rows()) if str(r.get("id") or "") == want), None)
    if row is None or row.get("event") not in UNDOABLE or "old" not in row:
        raise C.CommandError("no limit change %s in the usage log that can be undone (older entries carry no "
                             "previous value)" % want)
    rows = _audit_rows()
    if any(r.get("event") == "usage-undo" and r.get("of") == want for r in rows):
        raise C.CommandError("change %s was already undone" % want)
    if any(r.get("event") == "usage-failed" and r.get("of") == want for r in rows):
        raise C.CommandError("change %s was never made (its write failed), so there is nothing to undo" % want)
    op, folder = row["event"][6:], row.get("folder")
    if op == "lift" and row.get("week") and row["week"] != _current_week():
        raise C.CommandError("that lift's week is over, so there is nothing to undo")
    if not _valid(op, row.get("old")) or not _valid(op, row.get("new")) or (
            op != "budget" and folder != "all" and not isinstance(folder, str)) or (op == "budget" and folder):
        raise C.CommandError("change %s in the usage log is not a well-formed limit change, so it can't be "
                             "undone; set the limit on the board's form instead" % want)
    data = _writable()
    now = _get(data, op, folder)
    if now != row["new"]:
        raise C.CommandError("%s %s has changed since %s (it is now %s, not %s), so undoing it would overwrite the "
                             "later change; undo that one first, or set the limit on the board's form"
                             % (op, folder or "", want, json.dumps(now), json.dumps(row["new"])))
    if who["via"] == "terminal":
        print("Undo %s %s: %s becomes %s again." % (op, folder or "", json.dumps(now), json.dumps(row["old"])))
        _confirm("confirm")
    ev = {"event": "usage-undo", "id": uuid.uuid4().hex[:12], "of": want, "op": op, "via": who["via"],
          "old": now, "new": row["old"]}
    if folder is not None:
        ev["folder"] = folder
    apply(op, folder, now, row["old"], ev)
    print("Undone: %s %s is %s again." % (op, folder or "", "none" if row["old"] is None else json.dumps(row["old"])))
    return 0


def _valid(op: str, v) -> bool:
    """A value of the shape _put writes for that limit (a forged or damaged log row must not feed undo)."""
    num = isinstance(v, (int, float)) and not isinstance(v, bool)
    if op in ("ceiling", "allow"):
        return v is None or (num and 0 < v <= 100)
    if op == "lift":
        return isinstance(v, bool)
    if op == "budget":
        return v is None or (isinstance(v, dict) and set(v) == {"weekly", "unit"} and v["unit"] in U.UNITS
                             and isinstance(v["weekly"], (int, float)) and not isinstance(v["weekly"], bool)
                             and math.isfinite(v["weekly"]) and v["weekly"] >= 0
                             and (v["unit"] != "plan" or v["weekly"] <= 100))
    return False


def _owner_only(args, what: str) -> dict:
    if getattr(args, "from_board", False):
        if not _board_proof():
            raise C.CommandError("refused: `usage %s --from-board` needs the board server's token. Nothing was "
                                 "changed." % what)
        return {"via": "board"}
    if _terminal():
        return {"via": "terminal"}
    raise C.CommandError("refused: `usage %s` is the owner's, on the board (Usage limits, on the phone); tell "
                         "the owner in chat which change it is about. Nothing was changed." % what)


def _write_orders(**fields) -> dict:
    """Read-modify-write of the switch file under the allocation's lock. `add_seen` (a list) is appended to the
    seen ids as read under the lock."""
    with Lock():
        o = U.orders()
        d = {"on": o["on"], "project": o["project"], "seen": list(o["seen"]) + list(fields.pop("add_seen", []))}
        d.update(fields)
        d["seen"] = list(dict.fromkeys(d.get("seen") or []))[-200:]
        C.atomic_write(U.orders_path(), json.dumps(d))
        return d


def cmd_seen(args) -> int:
    """The owner has seen a change the orchestrator made: the board stops flagging it."""
    who = _owner_only(args, "seen")
    rows = [r for r in _audit_rows() if (r.get("via") == "order" or r.get("loosened") is True) and r.get("id")]
    ids = [str(r["id"]) for r in rows] if args.id.strip().lower() == "all" else [args.id.strip()]
    if not set(ids) <= {str(r["id"]) for r in rows}:
        raise C.CommandError("no change by the orchestrator %s in the usage log" % args.id)
    _write_orders(add_seen=ids)
    G.audit_append({"event": "usage-seen", "of": ids, "via": who["via"]}, G.audit_path("usage"))
    print("Marked as seen: %s." % ", ".join(ids) if ids else "Nothing to mark.")
    return 0


def _project_of(raw: str) -> str:
    """A board pick: a project folder, or (from an older phone page) a session id, read as that session's
    recorded project."""
    raw = raw.strip()
    rec = U._rec_of(G.roles_store(), [raw]) if raw else None
    project = str(rec["project"]) if rec and rec.get("project") else raw
    if not os.path.isabs(os.path.expanduser(project)):
        raise C.CommandError("the orchestrator project must be a full folder path, not %r (a bare name matches no "
                             "session's project). Nothing was changed." % project)
    return project


def cmd_orders(args) -> int:
    """Turn the owner's switch on or off, and optionally name the orchestrator project. The owner's only: the
    board's token, or a terminal with no Claude session among the process's ancestors and the typed word. A
    session can never change it, the orchestrator included."""
    who = _owner_only(args, "orders")
    on = args.state == "on"
    project = _project_of(args.project) if on and args.project else U.orders()["project"]
    if who["via"] == "terminal":
        print("The orchestrator will %s change usage limits on the owner's order%s." % (
            "be able to" if on else "no longer", " (orchestrator project %s)" % project if on and project else ""))
        _confirm("confirm")
    _write_orders(on=on, project=project)
    if not G.audit_append({"event": "usage-orders", "on": on, "project": project, "via": who["via"]},
                          G.audit_path("usage")):
        print("gnomonkit: the change was made but could not be logged", file=sys.stderr)
    print("The orchestrator %s change usage limits on the owner's order%s." % (
        "may" if on else "may not", " (orchestrator project %s)" % project if on and project else ""))
    return 0
