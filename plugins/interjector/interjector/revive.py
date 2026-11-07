"""Bring dispatched background sessions back after the computer restarts.

A restart ends every `claude --bg` session. Claude Code's daemon adopts its sessions across its own restarts,
but after a reboot their processes are gone and nothing resumes them. `dispatch.py revive` (run at logon by a
Scheduled Task, or by hand) resumes the ones a restart ended, from their own folders, the same way dispatch
resumes a session that holds a title (`claude --bg --resume <id>` with a short brief).

What counts as ended by the restart (select()):
- dispatch started it (a roles.json record) as a background session, and nothing since says it finished or
  was ended on purpose: not `done`, no merged pull request, not stopped (by dispatch, its watcher, or
  `claude stop`, which the session list shows as `stopped`), not retired by a handoff, never opened as a tab;
- no process carries its session id now (a session running, or open in a tab, is left alone);
- it was started (or last resumed) before this logon and after the previous one, and its last state was
  mid-turn or waiting on the user (`working`, `blocked`), idle between turns (`done`: a background session
  stays up for its next message, as a primary left for Remote Control does), or `failed` because the
  daemon found it gone when it first started after the restart (Claude Code's job record says so; dispatch
  reads it as a hint only), and nothing changed it after the restart.

The anchor is when the previous run of the computer ended: the logon run records its own start, a run by
hand uses the later of that and the system's boot time. A session is resumed once per restart: a second run
finds it running and leaves it alone. Standard library only; nothing here starts a process.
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
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{4,80}$")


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
                     boot: float | None, resumed: float | None = None, survived: bool = False) -> tuple:
    """(True, what it was doing) when this background session was ended by the restart at `anchor`, else
    (False, why not). `entry` has no process (the caller checked). `resumed`: when dispatch last resumed it,
    which counts as its start. `survived`: it was running when the previous run looked, so it outlived the
    previous restart, however long ago it started."""
    state = str(entry.get("state") or "").lower()
    started = epoch(job.get("createdAt")) or epoch(entry.get("startedAt"))
    if started is not None and resumed is not None:
        started = max(started, resumed)
    if started is None:
        return False, "its start time is unknown"
    if started >= anchor:
        return False, "it started after the restart"
    floor = previous if previous is not None else anchor - FIRST_RUN_DAYS * 86400
    if started <= floor and not survived:
        return False, ("it was started before the previous restart" if previous is not None
                       else f"it was started more than {FIRST_RUN_DAYS} days before the restart")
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
        if ended is not None and ended >= lower:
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
    if rec.get("client") in ("vscode", "tab") or not rec.get("bg"):
        return "a tab, which its client reopens"
    return None


def select(store: dict, entries, anchor: float | None, previous: float | None, now: float,
           boot: float | None, only=None, entry_for=None, job=job_record, survivors=()) -> list:
    """One row per dispatch record: {key, id, sessionId, name, role, folder, project, action, reason, was}.
    action is "resume" or "skip". Primaries first, then subs, each newest first. `only`: ids or session ids
    to consider (the rest are left out). `survivors`: the session ids the previous run saw running
    (alive_ids), which count however long ago they started."""
    live = running_ids(entries)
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
        if why is None and e is None:
            why = "not in the session list"
        if why is None and e.get("kind") != "background":
            why = "not a background session"
        if why is None and sid and sid in live:
            why = "already running"
        if why is None and anchor is not None and abs((epoch(rec.get("revived_after")) or 0) - anchor) < SAME_S:
            why = "already resumed after this restart"
        if why is None and anchor is None:
            why = "when the computer last started is unknown"
        if why is None:
            ok, was = ended_by_restart(e, job(e), anchor, previous, now, boot, epoch(rec.get("resumed")),
                                       survived=bool(survivors) and bool({sid, key} & set(survivors)))
            if ok:
                row.update(action="resume", was=was)
            else:
                why = was
        if why is not None:
            row["reason"] = why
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
    return "; ".join(parts) or "nothing to resume"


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
