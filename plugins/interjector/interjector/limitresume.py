"""Resume the dispatched sessions the plan's usage limit stopped, once the limit window has reset.

When a plan limit window (5-hour or 7-day) runs out, every session stops mid-item: Claude Code answers the turn
with a limit message and the session sits idle with its process still up. `claude agents` lists it as
`blocked`, the same as a session waiting on a permission prompt, so the session list alone cannot tell them
apart. The transcript can: the last assistant entry of a session the limit stopped carries
`apiError: "usage_limit_reached"` and the window's reset time (`apiErrorParams.rate_limit_info.resetsAt`).

What counts as stopped by the limit and still having work (select()):
- dispatch started it (a roles.json record) as a background session, and nothing since says it finished or
  was ended on purpose (revive.why_not_live: not done, not merged, not stopped, not retired, not a tab);
- its process runs and is idle (not busy);
- its transcript's last assistant entry is the limit message, and that stop was not resumed already;
- its last real reply before the limit message did not hand the turn to the user (ij_history.asks_user): a
  session waiting on the owner is left waiting, and a permission prompt is never answered;
- its project is not listed in `paused_projects`.

When it may be resumed (decide()): the window named in the limit message has reset (its reset time is behind
us; with no reset time on record, the window's own length after the stop), every live plan-meter window reads
under `limit_resume_ceiling_pct`, and the last resume was at least `limit_resume_stagger_minutes` ago, so the
sessions do not all spend the new window at once. One session per pass: primaries first, then the project's
share in `gnomonkit usage allow` (the same weights the queue uses), then the one stopped longest ago.

The resume itself is dispatch's (`claude stop`, then `claude --bg --resume <id>` from its own folder with
brief()); this module decides and never starts a process. With nothing stopped by the limit a pass reads the
session list and the transcript tails of idle dispatched sessions, and nothing else: no model call.
Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402

LIMIT_ERROR = "usage_limit_reached"
LENGTH = {"five_hour": 5 * 3600.0, "seven_day": 7 * 86400.0}
NAMES = {"five_hour": "5-hour", "seven_day": "7-day"}
GRACE_S = 60                     # after the reset time, before a resume: the window's clock and ours may differ
TAIL_BYTES = 512_000             # how much of a transcript's end is read
REPORT_HOURS = 24                # how long `--status` shows the last resume
TASK_NAME = "Gnomonkit Dispatch Limit Resume"
UNIT_NAME = "gnomonkit-dispatch-limit-resume"
PLIST_LABEL = "gnomonkit.dispatch-limit-resume"
LOG_MAX_BYTES = 256_000          # the launcher's log is cut back to half of this when it grows past it


# ---- state ---------------------------------------------------------------------------------------
def state_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "limit-resume.json"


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
    """Seconds since 1970 from an ISO time in UTC (fractions and a Z allowed) or a number (seconds, or
    milliseconds when it is that large)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    import calendar
    import re
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z?$", str(v).strip())
    if not m:
        return None
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)


def local_time(t: float | None) -> str:
    try:
        return time.strftime("%a %H:%M", time.localtime(t)) if t is not None else "an unknown time"
    except (OSError, OverflowError, ValueError):
        return "an unknown time"


