"""`dispatch.py poll`: an orchestrator's routine checks, run by a script instead of a model turn.

An orchestrating session that wakes itself every hour to look at the same few things spends a model turn
each time, and most of those turns find nothing. This loop does the looking with no model call:

- the resume line (`limit-resume --dry-run`): a session that stays ready to resume for two polls in a row
  (the scheduled resume would have taken it), or one whose resume was refused or failed;
- the heavy-job queue (`gnomonkit queue list --json`): a job waiting longer than --wait-minutes, a job
  holding a slot longer than --hold-minutes while others wait, and a job ended from outside (stopped or
  lost; a job that failed on its own is left to the session that ran it). An ended job counts only when it
  ended after the poll's first run and its folder still exists: an old one, or one whose worktree is gone,
  is nothing anyone can act on;
- the owner queue (`gnomonkit work owner`): a step newly asked for, checked every --owner-every minutes; a step
  already on the owner page (matched by its work item) is not news: the page shows it;
- the close-out pass (`dispatch.py reconcile`), every --reconcile-every minutes (default 180; 0 turns it
  off): something finished but never closed out (a green pull request, a merged branch, a finished
  worktree, an orphaned claim, a sub that ended without `done`). What was already there at the first run
  is not news; new findings wake the session as one line per project, counted by kind.
- the health check (`dispatch.py health-check`, interjector/health.py): every poll reads its last run and runs
  it when it is due (every dispatch.health_every_hours); each finding (a limit that does not fit what the
  sessions need, an unhealthy session) wakes the session once, and a clean run wakes nobody.
- the close-out pass (`dispatch.py tick-closeout`), every poll, a usage stop included: the sweep hands unfinished
  work to the primary and removes SAFE leftovers, every finished, replaced, superseded or handed-off session
  leaves the session list (transcript kept), the old rows a resume left go, and what `reconcile` finds safe (a
  merged branch, a clean merged worktree) is settled (interjector/settle.py). It wakes the session on a failed
  step, on ended sessions it removed none of, and on new Claude app entries to archive by hand;
- stop enforcement (`dispatch.py stop-enforce`, interjector/stopenforce.py), every poll while
  dispatch.stop_enforce is on: when a usage stop is in force it tells every running session once, re-checks
  them after dispatch.stop_enforce_recheck_minutes and stops one that kept working. The orchestrator's own
  message, each hard stop and each failure wake the session once per stop.

- the folder permissions monitor (hooks/gk_trustwatch.py, `gnomonkit trust monitor`), every poll while
  dispatch.trust_monitor is on: a known project a session cannot start in, or the orchestrator cannot steer,
  because a permission is missing. A broken one (work waits behind it) is keyed by the day, so it wakes the
  session again every day it stays open, with its age; an informational one wakes once, and so does one that
  clears. It changes no trust, grant or setting.

- the sign-in watch (hooks/gk_loginwatch.py, interjector/loginrecover.py), every poll while dispatch.login_watch
  is on: from dispatch.login_warn_days before the login's earlier end date a warning with the numbered sign-in
  steps, keyed by the day so it comes back daily (urgent from dispatch.login_urgent_days); it also files the owner
  item and runs the alert command. A lapse (the login ended, or sessions are signed out) is recorded and HELD:
  while it stands no finding wakes anyone (every session is signed out, and the wake would end this poll); once
  the owner signs in again the lapse wakes once with how long things were down, then the sessions still signed
  out (to message with `dispatch.py login-recover`), each one woken but silent past the grace (daily), and the
  counts once all have answered.

- the journal pass (interjector/journalpass.py, docs/JOURNAL.md), every poll: core's `journal tick` imports the
  interim day files; a project due its planning pass has its running primary told once a day, and a session that
  has worked journal.silent_hours today with nothing written to the journal is a finding once a day.
- the orchestrator's work log (core `gnomonkit orch`, docs/ORCH-LOG.md), every poll: each open line past its
  check is a finding once a day until it is moved on (`orch note ID --check ...`) or closed.

- the report digest (interjector/digest.py): sessions' routine reports (`dispatch.py report`) wake the session once
  per dispatch.digest_every_minutes while any wait unread; a report marked --blocked or --needs-owner wakes it at once.
- the owner page's drain (interjector/drain.py, `dispatch.py drain`), once an hour while dispatch.drain_relay is set:
  page answers go to the sessions that own their items by script; what is left needs a judgement and wakes.

Routine findings are settled by script (interjector/routine.py, dispatch.routine_settle, on): a journal reminder sent
to the silent session, a job ended from outside put back in line, a second reminder to a sub idle after its nudge,
close-out housekeeping left to the close-out pass. Each goes to the report digest instead of waking anyone, and the
poll keeps running; a settle that fails wakes as before.

Every finding has a class (interjector/routine.py): decide, route, bookkeeping, info or unsure. It exits only when a
finding not already reported and not settled has a class in the wake set (dispatch.wake_classes or `--wake`; by default
decide, route and unsure), printing `WAKE <time> <n> findings: [<class>] <line>` and one line per finding, each
headed by its class. Every exit costs the session that runs it a model turn. Routine classes (bookkeeping a script
did, info) never end it: they go to the report digest, and so does the empty heartbeat after --heartbeat-hours unless
`heartbeat` is a wake class. A work-log line wakes only when it is the orchestrator's and has been overdue longer than
dispatch.orchlog_wake_hours, at most once per line per day. The detached watcher (interjector/orchwatch.py, `dispatch.py
watch`) runs these same checks from a timer with no session at all and messages the orchestrator instead of exiting;
an orchestrator that still runs `poll` in its session starts it once, and again only after acting on a wake. Paused
projects never show in the
resume line (limit-resume skips them); a resume finding names the owner's command that pauses its project,
and `--skip PROJECT` leaves more projects out for this poll only (it can skip, never resume). Answers on published pages are not readable by a script: the
heartbeat is the floor for reading them.

A wake of several findings can be sorted by a local agent before it is printed (interjector/wakedigest.py,
docs/LOCAL-AGENTS.md): off unless dispatch.wake_digest_command names one. It reorders the lines only when
its order holds every finding exactly once, adds one UNVERIFIED headline line, and makes no Claude call.

What it reported is kept in $GNOMONKIT_HOME/dispatch/poll.json, so one finding wakes the session once; a
finding that clears and comes back is new again. Apart from stop enforcement, which messages and stops
sessions as its module says, and the close-out pass, which removes what its rules call finished, it reads
only: it resumes, stops and messages nothing.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

WAKE = "WAKE"
# Queue outcomes that mean a job was ended from outside (a reaper, a crash, a lost process), not by its own exit.
ENDED_FROM_OUTSIDE = ("stopped", "lost", "lease ran out")


def state_path() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "poll.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    p = state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                      # bookkeeping: a lost record means one repeated wake, never a missed one


# ---- the checks: each returns [(key, line)] for what it finds now --------------------------------------------

def _project(row: dict) -> str:
    """The project's folder name: what a paused_projects entry names. A worktree `<name>.worktrees/x` is <name>."""
    path = str(row.get("project") or row.get("folder") or "").replace("\\", "/").rstrip("/")
    parts = [x for x in path.split("/") if x]
    for part in parts:
        if part.endswith(".worktrees") and len(part) > len(".worktrees"):
            return part[: -len(".worktrees")]
    return parts[-1] if parts else ""


