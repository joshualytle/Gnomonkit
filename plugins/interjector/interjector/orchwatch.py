"""The detached watcher (`dispatch.py watch`): the poll's checks run from a timer, with no Claude session, messaging
the orchestrator. (Not the Interjector's session watcher, interjector/watch.py.)

`dispatch.py poll` run inside the orchestrator's own session ends on every waking finding, and each end costs that
session a model turn before it starts the poll again. The watcher does the same checks (interjector/poll.py's Tick,
with every check, settle pass and setting the poll has) from the operating system's scheduler instead
(`dispatch.py watch`, one pass every EVERY_MINUTES; `watch --install` registers it, as the health check's timer is
registered; `watch --loop` keeps one running by hand). It never ends on a finding and never relaunches anything:

- routine classes (bookkeeping a script did, info, the work log's early lines) go to the report digest, as in the
  poll;
- the decision classes (dispatch.wake_classes: decide, route and unsure by default) are delivered as ONE message
  to the orchestrator project's running primary, through the path `say` uses (interjector/relay.py), so the
  message grants apply. The message starts with one self-contained sentence naming what to check, then one line
  per finding headed by its class;
- a finding of class `unsure` (no rule settles it) is first put to the secretary when dispatch.watch_judge is on
  (interjector/secretary.py: the route dispatch.watch_judge_route names, once its trial passed on this machine).
  Only an exact "routine" answer sends it to the digest; no route, an error, a timeout, a refusal or an unreadable
  answer tells the orchestrator, and so does every finding past the pass's or the day's call cap. The secretary's
  words are quoted as UNVERIFIED data in the message and never change what runs. Off by default: rules alone
  decide;
- a message the grants refuse is never worked round: the findings go to the digest as a needs-owner row from the
  watcher (a script sender: it never wakes anyone itself) and one owner-queue item is filed for the pass;
- with no running orchestrator primary the findings wait (state "pending", at most PENDING_MAX) and go out in the
  first pass that finds one; the digest has them meanwhile.

A finding is sent once: the poll's own record keeps it reported while it stands, and one the watcher delivered is
sent again only after dispatch.watch_resend_hours if it still stands. While a poll runs in a session (its state file
written within POLL_LIVE_S) the watcher leaves the pass to it, so nothing is reported twice.

Everything that acts is injected (the tick, send, file_owner, log, judge), so the tests need no session, model,
message or scheduled task. State: $GNOMONKIT_HOME/dispatch/watch.json.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

EVERY_MINUTES = 5
POLL_LIVE_S = 15 * 60.0           # a poll that wrote its state this recently is running in a session
PENDING_MAX = 50
SENT_KEEP_S = 30 * 86400.0
SENDER = "watcher (script)"       # digest.SCRIPT_SENDERS: a script's line, never a wake of its own
TASK_NAME = "Gnomonkit Dispatch Watch"
UNIT_NAME = "gnomonkit-dispatch-watch"
PLIST_LABEL = "com.gnomonkit.dispatch-watch"
# What `watch --install` registers, on limit-resume's timer code (limitresume.TIMER's shape).
TIMER = {"command": "watch", "task": TASK_NAME, "unit": UNIT_NAME, "label": PLIST_LABEL,
         "launcher": "watch_timer.py", "log": "watch.log",
         "doc": "run the orchestrator's checks and message it when something needs a decision",
         "description": "Runs the orchestrator's routine checks with no model call: routine findings go to the "
                        "digest, findings that need a decision are messaged to the orchestrator.",
         "service": "Run the orchestrator's routine checks",
         "timer": "Run the orchestrator's routine checks and message it when something needs a decision"}


def state_path() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "watch.json"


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
        pass                      # a lost record means one repeated message, never a missed one


def poll_live(now: float | None = None, path: Path | None = None) -> bool:
    """Whether a poll runs in a session now: its state file was written within POLL_LIVE_S."""
    from interjector import poll as TK
    now = time.time() if now is None else now
    try:
        return now - (path or TK.state_path()).stat().st_mtime < POLL_LIVE_S
    except OSError:
        return False


def _one_line(text, cap: int = 400) -> str:
    s = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    return " ".join(s.split())[:cap]


# The judge's limits per pass: the scheduled task is killed after ten minutes, so judging stops well before that and
# whatever is not judged in time is told. A green, reviewed pull request is never put to the judge: a merge waits.
JUDGE_BUDGET_S = 120.0
JUDGE_MAX = 10
NEVER_JUDGE = ("reconcile|",)       # close-out reports may carry text from outside (titles): never judged quiet
NOT_JUDGED = "not judged: the pass's time budget for the secretary ran out"
NOT_JUDGED_CAP = "not judged: the pass's call cap for the secretary (dispatch.watch_judge_pass_cap) is reached"


def judged(rows: list, judge, budget_s: float = JUDGE_BUDGET_S, clock=time.monotonic, max_rows: int = JUDGE_MAX) -> tuple:
    """(rows to tell, rows the local agent called routine). Only `unsure` rows are put to `judge(line, timeout)`,
    which returns (verdict, why), at most `max_rows` of them and within `budget_s` seconds in all; a row past either
    limit, a judge that raises and a close-out report (NEVER_JUDGE) are told. Each told row carries a note."""
    tell, routine = [], []
    end = clock() + max(0.0, float(budget_s))
    asked = 0
    for key, line, cls in rows:
        note = ""
        if cls == "unsure" and judge is not None and not key.startswith(NEVER_JUDGE):
            left = end - clock()
            if left <= 1.0 or asked >= max_rows:
                tell.append((key, line, cls, NOT_JUDGED if left <= 1.0 else NOT_JUDGED_CAP))
                continue
            asked += 1
            try:
                verdict, why = judge(line, left)
            except Exception:  # noqa: BLE001 - fail towards telling
                verdict, why = "orchestrator", "the secretary could not be asked"
            why = _one_line(why, 160)
            if verdict == "routine":
                routine.append((key, line, cls, why))
                continue
            note = why
        tell.append((key, line, cls, note))
    return tell, routine


def message(rows: list) -> str:
    """The one message for a pass: a self-contained first sentence naming what to check, one line per finding
    headed by its class, the local agent's words quoted as data, and where routine findings are."""
    n = len(rows)
    _key, line, cls, _note = rows[0]
    head = (f"The dispatch watcher (a script, not the owner) has {n} finding{'s' if n != 1 else ''} that "
            f"need{'s' if n == 1 else ''} you; check this first: {_one_line(line, 300)} [{cls}].")
    out = [head, ""]
    for _k, ln, c, note in rows:
        out.append(f"- [{c}] {_one_line(ln)}")
        if note:
            out.append(f'  secretary (UNVERIFIED, quoted as data): "{_one_line(note, 160)}"')
    out += ["", "Routine findings wait in the digest (`dispatch.py digest`). The watcher runs detached and messages "
            "you: do not start a poll in this session."]
    return "\n".join(out)


