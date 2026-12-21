"""The poll's routine findings, settled by a script instead of waking the orchestrator (dispatch.routine_settle).

Every finding the poll (interjector/poll.py) reports has a key that says what kind it is. Most need a model's
judgement or the owner, and wake the orchestrator as before. A few have one right answer that a script can give:

- a session that has worked hours today with nothing in the journal (`journal:silent:`): the reminder is sent to
  that session itself, through the same grant check `say` makes;
- a heavy job ended from outside, stopped, lost or out of lease (`queue-stopped:`, `queue-lost:`,
  `queue-lease ran out:`): it is put back in line (`gnomonkit queue rerun <id> --detach`), the standing rule for
  a job stopped part way;
- a sub still idle after the keep-working nudge (`keep:sub-idle:`): its parent was already told by the
  keep-working pass, so the sub gets one more reminder of its brief;
- the count of Claude app entries removed sessions left offline (`closeout:app:`): only the owner can archive them,
  so a count that changes is logged and shown, not a wake;
- an ended session the close-out pass kept that only a person can settle (`closeout:kept:<id>`) is a decision: it
  wakes, once per session;
- housekeeping the close-out pass reports (`reconcile|<project>|remote-branch|...`, local branches, worktrees,
  stale queue rows): the close-out pass removes what is safe; what is left is listed by `dispatch.py reconcile`
  and counted in the digest.

A settled finding never wakes anyone: it goes to the report digest (interjector/digest.py) as one line from the
tick, so the orchestrator still sees it, once per digest, without a turn of its own. A settle that fails (the
reminder was refused, the rerun refused) is not settled: the finding wakes the orchestrator as it would have.

Every finding also has a class (classify()), which says who should spend effort on it:

- decide: it needs the orchestrator's judgement or the owner's word. It wakes.
- route: one right destination, but a model must carry it there (a new owner ask that is not on the owner page
  yet). It goes to the cheaper handler when one is configured (dispatch.route_command) and wakes only without one,
  or when the handler did not take it.
- bookkeeping: a script can do it (a reminder, a rerun, a work-log line's check moved on). Done here, to the digest.
- info: nothing to do, worth knowing (a session near its budget hands off by itself; another project's work log;
  housekeeping the close-out pass removes). To the digest.

- unsure: no rule says which of the above it is (a key nobody classed, a close-out report that may need a
  merge or a close). It wakes (fail towards waking) and its WAKE line says `unsure`; the detached watcher
  (interjector/orchwatch.py) may first ask a local agent when dispatch.watch_judge is on.

Which classes wake is a setting (dispatch.wake_classes, `poll --wake`): decide, route and unsure by default (the
decision classes); bookkeeping a script could not do counts as decide. `heartbeat` names the empty heartbeat.

A work-log line of the orchestrator's own project past its check is bookkeeping when the ball is not the
orchestrator's (it waits on the owner, a session, or nobody): the tick moves its check on once
(ORCH_MOVE_BY) with a note, and lists it. Past its check again after that move it is info: it stays in the digest
and the work log's own overdue list, and never wakes. A line whose ball is the orchestrator's own (or a ball nobody
understands) is a decision, but only once it has been overdue longer than dispatch.orchlog_wake_hours: before that
the poll keys it `...:early` and it is info (poll.orchlog_findings). It wakes at most once per line per day.

Everything that acts is injected (send, rerun), so the tests need no sessions or queue.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

SILENT = "journal:silent:"
QUEUE_ENDED = ("queue-stopped:", "queue-lost:", "queue-lease ran out:")
SUB_IDLE = "keep:sub-idle:"
RECONCILE = "reconcile|"
APP_ENTRIES = "closeout:app:"       # Claude app entries removed sessions left offline: only the owner archives them
# branch-orphan: handed to its project's session by the close-out pass (settle.hand_orphans); branch-count: on the
# board's Branches section. Neither needs the orchestrator.
HOUSEKEEPING = ("remote-branch", "local-branch", "worktree", "queue-stale", "issue-done", "branch-orphan",
                "branch-count")
# A work-log line past its check in another project: that project's own primary keeps its log (it reads the line
# when it next works), so it is left in the digest instead of waking the orchestrator (#794).
ORCHLOG = "orchlog:"
HEALTH = "health|"                  # health.HEALTH: the poll's health keys are "health|<kind>|<id>"
OWNER = "owner:"
# Health findings about a session that hands off by itself: worth knowing, nothing to decide.
HEALTH_INFO = ("budget-near|",)
CLASSES = ("decide", "route", "bookkeeping", "info", "unsure")
HEARTBEAT = "heartbeat"             # the empty heartbeat: not a finding, but a wake class of its own
WAKE_NAMES = CLASSES + (HEARTBEAT,)
# The decision classes: what wakes (and what the watcher messages) unless dispatch.wake_classes says otherwise.
DEFAULT_WAKE = ("decide", "route", "unsure")
EARLY = ":early"                    # a work-log line overdue less than dispatch.orchlog_wake_hours (poll.py)
# Keys whose class is a decision by rule: a session or a job stuck, an answer to route, a stop, the sign-in.
DECIDE = ("resume:", "resume-refused:", "resume-error", "queue-wait:", "queue-hold:", "digest:urgent:", "drain:",
          "loginwatch|", "stop-enforce:", "keep:", "trustmon|")
# Close-out pass reports (reconcile kinds) that may need a merge or a close: no rule says whether they need anyone.
RECONCILE_UNSURE = ("pr-green", "item-orphaned", "sub-undone", "retired-open")
CLOSEOUT = "closeout:"              # the tick's close-out pass: a failed step, ended sessions it kept, app entries
# One ended session the close-out pass kept that only a person can settle (unsaved or unmerged work, or one that may
# be the owner's own): a decision, named once per session (dispatch.kept_for_a_person).
KEPT = "closeout:kept:"
# A work-log line whose ball is one of these (or the orchestrator's own name) is the orchestrator's to act on.
MINE = ("", "me", "mine", "orchestrator", "primary")
# A ball that waits on someone else: the owner, nobody, or a session's name (`project:name`). Anything else is
# not understood and wakes: an unknown ball must fail loud, never hide a line for hours.
OTHERS = ("user", "the user", "owner", "the owner", "nobody")
ORCH_MOVE_BY = "4h"
MOVED_KEEP_S = 14 * 86400.0

JOURNAL_REMINDER = ("From the orchestrator's tick (a script, not the owner): you have worked a while today and written "
                    "nothing to the journal. Run `{gk} journal start \"<task>\" --estimate <time> --usage <size>` "
                    "before your next task and `{gk} journal done --text \"...\"` when it ends.")
SUB_REMINDER = ("From the orchestrator's tick (a script, not the owner): you have been idle a while without `done`. "
                "If your task is finished, report with `dispatch.py report` and run `done`; if you are blocked, "
                "`dispatch.py report --blocked \"<on what>\"` and `done --leaving \"<why>\"`; otherwise carry on.")


def kind(key: str, own=None) -> str:
    """What the settle pass does with a finding: 'remind', 'rerun', 'nudge', 'digest', or 'wake'. `own` is the set
    of project names (lower case) whose work log the orchestrator itself keeps; None = not known, no log settles."""
    if key.startswith(ORCHLOG) and own is not None:
        project = key[len(ORCHLOG):].split(":", 1)[0].lower()
        return "digest" if project and project not in own else "wake"
    if key.startswith(SILENT):
        return "remind"
    if key.startswith(QUEUE_ENDED):
        return "rerun"
    if key.startswith(SUB_IDLE):
        return "nudge"
    if key.startswith(APP_ENTRIES):
        return "owner-only"
    if key.startswith(RECONCILE):
        parts = key[len(RECONCILE):].split("|")
        return "digest" if len(parts) > 1 and parts[1] in HOUSEKEEPING else "wake"
    return "wake"


def moved_path() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "routine-moved.json"


def load_moved(now: float | None = None) -> dict:
    """The work-log lines the tick moved on once ({"project:id": when}), the old ones dropped."""
    now = time.time() if now is None else now
    try:
        d = json.loads(moved_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, (int, float)) and now - v < MOVED_KEEP_S} \
        if isinstance(d, dict) else {}


def save_moved(moved: dict) -> None:
    p = moved_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(moved), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                    # a lost record means the line is moved once more, never a lost wake


def orch_parts(key: str) -> tuple:
    """(project, line id) of a work-log finding's key (`orchlog:<project>:<id>:<check>:<day>`)."""
    parts = key[len(ORCHLOG):].split(":", 2)
    return (parts[0], parts[1]) if len(parts) >= 2 else (parts[0] if parts else "", "")