def pause_command(name: str, paused=()) -> str:
    """The owner's command that adds `name` to paused_projects, keeping the entries already there."""
    items = [str(x).strip() for x in paused if str(x).strip()]
    if name and name not in items:
        items.append(name)
    return "gnomonkit profile set dispatch.paused_projects=" + ",".join(items)


def _skipped(row: dict, skip: tuple) -> bool:
    from interjector import limitresume as LR
    return bool(LR.is_paused(row.get("project"), list(skip)) or LR.is_paused(row.get("folder"), list(skip)))


def resume_findings(out: dict | None, ready_before: set, skip=(), paused=()) -> tuple[list, set]:
    """Findings from a `limit_resume_sessions(dry_run=True)` result, and the ids ready to resume now. A session
    ready to resume is a finding only when it was ready at the previous poll too: the scheduled resume takes
    it within a poll when it is installed, and a session it leaves is one the orchestrator should look at.
    Its key carries the limit stop it waits on, so it wakes once per session and limit window, and its line
    gives the owner's command that pauses its project. A session in a `skip` project is left out: the
    caller can skip more than the owner's paused_projects, never resume more."""
    found, ready = [], set()
    skip = tuple(skip)
    for r in (out or {}).get("rows") or []:
        rid, name = str(r.get("id") or ""), r.get("name") or r.get("id") or "a session"
        if skip and _skipped(r, skip):
            continue
        action = r.get("action")
        if action == "would resume":
            ready.add(rid)
            if rid in ready_before:
                stop = r.get("stop") if isinstance(r.get("stop"), dict) else {}
                at = stop.get("at")
                proj = _project(r)
                line = f"resume line: {name} is ready to resume and has not been resumed"
                if proj:
                    line += f"; to never resume {proj}, the owner runs: {pause_command(proj, paused)}"
                found.append((f"resume:{rid}:{'' if at is None else at}", line))
        elif action in ("refused", "error"):
            found.append((f"resume-{action}:{rid}", f"resume line: resuming {name} was {action}"
                          + (f": {r['reason']}" if r.get("reason") else "")))
    if (out or {}).get("error"):
        found.append(("resume-error", f"resume line: {out['error']}"))
    return found, ready