# ---- the transcript --------------------------------------------------------------------------------
def tail_records(path) -> list:
    """The records in the transcript's last TAIL_BYTES, oldest first; [] when it can't be read."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            start = max(0, size - TAIL_BYTES)
            fh.seek(start)
            lines = fh.read().split(b"\n")
    except (OSError, TypeError):
        return []
    if start:
        lines = lines[1:]
    out = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _texts(rec: dict) -> list:
    msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
    c = msg.get("content")
    if isinstance(c, str):
        return [c] if c.strip() else []
    return [b.get("text") for b in c or () if isinstance(b, dict) and b.get("type") == "text"
            and isinstance(b.get("text"), str) and b["text"].strip()]


def limit_stop(records: list) -> dict | None:
    """{"at", "resets", "kind", "reply"} when the last assistant entry (outside subagent side chains) is the
    limit message, else None. `resets`: the window's reset time from the message, None when it gives none.
    `reply`: the text of the last real reply before it (what the session last said to anyone)."""
    last = None
    for i in range(len(records) - 1, -1, -1):
        r = records[i]
        if r.get("type") == "assistant" and not r.get("isSidechain"):
            last = i
            break
    if last is None or records[last].get("apiError") != LIMIT_ERROR:
        return None
    rec = records[last]
    info = ((rec.get("apiErrorParams") or {}).get("rate_limit_info") or {}) if isinstance(
        rec.get("apiErrorParams"), dict) else {}
    quota = rec.get("quotaLimits") if isinstance(rec.get("quotaLimits"), dict) else {}
    resets = epoch(info.get("resetsAt")) or epoch(quota.get("resetsAt"))
    kind = info.get("rateLimitType") or quota.get("rateLimitType")
    reply = None
    for r in reversed(records[:last]):
        if r.get("type") != "assistant" or r.get("isSidechain") or r.get("apiError"):
            continue
        texts = _texts(r)
        if texts:
            reply = "\n\n".join(texts)
            break
    return {"at": epoch(rec.get("timestamp")), "resets": resets, "kind": kind if kind in LENGTH else None,
            "reply": reply}


def reset_time(stop: dict) -> float | None:
    """When the window that stopped the session resets: the message's own time, else the window's length (the
    longest it can take, 5 hours when the window is not named) after the stop. None when neither is known."""
    if stop.get("resets") is not None:
        return stop["resets"]
    if stop.get("at") is None:
        return None
    return stop["at"] + LENGTH.get(stop.get("kind") or "", LENGTH["five_hour"])


# ---- settings the caller reads -------------------------------------------------------------------
def paused_list(raw) -> list:
    """The paused_projects setting as a list of entries: a comma-separated string or a list of strings."""
    items = raw if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip() for x in items if str(x).strip()]


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.expanduser(str(p)))).rstrip("\\/")


def is_paused(folder: str | None, paused: list) -> str | None:
    """The paused_projects entry that covers this project folder, else None. An entry is a folder name (the
    folder itself, or a worktree of it named `<name>.worktrees/...`) or an absolute folder that holds it."""
    if not folder:
        return None
    f = _norm(folder)
    parts = [x for x in f.replace("\\", "/").split("/") if x]
    for entry in paused:
        e = str(entry).strip()
        if not e:
            continue
        if os.path.isabs(os.path.expanduser(e)):
            n = _norm(e)
            if f == n or f.startswith(n + os.sep) or f.startswith(n + "/") or f.startswith(n + ".worktrees"):
                return e
            continue
        low = os.path.normcase(e)
        if any(os.path.normcase(p) in (low, low + ".worktrees") for p in parts):
            return e
    return None


# ---- the meter ---------------------------------------------------------------------------------------
def meter_hot(meter: dict, ceiling: float) -> str | None:
    """Why the plan meter says not now: a live window at or above the ceiling. None when none is (no reading
    is no gate: the reset time already says the window that stopped the sessions is over; nor is a reading
    the meter marks untrusted)."""
    if not ceiling or ceiling <= 0:
        return None
    hot = sorted((k, r) for k, r in (meter or {}).items()
                 if isinstance(r, dict) and isinstance(r.get("pct"), (int, float)) and r["pct"] >= ceiling
                 and not r.get("untrusted"))
    if not hot:
        return None
    k, r = hot[0]
    return "the plan's %s window reads %.0f%% (resume ceiling %g%%), resets %s" % (
        NAMES.get(k, k), r["pct"], ceiling, local_time(r.get("resets")))


# ---- which sessions ----------------------------------------------------------------------------------
def select(store: dict, entries, why_not_live, entry_for, transcript_for, asks_user, paused: list,
           share_of=None) -> list:
    """One row per dispatch record: {key, id, sessionId, name, role, folder, project, action, reason, stop,
    share}. action: "candidate" (stopped by the limit, has work) or "skip". `why_not_live(rec)`,
    `entry_for(entries, key, rec)`, `transcript_for(entry) -> path`, `asks_user(text) -> str|None` and
    `share_of(folder) -> float` are the callers' (revive, roles, ij_history, the usage allocation)."""
    rows = []
    for key, rec in (store or {}).items():
        if not isinstance(rec, dict):
            continue
        e = entry_for(entries, key, rec)
        sid = str((e or {}).get("sessionId") or rec.get("sessionId") or "")
        folder = str((e or {}).get("cwd") or rec.get("project") or "")
        row = {"key": key, "id": str((e or {}).get("id") or key), "sessionId": sid,
               "name": rec.get("name") or (e or {}).get("name"), "role": rec.get("role"), "folder": folder,
               "project": rec.get("project"), "parent_id": rec.get("parent_id"), "action": "skip"}
        why = why_not_live(rec)
        if why is None and e is None:
            why = "not in the session list"
        if why is None and e.get("kind") != "background":
            why = "not a background session"
        if why is None and not (e.get("status") or e.get("pid")):
            why = "not running (a restart's job: revive)"
        if why is None and str(e.get("status") or "").lower() == "busy":
            why = "busy"
        if why is None:
            hit = is_paused(rec.get("project") or folder, paused) or is_paused(folder, paused)
            if hit:
                why = f"its project is paused (paused_projects: {hit})"
        stop = None
        if why is None:
            stop = limit_stop(tail_records(transcript_for(e)))
            if stop is None:
                why = "not stopped by the usage limit"
        if why is None and stop.get("at") is not None and rec.get("limit_resumed_for") == iso(stop["at"]):
            why = "already resumed once for this stop, and the limit stopped it again before it replied"
        if why is None and stop.get("reply"):
            asked = asks_user(stop["reply"])
            if asked:
                why = "it was waiting on the owner before the limit (its last reply asks them something)"
        if why is not None:
            row["reason"] = why
        else:
            row.update(action="candidate", stop=stop,
                       share=float(share_of(rec.get("project") or folder) or 0) if share_of else 0.0)
        rows.append(row)
    # One session can hold two records (its short id and its full id): any record that says no wins.
    by_sid: dict = {}
    for row in rows:
        k = row["sessionId"] or row["key"]
        if k not in by_sid or (by_sid[k]["action"] == "candidate" and row["action"] != "candidate"):
            by_sid[k] = row
    rows = list(by_sid.values())
    rows.sort(key=order_key)
    return rows