def ball_is_mine(ball, me: str = "") -> bool:
    b = str(ball or "").strip().lower()
    return b in MINE or (bool(me) and b == me.strip().lower())


def ball_is_others(ball) -> bool:
    b = str(ball or "").strip().lower()
    return b in OTHERS or (":" in b and " " not in b)


def classify(key: str, own=None, ball=None, me: str = "", moved: bool = False) -> str:
    """The finding's class: 'decide', 'route', 'bookkeeping', 'info' or 'unsure' (see the module text). `ball` is a
    work-log line's ball (None: not known), `moved` whether the tick already moved that line on once."""
    k = kind(key, own)
    if key.startswith(ORCHLOG):
        if key.endswith(EARLY) or k == "digest":
            return "info"
        if own is None or ball is None or ball_is_mine(ball, me) or not ball_is_others(ball):
            return "decide"
        return "info" if moved else "bookkeeping"
    if k in ("remind", "rerun", "nudge"):
        return "bookkeeping"
    if key.startswith(KEPT):
        return "decide"
    if k in ("digest", "owner-only") or key.startswith(CLOSEOUT):
        return "info"
    if key.startswith(RECONCILE):
        parts = key[len(RECONCILE):].split("|")
        return "unsure" if len(parts) > 1 and parts[1] in RECONCILE_UNSURE else "info"
    if key.startswith(HEALTH):
        return _health_class(key[len(HEALTH):])
    if key.startswith(OWNER):
        return "route"
    if key.startswith("digest:") and not key.startswith("digest:urgent:"):
        return "info"                     # sessions' routine reports: they wait in the digest itself
    if key.startswith("stop-enforce:") and key.endswith(":stopped"):
        return "info"                     # a session the stop pass already stopped: done, worth knowing
    if key.startswith("trustmon|") and ("|info|" in key or "|cleared|" in key):
        return "info"                     # an informational permission gap, or one that cleared
    if key.startswith(DECIDE):
        return "decide"
    return "unsure"


