"""gnomonkit queue: heavy jobs on this machine take turns instead of starting at the same time.

    gnomonkit queue run [--kind K | --est 5G] [--label L] [--needs TAG ...] -- COMMAND ...
                                                                          wait for a turn, run, always release;
                                                                          the exit code is the command's (1 for a
                                                                          test job that ran no tests)
    gnomonkit queue acquire [--kind K | --est 5G] [--label L] [--pid N]  wait for a turn and hold it (prints its id)
    gnomonkit queue release ID [--rc N]                                  give a held turn back
    gnomonkit queue cancel ID                                            end one job of your own project
    gnomonkit queue list [--json]                                    what runs, what waits, what was stopped
    gnomonkit queue priority ID N                                        move a job up (higher first) or down
    gnomonkit queue rerun ID [--detach]                                  run a stopped or failed job again, in line
                                                                          (--detach: from a background child)
    gnomonkit queue desktop [status|dismiss|capture|show|reset]         the agents' hidden desktop (Windows)

A job runs now only when both gates let it:
  - memory: the free memory now, less the estimates of jobs the queue started in the last `queue.settle_seconds`
    (they have not allocated yet), less this job's estimate, stays at or above the floor (`queue.floor_gb`, or
    `ram.commit_floor_gb` when that is not set). On Windows free memory is the smaller of free RAM and free
    commit, since either running out stops processes;
  - slots: fewer than `queue.heavy_slots` heavy jobs run (a `--light` job does not take a slot).
A job that names a shared resource (`--needs TAG`, repeatable: `--needs port:9999`, `--needs emulator`; a tag is an
opaque string) does not start while a running job holds the same tag. It waits in line naming the tag and the
holder, and steps aside meanwhile, so jobs behind it with another tag or none still start; a later job never takes
a tag a job ahead of it wants, so a job naming several tags is not starved. Tags are case-folded. A holder that is lost or whose lease ran out frees its tags with its slot.
A job marked `--usage` (agent work, `--kind agent`) also waits while any plan limit window reads at or above
`queue.plan_ceiling_pct`, read from the plan meter (`gnomonkit usage`'s plan-meter.json). No reading: no wait.

Jobs wait in turn order: a higher `--priority` first, then the higher tier, then first come. A project's tier is
its share in the usage allocation (`gnomonkit usage allow FOLDER PERCENT`, set only by the user); a project with
the top share may fill every heavy slot, one with a smaller share at most its proportion of them (at least one),
and a job that has waited `queue.max_wait_minutes` ranks with the top tier, so lower tiers still work through.
With no shares set the queue is plain first come. Only the first in line may start (a job held only by its own
project's cap steps aside), so a big job is never passed over for ever. When nothing from the queue runs and the first in line has waited
`queue.alone_after_minutes`, it starts once free memory is at the floor, its estimate aside: the queue never
holds a job back for memory something else is using. The queue never stops a job.

GAME MODE (see _gamemode.py): every job is classed as showing a window or not (`--window`, a kind on
`game.window_kinds`, a known launch or window words from `game.window_commands`, or the project's recipes).
While the user plays, a window job waits in line until play ends wherever it would run (it draws on the GPU the
game uses, so the hidden desktop or a virtual display does not let it start), or runs hidden by the project's
recipe when `game.window_jobs` is `hidden`; it steps aside meanwhile, so the jobs behind it still start. Jobs
keep running at below-normal priority, and the queue's jobs together stay within
`game.memory_share_pct` of physical memory. While play lasts only `game.heavy_slots` heavy jobs (default 1) run at
once, jobs already running drop to below-normal CPU and low I/O priority when play starts, and go back when it ends
(`queue run` follows it; the memory watch does the same each pass; a failed game-mode reading changes nothing;
the game and the foreground app are never lowered). A job held for play records how long it waited, and `list`
names it.

HIDDEN DESKTOP (see _hiddendesk.py): on Windows `queue run` starts jobs (`queue.hidden_desktop`: all, window or
off) on the agents' own desktop, where their windows never reach the user's screen (during play a window job
still waits: it draws on the GPU). `--screen` keeps a job on the user's screen. A window job that cannot
be put there waits instead of starting on the screen. Linux uses xvfb-run where installed. A window job's
command sees GNOMONKIT_QUEUE_WINDOW=1. `queue desktop` shows, captures or closes what runs there.

STOP ENFORCEMENT: when a usage stop is in force, the interjector's stop enforcement stops a session that kept
working and lists it in queue/stopped-sessions.json. The queue refuses new jobs from a listed session (the
session comes from CLAUDE_CODE_SESSION_ID) and cancels its waiting ones, logged as `cancelled (stop)`. A job of
its that already runs finishes, or with `queue.stopped_running = cancel` is ended (its process tree) and logged
the same way. No file, or an unreadable one, stops nothing.

TEST JOBS (see _testcount.py): a `--kind test` job runs through a relay that passes its output through and keeps
its tail. A job whose output shows it ran no tests (the interpreter cannot import the test runner, the runner
collected 0 items or deselected them all) is never a pass: an exit of 0 becomes 1, the result line says
`RAN NO TESTS` and why, and the log entry and `list` carry the reason as its finding. Check counts, not exit status.

A turn whose process is gone (or, for `acquire` without `--pid`, whose lease of `queue.lease_minutes` ran out) is
taken back, so a crashed job cannot block the line. Every finished job is logged with its command, folder and exit
code, so one stopped part way (a low-memory reaper, a crash) can be put back in line with `queue rerun`. A rerun
is refused for a job that finished ok, was run again since, or was stopped with its session for plan usage
(`stop_reason: "usage"` on its log entry) while that stop still holds.

STOPPED BY ITS OWN SESSION (#939): only positive evidence counts. Core's hook on a session's own call that stops a
background task (TaskStop) notes, before the call, which of that session's running jobs have a live process
(queue/stop-calls/), and after it logs each one whose process is gone now as `stopped by its session` with
`stop_reason: "owner"`, at once, so a session that ends right after does not turn it into `lost`. A job that ends
while such a call is in progress is logged the same way by whatever sees it end. The orchestrator's tick never puts
such a job back in line; the session (or the owner) still may, with `queue rerun`. `queue cancel` is the other
deliberate stop (`cancelled (by ...)`). Everything else is lost or stopped and the tick reruns it: a crash, an
out-of-memory kill or a signal while the session runs, a kill by the memory watch, and the timeout of the shell
call that waited on `queue run` (not a decision to stop the job). An exit code, the session still running or memory
looking fine never count as evidence. A note older than a minute (a call that never came back) marks nothing.

State: ~/.gnomonkit/queue/ (GNOMONKIT_HOME moves it): state.json under an operating-system file lock (safe for
many processes, released by the system if a holder dies) and log.jsonl. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time

from . import _common as C
from . import _gamemode as G
from . import _hiddendesk as H
from . import _testcount as TC

GB = 1024 ** 3
STATE_V = 1
LOCK_WAIT_S = 30.0
LOG_KEEP = 2000           # finished jobs the log keeps when queue.log_keep is not set
SHOW_STOPPED_S = 86400    # how long `list` names a stopped or failed job
STILL_ACTIVE = 259
LIGHT_KINDS = ("light",)
USAGE_KINDS = ("agent",)
WINDOWS = {"five_hour": "5-hour", "seven_day": "7-day"}


class Waiting(Exception):
    """acquire(..., wait=False) found no room; the message says why."""


class Vanished(C.CommandError):
    """A waiting job's record is gone from the queue's state and no removal of it was logged (#1002): its waiter
    puts it back in line (requeue)."""


# ---- settings --------------------------------------------------------------------------------------------
def _num(key: str, default=None):
    raw, _src = C.setting(key)
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = C.SCHEMA_BY_KEY[key].default if default is None else default
        v = float(v) if v is not None else None
    if v is None or v != v or v in (float("inf"), float("-inf")):
        return None
    return max(v, 0.0)


def settings() -> dict:
    if C.setting("queue.floor_gb")[0] in (None, ""):
        floor = _num("ram.commit_floor_gb") or 0.0        # one floor for the warning and the queue
    else:
        floor = _num("queue.floor_gb") or 0.0
    estimates = {}
    raw = C.setting("queue.estimates")[0]
    for item in (raw if isinstance(raw, list) else str(raw or "").split(",")):
        k, _, v = str(item).partition("=")
        try:
            estimates[k.strip().lower()] = parse_size(v)
        except ValueError:
            continue
    return {"floor": int(floor * GB), "heavy_slots": int(_num("queue.heavy_slots") or 0),
            "estimates": estimates, "default_est": parse_size(str(_num("queue.default_gb") or 0)),
            "poll": max(1.0, _num("queue.poll_seconds") or 15.0),
            "settle": _num("queue.settle_seconds") or 0.0,
            "alone_after": (_num("queue.alone_after_minutes") or 0.0) * 60,
            "lease": max(60.0, (_num("queue.lease_minutes") or 120.0) * 60),
            "plan_ceiling": _num("queue.plan_ceiling_pct") or 0.0,
            "max_wait": (_num("queue.max_wait_minutes") or 0.0) * 60,
            "game": G.settings(),
            "hidden_desktop": H.mode(),
            "stopped_running": str(C.setting("queue.stopped_running")[0] or "finish").strip().lower(),
            "log_keep": max(1, int(_num("queue.log_keep", LOG_KEEP) or LOG_KEEP))}


_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)i?b?\s*$", re.I)


def parse_size(text: str) -> int:
    """Bytes from "5G", "512M", "1.5GB" or a bare number of GB."""
    m = _SIZE.match(str(text or ""))
    if not m:
        raise ValueError("a size such as 5G, 512M or 1.5 (GB): %r" % text)
    unit = (m.group(2) or "g").lower()
    return int(float(m.group(1)) * {"k": 1024, "m": 1024 ** 2, "g": GB, "t": 1024 ** 4}[unit])


def gb(n) -> str:
    return "%.1f GB" % ((n or 0) / GB)


# ---- the machine (each replaced in tests) ----------------------------------------------------------------
def free_memory() -> int | None:
    """Bytes free for a new job: free RAM, and on Windows the smaller of that and free commit. None: unknown."""
    from . import ram
    m = ram.memory()
    if not m.get("total"):
        return None
    free = int(m.get("free") or 0)
    if m.get("commit_limit"):
        free = min(free, int(m.get("commit_free") or 0))
    return free


def start_reserve(now: float | None = None) -> int:
    """Bytes spoken for by sessions dispatch started in the last `start_burst_minutes` (hooks/gk_startpace.py:
    `start_reserve_gb` each), counted like a job just started. 0 when unreadable."""
    try:
        hooks = os.path.join(C.core_dir(), "hooks")
        if hooks not in sys.path:
            sys.path.insert(0, hooks)
        import gk_startpace as SPACE
        return SPACE.reserved(C.gnomonkit_home(), now)
    except Exception:  # noqa: BLE001 - no log, no module: nothing is reserved
        return 0


def watch_hold() -> str:
    """Why the memory watch (`gnomonkit ramwatch`) holds heavy jobs now, or "" (no hold, no watch, stale)."""
    try:
        from . import ramwatch
        return ramwatch.hold()
    except Exception:  # noqa: BLE001 - an unreadable signal is no hold, never an error
        return ""


def game_now() -> dict:
    """{"on", "source", "total"} for game mode now; total is physical memory in bytes (None when unknown).
    Never raises. A failed reading is "unknown" (`unknown`: True): the last stored reading's answer stands, so
    a broken probe neither lifts the throttle mid-play nor starts one (see _gamemode.py)."""
    try:
        g = G.evaluate()
    except Exception as e:  # noqa: BLE001
        g = {"error": e.__class__.__name__}
    if g.get("error"):
        try:
            last = G.read_state()
        except Exception:  # noqa: BLE001
            last = {}
        g = {"on": bool(last.get("on")), "source": "unknown (the reading failed: %s)" % g["error"],
             "unknown": True}
    out = {"on": bool(g.get("on")), "source": g.get("source") or ""}
    if g.get("unknown"):
        out["unknown"] = True
    if out["on"]:
        try:
            from . import ram
            out["total"] = int(ram.memory().get("total") or 0) or None
        except Exception:  # noqa: BLE001
            out["total"] = None
    return out


def plan_reading() -> dict:
    """{window: {"pct", "resets"}} from the plan meter; {} when there is none."""
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    try:
        import gk_usage
        return gk_usage.read_meter()
    except Exception:  # noqa: BLE001 - no reading is no gate, never an error
        return {}


def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5        # access denied: it exists
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---- state, under one lock ---------------------------------------------------------------------------------
def folder() -> str:
    return os.path.join(C.gnomonkit_home(), "queue")


def state_path() -> str:
    return os.path.join(folder(), "state.json")


def log_path() -> str:
    return os.path.join(folder(), "log.jsonl")


STOP_CANCELLED = "cancelled (stop)"
OWNER_STOP = "owner"                       # stop_reason of a job its own session ended part way (#939)
OWNER_STOPPED = "stopped by its session"   # its outcome: the tick's automatic rerun leaves it alone
STOPPED_FILE_MAX_AGE_S = 6 * 3600   # every enforcement pass rewrites the file; one this old is from no live pass


def stopped_sessions(now: float | None = None) -> dict:
    """{session id: {"at", "why", "stop"}} the stop enforcement stopped (queue/stopped-sessions.json); empty when
    there is none, it can't be read, or no pass has rewritten it for STOPPED_FILE_MAX_AGE_S (enforcement off or
    not running: nobody stays refused on an old pass's word)."""
    path = os.path.join(folder(), "stopped-sessions.json")
    try:
        if (time.time() if now is None else now) - os.path.getmtime(path) > STOPPED_FILE_MAX_AGE_S:
            return {}
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    s = d.get("sessions") if isinstance(d, dict) else None
    return {str(k): v for k, v in s.items() if k} if isinstance(s, dict) else {}


ROOT_SLACK_S = 5                 # a job's process exists before its pid is recorded; this covers clock steps
CREATED_SLACK_S = 2              # two reads of one start time (off Windows "now - elapsed") differ by a second


def _epoch(created) -> float:
    """A process start time in epoch seconds: Windows gives FILETIME (100 ns since 1601), elsewhere seconds."""
    try:
        v = float(created or 0)
    except (TypeError, ValueError):
        return 0.0
    return v / 1e7 - 11644473600.0 if v > 1e15 else v


def _elapsed(text: str):
    """Seconds from `ps -o etime=` text ([[dd-]hh:]mm:ss), or None when it is not that shape."""
    try:
        days, _, rest = text.rpartition("-")
        parts = [int(p) for p in rest.split(":")]
        if not 2 <= len(parts) <= 3 or (days and not days.isdigit()):
            return None
        secs = 0
        for p in parts:
            secs = secs * 60 + p
        return secs + int(days or 0) * 86400
    except ValueError:
        return None


def process_started(pid):
    """When process `pid` started, in epoch seconds, or None when it cannot be read (gone, no rights, no
    source). Windows: GetProcessTimes; Linux: /proc; elsewhere `ps -o etime=` (bounded)."""
    try:
        pid = int(pid)
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.restype = wintypes.HANDLE
            k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            h = k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not k.GetProcessTimes(h, *[ctypes.byref(t) for t in times]):
                    return None
                ft = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
                return _epoch(ft) or None
            finally:
                k.CloseHandle(h)
        if os.path.exists("/proc/%d/stat" % pid):
            with open("/proc/%d/stat" % pid, encoding="ascii", errors="replace") as fh:
                ticks = int(fh.read().rsplit(")", 1)[1].split()[19])
            with open("/proc/stat", encoding="ascii") as fh:
                boot = next(int(l.split()[1]) for l in fh if l.startswith("btime "))
            return boot + ticks / os.sysconf("SC_CLK_TCK")
        r = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        val = _elapsed((r.stdout or "").strip())     # BSD/macOS ps has etime ([[dd-]hh:]mm:ss), not etimes
        return time.time() - val if val is not None else None
    except (OSError, ValueError, IndexError, StopIteration, AttributeError, subprocess.SubprocessError):
        return None


def identity(pid, since=None, created=None, started=..., alive=None, started_fn=None) -> str:
    """Whether a recorded pid is still the process it was recorded for: "same", "other" (another program has the
    pid now), "gone" (no process has it) or "unknown" (alive, but its start time cannot be read). `created`: the
    start time recorded with the pid (it must match); else `since`: when the pid was recorded (the process must
    have started by then); neither: a record from before start times were kept, taken as "same". `started`: the
    start time already read (None: unreadable; leave out to read it); `alive`/`started_fn` replace pid_alive and
    process_started. Every place that acts on a stored pid asks this first (is_same_process)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return "gone"
    if pid <= 0:
        return "gone"
    if started is ...:
        if not (alive or pid_alive)(pid):
            return "gone"
        started = (started_fn or process_started)(pid)
    if created is None and not since:
        return "same"
    if not started:
        return "unknown"
    if created is not None:
        c = _epoch(created)
        if not c:
            return "unknown"
        return "same" if abs(started - c) <= CREATED_SLACK_S else "other"
    try:
        return "same" if started <= float(since) + ROOT_SLACK_S else "other"
    except (TypeError, ValueError):
        return "unknown"


def is_same_process(pid, since=None, created=None, **kw) -> bool:
    """True only when `pid` is known to be the recorded process (identity == "same")."""
    return identity(pid, since, created, **kw) == "same"


def may_kill(pid, since=None) -> bool:
    """A recorded pid may be ended when it is still the recorded process, or gone (ending it does nothing). A pid
    another program took over, or one whose start time cannot be read, is never ended."""
    return identity(pid, since) in ("same", "gone")


def end_process(pid) -> bool:
    """End a job's process and its children (stop enforcement with queue.stopped_running = cancel)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30,
                               stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.returncode == 0
        import signal
        os.kill(pid, signal.SIGTERM)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def cancel_stopped(state: dict, now: float, stopped: dict | None = None, running_too: bool = False,
                   kill=end_process) -> list:
    """Remove the jobs of sessions the stop enforcement stopped: every waiting one, and the running ones when
    `running_too` (queue.stopped_running = cancel). Each is logged as cancelled (stop)."""
    stopped = stopped_sessions() if stopped is None else stopped
    if not stopped:
        return []
    keep, gone = [], []
    for j in state["jobs"]:
        sid = str(j.get("session") or "")
        if sid and sid in stopped and (j.get("state") != "running" or running_too):
            if j.get("state") == "running" and j.get("pid") and may_kill(j["pid"], j.get("pid_since")):
                kill(j["pid"])
            # Stopped for plan usage: the board and `queue rerun` hold it back while that stop holds.
            j["stop_reason"] = USAGE_STOP
            log_finished(j, None, STOP_CANCELLED, now)
            j["cancelled"] = True
            gone.append(j)
        else:
            keep.append(j)
    state["jobs"] = keep
    keep_lowered(state, gone)
    return gone


# ---- cancelling a job of one's own project ---------------------------------------------------------------------
CANCELLED_BY = "cancelled (by %s)"


def _roles() -> dict:
    """The session records (dispatch/roles.json) as a dict; {} when there are none. Never raises."""
    try:
        hooks = os.path.join(C.core_dir(), "hooks")
        if hooks not in sys.path:
            sys.path.insert(0, hooks)
        import gk_orchestrator as O
        return O.load_store()
    except Exception:  # noqa: BLE001 - no records is "nothing known", never an error
        return {}


def _norm(p) -> str:
    return os.path.normcase(os.path.normpath(str(p))).rstrip("/\\") if p else ""


def _record(store: dict, sid) -> tuple:
    """(key, record) of the session with this id, else (None, {})."""
    sid = str(sid or "")
    for k, r in store.items():
        if sid and isinstance(r, dict) and sid in (str(k), str(r.get("sessionId") or "")):
            return k, r
    return None, {}


def session_ended(store: dict, sid) -> bool:
    """True when the session's record says it ended (stopped, done or retired). A session with no record, or
    none named, is not known to have ended."""
    _, r = _record(store, sid)
    return bool(r and (r.get("stopped") or r.get("done") or r.get("retired")))


def orphaned_s(job: dict, store: dict, now: float) -> float | None:
    """Seconds a running job has been orphaned (its queuing session ended), else None."""
    if job.get("state") != "running" or not job.get("session") or not session_ended(store, job["session"]):
        return None
    return max(0.0, now - _t(job, "started", now))


def _project_of(store: dict, sid, cwd) -> str:
    _, r = _record(store, sid)
    return _norm(r.get("project") or cwd) if r else _norm(cwd)


def _same_project(a: str, b: str) -> bool:
    return bool(a and b and (a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)))