def _minutes(job: dict, key: str, now: float) -> int:
    try:
        return int((now - float(job.get(key) or now)) // 60)
    except (TypeError, ValueError):
        return 0


def _job(j: dict) -> str:
    where = os.path.basename(str(j.get("cwd") or "").rstrip("/\\"))
    return f"#{j.get('id')} {j.get('label') or j.get('kind') or 'job'}" + (f" ({where})" if where else "")


def _gone(cwd) -> bool:
    return bool(cwd) and not os.path.isdir(str(cwd))


def queue_findings(snap: dict | None, now: float, wait_min: int, hold_min: int, since: float | None = None) -> list:
    """Findings from the queue's `list --json` snapshot. A job ended from outside before `since` (the poll's
    first run), or in a folder that no longer exists, is not a finding."""
    if not isinstance(snap, dict):
        return []
    found = []
    waiting = snap.get("waiting") or []
    for j in waiting:
        m = _minutes(j, "asked", now)
        if m >= wait_min:
            found.append((f"queue-wait:{j.get('id')}", f"queue: {_job(j)} has waited {m} min for a turn"))
    if waiting:
        for j in snap.get("running") or []:
            m = _minutes(j, "started", now)
            if m >= hold_min and j.get("weight") != "light":
                found.append((f"queue-hold:{j.get('id')}",
                              f"queue: {_job(j)} has held a slot {m} min while {len(waiting)} wait"))
    for e in snap.get("stopped") or []:
        if e.get("outcome") not in ENDED_FROM_OUTSIDE:
            continue                # a job that failed on its own: the session that ran it has the exit code
        ended = e.get("ended")
        if since is not None and isinstance(ended, (int, float)) and ended < since:
            continue                # ended before this watch began: old news
        if _gone(e.get("cwd")):
            continue                # its worktree was removed: nothing to rerun there
        found.append((f"queue-{e.get('outcome')}:{e.get('id')}",
                      f"queue: {_job(e)} {e.get('outcome') or 'stopped'} (exit {e.get('rc')})"
                      + (f"; rerun: gnomonkit queue rerun {e.get('id')}" if e.get("cmd") else "")))
    return found


RECONCILE = "reconcile|"
CLOSEOUT = "closeout:"
JOURNAL = "journal:"
TRUSTMON = "trustmon|"           # gk_trustwatch.KEY
LOGIN = "loginwatch|"            # gk_loginwatch.KEY
ORCHLOG = "orchlog:"
DIGEST = "digest:"               # digest.KEY
DRAIN = "drain:"                 # drain.KEY


EARLY = ":early"                 # routine.EARLY: a line overdue less than dispatch.orchlog_wake_hours


def overdue_s(check, now: float) -> float | None:
    """Seconds a work-log line has been past its check (an ISO time, as core writes it), or None when the check
    cannot be read (then the line is treated as long overdue: it may wake, never hide)."""
    import datetime as _dt
    try:
        t = _dt.datetime.fromisoformat(str(check))
    except (TypeError, ValueError):
        return None
    return now - t.timestamp()


def orchlog_findings(due: list | None, day: str = "", now: float | None = None, early_s: float = 0.0) -> list:
    """(key, line) per work-log line past its check (core's `orch due --json --all-projects`). The key carries the
    check time and the day, so a line whose check was moved on (`orch note --check`) is news again when that time
    passes, and a line left overdue is news again once a day until it is moved on or closed. A line overdue less
    than `early_s` (dispatch.orchlog_wake_hours) gets a key of its own ending in EARLY: it goes to the digest, and
    the same line past that time is a new finding that may wake (routine.classify)."""
    out = []
    for x in due or []:
        if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not x["id"]:
            continue
        what = str(x.get("what") or "")
        what = what if len(what) <= 90 else what[:87] + "..."
        ball = f"; ball: {x['ball']}" if x.get("ball") else ""
        age = overdue_s(x.get("check"), now) if now is not None and early_s > 0 else None
        early = age is not None and age < early_s
        out.append((f"{ORCHLOG}{x.get('project')}:{x['id']}:{x.get('check')}:{day}" + (EARLY if early else ""),
                    f"work log: {x.get('project')} {x['id']} is past its check: {what}{ball} "
                    f"(gnomonkit orch note {x['id']} --check ..., or close it with --proof)"))
    return out


def reconcile_findings(findings: list | None) -> list:
    """(key, line) per finding of the close-out pass (`dispatch.py reconcile`), keyed project|kind|item."""
    out = []
    for f in findings or []:
        if isinstance(f, dict) and f.get("kind"):
            out.append((f"{RECONCILE}{f.get('project')}|{f.get('kind')}|{f.get('item')}",
                        f"close-out: {f.get('project')}: {f.get('kind')} {f.get('item')}"))
    return out


def reconcile_lines(keys: list) -> list:
    """The new close-out findings as one line per project, counted by kind: the details are in
    `dispatch.py reconcile`, so a project with twenty leftover branches is one line, not twenty."""
    by: dict = {}
    for k in keys:
        project, kind = (k[len(RECONCILE):].split("|") + ["", ""])[:2]
        by.setdefault(project, {}).setdefault(kind, 0)
        by[project][kind] += 1
    return [f"close-out: {p}: " + ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items()))
            + " new; `dispatch.py reconcile` lists them with the command that settles each"
            for p, kinds in sorted(by.items())]


OWNER = "owner:"
KEEP = "keep:"
# A check's row whose key starts with HELD is never a wake: it only adds to the held-back count, by the number at
# the end of its key (`held:app:7` adds 7).
HELD = "held:"
# Claude app entries to archive by hand: under this many they are counted in the held-back line, not a wake; past
# it the count wakes the session once for each further multiple.
APP_ENTRIES_WAKE = 10


def owner_findings(items: list | None) -> list:
    """Findings from the owner queue's rows: one per step, keyed by the step alone. A step asked again is the
    same standing step, not news: the standing queue is on the board, and only a step not seen before wakes."""
    found = []
    for it in items or []:
        if isinstance(it, dict) and it.get("ref"):
            who = ", ".join(it.get("sessions") or []) or "a session"
            found.append((f"{OWNER}{it['ref']}",
                          f"owner queue: {it['ref']} {str(it.get('title') or '')[:80]} (asked by {who})"))
    return found


def on_page(ask: dict, shown) -> bool:
    """Whether this owner ask is already on the owner page: a section for its work item whose title holds the
    ask's own title. A second, different ask on the same item is not."""
    ref = str(ask.get("ref") or "").lower()
    title = " ".join(str(ask.get("title") or "").lower().split())[:80]
    for pair in shown or ():
        if isinstance(pair, (tuple, list)) and len(pair) == 2 and pair[0] == ref and title and title in \
                " ".join(str(pair[1]).split()):
            return True
    return False


def owner_read(got) -> tuple:
    """(rows, complete) from what the owner check returned: a list (read whole), or {"items", "complete"} from a
    lookup where some repositories could not be read (a rate limit, a timeout). None stays None."""
    if got is None:
        return None, False
    if isinstance(got, dict):
        return list(got.get("items") or []), bool(got.get("complete", True))
    return list(got), True