def order_key(row: dict) -> tuple:
    """Candidates first; then primaries before subs, the larger project share first, the one stopped longest
    ago first."""
    stop = row.get("stop") or {}
    return (row["action"] != "candidate", row.get("role") != "primary", -(row.get("share") or 0.0),
            stop.get("at") if stop.get("at") is not None else float("inf"), row["key"])


def decide(rows: list, now: float, meter: dict, ceiling: float, stagger_s: float, last_resume: float | None) -> list:
    """Mark at most one candidate "resume"; the rest "wait" with the reason. The rows keep their order."""
    hot = meter_hot(meter, ceiling)
    spacing = None
    if last_resume is not None and stagger_s > 0 and now - last_resume < stagger_s:
        spacing = "the last resume was %d min ago; resumes are %g min apart (limit_resume_stagger_minutes)" % (
            int((now - last_resume) // 60), stagger_s / 60)
    chosen = False
    for row in rows:
        if row["action"] != "candidate":
            continue
        reset = reset_time(row["stop"])
        if reset is None:
            row.update(action="wait", reason="when its window resets is unknown")
        elif now < reset + GRACE_S:
            kind = NAMES.get(row["stop"].get("kind") or "", "plan")
            row.update(action="wait", reason=f"its {kind} window resets {local_time(reset)}")
        elif hot:
            row.update(action="wait", reason=hot)
        elif spacing:
            row.update(action="wait", reason=spacing)
        elif chosen:
            row.update(action="wait", reason="next in line: one resume per pass")
        else:
            row["action"] = "resume"
            chosen = True
    return rows


def brief(stop: dict) -> str:
    """The brief a resumed session reads."""
    kind = NAMES.get(stop.get("kind") or "", "plan")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(stop["at"])) if stop.get("at") else "earlier"
    return (f"# Resumed after the usage limit reset\n\n"
            f"The plan's {kind} usage limit stopped this session (around {when}) part way through its work. The "
            "window has reset, and session-dispatch resumed it; nothing else changed, and your task is the same.\n\n"
            "To resume it the session was stopped and started again, so anything you had running (builds, test "
            "runs, background shells, monitors, watchers) is gone: check what you still need and start it again.\n\n"
            "Carry on from where you were. Plan usage is limited: keep to what the task needs. If the limit stops "
            "you again, write where you are on your work item first.\n")


def summary(rows: list) -> str:
    done = [r for r in rows if r.get("action") in ("resumed", "would resume")]
    bad = [r for r in rows if r.get("action") in ("error", "refused")]
    wait = [r for r in rows if r.get("action") == "wait"]
    parts = []
    if done:
        parts.append(done[0]["action"] + " " + ", ".join(f"{r.get('name') or r['id']} ({r['id']})" for r in done))
    if bad:
        parts.append("NOT resumed " + "; ".join(f"{r.get('name') or r['id']} ({r['id']}): {r.get('reason')}"
                                               for r in bad))
    if wait:
        parts.append(f"{len(wait)} waiting ({wait[0].get('reason')})")
    return "; ".join(parts) or "nothing stopped by the usage limit"


# ---- the repeating trigger -------------------------------------------------------------------------
LAUNCHER = '''"""Gnomonkit session-dispatch: {doc}. Written by `dispatch.py {command} --install`; run every
{minutes} minutes by "{task}". It finds the interjector plugin where Claude Code installed it (so a plugin
update doesn't break it), else the path it was installed from, and runs `dispatch.py {command} --scheduled`,
appending what it did to {log} beside it. A pass with nothing to do prints nothing."""
import io, json, os, runpy, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
FALLBACK = {fallback!r}
LOG = os.path.join(HERE, {log!r})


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


buf = io.StringIO()
sys.stdout = sys.stderr = buf
script = find()
if not script:
    print("interjector's dispatch.py was not found; nothing ran")
else:
    sys.argv = [script, {command!r}, "--scheduled"] + sys.argv[1:]
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as e:
        if e.code not in (0, None):
            print("exit", e.code)
text = buf.getvalue().strip()
if text:
    try:
        if os.path.getsize(LOG) > {log_max}:
            with open(LOG, "rb") as fh:
                fh.seek(-({log_max} // 2), 2)
                keep = fh.read()
            with open(LOG, "wb") as fh:
                fh.write(keep)
    except OSError:
        pass
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write("--- " + time.strftime("%Y-%m-%d %H:%M:%S") + "\\n" + text + "\\n")
'''


# One repeating dispatch command: limit-resume here, and the usage watch (usagewatch.TIMER) on the same code.
TIMER = {"command": "limit-resume", "task": TASK_NAME, "unit": UNIT_NAME, "label": PLIST_LABEL,
         "launcher": "limit_resume_timer.py", "log": "limit-resume.log",
         "doc": "resume the dispatched sessions the plan's usage limit stopped, once the window has reset",
         "description": "Resumes the background sessions session-dispatch started that the plan usage limit stopped, "
                        "once the limit window has reset.",
         "service": "Resume the dispatched sessions the plan usage limit stopped",
         "timer": "Check for sessions the plan usage limit stopped"}


def launcher_path(timer: dict = TIMER) -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / timer["launcher"]


def launcher_text(fallback: str, minutes: int, timer: dict = TIMER) -> str:
    return LAUNCHER.format(task=timer["task"], fallback=str(fallback), minutes=int(minutes), log_max=LOG_MAX_BYTES,
                           command=timer["command"], log=timer["log"], doc=timer["doc"])


def install_script(pythonw: str, launcher: Path, minutes: int, ps_quote, win_arg, timer: dict = TIMER) -> str:
    """PowerShell that registers the repeating task: the current user, limited rights, hidden (pythonw), every
    `minutes` minutes from now on, one instance at a time, at most 10 minutes a run."""
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name\n"
        "$p = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited\n"
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew\n"
        f"$t = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval "
        f"(New-TimeSpan -Minutes {int(minutes)})\n"
        f"$a = New-ScheduledTaskAction -Execute {ps_quote(win_arg(pythonw))} -Argument {ps_quote(win_arg(str(launcher)))} "
        f"-WorkingDirectory {ps_quote(str(launcher.parent))}\n"
        f"Register-ScheduledTask -TaskName {ps_quote(timer['task'])} -Action $a -Principal $p -Settings $s "
        f"-Trigger $t -Description {ps_quote(timer['description'])} -Force | Out-Null\n")