def may_cancel(job: dict, caller_sid, caller_cwd, store: dict) -> tuple:
    """(True, why) when the caller may end this job's process tree, else (False, why not). Allowed, and only for
    a job of the caller's own project: the session that queued it; its parent (up the parent chain); the
    project's live primary once the queuing session has ended (or the job names none)."""
    caller = str(caller_sid or "")
    queued = str(job.get("session") or "")
    if caller and queued and caller == queued:
        return True, "the session that queued it"
    if not _same_project(_project_of(store, caller, caller_cwd), _project_of(store, queued, job.get("cwd"))):
        return False, "it belongs to another project; only that project's sessions may cancel it"
    seen, cur = set(), queued
    while cur and cur not in seen:
        seen.add(cur)
        _, r = _record(store, cur)
        cur = str(r.get("parent_id") or "") if r else ""
        if caller and cur == caller:
            return True, "the parent of the session that queued it"
    _, me = _record(store, caller)
    if me and me.get("role") == "primary" and not me.get("retired") and not me.get("stopped"):
        if not queued or session_ended(store, queued):
            return True, "the project's primary, and the session that queued it has ended"
        return False, "the session that queued it is still live: ask it, or its parent, to cancel"
    return False, "only the session that queued it, its parent, or the project's primary may cancel it"


def cancel_job(job_id, caller_sid, caller_cwd, store: dict | None = None, kill=end_process,
               now: float | None = None) -> dict:
    """End one job's process tree and take it out of the queue, logged as cancelled by the caller. Refuses a job
    the caller may not cancel (may_cancel). Returns {"job", "why", "killed"}."""
    now = time.time() if now is None else now
    store = _roles() if store is None else store
    with Lock():
        state = load()
        refuse_unread(state)
        job = next((j for j in state["jobs"] if j["id"] == job_id), None)
        if job is None:
            raise C.CommandError("job #%s is not in the queue" % job_id, 1)
        ok, why = may_cancel(job, caller_sid, caller_cwd, store)
        if not ok:
            raise C.CommandError("queue cancel #%s refused: %s" % (job_id, why), 1)
        killed = bool(job.get("pid")) and may_kill(job["pid"], job.get("pid_since")) and kill(job["pid"])
        state["jobs"] = [j for j in state["jobs"] if j["id"] != job_id]
        keep_lowered(state, [job])
        save(state)
        job["stop_reason"] = "cancel"
        log_finished(job, None, CANCELLED_BY % (str(caller_sid or "")[:8] or "a session"), now)
    restore_after_reap()                     # what it lowered is put back now, or once play ends
    return {"job": job, "why": why, "killed": killed}


class Lock:
    """An exclusive operating-system lock on queue/lock: msvcrt on Windows, flock elsewhere. The system drops it
    when the holder dies, so a crash never leaves the queue locked."""

    def __init__(self, timeout: float = LOCK_WAIT_S):
        self.timeout, self.fh = timeout, None

    def __enter__(self):
        C.ensure_dir(folder())
        mend_folder()
        path = os.path.join(folder(), "lock")
        try:
            self.fh = open(path, "a+b")
        except OSError as e:
            raise C.CommandError("queue: the queue's lock file %s cannot be opened (%s); nothing was changed. If an "
                                 "elevated process made it, an elevated queue pass gives it back to its owner; "
                                 "try again then" % (path, e), 1)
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
                _LOCKS_HELD.append(threading.get_ident())
                return self
            except OSError:
                if time.monotonic() > end:
                    self.fh.close()
                    raise C.CommandError("the queue's lock is held by another process for over %ds; try again"
                                         % self.timeout, 1)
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
        if threading.get_ident() in _LOCKS_HELD:
            _LOCKS_HELD.remove(threading.get_ident())


LOAD_TRIES = 10                  # reads of a state file that exists but will not open or parse, ~1.4 s in all
UNREAD_GIVE_UP_S = 15 * 60       # a waiter gives up on a state that stays unreadable this long
UNREAD = "_unread"               # set on the empty state load() gives for a file it could not read: never saved


class StateUnreadable(C.CommandError):
    """The queue's state file exists but could not be read just now; nothing was changed."""


def _fresh() -> dict:
    return {"v": STATE_V, "seq": 0, "jobs": []}


_ELEVATED = []


def elevated() -> bool:
    """Whether this process runs elevated on Windows (read once). A scheduled task set to run with the highest
    privileges (the memory watch's tick) is, and reads and writes the queue like any other process."""
    if not _ELEVATED:
        _ELEVATED.append(C.is_elevated())
    return _ELEVATED[0]


_MENDED = []                     # this process has granted the queue folder's owner the folder and its files


def grantee_ok(sid: str) -> bool:
    """Whether `sid` may be granted the queue's files: a person's account (S-1-5-21-...), never SYSTEM, a
    service, a built-in group such as Administrators, or a well-known group such as Everyone."""
    return bool(sid) and sid.startswith("S-1-5-21-") and sid.count("-") >= 7


def _sec():
    """The Win32 security calls the grant uses, with their argument types (built once)."""
    import ctypes
    from ctypes import wintypes
    if _SEC:
        return _SEC[0]

    class Trustee(ctypes.Structure):
        _fields_ = [("pMultipleTrustee", ctypes.c_void_p), ("MultipleTrusteeOperation", ctypes.c_int),
                    ("TrusteeForm", ctypes.c_int), ("TrusteeType", ctypes.c_int), ("ptstrName", ctypes.c_void_p)]

    class ExplicitAccess(ctypes.Structure):
        _fields_ = [("grfAccessPermissions", wintypes.DWORD), ("grfAccessMode", ctypes.c_int),
                    ("grfInheritance", wintypes.DWORD), ("Trustee", Trustee)]

    class FileInfo(ctypes.Structure):                  # BY_HANDLE_FILE_INFORMATION
        _fields_ = [("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", wintypes.FILETIME),
                    ("ftLastAccessTime", wintypes.FILETIME), ("ftLastWriteTime", wintypes.FILETIME),
                    ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
                    ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
                    ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.LocalFree.argtypes = (ctypes.c_void_p,)
    k32.GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.POINTER(FileInfo))
    k32.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    adv.GetSecurityInfo.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                                    ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
                                    ctypes.POINTER(ctypes.c_void_p))
    adv.SetSecurityInfo.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.c_void_p, ctypes.c_void_p)
    adv.SetEntriesInAclW.argtypes = (wintypes.ULONG, ctypes.POINTER(ExplicitAccess), ctypes.c_void_p,
                                     ctypes.POINTER(ctypes.c_void_p))
    adv.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p))
    _SEC.append({"ctypes": ctypes, "k32": k32, "adv": adv, "Trustee": Trustee, "ExplicitAccess": ExplicitAccess,
                 "FileInfo": FileInfo})
    return _SEC[0]


_SEC = []
INVALID_HANDLE = (1 << 64) - 1 if __import__("struct").calcsize("P") == 8 else (1 << 32) - 1
FILE_ATTRIBUTE_DIRECTORY, FILE_ATTRIBUTE_REPARSE_POINT = 0x10, 0x400


def _open_exact(path: str, directory: bool):
    """A handle to `path` itself, never what a link leads to: opened without following a reparse point, refused
    when it is one, when it is not the kind asked for, when a file has more than one name (a hard link), or when
    the handle's resolved path is not `path` (a junction or link anywhere above it). None when refused."""
    s = _sec()
    ctypes, k32 = s["ctypes"], s["k32"]
    # READ_CONTROL | WRITE_DAC; share read, write, delete; OPEN_EXISTING; FILE_FLAG_OPEN_REPARSE_POINT
    # (+ FILE_FLAG_BACKUP_SEMANTICS for a folder)
    flags = 0x00200000 | (0x02000000 if directory else 0)
    h = k32.CreateFileW(path, 0x00020000 | 0x00040000, 7, None, 3, flags, None)
    if not h or h == INVALID_HANDLE:
        return None
    ok = False
    try:
        info = s["FileInfo"]()
        if not k32.GetFileInformationByHandle(h, ctypes.byref(info)):
            return None
        attrs = info.dwFileAttributes
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT or bool(attrs & FILE_ATTRIBUTE_DIRECTORY) != directory:
            return None
        if not directory and info.nNumberOfLinks != 1:
            return None
        buf = ctypes.create_unicode_buffer(1024)
        n = k32.GetFinalPathNameByHandleW(h, buf, len(buf), 0)
        if not 0 < n < len(buf):
            return None
        final = buf.value[4:] if buf.value.startswith("\\\\?\\") else buf.value
        if os.path.normcase(os.path.normpath(final)) != os.path.normcase(os.path.normpath(os.path.abspath(path))):
            return None
        ok = True
        return h
    finally:
        if not ok:
            k32.CloseHandle(h)


def _owner_sid(h) -> str:
    """The owner of an open handle as a SID string ("" when it cannot be read); the descriptor is freed."""
    s = _sec()
    ctypes, k32, adv = s["ctypes"], s["k32"], s["adv"]
    owner, sd = ctypes.c_void_p(), ctypes.c_void_p()
    if adv.GetSecurityInfo(h, 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(sd)):   # OWNER
        return ""
    try:
        text = ctypes.c_wchar_p()
        if not adv.ConvertSidToStringSidW(owner, ctypes.byref(text)):
            return ""
        try:
            return text.value or ""
        finally:
            k32.LocalFree(text)
    finally:
        k32.LocalFree(sd)


def _grant(h, owner_of: object, inherit: bool) -> bool:
    """Merge a full-access entry for the owner of handle `owner_of` (a folder) into handle `h`'s DACL, set
    through the handle (no path is resolved again). `inherit`: the entry is passed to files and folders made
    inside it later."""
    s = _sec()
    ctypes, k32, adv = s["ctypes"], s["k32"], s["adv"]
    owner, osd = ctypes.c_void_p(), ctypes.c_void_p()
    if adv.GetSecurityInfo(owner_of, 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(osd)):
        return False
    try:
        dacl, sd, new = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        if adv.GetSecurityInfo(h, 1, 4, None, None, ctypes.byref(dacl), None, ctypes.byref(sd)):  # DACL
            return False
        try:
            # FILE_ALL_ACCESS, GRANT_ACCESS, OBJECT_INHERIT | CONTAINER_INHERIT when asked, TRUSTEE_IS_SID, user
            ea = s["ExplicitAccess"](0x001F01FF, 1, 3 if inherit else 0, s["Trustee"](None, 0, 0, 1, owner))
            if adv.SetEntriesInAclW(1, ctypes.byref(ea), dacl, ctypes.byref(new)):
                return False
            try:
                return adv.SetSecurityInfo(h, 1, 4, None, None, new, None) == 0
            finally:
                k32.LocalFree(new)
        finally:
            k32.LocalFree(sd)
    finally:
        k32.LocalFree(osd)


