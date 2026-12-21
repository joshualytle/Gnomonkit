"""Bring dispatched background sessions back after the computer restarts.

A restart ends every `claude --bg` session. Claude Code's daemon adopts its sessions across its own restarts,
but after a reboot their processes are gone and nothing resumes them. `dispatch.py revive` (run at logon by a
Scheduled Task, or by hand) resumes the ones a restart ended, from their own folders, the same way dispatch
resumes a session that holds a title (`claude --bg --resume <id>` with a short brief).

What counts as ended by the restart (select()):
- dispatch started it (a roles.json record) as a background session, and nothing since says it finished or
  was ended on purpose: not `done`, no merged pull request, not stopped (by dispatch, its watcher, or
  `claude stop`, which the session list shows as `stopped`), not retired by a handoff, never opened as a tab
  (typing into a background session, through Remote Control or `claude attach`, is not opening it);
- a sub is not finished in a way its record missed: its recorded pull request has not merged, and it was not
  idle or waiting on the user since before the previous restart (stale_sub);
- no process carries its session id now (a session running, or open in a tab, is left alone);
- it was started (or last resumed) before this logon and after the previous one, and its last state was
  mid-turn or waiting on the user (`working`, `blocked`), idle between turns (`done`: a background session
  stays up for its next message, as a primary left for Remote Control does), or `failed` because the
  daemon found it gone when it first started after the restart (Claude Code's job record says so; dispatch
  reads it as a hint only), and nothing changed it after the restart.

The anchor is when the previous run of the computer ended: the logon run records its own start, a run by
hand uses the later of that and the system's boot time. A session is resumed once per restart: a second run
finds it running and leaves it alone. Standard library only; nothing here starts a process.

A session that was running when the computer went down did not end: the restart killed it. Claude Code's
own record of it can say otherwise (its daemon marks a job that was mid-turn `failed`, at shutdown or when it
starts again after the restart, and cleanup may have settled a sub that sat quiet behind the sign-in screen),
so revive also looks for direct evidence (killed_by()): the session's transcript was written, or the
watcher's heartbeat (alive.json) saw its process, within `restart_window_minutes` before the restart point.
The restart point is when the computer began to shut down (shutdown_info(): the system's own log), else the
last heartbeat, else the boot time. Such a session is resumed whatever its last state says, unless something
ended it on purpose (done, merged, stopped, retired, handed off).
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402

TASK_NAME = "Gnomonkit Dispatch Revive"
LOGON_DELAY_S = 60               # the Scheduled Task waits this long after logon, so the network is up
REAP_WINDOW_S = 15 * 60          # how long before the logon run the daemon may have reaped a session
FIRST_RUN_DAYS = 3               # with no earlier run on record, sessions started longer ago are left alone
REPORT_HOURS = 24                # how long `list` shows the last run's result
MID_TURN = ("working", "blocked")
IDLE = ("done", "idle")          # its last turn ended and it waited for the next message
SAME_S = 120                     # boot times read this close together are the same start (the clock reading jitters)
TYPED_INTO = "someone typed into it"   # roles.TYPED_INTO: how an older release marked a typed-into session
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{4,80}$")
RESTART_WINDOW_MIN = 10          # the default of restart_window_minutes: twice the watcher's heartbeat period
CHAIN_GAP_S = 30 * 60            # shut down records closer than this before a boot are one restart
WAIT_FOR_REVIVE_S = 24 * 3600    # cleanup waits this long after a boot for revive to run before settling a sub
# Why the computer restarted, as shutdown_info() reads it from the system's log.
REASONS = {"update": "a planned restart for updates", "user-restart": "a restart someone asked for",
           "user-shutdown": "a shut down someone asked for", "power-loss": "a power loss or crash (no clean shut down)",
           "unknown": "unknown (the system log does not say)"}
_UPDATE_PROCS = ("mousocoreworker", "usoclient", "trustedinstaller", "wuauclt", "musnotification",
                 "updateorchestrator", "tiworker")
LOCK_WAIT_S = 15 * 60            # how long a logon run waits for another run's lock before it reports and gives up
LOCK_WAIT_OTHER_S = 2 * 60       # the same for any other revive run (the watcher tries again on its next loop)
RECHECK_WAIT_S = 20              # a resume starts Claude Code's daemon, which then settles the sessions the restart
RECHECK_PASSES = 3               # killed: look again this long after a pass that resumed any, at most this many passes
FIRST_READ_TRIES = 4             # a first read of the list that fails is tried again this many times in all
UNSETTLED_S = 2 * 3600          # a failed job with no end time, last changed this close before the restart, was live at it
RESUMED_SETTLE_S = 30 * 60      # a primary resumed this long ago that no longer runs has ended since: resume it again


def lock_wait(at_logon: bool) -> float:
    """How long a revive run waits for another run's lock. GNOMONKIT_DISPATCH_REVIVE_LOCK_WAIT (seconds)
    overrides it, for tests and for checking the logic without waiting."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_REVIVE_LOCK_WAIT") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return float(LOCK_WAIT_S if at_logon else LOCK_WAIT_OTHER_S)