def uninstall_script(ps_quote, timer: dict = TIMER) -> str:
    return (f"if (Get-ScheduledTask -TaskName {ps_quote(timer['task'])} -ErrorAction SilentlyContinue) {{\n"
            f"  Unregister-ScheduledTask -TaskName {ps_quote(timer['task'])} -Confirm:$false\n}}\n")


def systemd_paths(timer: dict = TIMER) -> tuple:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    d = Path(base) / "systemd" / "user"
    return d / (timer["unit"] + ".service"), d / (timer["unit"] + ".timer")


def _unit_arg(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def systemd_units(python: str, launcher: Path, minutes: int, timer: dict = TIMER) -> tuple:
    service = (f"[Unit]\nDescription={timer['service']}\n\n"
               f"[Service]\nType=oneshot\nExecStart={_unit_arg(python)} {_unit_arg(str(launcher))}\n"
               "TimeoutStartSec=600\n")
    unit = (f"[Unit]\nDescription={timer['timer']}\n\n"
            f"[Timer]\nOnBootSec={int(minutes)}min\nOnUnitActiveSec={int(minutes)}min\n\n"
            "[Install]\nWantedBy=timers.target\n")
    return service, unit


def launchd_path(timer: dict = TIMER) -> Path:
    return Path(os.path.expanduser("~")) / "Library" / "LaunchAgents" / (timer["label"] + ".plist")


def launchd_plist(python: str, launcher: Path, minutes: int, timer: dict = TIMER) -> bytes:
    import plistlib
    return plistlib.dumps({"Label": timer["label"], "ProgramArguments": [python, str(launcher)],
                           "StartInterval": int(minutes) * 60, "ProcessType": "Background"})