# How long a finding stays reported after it was last seen. A finding that drops out of a reading and comes
# back within this window is the same finding: a read that failed part way (a rate limit, a timeout), a restart
# that has not read everything yet, or a state that flaps. Owner asks stand for days, so they are kept longer.
FORGET_S = 6 * 3600.0
OWNER_FORGET_S = 14 * 86400.0
OWNER_PARTIAL_MAX = 3            # partial owner reads in a row before one is taken as whole
STATE_FORMAT = 2                 # poll.json's format; an older file's keys are learned once, not reported


def _seen(v) -> tuple:
    """(first reported, last seen) of a `reported` value: a dict, or the plain time an older poll wrote."""
    if isinstance(v, dict):
        first = float(v["at"]) if isinstance(v.get("at"), (int, float)) else 0.0
        return first, float(v["seen"]) if isinstance(v.get("seen"), (int, float)) else first
    return (float(v), float(v)) if isinstance(v, (int, float)) else (0.0, 0.0)


def forget_after(key: str) -> float:
    return OWNER_FORGET_S if key.startswith(OWNER) else FORGET_S


# ---- the loop ---------------------------------------------------------------------------------------------------

# Every name Tick._safe and the settle pass give a check (tick.current while it runs): the detached watcher
# defers a hang in one of these by that name alone (orchwatch._defer_keys).
CHECK_NAMES = ("resume", "queue", "owner", "on_page", "owner_stale", "health", "enforce", "closeout",
               "keep", "trust", "login", "journal", "digest", "held", "drain", "orchlog", "reconcile",
               "settle", "held_log")