def daemon_started(boot: float | None) -> bool | None:
    """Whether Claude Code's daemon has started since the boot (its status file was written after it). Every
    background session runs under that daemon, so before it starts after a restart no background session runs,
    whatever the session list, read from records the restart left behind, says. None when unknown (no boot time,
    no status file)."""
    if boot is None:
        return None
    try:
        data = json.loads((config_dir() / "daemon.status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    written = epoch(data.get("writtenAt")) if isinstance(data, dict) else None
    if written is None:
        return None
    return written >= boot - SAME_S


def ran_at_restart(entry, job: dict, anchor: float | None, previous: float | None, boot: float | None,
                   survived: bool = False, killed: str | None = None, sighted: bool = False) -> str | None:
    """Why this session was running when the computer went down (the evidence, in words), else None. A run
    accounts for every such session it does not resume: it gets a line with its name and why not."""
    if killed:
        return killed
    if survived:
        return "the previous revive run saw it running"
    if sighted:
        return "the watcher's last heartbeat before the restart saw it running"
    if not isinstance(entry, dict) or anchor is None:
        return None
    state = str(entry.get("state") or "").lower()
    started = epoch((job or {}).get("createdAt")) or epoch(entry.get("startedAt"))
    if started is None or started >= anchor:
        return None
    if state == "failed":
        ended = epoch((job or {}).get("lastTerminalAt"))
        if ended is None:
            changed = epoch((job or {}).get("updatedAt"))
            if (previous is None or started > previous) and changed is not None \
                    and anchor - UNSETTLED_S <= changed < anchor + SAME_S:
                return "Claude Code never recorded it ending, and it was active just before the restart"
            return None
        if (boot is not None and ended >= boot - SAME_S) or ended >= anchor - REAP_WINDOW_S:
            return "Claude Code's daemon found it gone when it started after the restart"
        return None
    if state in MID_TURN + IDLE:
        changed = epoch((job or {}).get("updatedAt"))
        if previous is None or started > previous or (changed is not None and changed > previous):
            return ("it was " + ("mid-turn" if state in MID_TURN else "idle between turns")
                    + " when the computer went down")
    return None


def state_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "revive.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(data: dict) -> bool:
    path = state_path()
    try:
        GR._private_dir(str(path.parent))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def iso(t: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t is not None else None


def epoch(v) -> float | None:
    """Seconds since 1970 from an ISO time in UTC or a number of milliseconds (the session list's startedAt)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z?$", str(v).strip())
    if not m:
        return None
    import calendar
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)


def boot_time() -> float | None:
    """When the system last started, or None. GNOMONKIT_DISPATCH_BOOT_TIME (seconds since 1970) overrides it,
    for tests and for checking the logic without a restart."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_BOOT_TIME") or "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            return None
    try:
        if os.name == "nt":
            import ctypes
            f = ctypes.windll.kernel32.GetTickCount64
            f.restype = ctypes.c_ulonglong
            return time.time() - f() / 1000.0
        if sys.platform.startswith("linux"):
            return time.time() - float(Path("/proc/uptime").read_text().split()[0])
        if sys.platform == "darwin":
            import subprocess
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"sec\s*=\s*(\d+)", out)
            return float(m.group(1)) if m else None
    except Exception:  # noqa: BLE001 - unknown: the caller says so
        return None
    return None


def _windows_shutdown_events() -> list:
    """[(epoch, event id, {param: value})], newest first: the System log's shutdown records (1074: a program
    or person asked for a restart or shut down, with the process and reason; 6006: the log stopped cleanly;
    6008 and 41: the previous shut down was unexpected). Read with wevtutil, hidden; [] when it can't run."""
    import subprocess
    import xml.etree.ElementTree as ET
    q = "*[System[(EventID=1074 or EventID=6006 or EventID=6008 or EventID=41)]]"
    try:
        out = subprocess.run(["wevtutil", "qe", "System", f"/q:{q}", "/c:50", "/rd:true", "/f:xml"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for chunk in re.findall(r"<Event .*?</Event>", out or "", re.S):
        try:
            ev = ET.fromstring(chunk)
        except ET.ParseError:
            continue
        ns = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
        eid = ev.findtext("e:System/e:EventID", default="", namespaces=ns).strip()
        tc = ev.find("e:System/e:TimeCreated", ns)
        when = epoch(re.sub(r"(\.\d{1,6})\d*", r"\1", (tc.get("SystemTime") if tc is not None else "") or ""))
        data = {d.get("Name") or str(i): (d.text or "") for i, d in enumerate(ev.findall("e:EventData/e:Data", ns))}
        if when is not None and eid.isdigit():
            rows.append((when, int(eid), data))
    return rows


def classify_windows(events: list, boot: float | None, previous: float | None = None,
                     upper: float | None = None) -> dict:
    """shutdown_info() from the System log's records (_windows_shutdown_events), looking only after `previous`
    (the last restart revive handled) and before `upper` (this run's anchor, else the boot: with Fast Startup a
    shut down does not reset the boot time, so its records can come after it). An unexpected-shut-down record
    logged at this start means a power loss or crash; else the 1074 that began the newest chain of shut down
    records says who asked and why (Windows Update's own processes, or a reason that names an update, mean a
    planned update restart); else unknown."""
    hi = upper if upper is not None else boot

    def inside(t):
        return (previous is None or t > previous) and (hi is None or t < hi + SAME_S)
    crash_from = boot if boot is not None else previous
    crash = [(t, eid, d) for t, eid, d in events if eid in (6008, 41) and inside(t)
             and (crash_from is None or t >= crash_from - SAME_S)]
    if crash:
        return {"at": None, "reason": "power-loss", "detail": f"event {crash[0][1]} at the next start",
                "source": "system log"}
    # An update can restart the computer more than once before the boot the user signs in to (a request, a
    # servicing start, a second request): the chain of shut down records with short gaps between them is one
    # restart, and its first request is when the sessions were killed.
    chain, last = [], None
    for t, eid, d in sorted(((t, e, d) for t, e, d in events if e in (1074, 6006) and inside(t)
                             and (hi is None or t < hi)), key=lambda x: -x[0]):
        if last is not None and last - t > CHAIN_GAP_S:
            break
        chain.append((t, eid, d))
        last = t
    asked = [(t, d) for t, eid, d in reversed(chain) if eid == 1074]
    if asked:
        t, d = asked[0]
        proc = str(d.get("param1") or "")
        why = str(d.get("param3") or "")
        kind = str(d.get("param5") or "").lower()
        exe = os.path.basename(proc.split(" (", 1)[0].replace("\\", "/")).lower()
        if any(p in exe for p in _UPDATE_PROCS) or "update" in why.lower() or "upgrade" in why.lower():
            reason = "update"
        else:
            reason = "user-shutdown" if "power off" in kind or "shutdown" in kind else "user-restart"
        detail = ", ".join(x for x in (exe or None, why or None) if x)
        return {"at": t, "reason": reason, "detail": detail, "source": "system log"}
    clean = [t for t, eid, _d in reversed(chain) if eid == 6006]
    if clean:
        return {"at": clean[0], "reason": "unknown", "detail": "the event log stopped cleanly", "source": "system log"}
    return {"at": None, "reason": "unknown", "detail": "", "source": "none"}


def shutdown_info(boot: float | None, previous: float | None = None, upper: float | None = None) -> dict:
    """When and why the computer last went down: {"at": epoch or None, "reason": a REASONS key, "detail",
    "source"}. GNOMONKIT_DISPATCH_SHUTDOWN (a JSON object with those keys) overrides it, for tests and for
    checking the logic without a restart. Read only; never raises."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_SHUTDOWN") or "").strip()
    if raw:
        try:
            d = json.loads(raw)
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}
        at = d.get("at")
        return {"at": float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                "reason": d.get("reason") if d.get("reason") in REASONS else "unknown",
                "detail": str(d.get("detail") or ""), "source": "environment"}
    try:
        if os.name == "nt":
            return classify_windows(_windows_shutdown_events(), boot, previous, upper)
        if sys.platform.startswith("linux"):
            import subprocess
            out = subprocess.run(["journalctl", "-b", "-1", "-n", "1", "-o", "short-unix", "--no-pager", "-q"],
                                 capture_output=True, text=True, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
            m = re.match(r"(\d+(?:\.\d+)?)\s", out)
            if m:
                return {"at": float(m.group(1)), "reason": "unknown",
                        "detail": "the previous boot's last journal line", "source": "journal"}
    except Exception:  # noqa: BLE001 - unknown: the boot time stands in
        pass
    return {"at": None, "reason": "unknown", "detail": "", "source": "none"}


# ---- the heartbeat: which dispatched sessions ran, and when ----------------------------------------
def alive_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "alive.json"


def note_alive(ids, now: float | None = None, boot: float | None = None) -> bool:
    """Record that these session ids run now (the watcher calls this every few minutes). The last sighting
    from before this boot is kept under `before`, so the run after a restart still knows who ran just before
    it, even once the watcher has written a new sighting."""
    now = time.time() if now is None else now
    path = alive_path()
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    old = old if isinstance(old, dict) else {}
    data = {"at": iso(now), "boot": iso(boot), "ids": sorted({str(x) for x in ids or () if x})}
    last = epoch(old.get("at"))
    if boot is not None and last is not None and last < boot - SAME_S:
        data["before"] = {"at": old.get("at"), "ids": old.get("ids") or []}      # this boot's first sighting
    elif isinstance(old.get("before"), dict):
        data["before"] = old["before"]
    try:
        GR._private_dir(str(path.parent))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def last_sighting(boot: float | None) -> dict:
    """The heartbeat's last sighting from before this boot: {"at": epoch, "ids": set} or {}."""
    try:
        d = json.loads(alive_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    for s in (d, d.get("before")):
        at = epoch((s or {}).get("at")) if isinstance(s, dict) else None
        if at is not None and (boot is None or at < boot - SAME_S):
            return {"at": at, "ids": {str(x) for x in s.get("ids") or ()}}
    return {}


def restart_window(boot: float | None, anchor: float | None, shutdown: dict, sighting: dict,
                   minutes: float = RESTART_WINDOW_MIN, previous: float | None = None) -> dict:
    """{"point", "lower", "upper", "source"}: the moment the computer went down (the system log's shut down
    time, else the heartbeat's last sighting, else the boot time) and the window around it in which a session's
    last activity means the restart killed it: from `minutes` before the point up to this run's anchor (the
    later of it and the boot: with Fast Startup a shut down keeps the boot time, so it can precede the shut
    down). The point must come after `previous`, the last restart revive handled: a sign-out and sign-in with
    no restart since, or a restart already handled, gives {} (no evidence counts). {} too when neither the boot
    time nor the anchor is known."""
    known = [x for x in (boot, anchor) if x is not None]
    if not known:
        return {}
    upper = max(known)

    def fits(x):
        return x is not None and x <= upper and (previous is None or x > previous + SAME_S)
    for point, source in ((shutdown.get("at"), "shut down"), (sighting.get("at"), "last heartbeat"), (boot, "boot")):
        if fits(point):
            return {"point": point, "lower": point - max(0.0, float(minutes)) * 60, "upper": upper,
                    "source": source}
    return {}


def sighting_in(window: dict, sighting: dict) -> dict:
    """The heartbeat's sighting when it falls inside the restart window, else {}: an older one says nothing
    about who ran when the computer went down."""
    at = sighting.get("at")
    return sighting if window and at is not None and window["lower"] <= at <= window["upper"] else {}


def killed_by(window: dict, sid: str, transcript_mtime: float | None, sighting: dict) -> str | None:
    """Why a session counts as killed by the restart (the evidence, in words), else None: its transcript was
    written, or the heartbeat saw its process, inside the restart window."""
    if not window:
        return None
    lo, hi = window["lower"], window["upper"]
    if transcript_mtime is not None and lo <= transcript_mtime <= hi:
        return ("its transcript was written at " + time.strftime("%H:%M:%S", time.localtime(transcript_mtime))
                + ", inside the restart window")
    at = sighting.get("at")
    if sid and at is not None and lo <= at <= hi and sid in (sighting.get("ids") or ()):
        return "its process ran at " + time.strftime("%H:%M:%S", time.localtime(at)) + ", inside the restart window"
    return None


def _anchor_from(state: dict) -> str | None:
    """Who took the stored anchor: "boot" (a run that is not the logon run), "logon", or None when the state
    does not say (then a logon run takes a new anchor, as before)."""
    if state.get("anchor_from") in ("boot", "logon"):
        return state["anchor_from"]
    if "at_logon" in state:
        return "logon" if state.get("at_logon") else "boot"
    return None


def anchors(state: dict, now: float, at_logon: bool, boot: float | None) -> tuple:
    """(anchor, previous anchor). The anchor is when the previous run of the computer, or of the user's
    logon, ended: a logon run's own start (signing out ends the sessions too, and a Windows "Shut down" with
    Fast Startup keeps the boot time), else the later of the last logon run and the boot time. The previous
    anchor bounds the other side, so a session ended by an earlier restart, and left alone since, is not
    resumed again."""
    last = epoch(state.get("anchor"))
    prev = epoch(state.get("previous_anchor"))
    if at_logon:
        if last is not None and abs(now - last) < SAME_S:
            return last, prev                 # the same logon run again
        if (last is not None and boot is not None and abs(last - boot) < SAME_S and last <= now
                and _anchor_from(state) == "boot"):
            # Another run (the watcher's) took this boot itself as the restart before the logon task ran: this
            # logon is the same restart, so it keeps that anchor and re-checks what that run left. An anchor
            # a logon run took (`anchor_from`, kept while the anchor stays) is a sign-in, and a later sign-out
            # and sign-in gets a new one.
            return last, prev
        return now, last
    if last is not None and (boot is None or last >= boot - SAME_S):
        return last, prev
    if boot is not None:
        return boot, last
    return None, last


def config_dir() -> Path:
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".claude"


def job_record(entry: dict) -> dict:
    """Claude Code's own record of a background job (<config>/jobs/<id>/state.json), read as a hint for
    when it started, last changed and ended. {} when there is none or it can't be read."""
    jid = str(entry.get("id") or "")
    if not _JOB_ID.match(jid):
        return {}
    try:
        data = json.loads((config_dir() / "jobs" / jid / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def has_process(entry) -> bool:
    """Whether a live process carries this listing entry: the session list gives a running session a status
    or a pid; one whose process is gone keeps only its last state."""
    return isinstance(entry, dict) and bool(entry.get("status") or entry.get("pid"))


def running_ids(entries) -> set:
    return {str(e.get("sessionId")) for e in entries or () if has_process(e) and e.get("sessionId")}


HISTORY_MAX = 20


def resumed_history(rec: dict, new_from: str | None = None) -> list:
    """The ids a session was resumed from, oldest first: `resumed_ids` plus `resumed_from`, and `new_from` when
    given (the fields to write after another resume). Capped at HISTORY_MAX."""
    ids = [str(x) for x in (rec or {}).get("resumed_ids") or [] if x]
    for x in ((rec or {}).get("resumed_from"), new_from):
        if x and str(x) not in ids:
            ids.append(str(x))
    return ids[-HISTORY_MAX:]


def twins(store: dict, entries) -> list:
    """[(old entry, new entry, key)]: a resumed session's old row still in the list. `claude --bg --resume`
    runs the conversation as a fork (a new id and session id, the same name) and the old row stays, with its
    last state (often blocked) and no process. The record follows the fork and keeps `resumed_from`; the old
    row is a twin once the fork has a process and the old row has none. Rows that still have a process, and
    forks that do not run (yet), are never listed. Every id the session was resumed from counts (`resumed_ids`,
    kept by resumed_history()), so a session resumed twice leaves no row behind from the first resume."""
    out = []
    for key, rec in (store or {}).items():
        old_ids = set(resumed_history(rec)) if isinstance(rec, dict) else set()
        if not old_ids:
            continue
        new = next((e for e in entries or () if isinstance(e, dict) and e.get("kind") == "background"
                    and key in (str(e.get("id") or ""), str(e.get("sessionId") or ""))), None)
        if new is None or not has_process(new):
            continue
        new_ids = {str(new.get("id") or ""), str(new.get("sessionId") or "")}
        for e in entries:
            if (isinstance(e, dict) and e.get("kind") == "background" and not has_process(e)
                    and old_ids & {str(e.get("id") or ""), str(e.get("sessionId") or "")}
                    and not new_ids & {str(e.get("id") or ""), str(e.get("sessionId") or "")}
                    and e.get("name") == new.get("name")):
                out.append((e, new, key))
    return out


def alive_ids(store: dict, entries) -> list:
    """The session ids of the background sessions dispatch started that run now: recorded by each run, so
    the next restart resumes one that ran for days (started before the previous run) as well."""
    live = running_ids(entries)
    return sorted({str(r.get("sessionId")) for r in store.values()
                   if isinstance(r, dict) and r.get("bg") and str(r.get("sessionId") or "") in live})


def survivors(state: dict, anchor: float | None) -> list:
    """The ids the run before this restart saw running: `alive` when this run's anchor is new, else the
    list kept from then (`previous_alive`)."""
    same = anchor is not None and abs((epoch(state.get("anchor")) or 0) - anchor) < SAME_S
    return list(state.get("previous_alive" if same else "alive") or ())


def ended_by_restart(entry: dict, job: dict, anchor: float, previous: float | None, now: float,
                     boot: float | None, resumed: float | None = None, survived: bool = False,
                     killed: str | None = None) -> tuple:
    """(True, what it was doing) when this background session was ended by the restart at `anchor`, else
    (False, why not). `entry` has no process (the caller checked). `resumed`: when dispatch last resumed it,
    which counts as its start. `survived`: it was running when the previous run looked, so it outlived the
    previous restart, however long ago it started. `killed`: the evidence (killed_by()) that it was running
    when the computer went down: then it is resumed whatever Claude Code's record says happened to it since
    (a mid-turn job marked failed at the shut down, or rewritten when the daemon started again)."""
    state = str(entry.get("state") or "").lower()
    started = epoch(job.get("createdAt")) or epoch(entry.get("startedAt"))
    if started is not None and resumed is not None:
        started = max(started, resumed)
    if started is None:
        return False, "its start time is unknown"
    if started >= anchor:
        return False, "it started after the restart"
    floor = previous if previous is not None else anchor - FIRST_RUN_DAYS * 86400
    if started <= floor and not survived and not killed:
        return False, ("it was started before the previous restart" if previous is not None
                       else f"it was started more than {FIRST_RUN_DAYS} days before the restart")
    if killed and state != "stopped":
        return True, ("waiting on the user" if state == "blocked" else "idle" if state in IDLE else "working")
    if state in MID_TURN:
        changed = epoch(job.get("updatedAt"))
        if changed is not None and changed >= anchor:
            return False, "it ended after the restart, not at it"
        return True, "waiting on the user" if state == "blocked" else "working"
    if state == "failed":
        if not job:
            return False, "it failed, and Claude Code's job record that would say why can't be read"
        ended = epoch(job.get("lastTerminalAt"))
        lower = max(boot, anchor - REAP_WINDOW_S) if boot is not None and boot <= anchor else anchor - REAP_WINDOW_S
        if ended is None:
            # The list calls it failed before the daemon wrote when it ended (a list read before the daemon
            # started): the restart, when its record changed last just before it. An old failure stays ended.
            changed = epoch(job.get("updatedAt"))
            if changed is not None and anchor - UNSETTLED_S <= changed < anchor + SAME_S:
                return True, "working"
            return False, "it failed, and Claude Code never recorded when, long before the restart"
        if ended >= lower:
            return True, "working"            # the daemon found it gone when it first started after the restart
        return False, "it failed before the restart"
    if state == "stopped":
        return False, "stopped on purpose (claude stop)"
    if state in IDLE:
        # A background session stays up between turns (a primary left for Remote Control, a sub waiting for
        # its reply), so an idle one with no process, that the records call live, was ended by the restart.
        changed = epoch(job.get("updatedAt"))
        if changed is not None and changed >= anchor:
            return False, "it ended after the restart, not at it"
        return True, "idle"
    return False, f"its last state was {state or 'unknown'}"


ON_PURPOSE = ("no role recorded", "it reported done", "its pull request merged", "stopped on purpose",
              "retired by a handoff", "a tab")


def ended_on_purpose(reason) -> bool:
    """Whether a skip reason (why_not_live) says the session was ended on purpose, not by the restart."""
    return str(reason or "").startswith(ON_PURPOSE)


def why_not_live(rec: dict) -> str | None:
    """Why a dispatch record is not a session that should still be running, else None."""
    if rec.get("role") not in ("primary", "sub"):
        return "no role recorded"
    if rec.get("done"):
        return "it reported done"
    if rec.get("merged"):
        return "its pull request merged"
    if rec.get("stopped"):
        return f"stopped on purpose ({rec.get('stopped_by') or 'dispatch'})"
    if rec.get("retired"):
        return "retired by a handoff"
    # A record an older release marked as a tab only because someone typed into it (Remote Control) is still
    # a background session: decided by how it was marked, not by client alone (roles.typed_only).
    if rec.get("opened_how") == TYPED_INTO:
        return None
    if rec.get("client") in ("vscode", "tab") or not rec.get("bg"):
        return "a tab, which its client reopens"
    return None


def stale_sub(rec: dict, job: dict, was: str, previous: float | None, check_pr=None) -> str | None:
    """Why a sub the restart ended should not be resumed although its record says nothing finished it, else
    None: its pull request merged (a sub recorded with one is finished then, even when nothing synced that),
    or it had sat idle or waiting on the user since before the previous restart (nothing it waited for came
    in a whole run of the computer). A primary is never stale here."""
    if rec.get("role") != "sub":
        return None
    if was in ("idle", "waiting on the user") and previous is not None:
        changed = epoch(job.get("updatedAt"))
        if changed is not None and changed < previous:
            return f"a sub {was} since before the previous restart"
    if rec.get("pr") and check_pr is not None:
        try:
            st, _err = check_pr(rec["pr"], rec.get("pr_dir") or rec.get("project"))
        except Exception:  # noqa: BLE001 - unknown: resume it, as before
            st = None
        if st == "MERGED":
            return f"its pull request {rec['pr']} merged"
    return None


def settled_after(rec: dict, boot: float | None) -> bool:
    """Whether cleanup settled this sub as ended without reporting done (dispatch.settle_ended) after this
    boot: a guess that it had stopped by itself, not an end on purpose, so evidence that the restart killed
    it outweighs it."""
    if boot is None or rec.get("done") or rec.get("merged") or rec.get("retired"):
        return False
    if rec.get("stopped_by") != "ended" or rec.get("stopped_as") != "ended-undone":
        return False
    at = epoch(rec.get("stopped"))
    return at is not None and at >= boot - SAME_S


def _other_primary_runs(store: dict, entries, key: str, rec: dict) -> bool:
    """Whether a background session with a process, other than this record's, is a primary of the same project
    by dispatch's records; or one runs whose record is unknown in that folder (it could be a lost fork)."""
    project = str(rec.get("project") or "")
    own = {str(key), str(rec.get("sessionId") or "")}
    for e in entries or ():
        if not isinstance(e, dict) or e.get("kind") != "background" or not has_process(e):
            continue
        ids = {str(e.get("id") or ""), str(e.get("sessionId") or "")}
        if ids & own:
            continue
        other = next((r for k, r in (store or {}).items() if isinstance(r, dict)
                      and ({str(k), str(r.get("sessionId") or "")} & ids)), None)
        if other is not None:
            if other.get("role") == "primary" and GR._same_project(str(other.get("project") or ""), project):
                return True
        elif e.get("name") == rec.get("name") or (GR._same_project(str(e.get("cwd") or ""), project)
                                                  and not str(e.get("name") or "").startswith("sub:")):
            return True
    return False


# Skip reasons that say the session runs now, so it was not left behind: never listed as "not resumed".
NOT_LEFT = ("already running", "already resumed after this restart", "it started after the restart")


def not_resumed(rows: list) -> list:
    """The rows of sessions that were running when the computer went down and that this run leaves ended: a
    skip with evidence it ran (`ran`), a refusal, an error, or a start rule that left it."""
    return [r for r in rows if (r.get("action") == "skip" and r.get("ran"))
            or r.get("action") in ("error", "refused")
            or (r.get("decision") not in (None, "resume") and r.get("action") not in ("resumed", "would resume"))]


def select(store: dict, entries, anchor: float | None, previous: float | None, now: float,
           boot: float | None, only=None, entry_for=None, job=job_record, survivors=(), check_pr=None,
           killed_of=None, trust_live: bool = True, sighted=()) -> list:
    """One row per dispatch record: {key, id, sessionId, name, role, folder, project, action, reason, was}.
    action is "resume" or "skip". Primaries first, then subs, each newest first. `only`: ids or session ids
    to consider (the rest are left out). `survivors`: the session ids the previous run saw running
    (alive_ids), which count however long ago they started. `check_pr(pr, folder) -> (state, error)`: asked
    for a sub with a recorded pull request before it is resumed (stale_sub); None asks nothing.
    `killed_of(entry, record) -> evidence or None`: whether the restart killed it (killed_by()); a row it
    names gets `killed` (the evidence), and a sub cleanup settled after the boot gets `unsettle`.
    `trust_live`: False when Claude Code's daemon has not started since the boot (daemon_started()): then no
    background session runs, and a list that gives one a process is read from what the restart left behind.
    `sighted`: the session ids the watcher's heartbeat saw just before the restart. A skipped row of a session
    that was running when the computer went down gets `ran` (ran_at_restart()), so the run can name it."""
    live = running_ids(entries) if trust_live else set()
    wanted = {str(x) for x in only or () if x}
    rows = []
    for key, rec in store.items():
        if not isinstance(rec, dict):
            continue
        e = entry_for(entries, key, rec) if entry_for else None
        sid = str((e or {}).get("sessionId") or rec.get("sessionId") or "")
        ident = str((e or {}).get("id") or key)
        if wanted and not wanted & {ident, sid, key}:
            continue
        row = {"key": key, "id": ident, "sessionId": sid, "name": rec.get("name") or (e or {}).get("name"),
               "role": rec.get("role"), "folder": str((e or {}).get("cwd") or rec.get("project") or ""),
               "project": rec.get("project"), "parent_id": rec.get("parent_id"), "action": "skip",
               "started": epoch((e or {}).get("startedAt")) or 0}
        why = why_not_live(rec)
        asked = bool(wanted)          # named by --only: the user's own word, so a restart is not the test
        if asked and why and why.startswith("stopped on purpose"):
            why = None
        killed = None
        if killed_of is not None and e is not None and (why is None or settled_after(rec, boot)):
            try:
                killed = killed_of(e, rec)
            except Exception:  # noqa: BLE001 - no evidence: the other checks decide
                killed = None
            if killed:
                row["killed"] = killed
                if why is not None:
                    why, row["unsettle"] = None, True
        if why is None and e is None:
            why = "not in the session list"
        if why is None and e.get("kind") != "background":
            why = "not a background session"
        if why is None and sid and sid in live:
            why = "already running"
        if why is None and asked:
            row.update(action="resume", was="ended")
        elif why is None and anchor is not None and abs((epoch(rec.get("revived_after")) or 0) - anchor) < SAME_S:
            revived = epoch(rec.get("revived")) or epoch(rec.get("resumed"))
            if rec.get("role") == "primary" and e is not None and not has_process(e) \
                    and str(e.get("state") or "").lower() != "stopped" \
                    and revived is not None and now - revived > RESUMED_SETTLE_S \
                    and not _other_primary_runs(store, entries, key, rec):
                # Only while no other primary of the project runs: a successor, or a fork the record lost track
                # of (a resume under a new id the record did not follow runs under the same name).
                # A primary resumed after this restart that has ended since (Claude Code retires a background
                # session left idle for hours) is a project with no primary: it is resumed again, not skipped.
                row.update(action="resume", was="retired while idle",
                           resumed_again="it ended after its resume after this restart, with nothing ending it on purpose")
            else:
                why = "already resumed after this restart"
        if why is None and row["action"] == "skip" and anchor is None:
            why = "when the computer last started is unknown"
        survived = bool(survivors) and bool({sid, key} & set(survivors))
        jr = None
        if why is None and row["action"] == "skip":
            jr = job(e)
            ok, was = ended_by_restart(e, jr, anchor, previous, now, boot, epoch(rec.get("resumed")),
                                       survived=survived, killed=killed)
            if ok:
                why = stale_sub(rec, jr, was, previous, check_pr)
                if why is None:
                    row.update(action="resume", was=was)
            else:
                why = was
        if why is not None:
            row["reason"] = why
        if row["action"] == "skip" and e is not None and why not in NOT_LEFT:
            try:
                ran = ran_at_restart(e, jr if jr is not None else job(e), anchor, previous, boot, survived, killed,
                                     bool({sid, key} & {str(x) for x in sighted or ()}))
            except Exception:  # noqa: BLE001 - no evidence: the row is still listed under --all
                ran = None
            if ran:
                row["ran"] = ran
        elif row["action"] == "skip" and e is None and why == "not in the session list":
            # Missing from the list (one read before the daemon started can lack it) but seen running: named.
            if bool({sid, key} & {str(x) for x in sighted or ()}):
                row["ran"] = "the watcher's last heartbeat before the restart saw it running"
            elif survived:
                row["ran"] = "the previous revive run saw it running"
        rows.append(row)
    # One session can hold two records (its short id and its full id): any record that says no wins.
    by_sid: dict = {}
    for row in rows:
        k = row["sessionId"] or row["key"]
        if k not in by_sid or (by_sid[k]["action"] == "resume" and row["action"] != "resume"):
            by_sid[k] = row
    rows = list(by_sid.values())
    rows.sort(key=lambda r: (r["action"] != "resume", r["role"] != "primary", -(r["started"] or 0)))
    return rows


def brief(was: str, anchor: float) -> str:
    """The brief a resumed session reads."""
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(anchor))
    if was == "ended":
        return ("# Resumed on request\n\nThis session had ended and was resumed by name, on request. Nothing else "
                "changed, and your task is the same. Anything you had running (builds, test runs, background "
                "shells, monitors, watchers) is gone: check what you still need and start it again, say in one "
                "line that you are back, and carry on from your last note.\n")
    if was == "retired while idle":
        return ("# Resumed: this project's primary had ended\n\nThis session was resumed after the restart (around "
                f"{when}) and later ended while idle, with nothing ending it on purpose (Claude Code retires a "
                "background session left idle for hours). A project's primary should be running, so session-dispatch "
                "resumed it again. Nothing else changed, and your task is the same: restart what you were waiting on "
                "(a monitor, a watched run), reply in one line that you are back, and carry on or wait.\n")
    text = (f"# Resumed after a restart\n\nThe computer restarted (around {when}) while this session was {was}, "
            "which ended its process. Session-dispatch resumed it at logon; nothing else changed, and your task "
            "is the same.\n\n"
            "Anything you had running (builds, test runs, background shells, monitors, watchers) is gone: check "
            "what you still need and start it again.\n")
    if was == "idle":
        text += ("\nYou had finished your turn and were waiting for the next message. Nothing new has arrived: "
                 "restart only what you were waiting on (a monitor, a watched run), reply in one line that you are "
                 "back, and wait.\n")
    elif was == "working":
        text += "\nCarry on from where you were.\n"
    elif was == "waiting on the user":
        text += ("\nYou were waiting on the user. Say again, in one or two lines, what you need from them, then "
                 "wait.\n")
    return text


def summary(rows: list) -> str:
    """One line on what a run did, for the log and `list`."""
    done = [r for r in rows if r.get("action") in ("resumed", "would resume")]
    bad = [r for r in rows if r.get("action") in ("error", "refused")]
    parts = []
    if done:
        parts.append(done[0]["action"] + " " + ", ".join(f"{r.get('name') or r['id']} ({r['id']})" for r in done))
    if bad:
        parts.append("NOT resumed " + "; ".join(f"{r.get('name') or r['id']} ({r['id']}): {r.get('reason')}"
                                               for r in bad))
    left = [r for r in rows if r.get("action") == "skip" and r.get("ran")]
    if left:
        parts.append(f"left ended {len(left)} that ran at the restart: " + "; ".join(
            f"{r.get('name') or r['id']} ({r['id']}): {r.get('reason')}" for r in left))
    return "; ".join(parts) or "nothing to resume"


def not_resumed_line(r: dict) -> str:
    """One session a run did not resume although it was running when the computer went down: its name, id and
    why, for the run's output, revive.log and `revive --status`."""
    why = r.get("reason") or r.get("action")
    return f"not resumed: {r.get('name') or r.get('id')} ({r.get('id')}): {why}" + (
        f" [it ran: {r['ran']}]" if r.get("ran") else "")


# ---- the logon trigger --------------------------------------------------------------------------
LAUNCHER = '''"""Gnomonkit session-dispatch: resume dispatched sessions a restart ended. Written by
`dispatch.py revive --install`; run at logon by the Scheduled Task "{task}". It finds the interjector
plugin where Claude Code installed it (so a plugin update doesn't break it), else the path it was
installed from, and runs `dispatch.py revive --at-logon`, appending its output to revive.log beside it."""
import json, os, runpy, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
FALLBACK = {fallback!r}


def find():
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
            plugins = json.load(fh).get("plugins") or {{}}
    except (OSError, ValueError, AttributeError):
        plugins = {{}}
    keys = sorted((k for k in plugins if k.split("@", 1)[0] == "interjector"), key=lambda k: k != "interjector@gnomonkit")
    for k in keys:
        for e in plugins.get(k) if isinstance(plugins.get(k), list) else []:
            p = os.path.join(str((e or {{}}).get("installPath") or ""), "skills", "session-dispatch", "dispatch.py")
            if isinstance(e, dict) and e.get("scope") == "user" and os.path.isfile(p):
                return p
    return FALLBACK if os.path.isfile(FALLBACK) else None


log = open(os.path.join(HERE, "revive.log"), "a", encoding="utf-8")
sys.stdout = sys.stderr = log
print("--- " + time.strftime("%Y-%m-%d %H:%M:%S") + " logon run")
script = find()
if not script:
    print("interjector's dispatch.py was not found; nothing was resumed")
    sys.exit(1)
sys.argv = [script, "revive", "--at-logon"] + sys.argv[1:]
try:
    runpy.run_path(script, run_name="__main__")
except SystemExit as e:
    print("exit", e.code)
'''


def launcher_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "revive_at_logon.py"


def launcher_text(fallback: str) -> str:
    return LAUNCHER.format(task=TASK_NAME, fallback=str(fallback))


def ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def win_arg(s: str) -> str:
    """One argument of a Windows command line, always quoted (CommandLineToArgvW rules)."""
    s = str(s)
    out, slashes = ['"'], 0
    for ch in s:
        if ch == "\\":
            slashes += 1
            continue
        if ch == '"':
            out.append("\\" * (slashes * 2 + 1) + '"')
        else:
            out.append("\\" * slashes + ch)
        slashes = 0
    out.append("\\" * (slashes * 2) + '"')
    return "".join(out)


def install_script(pythonw: str, launcher: Path) -> str:
    """PowerShell that registers the logon task: the current user, limited rights, hidden (pythonw), started
    a minute after logon, one instance at a time, at most 30 minutes."""
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name\n"
        "$p = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited\n"
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew\n"
        "$t = New-ScheduledTaskTrigger -AtLogOn -User $me\n"
        f"$t.Delay = 'PT{LOGON_DELAY_S}S'\n"
        f"$a = New-ScheduledTaskAction -Execute {ps_quote(win_arg(pythonw))} -Argument {ps_quote(win_arg(str(launcher)))} "
        f"-WorkingDirectory {ps_quote(str(launcher.parent))}\n"
        f"Register-ScheduledTask -TaskName {ps_quote(TASK_NAME)} -Action $a -Principal $p -Settings $s -Trigger $t "
        "-Description 'Resumes the background sessions session-dispatch started that a restart ended.' -Force | Out-Null\n")


def uninstall_script() -> str:
    return (f"if (Get-ScheduledTask -TaskName {ps_quote(TASK_NAME)} -ErrorAction SilentlyContinue) {{\n"
            f"  Unregister-ScheduledTask -TaskName {ps_quote(TASK_NAME)} -Confirm:$false\n}}\n")


def encoded_ps(script: str) -> list:
    import base64
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand",
            base64.b64encode(script.encode("utf-16-le")).decode("ascii")]


def pythonw() -> str:
    """pythonw.exe beside this Python (no console window), else this Python."""
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand) if cand.is_file() else str(exe)


# ---- Linux and macOS: the same launcher, run at login by the OS's own scheduler ------------------

UNIT_NAME = "gnomonkit-dispatch-revive.service"
PLIST_LABEL = "gnomonkit.dispatch-revive"


def systemd_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "systemd" / "user" / UNIT_NAME


def launchd_path() -> Path:
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents" / (PLIST_LABEL + ".plist")


def _unit_arg(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def systemd_unit(python: str, launcher: Path) -> str:
    """A systemd user unit that runs the launcher once per login session, a minute after it starts. Without
    `loginctl enable-linger` a user unit starts at login and stops at logout; with it, at boot."""
    return ("[Unit]\n"
            "Description=Resume the background sessions session-dispatch started that a restart ended\n"
            "After=network-online.target\nWants=network-online.target\n\n"
            "[Service]\nType=oneshot\n"
            f"ExecStartPre=/bin/sleep {LOGON_DELAY_S}\n"
            f"ExecStart={_unit_arg(python)} {_unit_arg(str(launcher))}\n"
            "TimeoutStartSec=1800\n\n"
            "[Install]\nWantedBy=default.target\n")


def launchd_plist(python: str, launcher: Path) -> bytes:
    """A launchd agent that runs the launcher at load (login) after a minute's wait."""
    import plistlib
    return plistlib.dumps({
        "Label": PLIST_LABEL,
        "ProgramArguments": ["/bin/sh", "-c", f'sleep {LOGON_DELAY_S}; exec "$0" "$@"', python, str(launcher)],
        "RunAtLoad": True,
        "ProcessType": "Background",
    })