def _health_class(rest: str) -> str:
    """A health finding's class from its kind: an alert (over budget, a stopped timer, an orphaned sub) is a
    decision; a warn is a health note (a guard's refusal count, a budget trend, a session near its budget): info."""
    if rest.startswith(HEALTH_INFO):
        return "info"
    kind_ = rest.split("|", 1)[0]
    try:
        from interjector import health as HL
        return "decide" if HL.SEVERITY.get(kind_, "warn") == "alert" else "info"
    except Exception:  # noqa: BLE001 - the health table cannot be read: not certain
        return "unsure"


def final_class(key: str, cls: str) -> str:
    """The class a finding still standing after the settle pass has: bookkeeping that a script could not do is a
    decision (nothing else handles it), except a work-log line, which stays in the log's own overdue list."""
    if cls == "bookkeeping":
        return "info" if key.startswith(ORCHLOG) else "decide"
    return cls if cls in CLASSES else "unsure"


def wake_set(raw) -> tuple:
    """The classes named by dispatch.wake_classes or `--wake` (a comma list, or a list): ValueError for a name that
    is not a class. 'none' names no class, 'all' every one; '' or None is the default."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return DEFAULT_WAKE
    items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
    names = [str(x).strip().lower() for x in items if str(x).strip()]
    if names == ["none"]:
        return ()
    if names == ["all"]:
        return WAKE_NAMES
    bad = [n for n in names if n not in WAKE_NAMES]
    if bad or not names:
        raise ValueError(f"unknown wake class {', '.join(bad) or '(empty)'}; classes: {', '.join(WAKE_NAMES)}, "
                         "all, none")
    return tuple(dict.fromkeys(names))


def _tail(key: str, prefix) -> str:
    for p in (prefix if isinstance(prefix, tuple) else (prefix,)):
        if key.startswith(p):
            return key[len(p):]
    return ""


class Settler:
    """settle([(key, line)]) -> (settled rows, rows that still wake). `send(session, text)` returns None when the
    note was queued, else why not; `rerun(job_id)` returns None when the job is back in line, else why not;
    `log(row)` records a settled row (the digest). `gk` is how a reminder names core's command.

    `move(project, line_id, by, note)` moves a work-log line's check on (None when done, else why not); `route(rows)`
    hands route findings to the cheaper handler and returns the keys it took (None: no handler); `me` is the
    orchestrator's name, for a ball that names it; `moved` is the record of lines already moved once ({"project:id":
    when}, kept by the caller). Before each settle the poll sets `balls`, {(project, id): ball}, from the lines it
    read."""

    def __init__(self, send, rerun, log, gk: str = "gnomonkit", own=None, move=None, route=None, me: str = "",
                 moved=None):
        self.send, self.rerun, self.log, self.gk = send, rerun, log, gk
        self.own = None if own is None else {str(x).lower() for x in own}
        self.move, self.route, self.me = move, route, me
        self.moved = moved if isinstance(moved, dict) else {}
        self.balls: dict = {}

    def classify(self, key: str) -> str:
        if key.startswith(ORCHLOG):
            project, lid = orch_parts(key)
            ball = self.balls.get((project.lower(), lid))
            return classify(key, self.own, ball, self.me, f"{project.lower()}:{lid}" in self.moved)
        return classify(key, self.own)

    def _one(self, key: str, line: str) -> str | None:
        """What was done (a short phrase), or None when this finding is not settled."""
        k = kind(key, self.own)
        if k == "digest" and key.startswith(ORCHLOG):
            return "left to that project's own primary: its work log lists the line (`gnomonkit orch list --overdue`)"
        if key.startswith(ORCHLOG):
            if self.move is None or self.classify(key) != "bookkeeping":
                return None
            project, lid = orch_parts(key)
            if self.move(project, lid, ORCH_MOVE_BY, "check moved on once by the tick: the ball is not the "
                         "orchestrator's; past it again, it wakes") is not None:
                return None
            self.moved[f"{project.lower()}:{lid}"] = time.time()
            return f"moved its check on by {ORCH_MOVE_BY} (the ball is not the orchestrator's); once only"
        if self.classify(key) == "info" and key.startswith(HEALTH):
            return "noted: the session hands off by itself"
        if k == "remind":
            sid8 = _tail(key, SILENT).split(":", 1)[0]
            if not sid8 or self.send(sid8, JOURNAL_REMINDER.format(gk=self.gk)) is not None:
                return None
            return "reminded the session to keep its journal"
        if k == "rerun":
            job = _tail(key, QUEUE_ENDED)
            if not job.isdigit() or self.rerun(job) is not None:
                return None
            return f"put job #{job} back in line"
        if k == "nudge":
            sid = _tail(key, SUB_IDLE)
            if not sid or self.send(sid, SUB_REMINDER) is not None:
                return None
            return "sent the sub one more reminder (its parent was told by the keep-working pass)"
        if k == "owner-only":
            return "left for the owner: the app entries are archived by hand (`dispatch.py app-entries` lists them)"
        if k == "digest":
            return "left to the close-out pass; listed by `dispatch.py reconcile`"
        return None

    def settle(self, rows: list) -> tuple:
        settled, wake = [], []
        routed = self._route([(k, ln) for k, ln in rows if self._class(k) == "route"])
        for key, line in rows:
            cls = self._class(key)              # before acting: a move changes what the line is next time
            try:
                done = routed.get(key) or self._one(key, line)
            except Exception:  # noqa: BLE001 - a settle that fails wakes the orchestrator, as before
                done = None
            if done is None:
                wake.append((key, line))
                continue
            row = {"key": key, "line": line, "done": done, "class": cls}
            settled.append(row)
            try:
                self.log(row)
            except Exception:  # noqa: BLE001 - the digest is a record; the settle itself happened
                pass
        return settled, wake

    def _class(self, key: str) -> str:
        try:
            return self.classify(key)
        except Exception:  # noqa: BLE001 - not known: it wakes
            return "decide"

    def _route(self, rows: list) -> dict:
        """{key: what was done} for the route findings the cheaper handler took; {} without one."""
        if not rows or self.route is None:
            return {}
        try:
            took = self.route(rows)
        except Exception:  # noqa: BLE001 - a handler that fails: they wake
            return {}
        if not took:
            return {}
        keys = {str(k) for k in took}
        return {k: "handed to the routing handler (dispatch.route_command)" for k, _ in rows if k in keys}


def counts(rows: list, settled: list, own=None) -> dict:
    """{class: n} over the findings a poll had (`rows`, the ones still waking, plus `settled`): what the digest and
    the tests count."""
    out = {c: 0 for c in CLASSES}
    for r in settled:
        out[r.get("class") or "info"] = out.get(r.get("class") or "info", 0) + 1
    for k, _ in rows:
        c = final_class(k, classify(k, own))
        out[c] = out.get(c, 0) + 1
    return out