class Tick:
    """One orchestrator's watch. `resume`, `queue` and `owner` are callables returning what the checks read
    (None when unavailable); they are injected so tests need no sessions, queue or GitHub."""

    def __init__(self, resume, queue, owner, wait_min=60, hold_min=120, owner_every_s=1800.0,
                 clock=time.time, skip=(), paused=(), reconcile=None, reconcile_every_s=3 * 3600.0, health=None, enforce=None,
                 closeout=None, owner_stale=None, keep=None, journal=None, trust=None, login=None,
                 orchlog=None, settle=None, digest=None, drain=None, held=None, on_page=None,
                 wake=None, orchlog_wake_after_s: float = 0.0, log=None, resend_s: float | None = None):
        self.resume, self.queue, self.owner = resume, queue, owner
        # The classes that wake (routine.wake_set; dispatch.wake_classes). None: every class wakes, the library's
        # old behaviour; the poll command and the watcher always pass the setting.
        self.wake = None if wake is None else tuple(wake)
        # A work-log line wakes only once it has been overdue this long (dispatch.orchlog_wake_hours); 0: at once.
        self.orchlog_wake_after_s = float(orchlog_wake_after_s or 0.0)
        # Records a finding held for the digest instead of a wake: log({"key", "line", "done", "class"}).
        self.log = log
        # The watcher's re-send interval: a finding it delivered (state["sent"]) that still stands is news again
        # after this long. None: never (the poll's own rule: once until it clears).
        self.resend_s = resend_s
        self.classes: dict = {}       # line -> class, for what the last poll returns
        self.woken: list = []         # (key, line, class) the last poll returns, in order
        self.digested: list = []      # (key, line, class) the last poll held for the digest instead
        self.skip, self.paused = tuple(skip), tuple(paused)
        self.wait_min, self.hold_min, self.owner_every_s = wait_min, hold_min, owner_every_s
        self.clock = clock
        self.ready: set = set()
        self.owner_at = None
        self.owner_rows: list = []
        self.reconcile, self.reconcile_every_s = reconcile, reconcile_every_s
        self.health = health          # returns the health check's last run (health.json), running it first when due
        self.enforce = enforce        # runs one stop-enforcement pass; returns its (key, line) findings
        self.closeout = closeout      # runs the close-out pass (sweep, archive, settle); returns (key, line) findings
        # Marks owner asks nobody waits on any more (interjector/ownerstale.py): called with the rows of a whole
        # read, returns {"open": n, "stale": n} (or None); the count goes in the held-back line, never a wake.
        self.owner_stale = owner_stale
        self.owner_note = None
        # Keeps idle sessions working (interjector/keepgoing.py): one pass, returns its (key, line) findings (a sub
        # still idle after its nudge, a nudge that failed); the nudges themselves are logged, not wakes.
        self.keep = keep
        self.trust = trust            # the folder permissions monitor: returns its (key, line) rows (gk_trustwatch)
        # The sign-in watch (gk_loginwatch, loginrecover): its (key, line) rows. While its HELD lapse row stands no
        # finding wakes anyone: every session is signed out, and a wake would end the poll that sees the login back.
        self.login = login
        self.lapsed = False
        self.journal = journal        # the journal pass (journalpass.py): given its saved memory, (key, line) findings
        self.orchlog = orchlog        # the work-log lines past their check (core's `orch due`), as dicts, or None
        self.held_back = 0            # known findings still standing at the last poll, reported before
        # The routine settle pass (interjector/routine.py): a Settler whose settle(rows) returns (settled, wake).
        # Settled findings go to the report digest instead of waking the session, and the poll keeps running.
        self.settle = settle
        self.settled: list = []       # what the last poll settled
        # The report digest (interjector/digest.py): returns its (key, line) rows for this poll, or None.
        self.digest = digest
        # The owner page's drain (interjector/drain.py), run by its own timer: its leftovers as (key, line), [] when
        # it is off, None when it was not due (what it reported before stays reported).
        self.drain = drain
        # Held actions (interjector/decisions.py): called every poll; raises one owner entry per hold whose
        # condition cleared. It reports nothing to wake on: the entry is the owner's, not the orchestrator's.
        self.held = held
        # The owner page's work items (lower-case refs), or None when it cannot be read: an owner-queue step already
        # on the page is not a finding.
        self.on_page = on_page
        # The detached watcher's time budget (orchwatch.PASS_BUDGET_S): a monotonic time after which no further
        # check starts this poll; each one left out is named in `skipped_checks` and read as unread (its findings
        # stay as they were). None: no budget, the session poll's way. `current` names the check running now.
        self.deadline = None
        self.mono = time.monotonic
        self.skipped_checks: list = []
        self.timings: dict = {}       # seconds each check took this poll (the watcher records them)
        self.current = ""
        # Called with the state before a slow step whose due time it records (the reconcile pass), so a pass that
        # is ended inside that step does not run it again at once. None: nothing saved mid-poll.
        self.checkpoint = None
        # Set by the reconcile callable when it stopped at the deadline with repositories left: it is due again.
        self.reconcile_cut = False
        # The detached watcher builds a tick per pass: it sets this so the owner queue keeps its own interval
        # (state owner_at / owner_rows). A session's poll keeps one tick, and a restarted one reads the queue at once.
        self.persist_owner = False
        # Checks this poll leaves out because one of them was running when the last watcher pass was ended by its
        # watchdog (orchwatch sets it from the state); the ones left out are listed in `deferred_checks`.
        self.defer: set = set()
        self.deferred_checks: list = []

    def over_budget(self) -> bool:
        return self.deadline is not None and self.mono() >= self.deadline

    def _safe(self, fn, name: str | None = None):
        name = (name or getattr(fn, "__name__", "") or "check").removeprefix("_poll_")
        if name in self.defer:
            # This check held up the last pass until its watchdog ended it: this pass runs without it, so what
            # the other checks find is told; it runs again at the next pass.
            self.deferred_checks.append(name)
            return None
        if self.over_budget():
            self.skipped_checks.append(name)
            return None
        outer, self.current = self.current, name     # the pass's own phase ("poll") comes back after the check
        t0 = self.mono()
        try:
            return fn()
        except Exception:  # noqa: BLE001 - a failed poll is never a reason to wake or to stop
            return None
        finally:
            self.current = outer
            self.timings[name] = round(self.timings.get(name, 0.0) + self.mono() - t0, 1)

    def _owner(self, state: dict, reported: dict, now: float) -> bool:
        """Read the owner queue when due; True when this poll read it whole. A read that was not whole (a
        repository could not be read) is tried again on the next poll. A step first seen now wakes only if it
        was asked after the last whole read: one that was there all along and only now could be read is
        standing, not news. Until the first whole read, every step read is learned as standing."""
        if self.persist_owner and self.owner_at is None and isinstance(state.get("owner_at"), (int, float)):
            # A tick built for one pass (the detached watcher) reads when the queue was last read, and what it
            # held, from the state: the queue is read every owner_every_s, not on every pass.
            self.owner_at = float(state["owner_at"])
            self.owner_rows = [tuple(r) for r in state.get("owner_rows") or []
                               if isinstance(r, (list, tuple)) and len(r) == 2]
        if self.owner_at is not None and now - self.owner_at < self.owner_every_s:
            return False
        if "owner" in self.defer:
            self.deferred_checks.append("owner")
            return False
        if self.over_budget():
            self.skipped_checks.append("owner")
            return False
        rows, complete = owner_read(self._safe(self.owner, "owner"))
        if rows is None:
            self.owner_at = state["owner_at"] = now
            return False
        last_whole = state.get("owner_complete_at")
        good = [r for r in rows if isinstance(r, dict) and r.get("ref")]
        shown = self._safe(self.on_page, "on_page") if self.on_page is not None else None
        every = good                      # the stale count reads every ask, shown on the page or not
        if shown:
            good = [r for r in good if not on_page(r, shown)]
        if not complete:
            # A read that stays partial (a repository that keeps failing) is taken as whole after a few polls,
            # so the queue is not read every poll for ever and a new ask can wake again.
            state["owner_partial"] = int(state.get("owner_partial") or 0) + 1
            complete = state["owner_partial"] >= OWNER_PARTIAL_MAX
        for it, (key, _line) in zip(good, owner_findings(good)):
            if key in reported:
                continue
            asked = it.get("last_asked")
            # Standing: read before the first whole read (or the first since an older poll file, which has no
            # whole read on record), or asked before the last whole read.
            if not state.get("owner_baseline") or not isinstance(last_whole, (int, float)) or (
                    isinstance(asked, (int, float)) and asked <= last_whole):
                reported[key] = {"at": now, "seen": now}
        self.owner_rows = owner_findings(good)
        state["owner_rows"] = [list(r) for r in self.owner_rows]
        if not complete:
            return False                  # owner_at stays: the next poll reads it again
        state["owner_partial"] = 0
        state["owner_complete_at"] = now
        state["owner_baseline"] = True
        self.owner_at = state["owner_at"] = now
        if self.owner_stale is not None:
            self.owner_note = self._safe(lambda: self.owner_stale(every), "owner_stale")
        return True

    def poll(self, state: dict) -> list:
        """The findings not reported before, as lines. Updates `state` (what has been reported, and when each
        was last seen) and `held_back` (how many known findings still stand)."""
        now = self.clock()
        self.classes, self.woken, self.digested = {}, [], []
        self.skipped_checks, self.timings, self.deferred_checks = [], {}, []
        # The sessions ready to resume are kept in the state: a restarted poll does not start the two-poll
        # count again, and a finding it already reported stays reported.
        before = self.ready | {str(x) for x in state.get("ready") or []}
        resumed = self._safe(self.resume, "resume")
        found, self.ready = resume_findings(resumed, before, self.skip, self.paused)
        state["ready"] = sorted(self.ready)
        since = state.setdefault("since", now)       # the first run's time: what ended before it is not news
        snap = self._safe(self.queue, "queue")
        found += queue_findings(snap, now, self.wait_min, self.hold_min, since)
        # What has been gone past its forget window is forgotten first, so it can be news again.
        reported = {k: v for k, v in (state.get("reported") or {}).items()
                    if now - _seen(v)[1] <= forget_after(k)}
        # An older poll file keys some findings differently (owner asks, close-out): its first poll with this
        # format learns what stands now instead of reporting it all again.
        migrate = bool(reported) and state.get("format") != STATE_FORMAT
        state["format"] = STATE_FORMAT
        self._owner(state, reported, now)
        from interjector import health as HL
        unread = []                       # prefixes of checks that read nothing this poll: theirs stay as they were
        hl = self._safe(self.health, "health") if self.health is not None else None
        if hl is None:
            unread.append(HL.HEALTH)
        health_rows = [] if hl is None else HL.poll_findings(hl)
        enforced = self._safe(self.enforce, "enforce") if self.enforce is not None else None
        if enforced is None:
            unread.append("stop-enforce:")
        closed = self._safe(self.closeout, "closeout") if self.closeout is not None else None
        if closed is None:
            unread.append(CLOSEOUT)
        kept = self._safe(self.keep, "keep") if self.keep is not None else None
        if kept is None:
            unread.append(KEEP)
        trusted = self._safe(self.trust, "trust") if self.trust is not None else None
        if trusted is None:
            unread.append(TRUSTMON)
        signin = self._safe(self.login, "login") if self.login is not None else None
        if signin is None:
            unread.append(LOGIN)
        jmem = dict(state.get("journal") or {})
        journaled = self._safe(lambda: self.journal(jmem), "journal") if self.journal is not None else None
        if journaled is None:
            unread.append(JOURNAL)
        else:
            state["journal"] = jmem
        reports = self._safe(self.digest, "digest") if self.digest is not None else None
        if reports is None:
            unread.append(DIGEST)
        if self.held is not None:         # held actions whose condition cleared become one owner entry each; no wake
            self._safe(self.held, "held")
        drained = self._safe(self.drain, "drain") if self.drain is not None else None
        if drained is None:
            unread.append(DRAIN)
        due = self._safe(self.orchlog, "orchlog") if self.orchlog is not None else None
        if due is None:
            unread.append(ORCHLOG)
        hold = self.skip + self.paused       # a paused or skipped project's log wakes nobody, like its sessions
        logged = orchlog_findings([x for x in due or [] if not (hold and isinstance(x, dict)
                                                                 and _skipped({"project": x.get("project")}, hold))],
                                  time.strftime("%Y-%m-%d", time.localtime(now)), now, self.orchlog_wake_after_s)
        # The reconcile pass last: it reads every repository (GitHub calls each), so the cheap checks above run
        # first and it gets what is left of a budget. What the checks above learned as standing is in the state
        # before it, since the reconcile's checkpoint saves the state and a pass can be ended inside it.
        state["reported"] = dict(reported)
        recon, held = self._reconcile(state, now)
        if recon is not None and not state.get("reconcile_baseline"):
            for key, _ in recon:          # what was left over before this watch began is not news either
                reported.setdefault(key, {"at": now, "seen": now})
            # A first run cut by the budget did not see every project: the baseline is done by the first whole run.
            if not self.reconcile_cut:
                state["reconcile_baseline"] = True
        if resumed is None:
            unread.append("resume")
        if snap is None:
            unread.append("queue-")
        if held or recon is None:
            unread.append(RECONCILE)
        current = (found + self.owner_rows + (recon or []) + health_rows + (enforced or []) + (closed or [])
                   + (kept or []) + (journaled or []) + (trusted or []) + (signin or []) + logged
                   + (reports or []) + (drained or []))
        held_only = [k for k, _ in current if k.startswith(HELD)]
        self.lapsed = any(k.startswith(HELD + LOGIN + "lapsed") for k in held_only)
        current = [(k, line) for k, line in current if not k.startswith(HELD)]
        if migrate:
            for k, _ in current:
                reported.setdefault(k, {"at": now, "seen": now})
        fresh = [(k, line) for k, line in current if k not in reported]
        if self.resend_s:
            # The watcher's re-send: a finding it delivered that still stands is news again once the interval passed.
            sent = state.get("sent") if isinstance(state.get("sent"), dict) else {}
            seen_fresh = {k for k, _ in fresh}
            fresh += [(k, line) for k, line in current if k not in seen_fresh and isinstance(sent.get(k), (int, float))
                      and now - sent[k] >= self.resend_s]
        # What is current is seen now, and so is what a check that read nothing reported before. The rest stays
        # reported until it has been gone for its forget window (forget_after): a read that failed part way, a
        # restart, or a flap is never news twice.
        cur = {k for k, _ in current}
        out = {}
        for k, v in reported.items():
            first, seen = _seen(v)
            if k in cur or k.startswith(tuple(unread)):
                seen = now
            out[k] = {"at": first, "seen": seen}
        for k in cur - set(out):
            if self.lapsed:
                continue                  # not reported while the login is lapsed: it is news once it is back
            out[k] = {"at": now, "seen": now}
        state["reported"] = {k: v for k, v in out.items() if now - v["seen"] <= forget_after(k)}
        self.held_back = len(cur - {k for k, _ in fresh}) + sum(_held_count(k) for k in held_only)
        if self.lapsed:
            self.held_back += len(fresh)
            return []
        self.settled = []
        if self.settle is not None and fresh and hasattr(self.settle, "balls"):
            self.settle.balls = {(str(x.get("project") or "").lower(), str(x.get("id"))): x.get("ball") or ""
                                 for x in due or [] if isinstance(x, dict) and x.get("id")}
        if self.settle is not None and fresh:
            if "settle" in self.defer:    # it held up a watcher pass: every finding is a wake this pass
                self.deferred_checks.append("settle")
            else:
                outer, self.current = self.current, "settle"
                t0 = self.mono()
                try:
                    self.settled, fresh = self.settle.settle(fresh)
                except Exception:  # noqa: BLE001 - a settle pass that fails leaves every finding a wake, as before
                    self.settled = []
                finally:
                    self.current = outer
                    self.timings["settle"] = round(self.timings.get("settle", 0.0) + self.mono() - t0, 1)
        return self._gate(fresh, state, now)

    def _class(self, key: str) -> str:
        """A finding's class before the gate: the settler's (it knows the orchestrator's project, each line's ball
        and what it moved), else the rule table's. Not known: unsure, which wakes."""
        from interjector import routine as RT
        try:
            if self.settle is not None and hasattr(self.settle, "_class"):
                return self.settle._class(key)
            return RT.classify(key)
        except Exception:  # noqa: BLE001 - a class nobody can work out wakes
            return "unsure"

    def _gate(self, fresh: list, state: dict, now: float) -> list:
        """The wake lines: each finding still standing after the settle pass, by its class. A class not in the wake
        set goes to the digest (self.log) instead. A work-log line wakes at most once per line per day."""
        from interjector import routine as RT
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        woke = {k: v for k, v in (state.get("orchlog_woke") or {}).items() if v == day}
        wake, held = [], []
        for k, line in fresh:
            cls = RT.final_class(k, self._class(k))
            if k.startswith(ORCHLOG) and cls == "decide":
                project, lid = RT.orch_parts(k)
                lk = f"{project.lower()}:{lid}"
                if lk in woke:
                    cls = "info"          # it woke today already: the log's overdue list keeps it
                elif self.wake is None or cls in self.wake:
                    woke[lk] = day
            (wake if self.wake is None or cls in self.wake else held).append((k, line, cls))
        if woke or "orchlog_woke" in state:
            state["orchlog_woke"] = woke
        self.digested = held
        self._log_held(held)
        lines, self.classes, self.woken = [], {}, []
        for k, line, cls in wake:
            if not k.startswith(RECONCILE):
                lines.append(line)
                self.classes[line] = cls
                self.woken.append((k, line, cls))
        for cls in dict.fromkeys(c for k, _, c in wake if k.startswith(RECONCILE)):
            keys = [k for k, _, c in wake if k.startswith(RECONCILE) and c == cls]
            for line in reconcile_lines(keys):
                lines.append(line)
                self.classes[line] = cls
                self.woken.append((RECONCILE + "|".join(keys), line, cls))
        return lines

    def _log_held(self, held: list) -> None:
        """Each held finding as one digest line (close-out reports counted per project). The digest's own rows are
        already in the digest, so they are not written again."""
        if self.log is None or not held:
            return
        if "held_log" in self.defer:      # its digest write held up a watcher pass: the findings stay held, unwritten
            self.deferred_checks.append("held_log")
            return
        why = "held for the digest: its class does not wake (dispatch.wake_classes)"
        rows = [(k, line, cls) for k, line, cls in held if not k.startswith(RECONCILE) and not k.startswith(DIGEST)]
        for cls in dict.fromkeys(c for k, _, c in held if k.startswith(RECONCILE)):
            for line in reconcile_lines([k for k, _, c in held if k.startswith(RECONCILE) and c == cls]):
                rows.append((RECONCILE, line, cls))
        outer, self.current = self.current, "held_log"   # a step of its own: the watcher can leave it out
        t0 = self.mono()
        try:
            for k, line, cls in rows:
                try:
                    self.log({"key": k, "line": line, "done": why, "class": cls})
                except Exception:  # noqa: BLE001 - the digest is a record; the finding is held either way
                    pass
        finally:
            self.current = outer
            self.timings["held_log"] = round(self.timings.get("held_log", 0.0) + self.mono() - t0, 1)

    def held_line(self) -> str:
        """One line: how many known findings are held back (reported before and still standing), and the owner
        queue's stale count when the last whole read marked any."""
        n = self.held_back
        s = f"holding back {n} known finding{'s' if n != 1 else ''} already reported"
        if self.lapsed:
            s += "; the Claude login has lapsed: every wake waits until the owner signs in again"
        note = self.owner_note if isinstance(self.owner_note, dict) else None
        if note and note.get("stale"):
            s += (f"; owner queue: {note.get('open', 0)} open, {note['stale']} marked stale (its work item closed "
                  "or every session that asked is gone)")
        return s

    def _reconcile(self, state: dict, now: float) -> tuple:
        """(the close-out pass's findings as (key, line), or None; whether its last findings were kept because the
        pass was not due). It runs every reconcile_every_s, timed from the state so a restarted poll does not run
        it again at once; half a minute of slack keeps it on the poll nearest its due time."""
        if self.reconcile is None or self.reconcile_every_s <= 0:
            return None, False
        last = state.get("reconcile_at")
        if isinstance(last, (int, float)) and now - last + 30 < self.reconcile_every_s:
            return None, True
        if "reconcile" in self.defer:
            self.deferred_checks.append("reconcile")
            return None, True
        if self.over_budget():
            self.skipped_checks.append("reconcile")
            return None, True
        # Recorded, and saved, before it runs: a pass ended inside it (a killed process) does not run it again at
        # once. Recorded only afterwards, one reconcile that outlasted the pass's slot made every pass rerun it.
        state["reconcile_at"] = now
        if self.checkpoint is not None:
            try:
                self.checkpoint(state)
            except Exception:  # noqa: BLE001 - the final save records it too
                pass
        self.reconcile_cut = False
        rows = self._safe(self.reconcile, "reconcile")
        if self.reconcile_cut:
            # It stopped at the budget with repositories left (they go first next time): due again next poll.
            state.pop("reconcile_at", None)
        if rows is None:
            return None, True             # the pass failed: keep what it found before, wake for nothing
        return reconcile_findings(rows), False