def _granted(path: str, inherit: bool, file_owner_ok: bool) -> bool:
    """Grant the owner of `path`'s folder full access to `path` (see give_to_user and mend_folder)."""
    k32 = _sec()["k32"]
    folder_path = os.path.dirname(os.path.abspath(path)) if not inherit else os.path.abspath(path)
    d = _open_exact(folder_path, True)
    if d is None:
        return False
    try:
        owner = _owner_sid(d)
        if not grantee_ok(owner):
            return False
        if inherit:
            return _grant(d, d, True)
        f = _open_exact(path, False)
        if f is None:
            return False
        try:
            if file_owner_ok and _owner_sid(f) not in (owner, ADMINISTRATORS):
                return False
            return _grant(f, d, False)
        finally:
            k32.CloseHandle(f)
    finally:
        k32.CloseHandle(d)


ADMINISTRATORS = "S-1-5-32-544"


def give_to_user(path: str) -> bool:
    """Windows: give the person who owns the queue's folder full access to `path`, a file in that folder. A file an
    elevated process writes is owned by the Administrators group, and a folder made with an owner-only ACL (SYSTEM,
    Administrators, OWNER RIGHTS) then grants that person nothing, so every normal session is refused it (#1002).
    The grant is made only through handles opened without following links, on a file with one name, whose
    resolved path is `path`, inside a folder owned by a person's account, to that account, and only when the file
    is owned by that account or by Administrators. The file's owner is left as it is: a new owner turns the
    OWNER RIGHTS entry inherit-only and locks the person out all the same. False when refused or not on Windows.
    Never raises."""
    if os.name != "nt":
        return False
    try:
        return _granted(path, inherit=False, file_owner_ok=True)
    except Exception:  # noqa: BLE001 - refused: the file stays as it is, and a normal session's read waits
        return False


def grant_folder(path: str) -> bool:
    """Windows: give the person who owns the queue's folder an inherited full-access entry on it, so every file
    made in it later, by an elevated process too, is theirs to read from the start. The same checks as
    give_to_user apply to the folder. False when refused or not on Windows. Never raises."""
    if os.name != "nt":
        return False
    try:
        return _granted(path, inherit=True, file_owner_ok=False)
    except Exception:  # noqa: BLE001
        return False


def mend_folder() -> None:
    """From an elevated process, once: grant the folder's owner the queue folder (inherited by new files) and the
    files already in it that an elevated process may have written (state, log, lock, counter, stop notes). A grant
    refused is said once on stderr. Never raises."""
    if _MENDED or not elevated():
        return
    _MENDED.append(True)
    failed = []
    if not grant_folder(folder()):
        failed.append(folder())
    for name in ("state.json", "log.jsonl", "lock", "seq", "stopped-sessions.json"):
        p = os.path.join(folder(), name)
        if os.path.isfile(p) and not give_to_user(p):
            failed.append(p)
    if failed:
        print("queue: running elevated, could not give the queue folder's owner access to %s; normal sessions "
              "may be refused them" % ", ".join(failed), file=sys.stderr, flush=True)


def _write(path: str, text: str) -> None:
    """Write a queue file; an elevated process first gives the folder's owner the folder (mend_folder), so the new
    file carries their entry from the moment it is made."""
    mend_folder()
    C.atomic_write(path, text)


_LOCKS_HELD = []                 # Lock entries this process holds: a corrupt state is moved aside only under one


def _unread(why: str) -> dict:
    return dict(_fresh(), **{UNREAD: why})


def load() -> dict:
    """The queue's state. A missing file is an empty queue. Nothing that exists is ever taken for an empty queue
    (#1002): a file that cannot be opened (one an elevated process wrote, one a scanner holds for a moment) is
    tried again for over a second, and a file that is a state of another version or shape is not this version's
    to judge; both give an empty state marked UNREAD, which save() refuses. Only a file that is not JSON at all
    after those tries is corrupt, and only a caller holding the lock moves it aside, as state.json.bad-<time>,
    and starts the queue again empty (a reader without the lock could move a good file a writer had just put
    there). An elevated process first mends the folder's access (mend_folder)."""
    mend_folder()
    err = None
    for attempt in range(LOAD_TRIES):
        if attempt:
            time.sleep(0.03 * attempt)
        try:
            with open(state_path(), encoding="utf-8") as fh:
                text = fh.read()
        except FileNotFoundError:
            return _fresh()
        except OSError as e:
            err = e
            continue
        try:
            d = json.loads(text)
        except ValueError as e:
            err = e
            continue
        if isinstance(d, dict) and d.get("v") == STATE_V and isinstance(d.get("jobs"), list):
            return d
        v = d.get("v") if isinstance(d, dict) else None
        if isinstance(v, int) and not isinstance(v, bool) and v > STATE_V:
            return _unread("it was written by a newer version of the queue (state version %d, this one reads %d); "
                           "update Gnomonkit in this session" % (v, STATE_V))
        return _unread("it is not a queue state this version reads (version %r)" % (v,))
    if isinstance(err, OSError):
        return _unread(str(err) or type(err).__name__)
    if threading.get_ident() not in _LOCKS_HELD:
        return _unread("it is not valid JSON (%s)" % err)
    try:
        aside = "%s.bad-%d" % (state_path(), int(time.time()))
        os.replace(state_path(), aside)
        print("queue: the queue's state file was not valid JSON (%s); kept aside as %s, the queue starts again "
              "empty" % (err, os.path.basename(aside)), file=sys.stderr)
    except OSError as e:
        return _unread(str(e) or type(e).__name__)
    return _fresh()


def refuse_unread(state: dict) -> None:
    """Raise StateUnreadable, naming the file and why, when `state` came from a file that could not be read: a
    caller then says so instead of acting on what looks like an empty queue."""
    if state.get(UNREAD):
        raise StateUnreadable("queue: the queue's state file %s cannot be read (%s); nothing was changed, try "
                              "again" % (state_path(), state[UNREAD]), 1)


def save(state: dict) -> None:
    if state.get(UNREAD):
        raise StateUnreadable("the queue's state file could not be read just now (%s); nothing was changed, try "
                              "again" % state[UNREAD], 1)
    _write(state_path(), json.dumps(state, indent=1))


def log_finished(job: dict, rc, outcome: str, now: float, keep: int | None = None) -> None:
    """Append one finished job to the log, which keeps the last `keep` (queue.log_keep). Each record carries what
    a dashboard needs without parsing text: the project, priority and weight, and when it was asked, started and
    ended (wait = started - asked, run = ended - started)."""
    entry = {k: job.get(k) for k in ("id", "label", "kind", "est", "cmd", "cwd", "session", "asked", "started",
                                     "project", "priority", "weight", "window", "game_held", "game_waited",
                                     "game_source", "run_hidden", "usage", "stop_reason", "rerun_of", "needs",
                                     "screen", "desktop", "desktop_note", "gpu", "finding", "tail")}
    entry.update({"rc": rc, "outcome": outcome, "ended": now})
    if keep is None:
        try:
            keep = settings()["log_keep"]
        except Exception:  # noqa: BLE001 - a bad setting never loses the record
            keep = LOG_KEEP
    lines = []
    try:
        with open(log_path(), encoding="utf-8") as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    except OSError:
        pass
    lines = (lines + [json.dumps(entry)])[-keep:]
    _write(log_path(), "\n".join(lines) + "\n")


def read_log() -> list:
    out = []
    try:
        with open(log_path(), encoding="utf-8") as fh:
            for ln in fh:
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


_REAPED_LOWERED = []             # set by keep_lowered under the lock; the caller restores after it (restore_after_reap)


LISTED_TTL_S = 120               # how long a start time read from the process list stands for reap
_LISTED = {}                     # {pid: (start time or None when not in the list, monotonic time read)}
_LIST_WANTED = []                # pids reap could not read; filled after the lock (read_listed)


def _reap_identity(j: dict, alive, started_fn, now_mono: float) -> str:
    """identity() of a job's recorded pid for reap. A start time that cannot be read directly (no rights to the
    process now holding the pid) is taken from the system process list, which names every process. That list is
    read after the queue lock (read_listed, through restore_after_reap), never under it, and stands for
    LISTED_TTL_S; until it is read the job is kept. A pid the list does not hold, or holds with no start time,
    counts as another program's: a job's own process belongs to this user and can be read. Only reap reads
    "unknown" this way; ending and lowering never do."""
    who = identity(j["pid"], j.get("pid_since"), alive=alive, started_fn=started_fn)
    if who != "unknown":
        return who
    pid = int(j["pid"])
    got = _LISTED.get(pid)
    if got is None or now_mono - got[1] > LISTED_TTL_S:
        if pid not in _LIST_WANTED:
            _LIST_WANTED.append(pid)
        return "unknown"
    if got[0] is None:
        return "other"
    who = identity(pid, j.get("pid_since"), started=got[0])
    return "other" if who == "unknown" else who


def read_listed(procs=None) -> None:
    """After the lock: read the process list once for the pids reap could not read (see _reap_identity). A list
    that cannot be read, or comes back empty, records nothing, so those jobs are kept. Never raises."""
    if not _LIST_WANTED:
        return
    wanted = list(_LIST_WANTED)
    del _LIST_WANTED[:]
    try:
        bypid = {int(p.get("pid") or 0): p for p in (procs or _processes)()}
    except Exception:  # noqa: BLE001 - unreadable: nothing recorded
        return
    if not bypid:
        return
    t = time.monotonic()
    for pid in wanted:
        p = bypid.get(pid)
        _LISTED[pid] = ((_epoch(_created(p)) or None) if p is not None else None, t)


# A stop call's note counts as evidence only this long. A call that failed or was refused stopped nothing: its
# after-call hook (PostToolUseFailure) drops the note, and when no hook comes back at all the note goes stale here,
# so a crash or low-memory kill of the session's job a little later is never taken for the session's own stop.
STOP_CALL_MAX_S = 10.0
STOP_CALL_WAIT_S = 1.5     # how long the after-call pass waits for a stopped tree to go; a slower one stays lost
HOOK_LOCK_S = 2.0          # the stop-call hooks wait no longer than this for the queue's lock: never hold a call up


def stop_calls_dir() -> str:
    return os.path.join(folder(), "stop-calls")


def _stop_call_path(session, call) -> str:
    safe = lambda s: re.sub(r"[^A-Za-z0-9_.-]", "_", str(s or ""))[:80]   # noqa: E731
    return os.path.join(stop_calls_dir(), "%s--%s.json" % (safe(session), safe(call) or "call"))


def note_stop_call(session, call, now: float | None = None, alive=None, started_fn=None) -> list:
    """Before a session's own call that stops a background task (TaskStop): note which of that session's running
    jobs have a process that runs now, as recorded. Returns their ids. Never raises."""
    sid = str(session or "")
    if not sid:
        return []
    now = time.time() if now is None else now
    try:
        _stop_calls(now)                     # sweeps the notes of earlier calls that never came back
        with Lock(HOOK_LOCK_S):
            jobs = [j for j in load()["jobs"] if j.get("state") == "running" and str(j.get("session") or "") == sid
                    and j.get("pid") and identity(j["pid"], j.get("pid_since"), alive=alive,
                                                  started_fn=started_fn) == "same"]
            os.makedirs(stop_calls_dir(), exist_ok=True)
            C.atomic_write(_stop_call_path(sid, call), json.dumps(
                {"session": sid, "at": now, "jobs": {str(j["id"]): j.get("pid_since") for j in jobs}}))
        return [j["id"] for j in jobs]
    except Exception:  # noqa: BLE001 - no note means no job counts as stopped by its session: they stay lost
        return []


def _stop_calls(now: float) -> list:
    """The fresh notes of stop calls in progress. Unreadable or stale ones are skipped (and stale ones removed)."""
    out = []
    try:
        names = os.listdir(stop_calls_dir())
    except OSError:
        return out
    for n in names:
        p = os.path.join(stop_calls_dir(), n)
        try:
            with open(p, encoding="utf-8") as fh:
                d = json.load(fh)
            if not 0 <= now - float(d["at"]) <= STOP_CALL_MAX_S:
                os.remove(p)
                continue
            out.append(d)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return out


def stopped_by_call(job: dict, now: float | None = None) -> bool:
    """Whether a stop call of the session that queued `job` is in progress and noted the job running before it:
    the positive evidence that the session itself ended it. Never raises; anything unreadable answers False."""
    try:
        sid, jid = str(job.get("session") or ""), str(job.get("id"))
        now = time.time() if now is None else now
        return bool(sid) and any(d.get("session") == sid and jid in (d.get("jobs") or {})
                                 and (d["jobs"][jid] == job.get("pid_since")) for d in _stop_calls(now))
    except Exception:  # noqa: BLE001 - when in doubt the job counts as lost, never as stopped on purpose
        return False


def ended_outcome(job: dict, outcome: str, now: float | None = None) -> str:
    """The outcome to log for a running job that ended with `outcome`: a `lost` or `stopped` one that a stop call
    of its own session ended (stopped_by_call) becomes OWNER_STOPPED, stop_reason "owner" set on the job; every
    other outcome is kept. An exit code, the session still running or memory looking fine prove nothing."""
    if outcome in ("lost", "stopped") and stopped_by_call(job, now):
        job["stop_reason"] = OWNER_STOP
        return OWNER_STOPPED
    return outcome


def settle_stop_call(session, call, now: float | None = None, alive=None, started_fn=None,
                     wait: float = STOP_CALL_WAIT_S, sleep=time.sleep) -> list:
    """After the session's stop call returned: the jobs noted before it whose process is gone now (waiting up to
    `wait` seconds for the tree to go) were ended by it. Each is logged at once as OWNER_STOPPED and taken out of
    the queue, so a session that ends right after does not turn it into `lost`. A job still running is left as
    it is. The note is removed. Returns the jobs logged. Never raises."""
    sid = str(session or "")
    if not sid:
        return []
    path, done = _stop_call_path(sid, call), []
    try:
        with open(path, encoding="utf-8") as fh:
            note = json.load(fh)
        noted = dict(note.get("jobs") or {})
        if not 0 <= (time.time() if now is None else now) - float(note["at"]) <= STOP_CALL_MAX_S:
            noted = {}                       # too old to be evidence: the jobs stay as they are, lost if gone
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        drop_stop_call(sid, call)
        return []
    try:
        deadline = time.monotonic() + max(0.0, wait)
        while noted:
            t = time.time() if now is None else now
            with Lock(HOOK_LOCK_S):
                state = load()
                keep, gone = [], []
                for j in state["jobs"]:
                    jid = str(j.get("id"))
                    if jid in noted and j.get("state") == "running" and j.get("pid_since") == noted[jid] \
                            and identity(j["pid"], j.get("pid_since"), alive=alive,
                                         started_fn=started_fn) in ("gone", "other"):
                        gone.append(j)
                    else:
                        keep.append(j)
                if gone:
                    state["jobs"] = keep
                    keep_lowered(state, gone)
                    save(state)
                    for j in gone:
                        j["stop_reason"] = OWNER_STOP
                        log_finished(j, None, OWNER_STOPPED, t)
                        done.append(j)
                left = {str(j.get("id")) for j in state["jobs"] if j.get("state") == "running"}
                noted = {k: v for k, v in noted.items() if k in left}
            if not noted or time.monotonic() >= deadline:
                break
            sleep(0.2)
    except Exception:  # noqa: BLE001 - what is not logged here is reaped later as lost, the safe side
        pass
    finally:
        drop_stop_call(sid, call)
    restore_after_reap()
    return done


def drop_stop_call(session, call) -> None:
    """After a stop call that failed or was refused (PostToolUseFailure): it stopped nothing, so its note goes and
    no job is marked. Never raises."""
    try:
        os.remove(_stop_call_path(str(session or ""), call))
    except OSError:
        pass