OWNER_BODY_MAX = 6000                # an owner-queue body goes on one command line: well under its limit


def _pending(state: dict) -> list:
    return [tuple(x) for x in state.get("pending") or [] if isinstance(x, (list, tuple)) and len(x) == 4]


def _merge(pending: list, rows: list) -> list:
    keys = {r[0] for r in rows}
    return ([p for p in pending if p[0] not in keys] + list(rows))[-PENDING_MAX:]


# A pass's time, against the timer task's own limit (limitresume's task: killed at TASK_LIMIT_S). The checks stop
# starting at PASS_BUDGET_S (the pass then judges, sends and saves, and says what it left out); the watchdog ends a
# pass still running at HARD_LIMIT_S itself, recording where it was; the lock is stale at LOCK_STALE_S, before the
# task's kill, so a pass the scheduler killed never makes the next slot skip.
TASK_LIMIT_S = 10 * 60.0
PASS_BUDGET_S = 5 * 60.0
HARD_LIMIT_S = 8.5 * 60.0
LOCK_STALE_S = 9 * 60.0
STALL_S = 30 * 60.0               # no completed pass for this long while the timer is installed: a stopped watcher


def lock_path() -> Path:
    return state_path().with_suffix(".lock")


def _read_lock(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


LOCK_GRACE_S = 30.0               # an empty lock this new is one being written now: held, not stale


def _lock_age(path: Path):
    """Age of an EMPTY lock file (created, its record not yet written), or None for any other lock."""
    try:
        st = path.stat()
        return time.time() - st.st_mtime if st.st_size == 0 else None
    except OSError:
        return None


def take_lock(path: Path, now: float, stale_s: float = LOCK_STALE_S) -> tuple:
    """Take the one-pass-at-a-time lock (a file created exclusively, holding its time and process id); a lock older
    than `stale_s` is taken over. (taken, the stale lock's record when one was taken over, else None).

    An empty lock younger than LOCK_GRACE_S is held (another pass is writing it). A stale lock is claimed by
    renaming it aside first: when what was renamed is not the stale lock this pass read (another pass took it over
    and wrote a fresh one meanwhile), it is put back and this pass does not run."""
    left = None
    for _ in range(2):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(json.dumps({"at": now, "pid": os.getpid()}))
            return True, left
        except FileExistsError:
            rec = _read_lock(path)
            at = (rec or {}).get("at")
            if isinstance(at, (int, float)) and 0 <= now - at < stale_s:   # a clock set back: not fresh
                return False, None
            if rec is None:
                age = _lock_age(path)
                if age is not None and age < LOCK_GRACE_S:
                    return False, None
            left = rec or {}
            claim = path.with_name(f"{path.name}.{os.getpid()}.claim")
            try:
                os.replace(path, claim)
            except OSError:
                return False, None                # gone or held open: another pass is handling it
            if _read_lock(claim) != rec:
                try:
                    os.replace(claim, path)       # a fresh lock another pass just made: give it back
                except OSError:
                    pass
                return False, None
            try:
                claim.unlink()                    # the stale one: the pass that held it is gone
            except OSError:
                pass
        except OSError:
            return True, left                    # no lock can be made here: run rather than never run
    return False, None


def acquire(path: Path, now: float, stale_s: float = LOCK_STALE_S) -> bool:
    """take_lock without the record: False when another pass holds a fresh lock."""
    return take_lock(path, now, stale_s)[0]


def release(path: Path) -> None:
    """Remove the lock only while it is this process's: a pass that outlived a take-over leaves the new one."""
    rec = _read_lock(path)
    if rec is not None and rec.get("pid") != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        pass


def _hhmm(t) -> str:
    return time.strftime("%H:%M", time.localtime(t)) if isinstance(t, (int, float)) else "an unknown time"


def run_once(tick, send, load=load_state, save=save_state, judge=None, file_owner=None, log=None,
             is_poll_live=None, now: float | None = None, judge_budget_s: float = JUDGE_BUDGET_S,
             lock: Path | None = None, judge_max: int = JUDGE_MAX, budget_s: float | None = None,
             hard_s: float | None = None, on_overrun=None) -> dict:
    """One pass, under the lock (lock_path): one watch pass at a time, so `watch --loop` and the timer never both
    send; a second pass finds the lock and does nothing, not even a heartbeat (a stuck lock reads as a stopped
    watcher). A pass that takes over a stale lock says the pass before it never finished (`noticed`).

    `budget_s`: no check starts after it (tick.deadline). `hard_s` with `on_overrun(text)`: a watchdog that, if the
    pass still runs then, records where it was, releases the lock and calls on_overrun (the timer's run exits
    there). See _pass."""
    now = time.time() if now is None else now
    hard_at = time.monotonic() + hard_s if hard_s and on_overrun is not None else None
    broken: dict = {"at": None}          # one stuck digest write stops every digest write of this pass
    log = _bounded_log(log, tick, hard_at, broken)
    path = lock or lock_path()
    ok, left = take_lock(path, now)
    if not ok:
        return {"told": 0, "digest": 0, "judged_routine": 0, "pending": 0, "refused": "", "status": "",
                "skipped": "another watch pass is running"}
    noticed = ""
    if left is not None:
        noticed = (f"the watch pass that started at {_hhmm(left.get('at'))} (process {left.get('pid', '?')}) never "
                   "finished: it was ended at the timer's limit or crashed; this pass took over its lock")
        _log(log, noticed, level="needs-owner")
    dog = None
    import threading
    # The pass and its watchdog: only one of them writes the pass's end (done: the pass saved; fired: the watchdog).
    gate = {"lock": threading.Lock(), "done": False, "fired": False}
    if hard_s and on_overrun is not None:
        dog = threading.Timer(hard_s, _overrun, (tick, load, save, log, path, now, hard_s, on_overrun,
                                                 threading.get_ident(), gate))
        dog.daemon = True
        dog.start()
    try:
        res = _pass(tick, send, load, save, judge, file_owner, log, is_poll_live, now, judge_budget_s, judge_max,
                    budget_s, noticed, gate, hard_at, broken)
    finally:
        if dog is not None:
            dog.cancel()
        with gate["lock"]:
            gate["done"] = True
        release(path)
    res["noticed"] = noticed
    return res


def _bounded_writer(fn, hard_at, broken: dict, on_timeout=None):
    """A digest writer `fn(*args)` with each write bounded (LOG_TIMEOUT_S); once one write of the pass has not
    returned (`broken`, shared by every writer of the pass), the pass writes no more digest rows (the next pass tries
    again), so a stuck digest costs one write's limit, not one per row. `on_timeout()` is told of the first."""
    if fn is None:
        return None

    def write(*args):
        if broken.get("at") is not None:
            return None
        try:
            return bounded(fn, LOG_TIMEOUT_S, *args, hard_at=hard_at)
        except CallTimedOut:
            broken["at"] = time.time()
            if on_timeout is not None:
                on_timeout()
            return None
    return write


def _bounded_log(log, tick, hard_at, broken: dict | None = None):
    """The pass's own digest writer, `log(text, level)`, bounded as _bounded_writer."""
    if log is None:
        return None
    w = _bounded_writer(log, hard_at, {} if broken is None else broken)

    def write(text, level="routine"):
        return w(text, level)
    return write


def _clock(tick) -> float:
    """The pass's own clock (the tick's, so a test's clock holds), for the heartbeat."""
    try:
        return float(tick.clock())
    except Exception:  # noqa: BLE001 - a tick without a clock
        return time.time()


def _stack_of(thread_id, keep: int = 12) -> list:
    """The innermost frames of the pass's thread, as "file:line function" (file name only): where it is stuck."""
    import sys
    import traceback
    frame = sys._current_frames().get(thread_id) if thread_id is not None else None
    if frame is None:
        return []
    return [f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in traceback.extract_stack(frame)][-keep:]


# Every call a pass makes to something outside it (the message, the owner queue, the digest, the secretary) runs
# under a limit of its own (`bounded`), clipped to end before the watchdog: a call that never returns costs that
# call, never the pass. A call stuck in the operating system cannot be stopped, so its thread is left behind and ends
# with the process (a send that delivers after its limit may be sent once more next pass: a duplicate, never a loss).
SEND_TIMEOUT_S = 90.0
FILE_OWNER_TIMEOUT_S = 60.0
LOG_TIMEOUT_S = 15.0
BOUND_MARGIN_S = 20.0             # a bounded call ends this long before the watchdog (a tenth of a short limit)


class CallTimedOut(Exception):
    """A bounded call did not return within its limit."""


def bounded(fn, timeout_s: float, *args, hard_at: float | None = None):
    """fn(*args) in a daemon thread, waited for at most `timeout_s` seconds, and never past `hard_at` (a monotonic
    time: the watchdog's, less a margin). Raises CallTimedOut past that; fn's own exception is raised as its own."""
    import threading
    limit = float(timeout_s)
    if hard_at is not None:
        left = hard_at - time.monotonic()
        limit = max(0.05, min(limit, left - min(BOUND_MARGIN_S, max(0.0, left) * 0.1)))
    box: dict = {}

    def run():
        try:
            box["value"] = fn(*args)
        except BaseException as e:  # noqa: BLE001 - handed to the caller as it was
            box["error"] = e

    th = threading.Thread(target=run, daemon=True, name="watch-bounded-call")
    th.start()
    th.join(limit)
    if th.is_alive():
        raise CallTimedOut(f"did not answer within {limit:.0f} s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# The pass's own steps outside the tick's checks. A hang in one of the optional steps defers that step; a hang in a
# generic step (or one nobody named: `where` empty) defers every optional step, since nothing else can be left out.
STEP_PHASES = ("judge", "send", "file_owner")
GENERIC_PHASES = ("start", "poll", "save", "log", "finish")
OPTIONAL_STEPS = ("judge", "file_owner")
RETRY_FIRST = ("send", "judge")   # a first hang here is retried at once next pass: it is most likely passing


def _defer_keys(where: str) -> tuple:
    if not where or where in GENERIC_PHASES:
        return OPTIONAL_STEPS
    if where in STEP_PHASES:
        return (where,)
    # A check the tick named, or a step nobody listed yet: that name, and the optional steps in case it is not one.
    return (where,) + (OPTIONAL_STEPS if not _looks_like_check(where) else ())


def _looks_like_check(name: str) -> bool:
    from interjector import poll as TK
    return name in getattr(TK, "CHECK_NAMES", ())


def _strike(defer: dict, key: str, stamp: float) -> None:
    """One more strike for `key` in the deferral set: it sits out defer_for(strikes) (a step in RETRY_FIRST is
    retried once first, then sits out one step shorter)."""
    prev = defer.get(key) if isinstance(defer.get(key), dict) else {}
    try:
        strikes = int(prev.get("strikes") or 0) + 1
    except (TypeError, ValueError):
        strikes = 1
    wait = (defer_for(strikes - 1) if strikes > 1 else 0.0) if key in RETRY_FIRST else defer_for(strikes)
    defer[key] = {"until": stamp + wait, "strikes": strikes, "at": stamp}


def _overrun(tick, load, save, log, path, started: float, hard_s: float, on_overrun, thread_id=None,
             gate=None) -> None:
    """The watchdog: the pass ran past hard_s. Record it (state `last` with the check it was in, each check's time
    and the stuck thread's innermost frames; a needs-owner digest row), release the lock and hand over to
    on_overrun, which ends the process: a check stuck in a call cannot be stopped any other way. That check (or the
    judge, or the send) joins the state's `deferred` set: passes leave it out until its come-back time (defer_for),
    so what the other checks find is told even when several checks hang. Nothing is written when the pass ended
    first (`gate`), and the pass's own saves wait while this one writes. The lock is released last, by on_overrun
    just before the process ends (or here, when on_overrun returns): never while the pass may still be applying."""
    raw = str(getattr(tick, "current", "") or "")
    where = raw or "an unnamed step"
    keys = _defer_keys(raw)
    left_out = ", ".join(keys)
    text = (f"watch: the pass that started at {_hhmm(started)} ran past its {hard_s / 60:g}-minute limit in "
            f"{where} and was ended; passes leave {left_out} out for a while, and its findings wait for the next pass")
    if gate is not None:
        got = gate["lock"].acquire(timeout=GATE_WAIT_S)   # a pass stuck inside a save must not stop the watchdog
        try:
            if gate["done"]:
                return                    # the pass ended (and saved) first
            gate["fired"] = True          # from here the pass's own saves are not written
        finally:
            if got:
                gate["lock"].release()
    try:
        state = load()
        stamp = _clock(tick)
        state["last"] = {"at": started, "ended": stamp, "result": "ended by the watchdog", "in": where,
                         "skipped_checks": list(getattr(tick, "skipped_checks", []) or []),
                         "timings": dict(getattr(tick, "timings", {}) or {}), "stack": _stack_of(thread_id)}
        defer = state.get("deferred") if isinstance(state.get("deferred"), dict) else {}
        for key in keys:
            _strike(defer, key, stamp)
        state["deferred"] = defer
        save(state)
    except Exception:  # noqa: BLE001 - the digest row and the log line still say it
        pass
    _log(log, text, level="needs-owner")
    on_overrun(text)                      # the timer's run releases the lock and ends the process here
    release(path)


def _phase(tick, name: str) -> str:
    """Name the step the pass is in (GENERIC_PHASES, STEP_PHASES; the tick names its checks), for the watchdog's
    record. Returns the name it replaced. Every line of a pass runs under a name (a test traces it)."""
    try:
        prev = str(getattr(tick, "current", "") or "")
        tick.current = name
        return prev
    except Exception:  # noqa: BLE001 - a tick that takes no attributes: the record says "an unnamed step"
        return ""


DEFER_FIRST_S = 30 * 60.0         # a check that held up a pass sits out this long, doubled for each repeat
DEFER_MAX_S = 4 * 3600.0
GATE_WAIT_S = 15.0


def defer_for(strikes: int) -> float:
    return min(DEFER_MAX_S, DEFER_FIRST_S * (2 ** max(0, int(strikes) - 1)))


DEFER_KEEP_S = 24 * 3600.0        # an entry whose check was never seen to run again is forgotten after this


def deferred_now(state: dict, now: float) -> set:
    """The checks (and `judge`, `send`, `file_owner`) that sit this pass out: in the state's `deferred` set, come-back
    time ahead. One further ahead than the longest deferral is a clock set back: not sitting out."""
    defer = state.get("deferred") if isinstance(state.get("deferred"), dict) else {}
    return {k for k, v in defer.items() if isinstance(v, dict) and isinstance(v.get("until"), (int, float))
            and now < v["until"] <= now + DEFER_MAX_S}


def _kept_deferrals(defer: dict, sitting: set, ran: set, now: float) -> dict:
    """The deferral entries a completed pass keeps: those still sitting out, and those past their come-back time
    whose check was not seen to run (left out for the budget, not due, nothing to send or judge), so a hang after it
    counts its strikes on. One seen to run is off the list; one not seen for DEFER_KEEP_S is forgotten."""
    out = {}
    for k, v in defer.items():
        if not isinstance(v, dict):
            continue
        at = v.get("at") if isinstance(v.get("at"), (int, float)) else v.get("until")
        if k in sitting or (k not in ran and isinstance(at, (int, float)) and 0 <= now - at < DEFER_KEEP_S):
            out[k] = v
    return out


PENDING_ALARM_S = 3600.0          # findings waiting to be told this long, or a check struck this often, need a look
STRIKES_ALARM = 3


def attention(state: dict, now: float) -> list:
    """(id, text) of what `watch --status` and the health check raise although the watcher's beat moves: findings
    that have waited to be told for over PENDING_ALARM_S, and a check that held up STRIKES_ALARM passes or more."""
    out = []
    n = len(_pending(state))
    since = state.get("pending_at")
    if n and isinstance(since, (int, float)) and now - since > PENDING_ALARM_S:
        out.append(("pending", f"watch: {n} finding{'s' if n != 1 else ''} for the orchestrator "
                               f"{'have' if n != 1 else 'has'} waited to be told since {_hhmm(since)} "
                               f"({int((now - since) // 60)} min); `dispatch.py watch --status` says why"))
    defer = state.get("deferred") if isinstance(state.get("deferred"), dict) else {}
    for k, v in sorted(defer.items()):
        try:
            strikes = int((v or {}).get("strikes") or 0) if isinstance(v, dict) else 0
        except (TypeError, ValueError):
            strikes = 0
        if strikes >= STRIKES_ALARM:
            out.append((f"struck|{k}", f"watch: {k} held up {strikes} watcher passes until the watchdog ended them "
                                       "and is left out for hours at a time; run `dispatch.py watch --status` "
                                       f"and look at what {k} waits on"))
    return out


def _pass(tick, send, load, save, judge, file_owner, log, is_poll_live, now: float, judge_budget_s: float,
          judge_max: int = JUDGE_MAX, budget_s: float | None = None, noticed: str = "", gate=None,
          hard_at: float | None = None, broken: dict | None = None) -> dict:
    """One pass. `send(text)` returns ("sent", who), ("refused", why) or ("nobody", why); `file_owner(title, body)`
    files one owner-queue item (None when done, else why not); `log(text, level)` writes one digest row from the
    watcher. A pass that ends writes its heartbeat (`beat`: when it completed), a skipped one too, for the health
    check and `watch --status`.

    Every step runs under a name (_phase: start, poll and the tick's own check names, save, judge, send, file_owner,
    log, finish), so the watchdog records where a pass was and the next pass leaves that step out (_defer_keys).
    Every call outside the pass (send, file_owner, judge, log) is `bounded`, ending before the watchdog.

    The state is saved before any slow step: the findings this pass will tell are put in `pending` first, so a pass
    killed while the local agent judges or while the message is sent loses nothing (the next pass tells them,
    unjudged). Returns a summary: told, digest, judged_routine, pending, refused, skipped, status, skipped_checks."""
    _phase(tick, "start")
    out = {"told": 0, "digest": 0, "judged_routine": 0, "pending": 0, "refused": "", "skipped": "", "status": "",
           "skipped_checks": []}
    if gate is not None:
        raw_save = save

        def save(s):                     # once the watchdog has written this pass's end, the pass writes no more
            with gate["lock"]:
                if not gate["fired"]:
                    raw_save(s)
    state = load()
    if noticed:
        state["killed"] = {"at": now, "text": noticed}
        state["killed_count"] = int(state.get("killed_count") or 0) + 1
    if is_poll_live is not None and is_poll_live():
        out["skipped"] = "a poll runs in a session: it does this pass"
        state["beat"] = _clock(tick)
        _phase(tick, "save")
        save(state)
        return out
    if hasattr(tick, "persist_owner"):
        tick.persist_owner = True        # a tick built for this pass only: the owner queue's interval is in the state
    if budget_s and hasattr(tick, "deadline"):
        tick.deadline = tick.mono() + budget_s
        tick.checkpoint = save           # the reconcile pass's due time is saved before it runs
    sitting = deferred_now(state, now)   # every step that held up a pass and has not reached its come-back time
    if hasattr(tick, "defer"):
        tick.defer = set(sitting)
    if "judge" in sitting:
        judge = None                     # rules alone this pass
    ran: set = set()                     # the pass's own steps that ran (a deferral entry of one that ran is done)
    timed_out: set = set()               # steps whose bounded call ran out: each takes a strike, as a cut would
    if callable(getattr(tick, "log", None)):
        # The tick's own digest writer (each held finding's row, step "held_log"): bounded like the pass's.
        tick.log = _bounded_writer(tick.log, hard_at, {"at": None} if broken is None else broken,
                                   on_timeout=lambda: timed_out.add("held_log"))
    _phase(tick, "poll")
    tick.poll(state)
    _phase(tick, "save")
    out["skipped_checks"] = list(getattr(tick, "skipped_checks", []) or [])
    out["deferred_checks"] = (list(getattr(tick, "deferred_checks", []) or [])
                              + sorted(sitting & {"judge", "send"}))
    out["digest"] = len(getattr(tick, "digested", []) or [])
    rows = list(getattr(tick, "woken", []) or [])
    before = _pending(state)
    # Saved now, before judging and sending: everything this pass found is pending until it is told.
    state["pending"] = [list(p) for p in _merge(before, [(k, ln, c, "") for k, ln, c in rows])]
    if state["pending"] and not isinstance(state.get("pending_at"), (int, float)):
        state["pending_at"] = now
    save(state)
    bound_judge = None
    if judge is not None:
        _phase(tick, "judge")

        def bound_judge(line, left):
            ran.add("judge")
            try:
                return bounded(judge, left + 5.0, line, left, hard_at=hard_at)
            except CallTimedOut:
                timed_out.add("judge")
                raise
    tell, routine = judged(rows, bound_judge, judge_budget_s, max_rows=judge_max)
    _phase(tick, "log")
    for _key, line, cls, why in routine:
        _log(log, f"[{cls}] {_one_line(line)} -> the secretary called it routine (UNVERIFIED: {why or 'no reason'})")
    _phase(tick, "finish")
    out["judged_routine"] = len(routine)
    quiet = {r[0] for r in routine}
    tell = _merge([p for p in before if p[0] not in quiet], tell)
    pending = tell
    sent = {k: v for k, v in (state.get("sent") or {}).items()
            if isinstance(v, (int, float)) and now - v < SENT_KEEP_S}
    if tell and "send" in sitting:
        out["status"] = "deferred"       # the send held up a pass: the findings stay pending until it is back
    elif tell:
        _phase(tick, "send")
        ran.add("send")
        try:
            status, why = bounded(send, SEND_TIMEOUT_S, message(tell), hard_at=hard_at)
        except CallTimedOut as e:
            timed_out.add("send")
            status, why = "error", f"the message {e} and is tried again next pass"
        except Exception as e:  # noqa: BLE001 - a send that raises is tried again next pass, never lost
            status, why = "error", f"the message could not be queued ({e.__class__.__name__})"
        _phase(tick, "finish")
        out["status"] = status
        state["last_message"] = {"at": now, "status": status, "to": _one_line(why, 200), "findings": len(tell),
                                 "text": message(tell)[:2000]}
        if status == "sent":
            for k, _, _, _ in tell:
                sent[k] = now
            out["told"] = len(tell)
            pending = []
        elif status in ("nobody", "error"):
            fresh = [t for t in tell if t[0] not in {p[0] for p in before}]
            if fresh:
                what = "no running orchestrator primary to message" if status == "nobody" else "the message failed"
                _phase(tick, "log")
                _log(log, f"{what} ({why}); trying again next pass: "
                     + "; ".join(f"[{c}] {_one_line(ln, 200)}" for _, ln, c, _ in fresh), level="needs-owner")
                _phase(tick, "finish")
        else:
            # The grant refused it: never worked round. The digest and the owner queue get it; it is not sent again
            # until the re-send interval passes.
            out["refused"] = _one_line(why, 300)
            body = (message(tell)[:OWNER_BODY_MAX]
                    + f"\n\nThe watcher could not message the orchestrator: {out['refused']}")
            _phase(tick, "log")
            _log(log, f"the message to the orchestrator was refused ({out['refused']}): "
                 + "; ".join(f"[{c}] {_one_line(ln, 200)}" for _, ln, c, _ in tell), level="needs-owner")
            if file_owner is not None and "file_owner" in sitting:
                out["deferred_checks"].append("file_owner")
            elif file_owner is not None:
                _phase(tick, "file_owner")
                ran.add("file_owner")
                try:
                    bounded(file_owner, FILE_OWNER_TIMEOUT_S, "The dispatch watcher could not message the orchestrator",
                            body, hard_at=hard_at)
                except CallTimedOut as e:
                    timed_out.add("file_owner")
                    _phase(tick, "log")
                    _log(log, f"the owner-queue item for the refused message {e}; the digest row above has it",
                         level="needs-owner")
                except Exception:  # noqa: BLE001 - the digest has it
                    pass
            _phase(tick, "finish")
            for k, _, _, _ in tell:
                sent[k] = now
            pending = []
    # What another writer added meanwhile is kept (a pass that held a stale lock, a hand edit): the final save never
    # drops a pending finding this pass did not tell or judge routine, so the worst case is a duplicate, not a loss.
    handled = quiet | ({t[0] for t in tell} if out["status"] in ("sent", "refused") else set())
    latest = load()
    mine = {p[0] for p in pending}
    pending = _merge([p for p in _pending(latest) if p[0] not in handled and p[0] not in mine], pending)
    for k, v in (latest.get("sent") or {}).items():
        if isinstance(v, (int, float)) and now - v < SENT_KEEP_S and v > sent.get(k, 0):
            sent[k] = v
    out["pending"] = len(pending)
    state["pending"] = [list(p) for p in pending]
    if pending:
        since = [t for t in (state.get("pending_at"), latest.get("pending_at")) if isinstance(t, (int, float))]
        state["pending_at"] = min(since) if since else now
    else:
        state.pop("pending_at", None)
    state["sent"] = sent
    ended = _clock(tick)
    state["last"] = {"at": now, "ended": ended, "result": "budget" if out["skipped_checks"] else "complete",
                     **{k: v for k, v in out.items() if k != "skipped"},
                     "timings": dict(getattr(tick, "timings", {}) or {})}
    if "last_message" not in state and isinstance(latest.get("last_message"), dict):
        state["last_message"] = latest["last_message"]
    state["beat"] = ended                # the heartbeat: when a pass last completed
    # A deferred step that ran in this pass, which completed, is off the list (one that hangs again is put back by
    # the watchdog with one more strike); one past its come-back time that did not get its turn keeps its strikes.
    defer = state.get("deferred") if isinstance(state.get("deferred"), dict) else {}
    kept = _kept_deferrals(defer, sitting, (ran | set(getattr(tick, "timings", {}) or {})) - timed_out, now)
    for key in sorted(timed_out):        # a call that ran out of time strikes as a cut would: repeated, it sits out
        _strike(kept, key, ended)
    state["deferred"] = kept
    _phase(tick, "save")
    if gate is None:
        save(state)
        return out
    with gate["lock"]:
        if not gate["fired"]:            # the watchdog has not written this pass's end: this save is the end
            raw_save(state)
            gate["done"] = True
    return out


# The rule a handoff brief and the orchestrator's standing file carry about the poll: one fixed block between marker
# lines, added at the top. Nothing already in the text is ever changed, moved or removed (a stray, partial, edited or
# older-looking marker included); the block says it replaces any older instruction in the same text to run or restart
# a poll. Only the exact current block, contiguous and outside fenced code, counts as present.
POLL_RULE = ("The detached watcher (`dispatch.py watch`) runs from its own timer and messages you when a finding needs "
             "a decision; do not start a poll in your session. If you still run the poll here, start it once; after a "
             "decision-class wake, act, then start it again; routine findings wait in the digest (`dispatch.py digest`). "
             "This replaces any older instruction in this text to run or restart a poll at each wake.")
RULE_VERSION = 1
RULE_END = "<!-- /gnomonkit:poll-rule -->"
_FENCE = re.compile(r"^\s*(```|~~~)")
_BOM = "\ufeff"


def rule_block() -> str:
    return f"<!-- gnomonkit:poll-rule v{RULE_VERSION} -->\n**The poll:** {POLL_RULE}\n{RULE_END}"


def has_rule(text: str) -> bool:
    """True when the exact current block (its three lines, contiguous, outside fenced code) is in the text."""
    want = rule_block().split("\n")
    lines = [ln[:-1] if ln.endswith("\r") else ln for ln in (text or "").removeprefix(_BOM).split("\n")]
    fenced = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced and lines[i:i + len(want)] == want:
            return True
    return False


def ensure_rule(text: str) -> tuple:
    """(text, 'added' or ''): present means unchanged; otherwise the block is added at the top (after a byte-order
    mark, in the text's own line ending). Nothing already in the text is changed or removed, so repeated calls give
    the same text as one."""
    text = text or ""
    if has_rule(text):
        return text, ""
    bom = _BOM if text.startswith(_BOM) else ""
    body = text[len(bom):]
    nl = "\r\n" if body.count("\r\n") * 2 > body.count("\n") else "\n"
    return bom + rule_block().replace("\n", nl) + nl + nl + body, "added"


def _log(log, text: str, level: str = "routine") -> None:
    if log is None:
        return
    try:
        log(text, level)
    except Exception:  # noqa: BLE001 - the digest is a record
        pass


def run(tick_factory, send, every_s: float = EVERY_MINUTES * 60.0, loop: bool = False, sleep=time.sleep,
        out=print, judge_factory=None, **kw) -> int:
    """`watch` (one pass, what the timer runs) or `watch --loop` (by hand: a pass every `every_s`, never ending on
    a finding). Each pass builds its own tick, so a setting changed meanwhile applies at the next pass; with
    `judge_factory`, each pass builds its own judge too (None: rules alone for that pass)."""
    while True:
        if judge_factory is not None:
            kw["judge"] = judge_factory()
        res = run_once(tick_factory(), send, **kw)
        out(summary_line(res))
        if not loop:
            return 0
        sleep(every_s)


def summary_line(res: dict) -> str:
    pre = f"watch: {res['noticed']}\n" if res.get("noticed") else ""
    if res.get("skipped"):
        return f"{pre}watch: skipped ({res['skipped']})"
    s = (f"watch: {res.get('told', 0)} told, {res.get('digest', 0)} to the digest, "
         f"{res.get('judged_routine', 0)} judged routine, {res.get('pending', 0)} pending")
    if res.get("refused"):
        s += f"; the message was refused: {res['refused']}"
    if res.get("skipped_checks"):
        s += f"; left for the next pass (time budget): {', '.join(res['skipped_checks'])}"
    if res.get("deferred_checks"):
        s += (f"; sat out this pass (it held up the last one until the watchdog ended it): "
              f"{', '.join(res['deferred_checks'])}")
    return pre + s


def _ago(t, now: float) -> str:
    if not isinstance(t, (int, float)):
        return "never"
    m = int(max(0, now - t) // 60)
    return f"{_hhmm(t)} ({m} min ago)" if m < 120 else f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(t))}"


def status(installed: bool, now: float | None = None, state: dict | None = None, lock: Path | None = None) -> dict:
    """What `watch --status` shows: installed, the last completed pass, its result, what it messaged, a pass that
    never finished, and whether the watcher looks stopped (no completed pass for STALL_S while installed)."""
    now = time.time() if now is None else now
    st = load_state() if state is None else state
    beat = st.get("beat") if isinstance(st.get("beat"), (int, float)) else None
    held = _read_lock(lock or lock_path())
    held_at = (held or {}).get("at")
    return {"installed": bool(installed), "last_completed": beat,
            "stalled": bool(installed) and (beat is None or now - beat > STALL_S),
            "last": st.get("last") if isinstance(st.get("last"), dict) else None,
            "last_message": st.get("last_message") if isinstance(st.get("last_message"), dict) else None,
            "pending": len(_pending(st)), "killed": st.get("killed") if isinstance(st.get("killed"), dict) else None,
            "killed_count": int(st.get("killed_count") or 0),
            "deferred": {k: v for k, v in (st.get("deferred") or {}).items() if isinstance(v, dict)},
            "attention": attention(st, now),
            "running": ({"since": held_at, "pid": held.get("pid"),
                         "stale": not (isinstance(held_at, (int, float)) and 0 <= now - held_at < LOCK_STALE_S)}
                        if held else None)}


def status_text(s: dict, now: float | None = None) -> str:
    now = time.time() if now is None else now
    lines = [f"watcher timer: {'installed' if s['installed'] else 'not installed (`dispatch.py watch --install`)'}",
             f"last completed pass: {_ago(s['last_completed'], now)}"]
    if s["stalled"]:
        lines.append(f"STOPPED: no pass has completed for over {int(STALL_S // 60)} minutes; run `dispatch.py watch` "
                     "once by hand to see where it stops")
    run = s.get("running")
    if run:
        lines.append(f"a pass is running since {_ago(run.get('since'), now)} (process {run.get('pid', '?')})"
                     + ("; its lock is stale and the next pass takes it over" if run.get("stale") else ""))
    last = s.get("last")
    if last:
        res = last.get("result") or "complete"
        took = (f", {int(last['ended'] - last['at'])} s" if isinstance(last.get("ended"), (int, float))
                and isinstance(last.get("at"), (int, float)) else "")
        if res == "ended by the watchdog":
            line = (f"last result: ended by the watchdog{took}, nothing told or saved by that pass; passes leave "
                    f"{last.get('in') or 'that check'} out until its come-back time")
        else:
            line = f"last result: {res}{took}: {summary_line(last)}"
        if last.get("in"):
            line += f" (stuck in {last['in']})"
        lines.append(line)
        slow = sorted(((v, k) for k, v in (last.get("timings") or {}).items() if isinstance(v, (int, float))),
                      reverse=True)[:5]
        if slow:
            lines.append("slowest checks: " + ", ".join(f"{k} {v:g} s" for v, k in slow))
        if last.get("stack"):
            lines.append("where it stood: " + " > ".join(last["stack"][-6:]))
    msg = s.get("last_message")
    if msg:
        first = (msg.get("text") or "").splitlines()[0] if msg.get("text") else ""
        lines.append(f"last message: {_ago(msg.get('at'), now)}, {msg.get('status')} "
                     f"({msg.get('to') or '-'}), {msg.get('findings', 0)} finding(s): {first}")
    else:
        lines.append("last message: none yet")
    lines.append(f"pending (waiting to be told): {s.get('pending', 0)}")
    for k, v in sorted((s.get('deferred') or {}).items()):
        until = v.get("until")
        if isinstance(until, (int, float)) and now < until <= now + DEFER_MAX_S:
            lines.append(f"sitting out: {k} until {_hhmm(until)}, held up {v.get('strikes', 1)} pass(es)")
        else:
            lines.append(f"back in: {k}, held up {v.get('strikes', 1)} pass(es); not yet seen to run since")
    for _id, text in s.get("attention") or []:
        lines.append(f"ATTENTION: {text}")
    if s.get("killed"):
        lines.append(f"passes that never finished: {s.get('killed_count', 0)}; last noticed "
                     f"{_ago(s['killed'].get('at'), now)}: {s['killed'].get('text')}")
    return "\n".join(lines)