def _held_count(key: str) -> int:
    try:
        return max(1, int(key.rsplit(":", 1)[-1]))
    except ValueError:
        return 1


def labelled(line: str, classes: dict | None) -> str:
    """A finding's line headed by its class (`[decide] ...`): every WAKE line names why it woke the session."""
    return f"[{(classes or {}).get(line) or 'unsure'}] {line}"


def wake_lines(found: list, clock=time.time, held: str | None = None, classes: dict | None = None) -> list:
    stamp = time.strftime("%H:%M", time.localtime(clock()))
    shown = [labelled(x, classes) for x in found]
    head = f"{WAKE} {stamp} {len(found)} finding{'s' if len(found) != 1 else ''}: {shown[0]}"
    return [head] + [f"  - {x}" for x in shown[1:]] + ([f"  ({held})"] if held else [])


def digested_lines(found: list, digest=None, digest_min: int = 3, clock=time.time,
                   held: str | None = None, classes: dict | None = None) -> list:
    """The wake lines, after the local agent's digest (interjector/wakedigest.py) when one is set and the wake
    has at least `digest_min` findings: the findings in its order when that order holds every one exactly
    once, and its note as the second line. Without a digest, or below the minimum, exactly wake_lines()."""
    if digest is None or len(found) < max(2, int(digest_min)):
        return wake_lines(found, clock, held, classes)
    try:
        d = digest(found)
        lines = d.get("lines")
        if not (isinstance(lines, list) and sorted(map(str, lines)) == sorted(map(str, found))):
            lines = found
        note = " ".join(str(d.get("note") or "").split())
    except Exception:  # noqa: BLE001 - the digest is extra; the wake goes out as it would have
        lines, note = found, "local digest skipped: it failed"
    out = wake_lines(lines, clock, held, classes)
    return out[:1] + ([f"  {note}"] if note else []) + out[1:]