def reap(state: dict, now: float, alive=pid_alive, started_fn=None) -> list:
    """Take back turns whose process is gone, whose pid another program took over (identity), or whose lease ran
    out; log the running ones as lost (or as stopped by their session, ended_outcome)."""
    keep, gone, mono = [], [], time.monotonic()
    for j in state["jobs"]:
        lease_out = j.get("lease_until") and now > j["lease_until"]
        dead = bool(j.get("pid")) and not j.get("lease_until") and _reap_identity(
            j, alive, started_fn, mono) in ("gone", "other")
        if lease_out or dead:
            gone.append(j)
            if j.get("state") == "running":
                log_finished(j, None, "lease ran out" if lease_out else ended_outcome(j, "lost", now), now)
        else:
            keep.append(j)
    state["jobs"] = keep
    keep_lowered(state, gone)
    return gone


def restore_after_reap() -> None:
    """After the lock: a job that left the queue with lowered processes (reaped, cancelled for a stop or by a
    session, released) has them put back now (play off), or the helper that waits for play to end is started.
    Also reads the process list a reap asked for (read_listed). Never raises."""
    read_listed()
    if not _REAPED_LOWERED:
        return
    del _REAPED_LOWERED[:]
    try:
        restore_orphans_soon()
    except Exception:  # noqa: BLE001
        pass


def _t(j: dict, key: str, now: float) -> float:
    """A job's time stamp, `now` when it has none (0 is a time, not a missing one)."""
    v = j.get(key)
    return now if v is None else float(v)


def line(state: dict, now: float | None = None, max_wait: float = 0.0) -> list:
    """Waiting jobs in the order they get their turn: higher priority first, then the project's share (its tier),
    then first come. A job that has waited `max_wait` seconds ranks with the top tier, so every tier works
    through."""
    now = time.time() if now is None else now

    def tier(j):
        if max_wait and now - _t(j, "asked", now) >= max_wait:
            return 101.0
        return float(j.get("share") or 0)
    return sorted((j for j in state["jobs"] if j.get("state") == "waiting"),
                  key=lambda j: (-int(j.get("priority") or 0), -tier(j), j.get("seq") or 0))


def running(state: dict) -> list:
    return [j for j in state["jobs"] if j.get("state") == "running"]


def project_cap(job: dict, heavy_slots: int) -> int:
    """Heavy slots one project may hold at once: all of them for the top share (or when no shares are set),
    fewer in proportion for a smaller share, and always at least one."""
    top, share = float(job.get("top_share") or 0), float(job.get("share") or 0)
    if not heavy_slots or not top or share >= top:
        return heavy_slots
    return max(1, int(heavy_slots * share / top + 0.5))


def capped(state: dict, job: dict, heavy_slots: int) -> list:
    """The project's running heavy jobs when they fill its cap, else []."""
    if job.get("weight") == "light" or not heavy_slots or project_cap(job, heavy_slots) >= heavy_slots:
        return []                         # the machine-wide slot limit is the only one that applies
    mine = [j for j in running(state) if j.get("weight") != "light" and j.get("project") == job.get("project")]
    return mine if len(mine) >= project_cap(job, heavy_slots) else []


NEEDS_MAX = 80      # a tag's length on record


def needs_of(job: dict) -> list:
    """The tags a job names (`--needs`); [] for a record from before tags or a malformed field."""
    v = job.get("needs")
    return [t for t in v if isinstance(t, str) and t] if isinstance(v, list) else []


def parse_needs(values) -> list:
    """`--needs` values without repeats, in the order given. One resource is one tag: case is folded and runs of
    spaces become one. An empty tag, one with a control character (a newline would split `list`'s rows) or one
    over NEEDS_MAX characters is refused."""
    out = []
    for raw in values or ():
        raw = str(raw)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise C.CommandError("--needs: a tag may not hold a control character (newline, tab)", 2)
        tag = " ".join(raw.split()).casefold()
        if not tag:
            raise C.CommandError("--needs takes a tag, such as port:9999 or emulator", 2)
        if len(tag) > NEEDS_MAX:
            raise C.CommandError("--needs: a tag is at most %d characters" % NEEDS_MAX, 2)
        if tag not in out:
            out.append(tag)
    return out


def tag_holders(runs: list, job: dict) -> list:
    """[(tag, running job)] for each tag `job` names that a running job holds."""
    out = []
    for tag in needs_of(job):
        holder = next((r for r in runs if r.get("id") != job.get("id") and tag in needs_of(r)), None)
        if holder is not None:
            out.append((tag, holder))
    return out


def tag_ahead(order: list, job: dict):
    """(tags in common, job) for the first waiting job ahead of `job` in `order` that wants one of its tags, or
    None."""
    mine = set(needs_of(job))
    if not mine:
        return None
    for j in order:
        if j.get("id") == job.get("id"):
            return None
        common = [t for t in needs_of(j) if t in mine]
        if common:
            return common, j
    return None


def tag_reason(held: list) -> str:
    return "; ".join("needs %s, held by %s" % (tag, describe(h)) for tag, h in held)


def runs_hidden(job: dict, cfg: dict) -> bool:
    """A window job that game mode lets run now, hidden by its project's recipe."""
    return bool(job.get("window") and job.get("hidden_cmd")
                and (cfg.get("game") or {}).get("window_jobs") == "hidden")


def held_for_game(job: dict, cfg: dict, game: dict | None, desk: dict | None = None) -> bool:
    """A window job or a GPU job while the user plays: it waits until play ends, wherever it would run. A job that
    draws (an app drive, an emulator, anything with a window) renders on the GPU the game uses, so the agents'
    hidden desktop or a virtual display does not let it start during play; only a project's recipe that runs it
    hidden (`game.window_jobs` = hidden) does, and only where it would otherwise land on the user's screen. A job
    marked as using the GPU (`--gpu`, `--kind gpu`, or words from `game.gpu_commands`) always waits."""
    if not (game or {}).get("on"):
        return False
    if job.get("gpu"):
        return True                          # it computes or renders on the GPU: no recipe or desktop changes that
    if not job.get("window"):
        return False
    return not (H.placement(job, desk)[0] == "screen" and runs_hidden(job, cfg))


def held_no_desktop(job: dict, desk: dict | None) -> str:
    """Why a window job may not start at all now (Windows, no hidden desktop to put it on); "" when it may."""
    where, why = H.placement(job, desk)
    return why if where == "hold" else ""


# ---- the grant rule ----------------------------------------------------------------------------------------
def game_slots(cfg: dict) -> int:
    """Heavy jobs that may run at once while the user plays (game.heavy_slots); 0 leaves the normal slot count."""
    try:
        return max(0, int((cfg.get("game") or {}).get("heavy_slots") or 0))
    except (TypeError, ValueError):
        return 0


def slots_words(n: int) -> str:
    return "%d heavy slot%s" % (n, "" if n == 1 else "s") if n else "the normal heavy slots"


def game_note(cfg: dict | None = None) -> str:
    """What the queue list and the board say while the user plays: "game mode: 1 slot, low priority"."""
    n = game_slots(cfg or settings())
    return "game mode: %s, low priority" % ("%d slot%s" % (n, "" if n == 1 else "s") if n else "normal slots")


def decide(state: dict, job: dict, cfg: dict, free, plan: dict, now: float, watch: str = "",
           game: dict | None = None, desk: dict | None = None) -> str | None:
    """None when `job` may start now, else the reason it waits (one line). `watch`: why the memory watch holds
    heavy jobs ("" for no hold). `game`: game mode now ({"on", "source", "total"}; None is off). `desk`: the
    hidden route now (_hiddendesk.route(); None places every job as before)."""
    slots = cfg["heavy_slots"]
    no_desk = held_no_desktop(job, desk)
    if no_desk:
        return no_desk
    if held_for_game(job, cfg, game, desk):
        return ("held for game mode (%s): waiting: the owner is playing. It draws on the screen or the GPU (the "
                "hidden desktop too), so it waits until play ends and then starts in turn; jobs with no window "
                "run meanwhile" % ((game or {}).get("source") or "on"))
    own = capped(state, job, slots)
    if own:
        return "its project's %d heavy slot%s in use (its share's cap): %s" % (
            len(own), "s" if len(own) != 1 else "", ", ".join(describe(j) for j in own))
    runs = running(state)
    held = tag_holders(runs, job)
    if held:
        return tag_reason(held)
    full = line(state, now, cfg.get("max_wait", 0.0))
    # A job never takes a tag that a job ahead of it in line also wants, even one that waits for another of its
    # tags: otherwise a job naming two tags could be passed for ever by single-tag jobs taking them in turn.
    ahead_tag = tag_ahead(full, job)
    if ahead_tag:
        common, j = ahead_tag
        return "waits for %s behind %s, which needs it too" % (", ".join(common), describe(j))
    # A job held only by its own project's cap, by a tag (held, or wanted by a job ahead of it), or for game mode,
    # does not hold up the jobs behind it. Once its tags are free it is in its place again.
    order = [j for j in full
             if j["id"] == job["id"] or not (capped(state, j, slots) or tag_holders(runs, j) or tag_ahead(full, j)
                                             or held_for_game(j, cfg, game, desk) or held_no_desktop(j, desk))]
    if order and order[0]["id"] != job["id"]:
        ids = [j["id"] for j in order]
        ahead = order[:ids.index(job["id"])] if job["id"] in ids else order
        return "%s in line behind %s" % (_nth(len(ahead) + 1), ", ".join(describe(j) for j in ahead[:3])
                                         + (" and %d more" % (len(ahead) - 3) if len(ahead) > 3 else ""))
    heavy = [j for j in runs if j.get("weight") != "light"]
    gslots = game_slots(cfg)
    if (game or {}).get("on") and job.get("weight") != "light" and gslots and len(heavy) >= gslots:
        return ("game mode (%s): %s, low priority (game.heavy_slots), in use: %s" % (
            (game or {}).get("source") or "on", slots_words(gslots), ", ".join(describe(j) for j in heavy)))
    if job.get("weight") != "light" and cfg["heavy_slots"] and len(heavy) >= cfg["heavy_slots"]:
        return "all %d heavy slot%s in use: %s" % (cfg["heavy_slots"], "s" if cfg["heavy_slots"] != 1 else "",
                                                   ", ".join(describe(j) for j in heavy))
    if job.get("usage") and cfg["plan_ceiling"]:
        hot = sorted((k, r) for k, r in (plan or {}).items()     # an untrusted reading holds nothing
                     if r.get("pct", 0) >= cfg["plan_ceiling"] and not r.get("untrusted"))
        if hot:
            k, r = hot[0]
            try:
                resets = time.strftime("%a %H:%M", time.localtime(r["resets"]))
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                resets = "later"
            return "plan %s window at %.0f%% (ceiling %.0f%%), resets %s" % (
                WINDOWS.get(k, k), r["pct"], cfg["plan_ceiling"], resets)
    if watch.startswith("game mode"):
        watch = ""                        # an older watch's game hold: play is read below, per job class
    if (game or {}).get("on") and job.get("weight") != "light":
        share = float((cfg.get("game") or {}).get("memory_share") or 0)
        total = (game or {}).get("total")
        if share and total and runs:
            limit = int(total * share / 100)
            used = sum(int(j.get("est") or 0) for j in runs)
            if used + int(job.get("est") or 0) > limit:
                return ("during play the queue's jobs may hold %s together (game.memory_share_pct %.0f%%): %s "
                        "running and this job's %s would pass it" % (gb(limit), share, gb(used), gb(job.get("est"))))
    if watch and job.get("weight") != "light":
        # Memory over a threshold: the alone rule still lets the first job start when nothing runs, so a
        # machine that stays over the line does not stop every job for ever.
        if runs or now - _t(job, "asked", now) < cfg["alone_after"] or (free is not None and free < cfg["floor"]):
            return "the memory watch holds heavy jobs: %s" % watch
    if free is None:
        return None                       # no reading on this platform: the slot limit is the only gate
    settling = sum(int(j.get("est") or 0) for j in runs if now - (j.get("started") or 0) < cfg["settle"])
    starting = start_reserve(now) if job.get("weight") != "light" else 0
    room = free - settling - starting - int(job.get("est") or 0)
    if room >= cfg["floor"]:
        return None
    alone = not runs and now - _t(job, "asked", now) >= cfg["alone_after"]
    if alone and free - settling >= cfg["floor"]:
        return None                       # the alone rule ignores session starts too: a lone job never waits for ever
    why = "free memory %s" % gb(free)
    if settling:
        why += ", %s held for jobs just started" % gb(settling)
    if starting:
        why += ", %s held for sessions just started" % gb(starting)
    return "%s less this job's %s would leave %s, under the %s floor" % (
        why, gb(job.get("est")), gb(max(room, 0)), gb(cfg["floor"]))


def orchestrator_line(cwd: str | None = None, session: str | None = None) -> str:
    """Whom a session reports to when memory holds or stops its job: the orchestrator named in its dispatch
    record, else the pinned one, with the command to message it; or that the project has none. Never raises."""
    try:
        hooks = os.path.join(C.core_dir(), "hooks")
        if hooks not in sys.path:
            sys.path.insert(0, hooks)
        import gk_orchestrator as O
        return O.report_line(O.load_store(), session or os.environ.get("CLAUDE_CODE_SESSION_ID"), cwd or os.getcwd())
    except Exception:  # noqa: BLE001 - no record is no line, never an error
        return ""


def _with_orchestrator(reason: str | None, job: dict) -> str | None:
    """A reason that is about memory (the watch or the floor) with the report-to line added."""
    if reason and (reason.startswith("the memory watch holds") or ("free memory" in reason and "floor" in reason)):
        extra = orchestrator_line(job.get("cwd"), job.get("session"))
        if extra:
            return "%s; %s" % (reason, extra)
    return reason


def _nth(n: int) -> str:
    return "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def describe(j: dict) -> str:
    return "#%s %s (%s%s%s)" % (j.get("id"), j.get("label") or "job", gb(j.get("est")),
                                ", light" if j.get("weight") == "light" else "",
                                (", on the hidden desktop" if j.get("desktop") == "hidden" else
                                 ", virtual display" if j.get("desktop") == "xvfb" else
                                 ", shows a window" if j.get("window") else ""))


# ---- acquire / release ---------------------------------------------------------------------------------------
def project_tier(cwd: str, alloc=None) -> dict:
    """{"project", "share", "top_share"} for a job started in `cwd`, from the usage allocation's per-project
    shares (`gnomonkit usage allow`, which only the user sets): the matching project folder and its share, and
    the largest share set. No allocation, or no share for this folder: share 0, the project is the folder."""
    if alloc is None:
        hooks = os.path.join(C.core_dir(), "hooks")
        if hooks not in sys.path:
            sys.path.insert(0, hooks)
        try:
            import gk_usage
            alloc = gk_usage.load()
            alloc = alloc if alloc.ok else None
        except Exception:  # noqa: BLE001 - no shares is plain first-come, never an error
            alloc = None
    out = {"project": os.path.normcase(os.path.abspath(cwd)), "share": 0.0, "top_share": 0.0}
    if alloc is None:
        return out
    shares = [float(p.get("share") or 0) for p in alloc.projects]
    out["top_share"] = max(shares) if shares else 0.0
    p = alloc.project_for(cwd)
    if p:
        out.update({"project": os.path.normcase(os.path.abspath(p["folder"])), "share": float(p.get("share") or 0)})
    return out


def new_job(label: str, est: int, kind: str | None, light: bool, usage: bool, priority: int, cmd=None,
            cwd: str | None = None, tier: dict | None = None, window: bool = False, hidden=None,
            needs=None, screen: bool = False, gpu: bool = False) -> dict:
    """`window`: the job shows a window or takes focus; `hidden`: (command, start minimized) that runs it
    without one, from the project's recipe (see _gamemode.py); `needs`: the shared-resource tags it names;
    `screen`: it needs the user's screen, so it never goes to the hidden desktop (and counts as a window job)."""
    cwd = cwd or os.getcwd()
    job = {"label": (label or "job")[:80], "est": int(est), "kind": kind,
           "weight": "light" if light else "heavy", "usage": bool(usage), "priority": int(priority or 0),
           "cmd": cmd, "cwd": cwd, "session": os.environ.get("CLAUDE_CODE_SESSION_ID") or None,
           "window": bool(window or screen), "needs": parse_needs(needs)}
    if screen:
        job["screen"] = True
    if gpu:
        job["gpu"] = True
    if window and hidden:
        job.update(hidden_cmd=list(hidden[0]), hidden_min=bool(hidden[1]))
    job.update(tier if tier is not None else project_tier(cwd))
    return job