def heartbeat_wakes(tick) -> bool:
    """Whether the empty heartbeat ends the poll: only when its class, `heartbeat`, is in the wake set (or the
    tick has no wake set, the library's old behaviour). By default it goes to the digest and the poll runs on."""
    wake = getattr(tick, "wake", None)
    return wake is None or "heartbeat" in wake


def run(tick: Tick, every_s: float = 300.0, heartbeat_s: float = 6 * 3600.0, once: bool = False,
        sleep=time.sleep, out=print, load=load_state, save=save_state, digest=None, digest_min: int = 3) -> int:
    """Poll until a finding of a waking class; print the wake lines and return 0. Every exit costs the session
    that runs it a model turn, so routine classes never end it: they go to the digest. The heartbeat ends it only
    when `heartbeat` is a wake class; otherwise it is one digest line and the poll keeps running. With `once`,
    poll one time and print what it found, or that nothing needs action. `digest` (found -> dict,
    wakedigest.digest bound to its command) sorts and heads a wake of at least `digest_min` findings."""
    start = tick.clock()
    while True:
        state = load()
        found = tick.poll(state)
        save(state)
        if found:
            for line in digested_lines(found, digest, digest_min, tick.clock,
                                      getattr(tick, "held_line", lambda: None)(), getattr(tick, "classes", None)):
                out(line)
            return 0
        if once:
            out(f"nothing new to act on ({tick.held_line()})")
            return 0
        if tick.clock() - start >= heartbeat_s and not getattr(tick, "lapsed", False):
            # (no heartbeat while the login is lapsed: nobody could answer it, and the poll must stay up to see
            # the sign-in come back)
            if heartbeat_wakes(tick):
                out(f"{WAKE} {time.strftime('%H:%M', time.localtime(tick.clock()))} [heartbeat] heartbeat: nothing "
                    f"needed action for {heartbeat_s / 3600:g} h ({tick.held_line()}); read the digest "
                    "(`dispatch.py digest`). Start the poll again only if you still run it in this session")
                return 0
            log = getattr(tick, "log", None)
            if log is not None:
                try:
                    log({"key": "heartbeat", "line": f"heartbeat: nothing needed action for {heartbeat_s / 3600:g} h "
                         f"({tick.held_line()})", "done": "held for the digest: the heartbeat does not wake",
                         "class": "heartbeat"})
                except Exception:  # noqa: BLE001 - a record only
                    pass
            start = tick.clock()
        sleep(every_s)