def enqueue(job: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    sid = str(job.get("session") or "")
    if sid and sid in stopped_sessions():
        raise C.CommandError("queue: refused: stop enforcement stopped this session (a usage stop is in force); "
                             "the orchestrator can exempt it for work the owner approved", 1)
    with Lock():
        state = load()
        _add(state, job, now)
        save(state)
    return job


def seq_path() -> str:
    return os.path.join(folder(), "seq")


def _last_number() -> int:
    """The highest job number ever handed out: the counter file, else (it is gone too) the highest number in the
    queue log. Numbers never go back, whatever happened to the state file (#1002)."""
    try:
        with open(seq_path(), encoding="utf-8") as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        pass
    return max([int(e["id"]) for e in read_log() if isinstance(e.get("id"), int)] or [0])


def _add(state: dict, job: dict, now: float, pid: int | None = None) -> dict:
    """Put `job` in line in a state the caller holds the lock for (and saves), under a number never used before:
    the state's counter and the counter file (seq_path), which outlives a state that was lost or reset."""
    state["seq"] = max(int(state.get("seq") or 0), _last_number()) + 1
    _write(seq_path(), str(state["seq"]))
    job.update({"id": state["seq"], "seq": state["seq"], "state": "waiting", "asked": now,
                "pid": pid or os.getpid(), "pid_since": now})
    state["jobs"].append(job)
    return job


def desk_route(cfg: dict) -> dict:
    """The hidden route for `cfg` now (see _hiddendesk.route); a config with no `hidden_desktop` is off."""
    return H.route(cfg.get("hidden_desktop") or "off")


def try_start(*a, **kw) -> tuple:
    """_try_start, then the restore a reap during it asked for (after the lock)."""
    try:
        return _try_start(*a, **kw)
    finally:
        restore_after_reap()


def _try_start(job_id, cfg: dict, now: float | None = None, free_fn=None, plan_fn=None, alive=pid_alive,
               hold: dict | None = None, watch_fn=None, game_fn=None, desk_fn=None, asked=None,
               session=None) -> tuple:
    """(started, reason, state) for one look at the queue under the lock. `hold` replaces the job's owner fields
    when it starts (an acquire without --pid hands its turn to a lease). `desk_fn(cfg)`: the hidden route."""
    now = time.time() if now is None else now
    desk = (desk_fn or desk_route)(cfg)
    with Lock():
        state = load()
        if state.get(UNREAD):
            return False, "the queue's state file %s cannot be read (%s); looking again" % (state_path(),
                                                                                         state[UNREAD]), state
        reap(state, now, alive)
        cancelled = cancel_stopped(state, now, running_too=cfg.get("stopped_running") == "cancel")
        job = next((j for j in state["jobs"] if j["id"] == job_id), None)
        if job is None:
            save(state)
            if any(j["id"] == job_id for j in cancelled):
                raise C.CommandError("job #%s was cancelled: stop enforcement stopped the session that asked for "
                                     "it (a usage stop is in force)" % job_id, 1)
            why = removal_logged(job_id, asked, session)
            if why:
                raise C.CommandError("job #%s was taken out of the queue: %s" % (job_id, why), 1)
            raise Vanished("job #%s is no longer in the queue's state and no removal of it was logged" % job_id, 1)
        if job["state"] == "running":
            return True, None, state
        free = (free_fn or free_memory)()
        plan = (plan_fn or plan_reading)() if job.get("usage") and cfg["plan_ceiling"] else {}
        game = (game_fn or game_now)()
        reason = _with_orchestrator(decide(state, job, cfg, free, plan, now, (watch_fn or watch_hold)(), game,
                                           desk), job)
        if reason is None:
            job.update({"state": "running", "started": now})
            where, note = H.placement(job, desk)
            job["desktop"] = where
            if note:
                job["desktop_note"] = note
            if job.get("game_held"):
                job["game_waited"] = round(now - float(job["game_held"]), 1)
            if game.get("on"):
                job["run_hidden"] = where == "screen" and runs_hidden(job, cfg)
                job["game_low"] = True            # below-normal priority while the user plays
            job.update(hold or {})
        elif held_for_game(job, cfg, game, desk):
            job.setdefault("game_held", now)
            job["game_source"] = game.get("source") or ""
        save(state)
        return reason is None, reason, state


def removal_logged(job_id, asked=None, session=None) -> str:
    """Why the queue log says job `job_id` left the queue (its outcome), or "" when no entry names it. `asked` and
    `session`, when given, must match too: a state that started again reuses numbers."""
    for e in reversed(read_log()):
        if e.get("id") != job_id:
            continue
        if asked is not None and e.get("asked") is not None and abs(float(e["asked"]) - float(asked)) > 0.001:
            continue
        if session and e.get("session") and str(e["session"]) != str(session):
            continue
        return str(e.get("outcome") or "removed")
    return ""


def requeue(job: dict, now: float | None = None, out=sys.stderr) -> dict:
    """Put a waiting job whose record vanished back in line (#1002), at its own number and its own place (its
    asked time and order) when that number is free, else under a new one. The waiter keeps waiting."""
    now = time.time() if now is None else now
    old = job.get("id")
    with Lock():
        state = load()
        if state.get(UNREAD):
            raise StateUnreadable("the queue's state file could not be read just now; job #%s not put back yet"
                                  % old, 1)
        back = {k: v for k, v in job.items() if k not in ("state", "started", "desktop", "desktop_note")}
        if isinstance(old, int) and not any(j.get("id") == old for j in state["jobs"]):
            state["seq"] = max(int(state.get("seq") or 0), old)
            back.update({"state": "waiting", "pid": os.getpid(), "pid_since": back.get("pid_since") or now})
            back.setdefault("asked", now)
            state["jobs"].append(back)
        else:
            asked = back.get("asked")
            _add(state, back, now)
            if asked is not None:
                back["asked"] = asked
        save(state)
    job.update(back)
    print("queue: #%s %s was missing from the queue's state with no logged removal; put back in line%s"
          % (job["id"], job.get("label") or "job",
             "" if job["id"] == old else " as #%s (#%s is another job's now)" % (job["id"], old)),
          file=out, flush=True)
    return job


def wait_for_turn(job: dict, cfg: dict, out=sys.stderr, sleep=time.sleep, wait: bool = True, hold=None,
                  **kw) -> dict:
    """Wait for `job`'s turn. A state that cannot be read is waited out (an elevated queue pass gives it back to
    its owner), for UNREAD_GIVE_UP_S at most: then the wait ends with an error that names the file and why (#1002),
    rather than going on for ever."""
    said, unread_since = None, None
    while True:
        try:
            started, reason, state = try_start(job["id"], cfg, hold=hold, asked=job.get("asked"),
                                               session=job.get("session"), **kw)
        except Vanished:
            try:
                requeue(job, now=kw.get("now"), out=out)
            except StateUnreadable:
                pass
            said = None
            sleep(cfg["poll"])
            continue
        if not started and state.get(UNREAD):
            unread_since = time.time() if unread_since is None else unread_since
            if time.time() - unread_since >= UNREAD_GIVE_UP_S:
                raise StateUnreadable(
                    "queue: #%s %s was not run: the queue's state file %s has not been readable for %d minutes (%s). "
                    "A file an elevated process wrote is given back to its owner by the next elevated queue pass; "
                    "when `gnomonkit queue list` reads the queue again, run the job again"
                    % (job["id"], job["label"], state_path(), UNREAD_GIVE_UP_S // 60, state[UNREAD]), 1)
        else:
            unread_since = None
        if started:
            if said is not None:
                print("queue: #%s %s starts now" % (job["id"], job["label"]), file=out, flush=True)
            return next((j for j in state["jobs"] if j["id"] == job["id"]), job)
        if not wait:
            release(job["id"], quiet=True, record=job)
            raise Waiting(reason)
        if reason != said:
            print("queue: #%s %s waits: %s" % (job["id"], job["label"], reason), file=out, flush=True)
            said = reason
        sleep(cfg["poll"])


def release(job_id, rc=None, outcome: str | None = None, quiet: bool = False, now: float | None = None,
            finding: str | None = None, tail: list | None = None, record: dict | None = None) -> bool:
    """Give a job's turn back and log it when it ran. `finding`: what the queue found about the run (a test job
    that ran no tests), kept in the log entry; `tail`: the last lines of its output (keep_tail), kept there too, so
    `gnomonkit wait-job` can show them once without anyone reading a log file. `record`: the caller's own copy of
    the job. With it, only the entry asked at the same time is released, so a job whose number was given to another
    job after the state started again never gives that other job's turn back (#1002), and a run whose entry is gone
    is still logged from that copy."""
    now = time.time() if now is None else now
    for attempt in range(RELEASE_TRIES):
        if attempt:
            time.sleep(0.5)
        with Lock():
            state = load()
            if state.get(UNREAD):
                continue                    # never decided on a state that could not be read: look again
            done = _release(state, job_id, rc, outcome, quiet, now, finding, tail, record)
        if done:
            restore_after_reap()            # what it lowered is put back now, or once play ends
        return done
    if quiet:
        return False
    raise StateUnreadable("the queue's state file could not be read; job #%s was not released, it is taken back "
                          "once its process ends" % job_id, 1)


RELEASE_TRIES = 6


def same_entry(j: dict, record: dict | None) -> bool:
    """Whether queue entry `j` is the job `record` is a copy of: the same number, and asked at the same time. A
    record that says when it was asked never matches an entry that does not; only a record with no asked time (a
    caller from before this check) matches on the number alone."""
    if record is None or record.get("asked") is None:
        return True
    a = j.get("asked")
    return a is not None and abs(float(a) - float(record["asked"])) <= 0.001


def _release(state, job_id, rc, outcome, quiet, now, finding, tail, record=None) -> bool:
    """release() under the lock, with a state that was read; the caller restores what it lowered after the lock."""
    job = next((j for j in state["jobs"] if j["id"] == job_id and same_entry(j, record)), None)
    if job is None:
        if record is not None and record.get("state") == "running" and record.get("started"):
            job = dict(record)              # its entry went (the state started again): the run is still logged
        elif quiet:
            return False
        else:
            raise C.CommandError("job #%s is not in the queue" % job_id, 1)
    else:
        state["jobs"] = [j for j in state["jobs"] if j is not job]
        keep_lowered(state, [job])
        save(state)
    if job.get("state") == "running":
        if finding:
            job["finding"] = finding
        if tail:
            job["tail"] = tail
        outcome = outcome or ("ok" if rc == 0 else "released" if rc is None else "failed")
        log_finished(job, rc, ended_outcome(job, outcome, now), now)
    return True


# ---- running a command in a slot -----------------------------------------------------------------------------
def _argv(cmd: list):
    """(argv or a string, shell): a single argument is a shell command line; several are argv."""
    if len(cmd) == 1:
        return cmd[0], True
    exe = shutil.which(cmd[0]) or cmd[0]
    return [exe] + cmd[1:], False


BELOW_NORMAL = 0x00004000       # BELOW_NORMAL_PRIORITY_CLASS
WINDOW_ENV = "GNOMONKIT_QUEUE_WINDOW"   # set to 1 in the environment of every window job's command
SW_SHOWMINNOACTIVE = 7


IO_LOW, IO_NORMAL = 1, 2        # NtSetInformationProcess(ProcessIoPriority): very low 0, low 1, normal 2
NORMAL_PRIORITY = 0x00000020


def set_priority(pid: int, low: bool) -> bool:
    """Put one process at below-normal CPU priority and low I/O priority (low) or back to normal. True when the
    system accepted the CPU priority; a process that is gone, or one this user may not change, is False. On Linux
    and macOS only root can raise a priority back, so there a running process is lowered only as root: lowered
    by anyone else, it would stay low for good."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = ctypes.c_void_p
            h = k.OpenProcess(0x0200 | 0x1000, False, int(pid))      # SET_INFORMATION | QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                ok = bool(k.SetPriorityClass(ctypes.c_void_p(h), BELOW_NORMAL if low else NORMAL_PRIORITY))
                try:                                                # I/O priority: best effort, never fatal
                    val = ctypes.c_ulong(IO_LOW if low else IO_NORMAL)
                    ctypes.windll.ntdll.NtSetInformationProcess(ctypes.c_void_p(h), 33, ctypes.byref(val), 4)
                except Exception:  # noqa: BLE001
                    pass
                return ok
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        if os.geteuid() != 0:
            return False
        os.setpriority(os.PRIO_PROCESS, int(pid), 10 if low else 0)
        return True
    except (OSError, AttributeError, ValueError):
        return False


def _created(p: dict):
    try:
        return int(p.get("created") or 0) or None
    except (TypeError, ValueError):
        return None


def descendants(pid: int, procs: list) -> list:
    """Pids below `pid` in a process list ([{pid, ppid, created}]), nearest first. A parent pid is only a number
    that the system never clears and may give to a new process, so a process is taken as a child only when it
    was created no earlier than its parent (when both times are known): an older process that names a reused
    pid as its parent (a game whose launcher has exited, say) is not part of the tree."""
    made = {p.get("pid"): _created(p) for p in procs or []}
    kids = {}
    for p in procs or []:
        kids.setdefault(p.get("ppid"), []).append(p.get("pid"))
    out, todo, seen = [], [(c, pid) for c in kids.get(pid, [])], {pid}
    while todo:
        c, parent = todo.pop(0)
        if c in seen or c is None:
            continue
        born, pborn = _epoch(made.get(c)), _epoch(made.get(parent))
        if born and pborn and born < pborn - CREATED_SLACK_S:
            continue
        seen.add(c)
        out.append(c)
        todo.extend((g, c) for g in kids.get(c, []))
    return out


def is_normal_priority(pid: int) -> bool:
    """True when a process runs at normal CPU priority: only such a process is lowered, so a tool that already
    runs below normal is left as it is and is not raised to normal when play ends."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = ctypes.c_void_p
            h = k.OpenProcess(0x1000, False, int(pid))               # QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                return k.GetPriorityClass(ctypes.c_void_p(h)) == NORMAL_PRIORITY
            finally:
                k.CloseHandle(ctypes.c_void_p(h))
        return os.getpriority(os.PRIO_PROCESS, int(pid)) == 0
    except (OSError, AttributeError, ValueError):
        return False


def foreground_pid():
    """The pid owning the foreground window (Windows), or None (also with the live probes off: GNOMONKIT_GAME_PROBE)."""
    if os.name != "nt" or G.probes_off():
        return None
    try:
        import ctypes
        u = ctypes.windll.user32
        u.GetForegroundWindow.restype = ctypes.c_void_p
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return None
        pid = ctypes.c_ulong(0)
        u.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:  # noqa: BLE001
        return None


def protected_pids(procs: list, games=None, fg=None) -> set:
    """Processes the throttle never touches whatever tree they seem to be in: the app in the foreground, and every
    process on the games list (`ram.game_processes`) with everything below it. `games`: names (None reads the
    setting); `fg`: the foreground pid (None reads it)."""
    if games is None:
        try:
            games = G.settings().get("game_processes") or []
        except Exception:  # noqa: BLE001
            games = []
    names = set(G._names(games)) if games else set()
    fg = foreground_pid() if fg is None else fg
    roots = {p.get("pid") for p in procs or []
             if names and (G._names([p.get("name") or ""]) or [""])[0] in names}
    out = set(roots)
    for r in roots:
        out.update(descendants(r, procs))
    if fg:
        out.add(fg)                          # the foreground app itself: below it may sit a whole shell
    out.discard(None)
    return out


def _entries(raw) -> dict:
    """A record's lowered processes as {pid: created or None} (older records kept bare pids)."""
    out = {}
    for e in raw if isinstance(raw, list) else []:
        try:
            if isinstance(e, (list, tuple)) and e:
                out[int(e[0])] = e[1] if len(e) > 1 and isinstance(e[1], (int, float)) else None
            elif isinstance(e, int):
                out[e] = None
        except (TypeError, ValueError):
            continue                         # a malformed entry is skipped, never a failed pass
    return out


def _as_list(entries: dict) -> list:
    return [[pid, entries[pid]] for pid in sorted(entries)]


def lowered_summary(state: dict | None = None) -> str:
    """One line naming every process still lowered for play ("" when none): per running job, and those left by
    jobs that ended. They go back to normal when play ends."""
    state = load() if state is None else state
    parts, n = [], 0
    unverified = ["#%s" % j["id"] for j in running(state) if j.get("game_root")]
    for j in running(state):
        k = len(_entries(j.get("game_lowered")))
        if k:
            parts.append("job #%s (%d)" % (j["id"], k))
            n += k
    k = len(_entries(state.get("game_orphans")))
    if k:
        parts.append("left by ended jobs (%d)" % k)
        n += k
    tail = ("; not lowered, their process could not be identified: job %s" % ", ".join(unverified)
            if unverified else "")
    if not n:
        return tail.lstrip("; ").capitalize() if tail else ""
    return ("lowered for play (recorded; some may have exited since): %d process%s: %s; back to normal when play "
            "ends%s" % (n, "" if n == 1 else "es", ", ".join(parts), tail))


def restore_orphans_soon(game_fn=None, starter=None, **kw) -> str:
    """After a job left the queue: put the processes left lowered by ended jobs back now when play is off, or
    start the one background helper that waits for play to end and does it (so this works with no memory-watch
    task installed). Returns what it did ("" for nothing to do)."""
    if not _entries(load().get("game_orphans")):
        return ""
    g = (game_fn or game_now)()
    if not g.get("on") and not g.get("unknown"):
        apply_game_priority(False, **kw)
        return "restored"
    return (starter or _start_restorer)()


def _start_restorer() -> str:
    """Start `queue game-restore` in the background unless one runs (never with the live probes off: tests)."""
    if G.probes_off():
        return ""
    with Lock():
        rec = load().get("game_restorer")
    if _restorer_alive(rec):
        return "restorer running"
    cmd = [sys.executable, C.gnomonkit_script(), "queue", "game-restore"]
    try:
        _spawn_detached(cmd, os.path.expanduser("~"), os.path.join(folder(), "game-restore.log"))
    except OSError:
        return ""
    return "restorer started"


RESTORE_POLL_S = 60
RESTORE_FOR_S = 24 * 3600


def run_restorer(game_fn=None, sleep=time.sleep, now_fn=time.monotonic, poll: float = RESTORE_POLL_S,
                 limit: float = RESTORE_FOR_S, **kw) -> int:
    """The background helper: until no process is left lowered by an ended job, wait for play to end (a failed
    reading counts as still playing) and put them back. Gives up after `limit` seconds. 0 when done."""
    me = os.getpid()
    with Lock():
        state = load()
        other = state.get("game_restorer")
        if _restorer_pid(other) != me and _restorer_alive(other):
            return 0
        state["game_restorer"] = [me, time.time()]
        save(state)
    end = now_fn() + limit
    try:
        while _entries(load().get("game_orphans")):
            g = (game_fn or game_now)()
            if not g.get("on") and not g.get("unknown"):
                apply_game_priority(False, **kw)
                if not _entries(load().get("game_orphans")):
                    break
            if now_fn() > end:
                return 1
            sleep(poll)
        return 0
    finally:
        with Lock():
            state = load()
            if _restorer_pid(state.get("game_restorer")) == me:
                state.pop("game_restorer", None)
                save(state)


def _restorer_pid(rec):
    try:
        return int(rec[0] if isinstance(rec, (list, tuple)) else rec)
    except (TypeError, ValueError, IndexError):
        return None


def _restorer_alive(rec) -> bool:
    """The recorded helper still runs: same pid and started by the time it recorded itself (a bare pid from an
    older record, or one another program took over after a restart, is not it)."""
    if not isinstance(rec, (list, tuple)) or len(rec) < 2:
        return False
    return is_same_process(rec[0], since=rec[1])


def cmd_game_restore(args) -> int:
    return run_restorer()


def keep_lowered(state: dict, gone: list) -> None:
    """Jobs leaving the queue hand the processes they lowered for play to `game_orphans`: a child that outlives
    its job (a build daemon, an emulator's server) is still restored when play ends. Handing any over asks the
    caller to restore after the lock (restore_after_reap), so no memory-watch task is needed for it."""
    left = _entries(state.get("game_orphans"))
    for j in gone or []:
        left.update(_entries(j.get("game_lowered")))
        if _entries(j.get("game_lowered")):
            _REAPED_LOWERED.append(1)
    if left:
        state["game_orphans"] = _as_list(left)


def _listed_identity(pid: int, created, bypid: dict) -> str:
    """identity() of a recorded lowered process in this pass's process list."""
    p = bypid.get(pid)
    if p is None:
        return "gone"
    return identity(pid, created=created, started=_epoch(_created(p)) or None)


def apply_game_priority(game_on: bool, procs=None, setter=None, refresh: bool = False, only=None,
                        normal=None, protect=None) -> dict:
    """Keep the running queue jobs' processes in step with game mode: when play starts, every command a running
    job started that runs at normal priority drops to below-normal CPU and low I/O priority; when play ends
    exactly those go back to normal. A job's record keeps the processes it lowered (`game_lowered`, pid and start
    time), so a pass that finds nothing new reads no process list, and a process is restored only while it is
    still the one that was lowered (same pid, same start time). A record is dropped only for what was restored or
    has exited: a process list that could not be read, or a restore the system refused, keeps it for the next
    pass. A job that ends during play hands its lowered processes to the queue's `game_orphans`, which the end of
    play restores too. The game and the foreground app are never touched (protected_pids). `refresh` also lowers
    children that appeared since. `procs`: a function returning [{pid, ppid, created, name}] (None reads the
    machine's); `setter(pid, low)`: sets one process's priority (None is set_priority); `normal(pid)`: whether it
    runs at normal priority now (None is is_normal_priority); `protect(procs)`: the pids never touched (None is
    protected_pids); `only`: one job id. Only jobs the queue itself started (`queue run`) are touched: a lease
    handed to a session never is. The process list and the priority calls run outside the queue's lock. Returns
    {"lowered": [pids], "restored": [pids]}."""
    setter = setter or set_priority
    normal = normal or is_normal_priority
    protect = protect or protected_pids
    done = {"lowered": [], "restored": []}
    with Lock():
        state = load()
        picked = [dict(id=j["id"], pid=j.get("pid"), lowered=_entries(j.get("game_lowered")),
                       started_low=bool(j.get("game_low")), since=j.get("pid_since"))
                  for j in running(state)
                  if j.get("cmd") and (only is None or j["id"] == only)
                  and (refresh or (game_on and not j.get("game_lowered") and not j.get("game_low_applied"))
                       or (not game_on and (j.get("game_lowered") or j.get("game_low_applied")
                                            or j.get("game_low"))))]
        orphans = _entries(state.get("game_orphans")) if not game_on else {}     # every pass that sees play off
    if not picked and not orphans:
        return done
    try:
        plist = (procs or _processes)()
    except Exception:  # noqa: BLE001 - no process list: leave the priorities and the records as they are
        return done
    if not plist:
        return done                          # an empty list is a failed read, not "every process has exited"
    bypid = {p.get("pid"): p for p in plist}
    try:
        safe = set(protect(plist))
    except Exception:  # noqa: BLE001 - not knowing what to protect: touch nothing
        return done
    results, unverified = {}, []
    for j in picked:
        root = _root_identity(j, bypid)
        if root in ("other", "unknown"):
            unverified.append(j["id"])
        tree = descendants(j["pid"], plist) if root == "same" else []
        if game_on:
            add = {}
            for pid in tree:
                if pid in j["lowered"] or pid in safe or _created(bypid[pid]) is None:
                    continue                    # no start time: it could not be told apart later, so not lowered
                if normal(pid):
                    if setter(pid, True):
                        done["lowered"].append(pid)
                        add[pid] = _created(bypid[pid])
                elif j["started_low"]:
                    add[pid] = _created(bypid[pid])    # below normal because it started during play
            results[j["id"]] = ("on", add, bool(tree))
        else:
            todo = dict(j["lowered"])
            if j["started_low"]:
                todo.update({pid: _created(bypid[pid]) for pid in tree if pid not in todo})
            results[j["id"]] = ("off",) + _restore(todo, bypid, setter, done) + (root,)
    orphans_gone = _restore(orphans, bypid, setter, done)[0] if orphans else set()
    with Lock():
        state = load()
        if state.get(UNREAD):
            return done                      # which jobs still run is unknown: no record is changed on a guess
        live = {j["id"] for j in running(state)}
        orph = _entries(state.get("game_orphans"))
        for jid, res in results.items():
            if jid in live:
                continue
            # The job left the queue between the two locks (keep_lowered already handed its older record to
            # game_orphans): what this pass lowered, or could not restore, goes there too, never lost.
            if res[0] == "on":
                orph.update(res[1])
            else:
                orph.update(res[2])
                for pid in res[1]:
                    orph.pop(pid, None)
        for pid in orphans_gone:
            orph.pop(pid, None)
        if orph:
            state["game_orphans"] = _as_list(orph)
        else:
            state.pop("game_orphans", None)
        for j in running(state):
            if j["id"] not in results:
                continue
            res = results[j["id"]]
            if j["id"] in unverified:
                j["game_root"] = "not verified"      # its process could not be identified: nothing lowered
            else:
                j.pop("game_root", None)
            if res[0] == "on":
                if res[1] or res[2]:
                    cur = _entries(j.get("game_lowered"))
                    cur.update(res[1])
                    j["game_lowered"] = _as_list(cur)
                    j["game_low_applied"] = True
            else:
                gone, kept = res[1], res[2]
                cur = _entries(j.get("game_lowered"))
                cur.update(kept)
                for pid in gone:
                    cur.pop(pid, None)
                if res[3] != "unknown":        # an unreadable root: its started-low children are tried again
                    j.pop("game_low", None)
                    j.pop("game_low_applied", None)
                if cur:
                    j["game_lowered"] = _as_list(cur)
                else:
                    j.pop("game_lowered", None)
        save(state)
    return done


def _root_identity(j: dict, bypid: dict) -> str:
    """identity() of the job's root process in this pass's process list: "other" when a process created after the
    pid was recorded (`pid_since`) holds it (the job's own process died without a release), "unknown" when its
    start time is missing. Only "same" lets anything in its tree be lowered."""
    root = bypid.get(j.get("pid"))
    if root is None:
        return "gone"
    return identity(j.get("pid"), since=j.get("since"), started=_epoch(root.get("created")) or None)


def _restore(todo: dict, bypid: dict, setter, done: dict) -> tuple:
    """Put the processes in `todo` ({pid: created}) back to normal: (pids done with, {pid: created} still owed).
    Done with: restored, or exited (its pid gone or reused). Owed: the system refused, or the process could not
    be identified (its start time unreadable); the next pass retries."""
    gone, kept = set(), {}
    for pid, created in sorted(todo.items()):
        who = _listed_identity(pid, created, bypid)
        if who in ("gone", "other"):
            gone.add(pid)
        elif who == "unknown":
            kept[pid] = created
        elif setter(pid, False):
            done["restored"].append(pid)
            gone.add(pid)
        else:
            kept[pid] = created
    return gone, kept


def _processes() -> list:
    from . import ram
    return ram.processes()


def watch_game(job_id, stop, poll: float = 15.0, game_fn=None, **kw) -> None:
    """Thread body for a running `queue run` job: until `stop` is set, follow game mode and lower or restore the
    job's processes when it changes (the memory watch does the same each pass, for jobs this one does not cover).
    A reading that failed (`unknown`) changes nothing."""
    while not stop.wait(max(1.0, poll)):
        try:
            g = (game_fn or game_now)()
            if g.get("unknown"):
                continue
            apply_game_priority(bool(g.get("on")), only=job_id, **kw)
        except Exception:  # noqa: BLE001 - following play must never stop the job
            pass


def launch_options(low: bool = False, minimized: bool = False) -> dict:
    """subprocess options for a job started during play: below-normal priority, and for a recipe that says
    so, its first window minimized and not activated."""
    kw = {}
    if os.name == "nt":
        if low:
            kw["creationflags"] = BELOW_NORMAL
        if minimized:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = SW_SHOWMINNOACTIVE
            kw["startupinfo"] = si
    elif low:
        kw["preexec_fn"] = lambda: os.nice(10)
    return kw


def run_command(cmd: list, cwd: str | None = None, low: bool = False, minimized: bool = False,
                desktop: str | None = None, env: dict | None = None, console: bool = False,
                window: bool = False) -> int:
    """Run `cmd` and return its exit code. `desktop`: start it on that hidden desktop (Windows) and watch it
    there; raises _hiddendesk.DesktopFailed or WindowEscaped (see run_queued). `console`: the hidden desktop is
    not available and the job shows no window: it starts on the user's desktop with no console window and its
    first window hidden (CREATE_NO_WINDOW, SW_HIDE), in a job object, kept watched (a window that appears anyway
    is ended within half a second). `env`: variables added to the child's
    environment (WINDOW_ENV for a window job); `window`: the job is expected to show a window."""
    if desktop or console:
        return H.run(cmd, cwd, low=low, name=desktop or H.DESKTOP, env=env, window=window, on_screen=console)
    argv, shell = _argv(cmd)
    kw = launch_options(low, minimized)
    if env:
        kw["env"] = dict(os.environ, **env)
    try:
        return subprocess.call(argv, shell=shell, cwd=cwd, **kw)
    except OSError as e:
        print("queue: could not start %s (%s)" % (cmd[0], e), file=sys.stderr)
        return 127


def outcome_of(rc: int) -> str:
    if rc == 0:
        return "ok"
    # Ended from outside: a signal on POSIX (negative, or 128+9 / 128+15 through a shell), Ctrl+C or a forced
    # end on Windows. A plain non-zero exit may be a stop too (TerminateProcess picks any code): both are listed.
    if rc < 0 or rc in (137, 143, 0xC000013A, 0xFFFFFFFF):
        return "stopped"
    return "failed"


def launch_plan(started: dict, cmd: list) -> tuple:
    """(command, runner options, note) for a job that has its turn: during play a window job runs by its hidden
    recipe and every job runs at below-normal priority. A job placed on the hidden desktop runs there (its own
    command: the desktop keeps its windows off the screen), one placed under a virtual display runs in xvfb-run."""
    opts, notes = {}, []
    if started.get("window"):
        opts["env"] = {WINDOW_ENV: "1"}           # the child can tell it runs as a queue window job
    where = started.get("desktop")
    if where == "hidden":
        opts["desktop"] = H.DESKTOP
        if started.get("window"):
            opts["window"] = True
        notes.append("runs on the agents' hidden desktop (%s): its windows never reach your screen" % H.DESKTOP)
    elif where == "console":
        opts["console"] = True
        notes.append(started.get("desktop_note") or "runs on your desktop with no console window, kept watched")
    elif where == "xvfb":
        cmd = H.xvfb_command(cmd)
        notes.append("runs under a virtual display (xvfb-run): its windows never reach your screen")
    elif started.get("desktop_note"):
        notes.append(started["desktop_note"])
    if started.get("run_hidden") and started.get("hidden_cmd"):
        cmd = list(started["hidden_cmd"])
        if started.get("hidden_min"):
            opts["minimized"] = True
            notes.append("starts minimized by the project's recipe")
        else:
            notes.append("runs hidden by the project's recipe: %s" % " ".join(cmd))
    if started.get("game_low"):
        opts["low"] = True
        notes.append("below-normal priority")
    note = ("%s#%s %s" % ("game mode: " if started.get("game_low") or started.get("run_hidden") else "",
                          started.get("id"), ", ".join(notes))) if notes else ""
    return cmd, opts, note


TEST_KINDS = ("test",)
NO_TESTS_RC = 1           # the exit code of a test job that exited 0 but ran no tests


def count_tests(job: dict, cmd: list, opts: dict | None = None) -> tuple:
    """(command, tail file or None): a test job runs through the _testcount relay, which passes its output
    through and keeps the tail in a file for judge_tests(); any other job runs as it is. So does a window job
    (or a window or minimized launch): its show-window options apply to the process the runner starts, and a
    relay in between would leave the command's own window shown. A job with no window on the console fallback is
    judged: the relay starts it with no window, as it was started."""
    opts = opts or {}
    if (job.get("kind") or "") not in TEST_KINDS or not cmd or job.get("window") \
            or any(opts.get(k) for k in ("window", "minimized")):
        return cmd, None
    path = os.path.join(folder(), "tests-%s-%s.out" % (job.get("id"), os.getpid()))
    # A tail a queue process ended hard left behind: removed once it is a day old. Best effort on its own: another
    # job's tail vanishing meanwhile must never leave this job unjudged.
    try:
        for name in os.listdir(folder()):
            if name.startswith("tests-") and name.endswith(".out"):
                old = os.path.join(folder(), name)
                try:
                    if time.time() - os.path.getmtime(old) > 86400:
                        os.remove(old)
                except OSError:
                    pass
    except OSError:
        pass
    try:
        os.makedirs(folder(), exist_ok=True)
        with open(path, "wb"):
            pass                 # an empty file: a relay that never wrote leaves no count, which says so
    except OSError:
        return cmd, None
    return [sys.executable, TC.__file__, path, "--"] + [str(c) for c in cmd], path


TAIL_KEEP_LINES = 40             # how many output lines a finished test job keeps in the log (wait-job shows them)
TAIL_KEEP_CHARS = 200            # each kept line is cut to this length
_ANSI_CODE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def keep_tail(text: str, lines: int = TAIL_KEEP_LINES, width: int = TAIL_KEEP_CHARS) -> list:
    """The last `lines` non-blank lines of a job's output, colour codes removed and each cut to `width`."""
    out = [ln.rstrip()[:width] for ln in _ANSI_CODE.sub("", text or "").splitlines() if ln.strip()]
    return out[-lines:]


def judge_tests(job: dict, rc: int, path: str, out=sys.stderr) -> int:
    """The exit code of a test job, judged by its output (#901): one whose output shows it ran no tests (the
    runner could not be started, or it collected nothing) is a failure, never a plain success. The result line
    says so and the log keeps the reason as the job's `finding`."""
    text = TC.read_tail(path)
    if text:
        job["tail"] = keep_tail(text)
    why = TC.verdict(text) if text else None
    label = "#%s %s" % (job.get("id"), job.get("label") or "job")
    if why:
        job["finding"] = "ran no tests: " + why
        if rc == 0:
            print("queue: %s RAN NO TESTS: %s. Reported as failed (exit %d), not as a pass: check counts, not the "
                  "exit status" % (label, why, NO_TESTS_RC), file=out, flush=True)
            return NO_TESTS_RC
        print("queue: %s failed (exit %s) and ran no tests: %s" % (label, rc, why), file=out, flush=True)
    elif rc == 0 and not text:
        print("queue: %s printed nothing, so no test count could be read: check that tests ran" % label,
              file=out, flush=True)
    return rc


def back_in_line(job_id, window: bool = False) -> None:
    """Put a job that had its turn back to waiting (its hidden desktop failed before it could run)."""
    with Lock():
        state = load()
        for j in state["jobs"]:
            if j["id"] == job_id:
                j["state"] = "waiting"
                for k in ("started", "desktop", "desktop_note", "run_hidden", "game_low"):
                    j.pop(k, None)
                if window:
                    j["window"] = True
        save(state)


def run_in_slot(job: dict, cfg: dict, cmd: list, runner=run_command, out=sys.stderr, **kw) -> int:
    enqueue(job)
    return run_queued(job, cfg, cmd, runner=runner, out=out, **kw)


def run_queued(job: dict, cfg: dict, cmd: list, runner=run_command, out=sys.stderr, follow_game: bool = False,
               **kw) -> int:
    """run_in_slot for a job already in line: wait for its turn, run, always give it back.

    Hidden desktop failures (see _hiddendesk.py): when the desktop cannot be created, started on or verified,
    the failure is recorded (window jobs then wait for `queue desktop reset`) and this job goes back in line: a
    window job (or one whose process had started) waits, any other job runs in its next turn on the user's
    desktop with no console window, kept watched ("console"), so no window job falls back to the user's screen.
    When the failure is that the job could not be put in a job object (containment unavailable), that is
    recorded too, and a job with no window runs in its next turn as before, plain and not contained, with a log
    line that says so, so the queue never becomes unable to run console jobs. A job that fails again, already
    ran as "console" for another reason, or whose failure could not be recorded (an unwritable home) is logged as
    failed rather than tried again in a loop. When a window of the job showed on the user's screen anyway, its
    tree was ended at once; the job is logged as failed and not run again by itself."""
    attempts = 0
    while True:
        try:
            started = wait_for_turn(job, cfg, out=out, **kw) or job
        except KeyboardInterrupt:
            release(job["id"], quiet=True, record=job)
            raise
        rc, again, counted = 1, False, None
        try:
            run_cmd, opts, note = launch_plan(started, cmd)
            if note:
                print("queue: " + note, file=out, flush=True)
            run_cmd, counted = count_tests(started, run_cmd, opts)
            stop, follower = threading.Event(), None
            if follow_game:
                follower = threading.Thread(target=watch_game, args=(job["id"], stop, cfg.get("poll") or 15.0),
                                            daemon=True)
                follower.start()
            try:
                rc = runner(run_cmd, job.get("cwd"), **opts) if opts else runner(run_cmd, job.get("cwd"))
            finally:
                stop.set()
                if follower is not None:
                    follower.join(10)        # a pass in progress records what it lowered before the release
            if counted:
                rc = judge_tests(job, rc, counted, out)
            return rc
        except H.DesktopFailed as e:
            attempts += 1
            contain = getattr(e, "contain", True) is not False
            H.mark_broken(str(e), contain=contain)
            label = "#%s %s" % (job["id"], job.get("label") or "job")
            console, recorded = started.get("desktop") == "console", bool(H.read_broken())
            if (console and contain) or attempts >= 3 or not recorded:
                why = ("its start on your desktop with no console window failed too" if console and contain else
                       "the failure could not be recorded" if not recorded else "it failed %d times" % attempts)
                print("queue: %s did not start: %s. It does not run on your screen, and it is not tried again "
                      "by itself (%s); `gnomonkit queue desktop status` says more" % (label, e, why),
                      file=out, flush=True)
                rc = 1
                return rc
            if not contain and not (e.ran or started.get("window")):
                print("queue: %s did not start: %s. Jobs cannot be contained here, so it goes back in line and "
                      "runs as before, not contained; window jobs wait (`gnomonkit queue desktop status`)"
                      % (label, e), file=out, flush=True)
            else:
                print("queue: %s did not start: %s. It does not run on your screen: it goes back in line and "
                      "waits until the hidden desktop works (`gnomonkit queue desktop status`, then `gnomonkit "
                      "queue desktop reset`)" % (label, e), file=out, flush=True)
            back_in_line(job["id"], window=e.ran)
            again = True
        except H.WindowEscaped as e:
            print("queue: #%s %s stopped: %s. It is not run again by itself: give the command its no-window flag "
                  "(such as --headless), or run it with --screen when the user is not playing"
                  % (job["id"], job.get("label") or "job", e), file=out, flush=True)
            rc = 1
            return rc
        except OSError as e:                         # a failed wait on a running job (its tree was ended)
            print("queue: #%s %s failed: %s" % (job["id"], job.get("label") or "job", e), file=out, flush=True)
            rc = 1
            return rc
        finally:
            if counted:
                try:
                    os.remove(counted)
                except OSError:
                    pass
            if not again:
                release(job["id"], rc=rc, outcome=outcome_of(rc), quiet=True, finding=job.get("finding"),
                        tail=job.get("tail"), record=started)


# ---- the view --------------------------------------------------------------------------------------------------
def snapshot(now: float | None = None, alive=pid_alive) -> dict:
    now = time.time() if now is None else now
    with Lock():
        state = load()
        gone = []
        if not state.get(UNREAD):            # an unread state is not "every job is gone"
            gone = reap(state, now, alive)
            gone += cancel_stopped(state, now, running_too=settings().get("stopped_running") == "cancel")
        if gone:
            save(state)
    restore_after_reap()
    log = read_log()
    recent = []
    for i, e in enumerate(log):
        if e.get("outcome") in ("ok", "released") or now - (e.get("ended") or 0) >= SHOW_STOPPED_S:
            continue
        same = (e.get("cmd"), e.get("cwd"))
        if e.get("cmd") and any((x.get("cmd"), x.get("cwd")) == same for x in log[i + 1:]):
            continue                      # run again since: the later run is what counts
        recent.append(e)
    runs = running(state)
    waits = line(state, now, settings()["max_wait"])
    for j in waits:                       # for `list --json`: which running job holds each tag it waits on
        j["held_by"] = [{"tag": t, "id": h.get("id"), "label": h.get("label") or "job"}
                        for t, h in tag_holders(runs, j)]
    store = _roles() if runs else {}
    for j in runs:                        # a job whose queuing session ended: orphaned, with its age
        age = orphaned_s(j, store, now)
        if age is not None:
            j["orphaned_s"] = age
    snap = {"running": runs, "waiting": waits, "stopped": recent[-10:]}
    if state.get(UNREAD):
        snap["unreadable"] = ("the queue's state file %s cannot be read (%s): what runs and waits is not known"
                              % (state_path(), state[UNREAD]))
    return snap


def text_lines(snap: dict, now: float | None = None) -> list:
    now = time.time() if now is None else now
    out = [snap["unreadable"]] if snap.get("unreadable") else []
    for j in snap["running"]:
        tags = needs_of(j)
        out.append("running  %s  %dm  %s%s" % (describe(j), (now - _t(j, "started", now)) // 60,
                                               os.path.basename(str(j.get("cwd") or "")),
                                               "  holds %s" % ", ".join(tags) if tags else ""))
        if j.get("orphaned_s") is not None:
            out[-1] += "  ORPHANED %dm: its session ended; `gnomonkit queue cancel %s`" % (j["orphaned_s"] // 60,
                                                                                         j.get("id"))
    for n, j in enumerate(snap["waiting"], 1):
        held = tag_holders(snap["running"], j)
        out.append("waiting  %s  %s, %dm  %s%s%s" % (describe(j), _nth(n), (now - _t(j, "asked", now)) // 60,
                                                     os.path.basename(str(j.get("cwd") or "")),
                                                     "  held for game mode" if j.get("game_held") else "",
                                                     "  " + tag_reason(held) if held else ""))
    for e in snap["stopped"]:
        out.append("%-8s #%s %s (exit %s)%s%s" % (e.get("outcome"), e.get("id"), e.get("label") or "job",
                                                  e.get("rc"), "  " + e["finding"] if e.get("finding") else "",
                                                  "  rerun: gnomonkit queue rerun %s" % e["id"]
                                                  if e.get("cmd") else ""))
    return out


# ---- commands --------------------------------------------------------------------------------------------------
def _estimate(args, cfg: dict) -> int:
    if args.est:
        try:
            return parse_size(args.est)
        except ValueError as e:
            raise C.CommandError("--est: %s" % e, 2)
    kind = (args.kind or "").lower()
    if kind and kind in cfg["estimates"]:
        return cfg["estimates"][kind]
    return cfg["default_est"]


def classify(cmd, kind, cfg: dict, cwd: str | None = None, flag: bool = False) -> tuple:
    """(window, hidden) for a job: whether it shows a window, and the project's hidden run for it (or None)."""
    gcfg = cfg.get("game") or G.settings()
    recs = G.recipes(cwd or os.getcwd())
    window = G.shows_window(cmd or [], kind, gcfg, recs, flag)
    return window, (G.hidden_run(list(cmd), recs) if window and cmd else None)


def _job_from(args, cfg: dict, cmd=None) -> dict:
    kind = (args.kind or "").lower() or None
    label = args.label or (" ".join(cmd)[:60] if cmd else kind or "job")
    window, hidden = classify(cmd, kind, cfg, flag=bool(getattr(args, "window", False)))
    # a hand-off (a link or document opened in a program already running) cannot be kept off the screen by the
    # hidden desktop: it needs the user's screen, and game mode holds it during play
    handoff = bool(cmd) and G.hands_off(cmd, cfg.get("game") or G.settings(), G.recipes(os.getcwd()))
    gpu = bool(getattr(args, "gpu", False)) or kind == "gpu" or bool(
        G.gpu_words(cmd, cfg.get("game") or G.settings()))
    return new_job(label, _estimate(args, cfg), kind, args.light or kind in LIGHT_KINDS,
                   args.usage or kind in USAGE_KINDS, args.priority, cmd=cmd, window=window, hidden=hidden,
                   needs=getattr(args, "needs", None), screen=bool(getattr(args, "screen", False)) or handoff,
                   gpu=gpu)


def gpu_setting_warnings(cfg: dict | None = None) -> list:
    """One line per refused `game.gpu_commands` entry (see _gamemode.gpu_entry_problem)."""
    g = (cfg or {}).get("game") or G.settings()
    return ["queue: game.gpu_commands entry refused: %s; fix it with `gnomonkit profile set game.gpu_commands ...`"
            % G.gpu_entry_problem(e) for e in g.get("gpu_commands") or [] if G.gpu_entry_problem(e)]


def cmd_run(args) -> int:
    cmd = list(args.cmd or [])
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise C.CommandError("queue run needs a command after --", 2)
    cfg = settings()
    for line in gpu_setting_warnings(cfg):
        print(line, file=sys.stderr)
    return run_in_slot(_job_from(args, cfg, cmd), cfg, cmd, follow_game=True)


def cmd_acquire(args) -> int:
    cfg = settings()
    job = enqueue(_job_from(args, cfg))
    hold = {"pid": args.pid} if args.pid else {"pid": None, "lease_until": time.time() + cfg["lease"]}
    try:
        wait_for_turn(job, cfg, wait=not args.no_wait, hold=hold)
    except Waiting as w:
        print("queue: no room now: %s" % w, file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        release(job["id"], quiet=True, record=job)
        raise
    print(job["id"])
    return 0


def cmd_release(args) -> int:
    release(args.id, rc=args.rc)
    return 0


def cmd_cancel(args) -> int:
    r = cancel_job(args.id, os.environ.get("CLAUDE_CODE_SESSION_ID"), os.getcwd())
    print("cancelled #%s %s (%s); its process tree %s" % (
        r["job"].get("id"), r["job"].get("label"), r["why"], "was ended" if r["killed"] else "was already gone"))
    return 0


def cmd_priority(args) -> int:
    with Lock():
        state = load()
        job = next((j for j in state["jobs"] if j["id"] == args.id), None)
        if job is None:
            raise C.CommandError("job #%s is not in the queue" % args.id, 1)
        job["priority"] = args.priority
        save(state)
    print("#%s %s: priority %d" % (job["id"], job.get("label"), args.priority))
    return 0


DONE_OUTCOMES = ("ok", "released")    # every other outcome (failed, stopped, lost, lease ran out) may run again
USAGE_STOP = "usage"      # a log entry's "stop_reason" when its session was stopped for plan usage


def _core_hooks() -> None:
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)


def usage_stop_holds(cwd, alloc=None, meter=None) -> str:
    """Why a usage stop still holds for a job started in `cwd` ("" when none does): gk_usage's one rule, which the
    board's rerun offer reads too. A fault in it raises; rerun_block then refuses."""
    _core_hooks()
    import gk_usage as U
    return U.usage_stop_holds(str(cwd or ""), alloc=alloc, meter=meter)


def rerun_block(entry, log: list | None = None, state: dict | None = None, hold=None) -> str:
    """Why a logged job may not be run again ("" when it may): only a stopped or failed job with a command on
    record whose folder still exists, not already run again (a later log entry, or a waiting or running job, with
    the same command and folder), and not one stopped with its session for plan usage while that stop holds (or
    when the hold cannot be checked). The rerun itself goes through the line like any job, so it never passes the
    memory floor or game mode."""
    if not entry or not entry.get("cmd"):
        return "it has no command on record (only `queue run` records one)"
    if not entry.get("outcome") or entry.get("outcome") in DONE_OUTCOMES:
        return "it did not fail or stop (outcome %s)" % (entry.get("outcome") or "unknown")
    if not entry.get("cwd") or not os.path.isdir(str(entry["cwd"])):
        return "its folder no longer exists (%s)" % (entry.get("cwd") or "none on record")
    same = (entry.get("cmd"), entry.get("cwd"))
    log = read_log() if log is None else log
    later = [e for e in log if (e.get("ended") or 0) > (entry.get("ended") or 0)
             and (e.get("cmd"), e.get("cwd")) == same]
    if later:
        return "it was run again since, as #%s" % later[-1].get("id")
    for j in (state or {}).get("jobs") or []:
        if j.get("rerun_of") == entry.get("id") or (j.get("cmd"), j.get("cwd")) == same:
            return "it is in the queue again, as #%s (%s)" % (j.get("id"), j.get("state"))
    if entry.get("stop_reason") == USAGE_STOP:
        try:
            why = (hold or usage_stop_holds)(entry.get("cwd"))
        except Exception as e:  # noqa: BLE001 - a hold that cannot be checked refuses; it never lifts the stop
            return "it was stopped for plan usage and the stop could not be checked (%s)" % e.__class__.__name__
        if why:
            return "its session was stopped for plan usage and the stop still holds: " + why
    return ""


_SPAWN = subprocess.Popen


def rerun_output(job_id) -> str:
    """Where a detached rerun's own output goes (its waits, the command's output, any refusal)."""
    return os.path.join(folder(), "reruns", "%s.log" % job_id)


def _spawn_detached(cmd: list, cwd: str, out_path: str):
    """Start `cmd` as a child that outlives this call: no window, its own process group, the board's token
    dropped, its output in `out_path`."""
    _core_hooks()
    import gk_grants
    env = {k: v for k, v in os.environ.items() if k not in gk_grants.PROOF_NAMES}
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "ab") as fh:
        kw = {"stdin": subprocess.DEVNULL, "stdout": fh, "stderr": subprocess.STDOUT, "env": env, "cwd": cwd}
        if os.name == "nt":
            breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
            kw["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | breakaway)
            try:
                return _SPAWN(cmd, **kw)
            except OSError:
                if not breakaway:
                    raise
                kw["creationflags"] &= ~breakaway       # inside a job object that forbids breaking away
        else:
            kw["start_new_session"] = True
        return _SPAWN(cmd, **kw)


def _rerun_job(entry: dict, args, cfg: dict) -> dict:
    window, hidden = classify(entry["cmd"], entry.get("kind"), cfg, entry.get("cwd"), bool(entry.get("window")))
    job = new_job(entry.get("label") or "job", int(entry.get("est") or cfg["default_est"]), entry.get("kind"),
                  entry.get("weight") == "light" or entry.get("kind") in LIGHT_KINDS,
                  bool(entry.get("usage")) or entry.get("kind") in USAGE_KINDS, args.priority,
                  cmd=entry["cmd"], cwd=entry.get("cwd"), window=window, hidden=hidden, needs=needs_of(entry),
                  screen=bool(entry.get("screen")),
                  gpu=bool(entry.get("gpu")) or entry.get("kind") == "gpu"
                  or bool(G.gpu_words(entry["cmd"], cfg.get("game") or G.settings())))
    job["rerun_of"] = args.id
    return job


def _adopt(args) -> int:
    """The detached child: take over the job its parent put in line for it, then wait, run and give it back."""
    with Lock():
        state = load()
        refuse_unread(state)
        job = next((j for j in state["jobs"] if j.get("id") == args.adopt), None)
        if job is None or job.get("rerun_of") != args.id or job.get("state") != "waiting":
            raise C.CommandError("queue: rerun #%s is no longer waiting in line (taken back or started)"
                                 % args.adopt, 1)
        job["pid"], job["pid_since"] = os.getpid(), time.time()
        save(state)
    print("queue: rerunning #%s as #%s in %s: %s" % (args.id, job["id"], job.get("cwd"),
                                                    " ".join(shlex.quote(c) for c in job["cmd"])),
          file=sys.stderr, flush=True)
    return run_queued(job, settings(), job["cmd"], follow_game=True)


def cmd_rerun(args) -> int:
    if getattr(args, "adopt", None):
        return _adopt(args)
    entry = next((e for e in reversed(read_log()) if e.get("id") == args.id), None)
    why = rerun_block(entry, [], {})       # the cheap refusals first, without the lock
    if why:
        raise C.CommandError("job #%s cannot be run again: %s" % (args.id, why), 1)
    cfg = settings()
    job = _rerun_job(entry, args, cfg)
    detach = getattr(args, "detach", False)
    # The check and the enqueue happen under one lock, so two reruns of one job (a double tap on the board) can
    # never both pass: the second finds the first in line.
    with Lock():
        state = load()
        why = rerun_block(entry, read_log(), state)
        if why:
            raise C.CommandError("job #%s cannot be run again: %s" % (args.id, why), 1)
        _add(state, job, time.time())
        if detach:
            out = rerun_output(job["id"])
            cmd = [sys.executable, C.gnomonkit_script(), "queue", "rerun", str(args.id), "--adopt", str(job["id"])]
            try:
                child = _spawn_detached(cmd, entry["cwd"], out)
            except OSError as e:
                raise C.CommandError("job #%s could not be put back in line (%s)" % (args.id,
                                                                                    e.__class__.__name__), 1)
            job["pid"] = getattr(child, "pid", None) or job["pid"]
            job["pid_since"] = time.time()
        save(state)
    if detach:
        print("queue: #%s is back in line as #%s (same kind, size and limits); its output goes to %s"
              % (args.id, job["id"], out))
        return 0
    print("queue: rerunning #%s as #%s in %s: %s" % (args.id, job["id"], entry.get("cwd"),
                                                    " ".join(shlex.quote(c) for c in entry["cmd"])),
          file=sys.stderr)
    return run_queued(job, cfg, entry["cmd"], follow_game=True)


def machine(snap: dict, cfg: dict | None = None, free_fn=None) -> dict:
    """What `list` prints on its last line, as numbers: free memory and the floor in bytes (free None when
    unknown), and the heavy slots (0 = unlimited) with how many are in use."""
    cfg = cfg or settings()
    free = (free_fn or free_memory)()
    return {"free": free, "floor": cfg["floor"], "heavy_slots": cfg["heavy_slots"],
            "heavy_in_use": len([j for j in snap["running"] if j.get("weight") != "light"])}


def vm_caps() -> list:
    """The virtual machines the memory watch has capped for play and not lifted yet (ram/game-vm.json); one whose
    cap is marked to CHECK says so, because no pass undoes it."""
    try:
        with open(os.path.join(C.gnomonkit_home(), "ram", "game-vm.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        applied = (st.get("applied") or {}) if isinstance(st, dict) else {}
        check = " (to CHECK: the undo setting changed since the cap; check the VM)"
        return sorted(n + (check if isinstance(r, dict) and r.get("verify") else "") for n, r in applied.items())
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def cmd_list(args) -> int:
    snap = snapshot()
    m = machine(snap)
    if args.json:
        print(json.dumps(dict(snap, machine=m), indent=2))
        return 0
    rows = text_lines(snap)
    print("\n".join(rows) if rows else "the queue is empty")
    g = G.read_state()
    held = [j for j in snap["waiting"] if j.get("game_held")]
    if g.get("on"):
        print(game_note())
    if g.get("on") or held:
        print("game mode: %s; %d window job%s held until play ends" % (G.describe(g), len(held),
                                                                     "" if len(held) == 1 else "s"))
    low = lowered_summary()
    if low:
        print(low)
    for line in gpu_setting_warnings():
        print(line)
    caps = vm_caps()
    if caps:
        print("VM cap applied to %s: an ordinary cap is lifted when play ends (`gnomonkit ramwatch status`)"
              % ", ".join(caps))
    print("free memory %s, floor %s, heavy slots %s" % (
        gb(m["free"]) if m["free"] is not None else "unknown", gb(m["floor"]),
        "%d of %d in use" % (m["heavy_in_use"], m["heavy_slots"]) if m["heavy_slots"] else "unlimited"))
    return 0


def cmd_desktop(args, api=None, game_fn=None) -> int:
    """`queue desktop [status|dismiss|capture|show|reset]`. Only `show --switch` changes what the screen shows."""
    act = args.action or "status"
    if act == "reset":
        print("hidden desktop: recorded failure cleared; window jobs try it again" if H.reset_broken()
              else "hidden desktop: no failure recorded")
        return 0
    if H.platform_name() != "windows" and api is None:
        print("the hidden desktop is a Windows feature; here window jobs use %s" % (
            "a virtual display (xvfb-run)" if H.platform_name() == "linux" else "game mode's hold (no hidden display)"))
        return 0
    try:
        if act == "status":
            st = H.status(api, jobs=running(load()))
            print(json.dumps(st, indent=2) if args.json else "\n".join(H.status_lines(st)))
        elif act == "dismiss":
            r = H.dismiss(api, force=args.force)
            print("hidden desktop: asked %d window%s to close%s" % (
                r["asked"], "" if r["asked"] == 1 else "s",
                "; ended processes %s" % ", ".join(map(str, r["ended"])) if r["ended"] else ""))
        elif act == "capture":
            shots = H.capture(args.out or os.path.join(folder(), "captures"), api)
            for s in shots:
                print("%s  pid %s %r%s" % (s["path"], s["pid"], s["title"], "  (came out black: a GPU-drawn "
                      "window; use the app's own screenshot route)" if s["blank"] else ""))
            if not shots:
                print("hidden desktop: no visible window to capture")
        elif act == "show":
            if not args.switch:
                print("show switches your screen to the hidden desktop for --seconds and back; it runs only with "
                      "--switch, given on purpose (never while the user plays)")
                return 2
            playing = bool((game_fn or game_now)().get("on"))
            if playing:
                print("hidden desktop: refused: the user is playing (game mode is on), and show --switch would take "
                      "the screen; use `queue desktop capture` instead", file=sys.stderr)
                return 2
            print(H.show(args.seconds, api, playing=playing))
    except OSError as e:
        print("hidden desktop: %s" % e, file=sys.stderr)
        return 1
    return 0


def _common_args(p) -> None:
    p.add_argument("--kind", help="test, build, emulator, drive, agent or light; its estimate is a setting "
                                  "(drive and emulator show a window: game.window_kinds)")
    p.add_argument("--est", help="estimated memory, such as 5G or 512M (wins over --kind)")
    p.add_argument("--label", help="what the queue shows for this job")
    p.add_argument("--light", action="store_true", help="does not take a heavy slot (memory still counts)")
    p.add_argument("--usage", action="store_true", help="spends plan usage (agent work): waits while a plan "
                                                         "window is over queue.plan_ceiling_pct")
    p.add_argument("--priority", type=int, default=0, help="higher goes first (default 0)")
    p.add_argument("--window", action="store_true", help="it shows a window or takes focus (a drive, an emulator, "
                                                          "a desktop app run): on Windows it runs on the agents' "
                                                          "hidden desktop, never on the user's screen")
    p.add_argument("--gpu", action="store_true", help="it computes or renders on the GPU (a local model, CUDA, a "
                                                       "hardware encode): it waits while the user plays")
    p.add_argument("--screen", action="store_true", help="it needs the user's screen: it runs there, never on the "
                                                          "hidden desktop, and waits while the user plays")
    p.add_argument("--needs", action="append", metavar="TAG", help="a shared resource it uses, such as "
                   "port:9999 or emulator (repeatable): it never runs while another job holding the tag runs")


def register(sub) -> None:
    p = sub.add_parser("queue", help="heavy jobs take turns on this machine instead of starting at once",
                       description=__doc__.split("\n\n")[0])
    qs = p.add_subparsers(dest="queue_cmd", metavar="<run|acquire|release|cancel|list|priority|rerun|desktop>")
    q = qs.add_parser("run", help="wait for a turn, run COMMAND, always release; keeps its exit code")
    _common_args(q)
    q.add_argument("cmd", nargs=__import__("argparse").REMAINDER, help="-- COMMAND ...")
    q.set_defaults(func=cmd_run)
    q = qs.add_parser("acquire", help="wait for a turn and hold it; prints its id")
    _common_args(q)
    q.add_argument("--pid", type=int, help="the process that holds the turn (default: a lease of "
                                            "queue.lease_minutes)")
    q.add_argument("--no-wait", action="store_true", help="take a turn only if there is room now (exit 3 if not)")
    q.set_defaults(func=cmd_acquire)
    q = qs.add_parser("release", help="give a held turn back")
    q.add_argument("id", type=int)
    q.add_argument("--rc", type=int, help="the job's exit code, for the log")
    q.set_defaults(func=cmd_release)
    q = qs.add_parser("cancel", help="end a job of your own project (its process tree only) and log it")
    q.add_argument("id", type=int)
    q.set_defaults(func=cmd_cancel)
    q = qs.add_parser("list", help="what runs, what waits, what was stopped (reads only)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_list)
    q = qs.add_parser("game-restore", help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_game_restore)
    q = qs.add_parser("priority", help="set a job's priority (higher first)")
    q.add_argument("id", type=int)
    q.add_argument("priority", type=int)
    q.set_defaults(func=cmd_priority)
    q = qs.add_parser("rerun", help="run a logged job's command again, through the queue")
    q.add_argument("id", type=int)
    q.add_argument("--priority", type=int, default=0)
    q.add_argument("--detach", action="store_true", help="put it back in line from a background child and return "
                   "at once (the board's rerun)")
    q.add_argument("--adopt", type=int, default=None, help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_rerun)
    q = qs.add_parser("desktop", help="the agents' hidden desktop: what runs there, close it, picture it")
    q.add_argument("action", nargs="?", default="status", choices=("status", "dismiss", "capture", "show", "reset"),
                   help="status (default): its windows and jobs; dismiss: close its windows; capture: a PNG of "
                        "each window there; show: put it on the screen for a while (needs --switch); reset: clear "
                        "a recorded failure so window jobs try it again")
    q.add_argument("--force", action="store_true", help="dismiss: end the processes whose windows stay open")
    q.add_argument("--out", help="capture: the folder for the pictures (default: queue/captures)")
    q.add_argument("--switch", action="store_true", help="show: really switch the screen to it (and back)")
    q.add_argument("--seconds", type=float, default=10.0, help="show: how long, 3 to %d (default 10)"
                   % H.SHOW_MAX_S)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_desktop)
    p.add_argument("--json", action="store_true", help=__import__("argparse").SUPPRESS)
    p.set_defaults(func=cmd_list)
