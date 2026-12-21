"""The agents' hidden desktop: windows a queued job opens never reach the user's screen.

WHERE A JOB RUNS (placement). On Windows the heavy-job queue starts its jobs on a desktop of their own, a second
desktop in the user's window station named `GnomonkitAgents`, created on demand and never switched to. A process
started there (STARTUPINFO.lpDesktop) opens its windows there, and so do its children (a child inherits its
parent's desktop): nothing it shows appears on the user's screen or can take its focus or input.
`queue.hidden_desktop` says which jobs go there:

  - all (the default): every job. A console job runs there unchanged (its output still comes back); a job that
    opens a window the queue did not expect is kept off the screen too, which is the case a command table
    cannot cover. This is the only mode with that safety net;
  - window: only jobs classed as showing a window (`--window`, a window kind, the command table in
    _gamemode.py, the project's recipes); a window job the table misses runs on the user's screen;
  - off: nothing; window jobs follow game mode as before (they wait during play).

A job started with `--screen` says it needs the user's screen: it runs there, and game mode holds it during play.
So does a command that hands a link or document to a program already running (`start https://...`, `explorer`,
`xdg-open`): the desktop cannot keep that program's window off the screen. `queue acquire` hands no command to
the queue, so its job is never placed.

THE JOB OBJECT. Each job is started suspended and put in a job object of its own before it runs. Its process
tree is the object's members, so the watch never mistakes a process ID that another program reused for the
job's, and ending the job ends exactly its tree (TerminateJobObject), never a process found by ID alone. The tree
is ended when the run is interrupted or fails, and when the queue process dies (the object ends its processes
when its last handle closes). Only the job's three standard handles are inherited (an explicit handle list).
Whether a job object can hold a process here is probed once per process (a command interpreter created suspended,
never run, put in one and ended), so the route does not read as healthy when it cannot. Where it cannot (an outer
job that does not allow nesting, a hardened host), or when a job's start finds so, that is recorded
(`"contain": false` in queue/desktop-broken.json): a job with no window then runs as before, plain and not
contained, and its log line says so; window jobs wait. The queue never stops running console jobs for it.

VERIFY OR HOLD. After the start the queue confirms the job's main thread is on the hidden desktop when it can be
read (a console program that never touches the window system has none to read), and for the whole run it
watches the user's desktop: a visible window owned by a live member of the job object there ends the tree
within half a second (WATCH_S: this is detection, not prevention; the desktop is the prevention). If the desktop
cannot be created or opened, the job cannot be put in its job object, or the start fails because of the desktop,
the job is not started on the user's screen: the failure is written to queue/desktop-broken.json, and every
window job waits in line (stepping aside, as a job held for play does) with a line naming why, until
`gnomonkit queue desktop reset` clears it. A start failure is the desktop's only when the same command starts
without it: it is tried once more off the desktop, created suspended so none of it runs, and ended at once. A
start that fails that way too (a program or folder that does not exist, access denied, a command line too long,
blocked by policy, low memory) is the job's own failure (code 127, as before) and marks nothing. While the
desktop is not available under `all`, a job that shows no window runs on the user's desktop with no console
window and its first window hidden (CREATE_NO_WINDOW, SW_HIDE), in its job object, kept watched; its log line
says so. That does not stop a window: a GUI program that shows its own window (most do) still shows it on the
user's screen, where it can take focus until the watch ends it within half a second. That is the accepted cost
of `all` for a window job the command table missed; a window job waits.
A reading of the main thread on another desktop never ends a job by itself (the reading is not proven):
after MISMATCH_READS readings with no window of the job on the hidden desktop, a window job is stopped before it
can show anything and waits, any other job keeps running watched, and the desktop is recorded as not verified.
A job whose own window turned up on the user's screen is ended, logged as failed and not run again by itself.

OTHER PLATFORMS. On Linux a window job runs under a virtual display (`xvfb-run -a`) when xvfb-run is installed;
otherwise, and on macOS and anything else, window jobs follow game mode as before and the queue says so.

INSPECTING IT. `gnomonkit queue desktop status` lists the windows and processes on the hidden desktop and the
queue's jobs there; `dismiss` closes its windows (`--force` ends the processes that keep them); `capture` saves
a picture of each window there (PrintWindow, so it works off the input desktop; a window drawn by the GPU may
come out black, and then the app's own screenshot route is the one to use); `show --switch` puts it on the
screen for a few seconds (at most SHOW_MAX_S), refused while the user plays, and switches back to the desktop
that was on the screen, with a helper process that switches back by itself if the run is killed. Nothing here
switches desktops unless `show --switch` is given.

THE SEAM. Every Win32 call goes through one object (`Win32`); tests pass a fake, and GNOMONKIT_HIDDEN_DESKTOP=off
turns the hidden route off (the test suite sets it, so no test touches a desktop). Standard library only.
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib

from . import _common as C

DESKTOP = "GnomonkitAgents"
BROKEN_FILE = "desktop-broken.json"
MODES = ("all", "window", "off")
WATCH_S = 0.5             # how often a running job's windows are checked
CONFIRM_S = 5.0           # how long the start check looks for the main thread's desktop
MISMATCH_READS = 3        # readings of another desktop, with no window of the job found, before it counts
PROBE_TTL_S = 10.0        # how long a probe of the desktop is reused (the queue reads the route on every poll)
SHOW_MAX_S = 30.0         # `show --switch` puts the hidden desktop on the screen for at most this long
BELOW_NORMAL = 0x00004000
# CreateProcess errors that are known to belong to the job's own command or folder, not to the desktop: the job
# fails with 127 at once, as `subprocess` would (file or path not found, bad name, not a program, the folder is not
# a folder, the program needs elevation, ...). Any other start failure on the hidden desktop is tried once more
# without the desktop, suspended so it can run nothing (`start_elsewhere`): only when that start succeeds is the
# desktop at fault; otherwise the failure is the job's own (access denied, a command line too long, blocked by
# policy, low memory, ...) and it too fails with 127 and marks nothing.
JOB_START_ERRORS = frozenset((2, 3, 123, 129, 191, 193, 206, 216, 267, 740))


class DesktopFailed(Exception):
    """The hidden desktop could not be used for this job (create, start or verify): it must not run on screen.
    `ran`: a process of the job had started (and was ended), so the job is known to open a window.
    `contain`: False when the failure is that the job could not be put in a job object (containment is not
    available here), not the desktop itself."""

    def __init__(self, message: str, ran: bool = False, contain: bool = True):
        super().__init__(message)
        self.ran = ran
        self.contain = contain


class WindowEscaped(Exception):
    """A window of the job's process tree showed on the user's desktop; the tree was ended."""


class Uncontained(OSError):
    """The job could not be put in its job object (so its process tree could not be tracked or ended exactly);
    the suspended process was ended before it ran."""


# ---- settings and the route ------------------------------------------------------------------------------------
def env_off() -> bool:
    return (os.environ.get("GNOMONKIT_HIDDEN_DESKTOP") or "").strip().lower() in ("off", "0", "false", "no")


def mode() -> str:
    """all, window or off (`queue.hidden_desktop`; GNOMONKIT_HIDDEN_DESKTOP=off wins)."""
    if env_off():
        return "off"
    raw = str(C.setting("queue.hidden_desktop")[0] or "all").strip().lower()
    return raw if raw in MODES else "all"


def platform_name(osname: str | None = None, plat: str | None = None) -> str:
    osname, plat = osname or os.name, plat or sys.platform
    if osname == "nt":
        return "windows"
    if plat.startswith("linux"):
        return "linux"
    return "macos" if plat == "darwin" else plat


def wanted(how: str | None = None, osname: str | None = None) -> bool:
    """Whether agent windows are meant to go to the hidden desktop here (Windows and not off)."""
    return platform_name(osname) == "windows" and not env_off() and (how or mode()) != "off"


def broken_path() -> str:
    return os.path.join(C.gnomonkit_home(), "queue", BROKEN_FILE)


def read_broken() -> dict | None:
    try:
        with open(broken_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and d.get("reason") else None
    except (OSError, ValueError):
        return None


def mark_broken(reason: str, now: float | None = None, contain: bool = True) -> None:
    """Record that the hidden route failed. `contain` False: the failure is that jobs cannot be put in a job
    object here, so a job with no window then runs as before (not contained) instead of waiting."""
    path = broken_path()
    rec = {"reason": str(reason)[:400], "at": time.time() if now is None else now}
    if not contain:
        rec["contain"] = False
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rec, fh)
    except OSError:
        pass


def reset_broken() -> bool:
    _PROBED.clear()
    _CONTAIN.clear()
    try:
        os.remove(broken_path())
        return True
    except OSError:
        return False


_PROBED: dict = {}
_CONTAIN: dict = {}           # whether a job object can hold a process here (read once per process)
_API: list = []


def shared_api():
    """One Win32 seam per process (its DLLs and structures are set up once)."""
    if not _API:
        _API.append(Win32())
    return _API[0]


def route(how: str | None = None, api_fn=None, which=shutil.which, osname: str | None = None,
          plat: str | None = None) -> dict:
    """How window jobs are kept off the screen here now: {"mode", "platform", "route", "why", "contain"?}.
    `route` is "desktop" (Windows, the hidden desktop opens and a job object can hold a job), "xvfb" (Linux with
    xvfb-run) or None, with `why` saying what is missing. On Windows `contain` says whether a job object can hold
    a job here (probed once per process by starting a program suspended and putting it in one; the program never
    runs), so the route never reads healthy when every job would fail to be contained. Never raises.
    GNOMONKIT_HIDDEN_DESKTOP=off wins over `how`."""
    how = "off" if env_off() else (how or mode())
    name = platform_name(osname, plat)
    out = {"mode": how, "platform": name, "route": None, "why": ""}
    if how == "off":
        out["why"] = "the hidden desktop is off (queue.hidden_desktop)"
        return out
    if name == "windows":
        broken = read_broken()
        if broken:
            out["why"] = "it failed %s: %s" % (_when(broken.get("at")), broken["reason"])
            out["contain"] = broken.get("contain") is not False
            return out
        cached = _PROBED.get("at") is not None and time.monotonic() - _PROBED["at"] < PROBE_TTL_S
        if api_fn is None and cached:
            ok, why = _PROBED["ok"], _PROBED["why"]
        else:
            try:
                ok, why = (api_fn or shared_api)().probe(DESKTOP)
            except Exception as e:  # noqa: BLE001 - a broken probe holds window jobs, never runs them on screen
                ok, why = False, "%s: %s" % (type(e).__name__, e)
            if api_fn is None:
                _PROBED.update(at=time.monotonic(), ok=ok, why=why)
        contain, cwhy = containment(api_fn)
        out["contain"] = contain
        if not contain:
            out["why"] = "jobs cannot be put in a job object here (%s)" % cwhy
            return out
        out.update(route="desktop" if ok else None, why="" if ok else "it could not be created (%s)" % why)
        return out
    if name == "linux":
        if which("xvfb-run"):
            out["route"] = "xvfb"
        else:
            out["why"] = "no virtual display: xvfb-run is not installed"
        return out
    out["why"] = "no hidden display on %s" % name
    return out


def containment(api_fn=None) -> tuple:
    """(ok, why): whether a job object can hold a job here. Read once per process (it does not change while the
    process runs; `queue desktop reset` reads it again); a seam with no such probe counts as able."""
    if api_fn is None and "ok" in _CONTAIN:
        return _CONTAIN["ok"], _CONTAIN["why"]
    try:
        probe = getattr((api_fn or shared_api)(), "probe_containment", None)
        ok, why = probe() if probe else (True, "")
    except Exception as e:  # noqa: BLE001 - an unknown answer: the start itself still checks it
        ok, why = True, "not tested (%s: %s)" % (type(e).__name__, e)
    if api_fn is None:
        _CONTAIN.update(ok=ok, why=why)
    return ok, why


def _when(at) -> str:
    try:
        return "at " + time.strftime("%a %H:%M", time.localtime(float(at)))
    except (TypeError, ValueError, OSError, OverflowError):
        return "earlier"


def placement(job: dict, desk: dict | None) -> tuple:
    """(where, why) for a job about to be weighed. where:
      hidden: on the hidden desktop;  xvfb: under a virtual display;  plain: started as before (no window expected);
        on Windows under `all` a job with no window is also placed plain when jobs cannot be put in a job object
        here (containment unavailable): `why` says it runs not contained and goes into its log line;
      console: Windows, mode all, the hidden desktop not available and no window expected: on the user's desktop
        with no console window and its first window hidden (CREATE_NO_WINDOW, SW_HIDE), in a job object, watched:
        a GUI program that shows its window itself still shows it, and it is ended within half a second (WATCH_S);
        `why` says so and goes into its log line;
      screen: on the user's screen, as before (game mode holds a window job during play); only `--screen`, a
        hand-off (a link opened in a running browser), `off` or a platform with no hidden display get here;
      hold: it shows a window and has no hidden route on Windows: it waits, `why` says what is missing.
    `desk` None (no route was read: `acquire`, older callers) places every job as before."""
    window = bool(job.get("window"))
    if desk is None or job.get("screen") or not job.get("cmd") or desk.get("mode") == "off":
        return ("screen" if window else "plain"), ""
    r = desk.get("route")
    if r == "desktop":
        return ("hidden" if window or desk.get("mode") == "all" else "plain"), ""
    if desk.get("platform") == "windows":
        if not window:
            if desk.get("mode") == "all" and desk.get("contain") is False:
                return "plain", ("the agents' hidden desktop is not available (%s): it shows no window, so it runs "
                                 "as before, not contained: its process tree is not tracked or ended by the queue "
                                 "and a window it opens is not watched" % (desk.get("why") or "unknown"))
            if desk.get("mode") == "all":
                return "console", ("the agents' hidden desktop is not available (%s): it shows no window, so it "
                                   "runs on your desktop with no console window and its first window hidden "
                                   "(CREATE_NO_WINDOW), kept watched: a window that appears is ended within half "
                                   "a second" % (desk.get("why") or "unknown"))
            return "plain", ""
        return "hold",("the agents' hidden desktop is not available (%s), and it shows a window, so it does not "
                        "start on your screen: it waits and steps aside; `gnomonkit queue desktop status` says "
                        "more and `gnomonkit queue desktop reset` tries the desktop again; `--screen` runs it on "
                        "your screen instead (held during play)" % (desk.get("why") or "unknown"))
    if r == "xvfb":
        return ("xvfb" if window else "plain"), ""
    return ("screen" if window else "plain"), ("%s, so window jobs run on your screen and wait during play"
                                               % (desk.get("why") or "no hidden display")) if window else ""


def xvfb_command(cmd: list) -> list:
    """`cmd` under a virtual display: a shell line goes through sh -c, an argv as is."""
    if len(cmd) == 1:
        return ["xvfb-run", "-a", "sh", "-c", cmd[0]]
    return ["xvfb-run", "-a"] + list(cmd)


def command_line(cmd: list) -> str:
    """The Windows command line for a queued command: one argument is a shell line (cmd /c, as subprocess's
    shell=True builds it), several are an argv whose program is found on PATH."""
    if len(cmd) == 1:
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        return '"%s" /c "%s"' % (comspec, cmd[0])
    exe = shutil.which(cmd[0]) or cmd[0]
    return subprocess.list2cmdline([exe] + [str(c) for c in cmd[1:]])


# ---- running a job there ---------------------------------------------------------------------------------------
def _flush(*streams) -> None:
    for s in streams:
        try:
            s.flush()
        except (AttributeError, OSError, ValueError):
            pass


def escaped(api, proc: dict) -> list:
    """Visible windows on the user's desktop whose process is a live member of the job's job object now. The
    members are read from the job object (exited processes are not in it), and each window's process is checked
    against the job object again through a handle, so a process ID reused by one of the user's programs never
    counts."""
    members = api.members(proc)
    if not members:
        return []
    return [w for w in api.user_desktop_windows(members) if api.owns(proc, w.get("pid"))]


def _start_contained_again(api, first: Exception, line: str, cwd, low, desk, env, on_screen: bool, prog: str,
                           out) -> dict:
    """After one start could not put the job in its job object (Uncontained; the job was ended before it ran):
    probe containment again at once and, when the probe passes, start the job once more. A single transient
    failure (the child gone before it was assigned) therefore never records containment as broken; only a
    failure the re-probe confirms, or a second failed start, raises DesktopFailed(contain=False), which the
    queue records. Other start errors of the second try are raised as they come (the caller reads them)."""
    try:
        probe = getattr(api, "probe_containment", None)
        ok, why = probe() if probe else (True, "")
    except Exception as e:  # noqa: BLE001 - an unknown answer: the second start decides
        ok, why = True, "not tested (%s: %s)" % (type(e).__name__, e)
    if not ok:
        raise DesktopFailed("the job could not be put in a job object, so it cannot be watched: %s (probed again "
                            "at once: %s)" % (first, why), contain=False) from first
    print("queue: %s could not be put in a job object (%s); a new probe says jobs can be, so it is started once "
          "more" % (prog, first), file=out, flush=True)
    try:
        return api.start(line, cwd, low, desk, env, no_window=on_screen)
    except Uncontained as e:
        raise DesktopFailed("the job could not be put in a job object, so it cannot be watched: %s (twice in a "
                            "row)" % e, contain=False) from e


def run(cmd: list, cwd: str | None = None, low: bool = False, name: str = DESKTOP, api=None, out=sys.stderr,
        poll: float = WATCH_S, confirm_s: float = CONFIRM_S, clock=time.monotonic, env: dict | None = None,
        window: bool = False, on_screen: bool = False) -> int:
    """Start `cmd` on the hidden desktop, verify it, watch it until it exits; its exit code. `env`: variables
    added to the child's environment; `window`: the job is expected to show a window.
    `on_screen`: the hidden desktop is not available and the job shows no window (placement "console"): it starts
    on the user's desktop with no console window and its first window hidden, and is watched the same way.

    The job runs in a job object: its process tree is exactly the object's members (no process ID guesswork), and
    the tree is ended with the object. It is ended when this run is interrupted or fails (Ctrl-C, a killed shell
    call, any exception), and when this process dies (the object is closed). When the job's main process exits
    normally, processes it left behind (a build daemon) keep running, as with `subprocess`; on the user's desktop
    (`on_screen`) they are ended, since nothing watches them there.

    A program or folder that cannot be started is the job's own failure: the line says so and the code is 127, as
    `subprocess` gives. A start on the hidden desktop that fails with any other error is tried once more without
    the desktop, started suspended so it runs nothing and ended at once (`start_elsewhere`): only if that start
    succeeds is the desktop at fault; if it fails too, the failure is the job's own (127, nothing marked).
    Raises DesktopFailed (the desktop could not be created or started on, the job could not be contained
    (`contain` False), or a window job could not be verified there; nothing of it is left running) or
    WindowEscaped (a window of its showed on the user's desktop; the tree was ended)."""
    if cwd and not os.path.isdir(cwd):
        print("queue: could not start %s (no such folder: %s)" % (cmd[0], cwd), file=out, flush=True)
        return 127
    handle = None
    try:
        api = api or shared_api()
        if not on_screen:
            handle, why = api.open_desktop(name, create=True)
    except Exception as e:  # noqa: BLE001 - any failure here means: not on the hidden desktop, so not at all
        handle, why = None, "%s: %s" % (type(e).__name__, e)
        if on_screen:
            raise DesktopFailed("the job could not be watched: %s" % why) from e
    if not handle and not on_screen:
        raise DesktopFailed("the hidden desktop could not be created: %s" % why)
    proc, keep_rest = None, not on_screen
    try:
        _flush(sys.stdout, out)
        line = command_line(cmd)
        desk = None if on_screen else "%s\\%s" % (api.station(), name)
        try:
            try:
                proc = api.start(line, cwd, low, desk, env, no_window=on_screen)
            except Uncontained as first:
                proc = _start_contained_again(api, first, line, cwd, low, desk, env, on_screen, cmd[0], out)
        except OSError as e:
            if on_screen or getattr(e, "winerror", None) in JOB_START_ERRORS:
                print("queue: could not start %s (%s)" % (cmd[0], e), file=out, flush=True)
                return 127
            elsewhere = start_elsewhere(api, line, cwd, low, env)
            if elsewhere:
                print("queue: could not start %s (%s; it cannot be started without the hidden desktop either: %s)"
                      % (cmd[0], e, elsewhere), file=out, flush=True)
                return 127
            raise DesktopFailed("the job could not be started on the hidden desktop (%s), and it starts without "
                                "it, so the desktop is at fault" % e) from e
        confirmed, began, other = on_screen, clock(), []
        while True:
            rc = api.wait(proc, poll)
            shown = escaped(api, proc)
            if shown:
                _end(api, proc)
                w = shown[0]
                raise WindowEscaped("a window of its (process %s, %r) showed on your screen; it was ended within "
                                    "half a second" % (w.get("pid"), w.get("title") or ""))
            if not confirmed:
                where = api.thread_desktop(proc) or ""
                if where.lower() == name.lower() or api.desktop_windows(name, api.members(proc)):
                    confirmed = True
                    print("queue: on the hidden desktop (%s), confirmed: its windows cannot reach your screen"
                          % name, file=out, flush=True)
                elif where:
                    other.append(where)
                    if len(other) >= MISMATCH_READS:
                        confirmed = True
                        _unverified(api, proc, name, other, window, out)
                elif clock() - began >= confirm_s:
                    confirmed = True
                    print("queue: its desktop could not be read (a console program has none); it is watched for "
                          "the whole run: a window of it on your screen ends it", file=out, flush=True)
            if rc is not None:
                return rc
    except BaseException:
        keep_rest = False
        if proc is not None:
            try:
                _end(api, proc)
            except Exception:  # noqa: BLE001 - closing the job object below ends the tree anyway
                pass
        raise
    finally:
        if proc is not None and api.close_process(proc, keep_rest=keep_rest) is False:
            print("queue: the job object could not be told to keep the processes the job left running, so they "
                  "were ended with it", file=out, flush=True)
        if handle:
            api.close_desktop(handle)


def start_elsewhere(api, line: str, cwd: str | None, low: bool, env: dict | None) -> str:
    """Try the start of a job whose start on the hidden desktop failed once more without the desktop, so it can
    show nothing: created suspended (no code of it ever runs), with no console window, and ended at once. ""
    when that start succeeds (then the desktop is at fault), else why it failed (the job's own failure)."""
    try:
        api.start_probe(line, cwd, low, env)
        return ""
    except OSError as e:
        return str(e) or type(e).__name__
    except Exception as e:  # noqa: BLE001 - no proof against the desktop: the job's own failure, nothing marked
        return "%s: %s" % (type(e).__name__, e)


def _end(api, proc: dict) -> None:
    """End the job's tree once (through its job object)."""
    if not proc.get("_ended"):
        proc["_ended"] = True
        api.end(proc)


def _unverified(api, proc: dict, name: str, other: list, window: bool, out) -> None:
    """The job's main thread was read on another desktop (`other`) MISMATCH_READS times and no window of it was
    found on the hidden desktop. That reading (GetThreadDesktop on another process's thread) is not proven, and a
    single wrong one must not end every job, so: no job is ended on it alone; the desktop is recorded as not
    verified, so later window jobs wait for `queue desktop reset` after the live proof. A window job is stopped
    before it can show anything (it goes back in line and waits); any other job keeps running, watched, since a
    window of it on the user's screen still ends it."""
    reason = ("could not verify that jobs start on %r: the main thread of one read %r; run "
              "scripts/prove_hidden_desktop.py when the user is not playing, then `gnomonkit queue desktop reset`"
              % (name, other[-1]))
    if window:
        _end(api, proc)
        raise DesktopFailed(reason + "; it shows a window, so it was stopped before it could and waits", ran=True)
    mark_broken(reason)
    print("queue: %s. It shows no window, so it keeps running, watched; window jobs wait until the reset"
          % reason, file=out, flush=True)


# ---- inspecting it -----------------------------------------------------------------------------------------------
def status(api=None, name: str = DESKTOP, jobs=()) -> dict:
    """{"exists", "windows": [{"hwnd", "pid", "title", "visible", "exe"}], "jobs": [queue jobs there], "broken"}."""
    api = api or Win32()
    wins = api.desktop_windows(name, None)
    exes = api.process_names() if wins else {}
    for w in wins:
        w["exe"] = exes.get(w.get("pid"), "")
    return {"exists": api.desktop_exists(name), "windows": wins,
            "jobs": [j for j in jobs if j.get("desktop") == "hidden"], "broken": read_broken()}


def status_lines(st: dict, name: str = DESKTOP) -> list:
    out = ["hidden desktop %s: %s" % (name, "open" if st.get("exists") else "not open now (created when a job needs it)")]
    if st.get("broken"):
        b = st["broken"]
        out.append("  failed %s: %s (window jobs wait; `gnomonkit queue desktop reset` tries again)"
                   % (_when(b.get("at")), b.get("reason")))
    for j in st.get("jobs") or []:
        out.append("  job #%s %s (pid %s)" % (j.get("id"), j.get("label") or "job", j.get("pid")))
    shown = [w for w in st.get("windows") or [] if w.get("visible")]
    for w in shown:
        out.append("  window %s  pid %s %s  %r" % (w.get("hwnd"), w.get("pid"), w.get("exe") or "", w.get("title") or ""))
    if not shown:
        out.append("  no visible window there")
    return out


def dismiss(api=None, name: str = DESKTOP, force: bool = False, grace: float = 5.0, sleep=time.sleep) -> dict:
    """Ask each visible window on the hidden desktop to close; with `force`, end the processes still holding one
    after `grace` seconds. {"asked": n, "ended": [pids]}. A process is ended only through a handle opened first
    and only if, with that handle held, it still owns a visible window on the hidden desktop: a process ID that was
    reused meanwhile is never ended."""
    api = api or Win32()
    wins = [w for w in api.desktop_windows(name, None) if w.get("visible")]
    api.close_windows(name, [w["hwnd"] for w in wins])
    ended = []
    if force and wins:
        sleep(grace)
        left = {w["pid"] for w in api.desktop_windows(name, None) if w.get("visible") and w.get("pid")}
        if left:
            ended = sorted(api.end_window_owners(name, left))
    return {"asked": len(wins), "ended": ended}


def capture(folder: str, api=None, name: str = DESKTOP, stamp: str | None = None) -> list:
    """A PNG of each visible window on the hidden desktop, written to `folder`: [{"path", "pid", "title",
    "blank"}]. `blank` is true when the picture came out all black: a GPU-drawn window that PrintWindow cannot
    read, for which the app's own screenshot route is the one to use."""
    api = api or Win32()
    os.makedirs(folder, exist_ok=True)
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    out = []
    for i, shot in enumerate(api.capture_windows(name)):
        path = os.path.join(folder, "hidden-%s-%d.png" % (stamp, i + 1))
        with open(path, "wb") as fh:
            fh.write(png(shot["width"], shot["height"], shot["bgra"]))
        out.append({"path": path, "pid": shot.get("pid"), "title": shot.get("title") or "",
                    "blank": is_blank(shot["bgra"])})
    return out


def is_blank(bgra: bytes) -> bool:
    """All colour bytes zero (the alpha bytes are ignored)."""
    b = bytearray(bgra)
    b[3::4] = b"\x00" * (len(b) // 4)
    return not any(b)


def png(width: int, height: int, bgra: bytes) -> bytes:
    """A PNG (8-bit RGBA) from top-down BGRA rows, standard library only."""
    rgba = bytearray(bgra)
    rgba[0::4], rgba[2::4] = bgra[2::4], bgra[0::4]
    rgba[3::4] = b"\xff" * (len(rgba) // 4)
    stride = width * 4
    raw = b"".join(b"\x00" + bytes(rgba[y * stride:(y + 1) * stride]) for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def show(seconds: float, api=None, name: str = DESKTOP, sleep=time.sleep, pause=time.sleep,
         playing: bool = False, tries: int = 5) -> str:
    """Put the hidden desktop on the screen for `seconds` (3 to SHOW_MAX_S), then switch back to the desktop that
    was on the screen before. Only `queue desktop show --switch` calls this; nothing calls it by itself.

    Refused while the user plays. Before switching, a helper process is started that switches back by itself
    a few seconds after the time is up, if the hidden desktop is still on the screen then: so a run that is killed
    (a shell call's time limit) still gives the screen back. The helper is started through a short-lived starter
    that has exited before anything is switched, so it has no live parent a process-tree kill could follow, and
    it leaves this process's job object when this process is in one; if that is not allowed, or the helper cannot
    be started or is not running, it is not safe and nothing is switched (start_switch_back).
    The switch back in this process is tried `tries` times; Ctrl+Alt+Del then Cancel also returns."""
    if playing:
        raise OSError("refused: the user is playing (game mode is on); `show --switch` would take the screen")
    api = api or Win32()
    seconds = max(3.0, min(float(seconds), SHOW_MAX_S))
    if not api.desktop_exists(name):
        return "the hidden desktop is not open: nothing to show"
    back = api.input_desktop() or "Default"
    if back.lower() == name.lower():
        back = "Default"
    try:
        api.switch_back_later(back, seconds + 3.0, name)
    except OSError as e:
        raise OSError("refused: the switch-back helper could not be started (%s), so the screen is not switched"
                      % e) from e
    api.switch_to(name)
    try:
        sleep(seconds)
    finally:
        err = None
        for _ in range(max(1, tries)):
            try:
                api.switch_to(back)
                err = None
                break
            except OSError as e:
                err = e
                pause(0.5)
        if err is not None:
            raise OSError("could not switch back to %s (%s); the helper tries again in a few seconds, and "
                          "Ctrl+Alt+Del then Cancel also returns" % (back, err))
    return "showed the hidden desktop for %.0f s and switched back to %s" % (seconds, back)


SWITCH_BACK_HELPER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from gnomonkit_cmds import _hiddendesk as H
time.sleep(float(sys.argv[3]))
api = H.Win32()
for _ in range(10):
    try:
        if (api.input_desktop() or "").lower() != sys.argv[4].lower():
            break
        api.switch_to(sys.argv[2])
        break
    except OSError:
        time.sleep(1)
"""

# The starter: starts the helper (argv after the flags), prints its process ID and exits at once, so the helper's
# parent is gone before the screen is switched and a kill that walks the process tree from `show` cannot reach it.
SWITCH_BACK_STARTER = """
import subprocess, sys
p = subprocess.Popen(sys.argv[2:], creationflags=int(sys.argv[1]), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
print(p.pid)
"""
CREATE_NO_WINDOW, CREATE_NEW_PROCESS_GROUP, CREATE_BREAKAWAY_FROM_JOB = 0x08000000, 0x00000200, 0x01000000


def start_switch_back(back: str, after: float, shown: str, in_job: bool, popen=subprocess.Popen,
                      python: str | None = None, timeout: float = 20.0) -> int:
    """Start the switch-back helper safely; its process ID. It is started by a starter that exits at once (no
    live parent links the helper to this process's tree), with no window and in a process group of its own; when
    this process is in a job object (`in_job`) the starter leaves it (CREATE_BREAKAWAY_FROM_JOB), so killing that
    job does not end the helper. Both run Python isolated (-I: nothing in the current folder is imported).
    Raises OSError when it cannot be done safely: the breakaway is refused (a start that stayed in the job would
    die with it, so it is not tried), the starter fails or the helper's ID does not come back."""
    python = python or sys.executable
    core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    helper = [python, "-I", "-c", SWITCH_BACK_HELPER, core, back, "%.1f" % after, shown]
    argv = [python, "-I", "-c", SWITCH_BACK_STARTER, str(base)] + helper
    try:
        p = popen(argv, creationflags=base | (CREATE_BREAKAWAY_FROM_JOB if in_job else 0),
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True)
    except OSError as e:
        if in_job:
            raise OSError("this process runs in a job object that does not let the helper leave it (%s), so a "
                          "kill of that job would end the helper too" % e) from e
        raise
    try:
        text, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as e:
        p.kill()
        raise OSError("the helper's starter did not finish in %.0f s" % timeout) from e
    text = (text or b"").decode("ascii", "replace").strip() if isinstance(text, bytes) else str(text or "").strip()
    if p.returncode != 0 or not text.isdigit():
        raise OSError("the helper's starter failed (exit code %s)" % p.returncode)
    return int(text)


# ---- the Win32 seam ----------------------------------------------------------------------------------------------
class Win32:
    """The real calls (ctypes). Each method is small so a fake can stand in for it."""

    GENERIC_ALL = 0x10000000
    DESKTOP_READOBJECTS, DESKTOP_ENUMERATE, DESKTOP_SWITCHDESKTOP = 0x0001, 0x0040, 0x0100
    DESKTOP_WRITEOBJECTS = 0x0080
    UOI_NAME = 2
    STARTF_USESHOWWINDOW, STARTF_USESTDHANDLES = 0x00000001, 0x00000100
    SW_HIDE = 0
    PROCESS_TERMINATE, PROCESS_QUERY_LIMITED_INFORMATION, SYNCHRONIZE = 0x0001, 0x1000, 0x00100000
    WAIT_OBJECT_0, WAIT_TIMEOUT = 0x0, 0x102
    TH32CS_SNAPPROCESS = 0x2
    WM_CLOSE = 0x0010
    PW_RENDERFULLCONTENT = 0x2
    CREATE_SUSPENDED, CREATE_UNICODE_ENVIRONMENT = 0x00000004, 0x00000400
    EXTENDED_STARTUPINFO_PRESENT, CREATE_NO_WINDOW = 0x00080000, 0x08000000
    CREATE_NEW_PROCESS_GROUP, CREATE_BREAKAWAY_FROM_JOB = 0x00000200, 0x01000000
    PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JobObjectBasicProcessIdList, JobObjectExtendedLimitInformation = 3, 9
    ERROR_MORE_DATA = 234

    def __init__(self):
        if os.name != "nt":
            raise OSError("the hidden desktop needs Windows")
        import ctypes
        from ctypes import wintypes as W
        self.ct, self.W = ctypes, W
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.u32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        u, k, g = self.u32, self.k32, self.gdi
        H, D, B, P = W.HANDLE, W.DWORD, W.BOOL, ctypes.c_void_p
        u.CreateDesktopW.argtypes = [W.LPCWSTR, W.LPCWSTR, P, D, D, P]
        u.CreateDesktopW.restype = H
        u.OpenDesktopW.argtypes = [W.LPCWSTR, D, B, D]
        u.OpenDesktopW.restype = H
        u.CloseDesktop.argtypes = [H]
        u.SwitchDesktop.argtypes = [H]
        u.SetThreadDesktop.argtypes = [H]
        u.GetThreadDesktop.argtypes = [D]
        u.GetThreadDesktop.restype = H
        u.GetProcessWindowStation.restype = H
        u.GetUserObjectInformationW.argtypes = [H, ctypes.c_int, P, D, ctypes.POINTER(D)]
        self.ENUMPROC = ctypes.WINFUNCTYPE(B, W.HWND, W.LPARAM)
        u.EnumDesktopWindows.argtypes = [H, self.ENUMPROC, W.LPARAM]
        u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(D)]
        u.GetWindowThreadProcessId.restype = D
        u.IsWindowVisible.argtypes = [W.HWND]
        u.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        u.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
        u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        u.GetDC.argtypes = [W.HWND]
        u.GetDC.restype = W.HDC
        u.ReleaseDC.argtypes = [W.HWND, W.HDC]
        u.PrintWindow.argtypes = [W.HWND, W.HDC, W.UINT]
        g.CreateCompatibleDC.argtypes = [W.HDC]
        g.CreateCompatibleDC.restype = W.HDC
        g.CreateCompatibleBitmap.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = W.HBITMAP
        g.SelectObject.argtypes = [W.HDC, W.HGDIOBJ]
        g.SelectObject.restype = W.HGDIOBJ
        g.GetDIBits.argtypes = [W.HDC, W.HBITMAP, W.UINT, W.UINT, P, P, W.UINT]
        g.DeleteObject.argtypes = [W.HGDIOBJ]
        g.DeleteDC.argtypes = [W.HDC]
        k.CreateProcessW.argtypes = [W.LPCWSTR, W.LPWSTR, P, P, B, D, P, W.LPCWSTR, P, P]
        k.GetStdHandle.argtypes = [D]
        k.GetStdHandle.restype = H
        k.GetCurrentProcess.restype = H
        k.DuplicateHandle.argtypes = [H, H, H, ctypes.POINTER(H), D, B, D]
        k.CloseHandle.argtypes = [H]
        k.WaitForSingleObject.argtypes = [H, D]
        k.WaitForSingleObject.restype = D
        k.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(D)]
        k.OpenProcess.argtypes = [D, B, D]
        k.OpenProcess.restype = H
        k.TerminateProcess.argtypes = [H, W.UINT]
        k.CreateToolhelp32Snapshot.argtypes = [D, D]
        k.CreateToolhelp32Snapshot.restype = H
        k.CreateJobObjectW.argtypes = [P, W.LPCWSTR]
        k.CreateJobObjectW.restype = H
        k.SetInformationJobObject.argtypes = [H, ctypes.c_int, P, D]
        k.QueryInformationJobObject.argtypes = [H, ctypes.c_int, P, D, ctypes.POINTER(D)]
        k.AssignProcessToJobObject.argtypes = [H, H]
        k.TerminateJobObject.argtypes = [H, W.UINT]
        k.IsProcessInJob.argtypes = [H, H, ctypes.POINTER(B)]
        k.ResumeThread.argtypes = [H]
        k.ResumeThread.restype = D
        k.InitializeProcThreadAttributeList.argtypes = [P, D, D, ctypes.POINTER(ctypes.c_size_t)]
        k.UpdateProcThreadAttribute.argtypes = [P, D, ctypes.c_size_t, P, ctypes.c_size_t, P, P]
        k.DeleteProcThreadAttributeList.argtypes = [P]
        k.GetCurrentThreadId.restype = D
        u.OpenInputDesktop.argtypes = [D, B, D]
        u.OpenInputDesktop.restype = H

        class STARTUPINFOW(ctypes.Structure):
            _fields_ = [("cb", D), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR), ("lpTitle", W.LPWSTR),
                        ("dwX", D), ("dwY", D), ("dwXSize", D), ("dwYSize", D), ("dwXCountChars", D),
                        ("dwYCountChars", D), ("dwFillAttribute", D), ("dwFlags", D), ("wShowWindow", W.WORD),
                        ("cbReserved2", W.WORD), ("lpReserved2", P), ("hStdInput", H), ("hStdOutput", H),
                        ("hStdError", H)]

        class STARTUPINFOEXW(ctypes.Structure):
            _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", P)]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", D), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", D),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", D), ("SchedulingClass", D)]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                                       "OtherOperationCount", "ReadTransferCount",
                                                       "WriteTransferCount", "OtherTransferCount")]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.STARTUPINFOEXW = STARTUPINFOEXW
        self.JOBOBJECT_EXTENDED_LIMIT_INFORMATION = JOBOBJECT_EXTENDED_LIMIT_INFORMATION

        class PROCESS_INFORMATION(ctypes.Structure):
            _fields_ = [("hProcess", H), ("hThread", H), ("dwProcessId", D), ("dwThreadId", D)]

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", D), ("cntUsage", D), ("th32ProcessID", D), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", D), ("cntThreads", D), ("th32ParentProcessID", D),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", D), ("szExeFile", W.WCHAR * 260)]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", D), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
                        ("biBitCount", W.WORD), ("biCompression", D), ("biSizeImage", D),
                        ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", D),
                        ("biClrImportant", D)]

        self.STARTUPINFOW, self.PROCESS_INFORMATION = STARTUPINFOW, PROCESS_INFORMATION
        self.PROCESSENTRY32W, self.BITMAPINFOHEADER = PROCESSENTRY32W, BITMAPINFOHEADER
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [H, ctypes.POINTER(PROCESSENTRY32W)]

    def _err(self) -> str:
        n = self.ct.get_last_error()
        return "error %d: %s" % (n, self.ct.FormatError(n).strip())

    # desktops
    def open_desktop(self, name: str, create: bool = False, access: int | None = None):
        """(handle, why): open `name` in this window station, creating it when `create`. Never switches."""
        access = self.GENERIC_ALL if access is None else access
        h = self.u32.OpenDesktopW(name, 0, False, access)
        if not h and create:
            h = self.u32.CreateDesktopW(name, None, None, 0, access, None)
        return (h, "") if h else (None, self._err())

    def close_desktop(self, handle) -> None:
        if handle:
            self.u32.CloseDesktop(handle)

    def probe(self, name: str) -> tuple:
        h, why = self.open_desktop(name, create=True)
        self.close_desktop(h)
        return bool(h), why

    def desktop_exists(self, name: str) -> bool:
        h, _ = self.open_desktop(name, access=self.DESKTOP_READOBJECTS)
        self.close_desktop(h)
        return bool(h)

    def _name(self, handle) -> str:
        buf = self.ct.create_unicode_buffer(256)
        need = self.W.DWORD()
        ok = self.u32.GetUserObjectInformationW(handle, self.UOI_NAME, buf, self.ct.sizeof(buf), self.ct.byref(need))
        return buf.value if ok else ""

    def station(self) -> str:
        return self._name(self.u32.GetProcessWindowStation()) or "WinSta0"

    def thread_desktop(self, proc: dict) -> str:
        """The desktop the job's main thread is connected to, or "" when it has none yet (or it is gone)."""
        h = self.u32.GetThreadDesktop(proc["tid"])
        return self._name(h) if h else ""         # GetThreadDesktop's handle is not closed (the docs say so)

    def input_desktop(self) -> str:
        """The name of the desktop on the screen now, or "" (the secure desktop, a locked session)."""
        h = self.u32.OpenInputDesktop(0, False, self.DESKTOP_READOBJECTS)
        if not h:
            return ""
        try:
            return self._name(h)
        finally:
            self.close_desktop(h)

    # processes
    def _inheritable(self, which: int):
        k = self.k32
        h = k.GetStdHandle(which)
        if not h or h == self.W.HANDLE(-1).value:
            return None
        dup = self.W.HANDLE()
        if not k.DuplicateHandle(k.GetCurrentProcess(), h, k.GetCurrentProcess(), self.ct.byref(dup), 0, True, 2):
            return None
        return dup

    def _winerror(self, what: str) -> OSError:
        n = self.ct.get_last_error()
        return self.ct.WinError(n, "%s: %s" % (what, self.ct.FormatError(n).strip()))

    def new_job(self, kill_on_close: bool = True):
        """A job object whose processes all end when its last handle closes (or None)."""
        job = self.k32.CreateJobObjectW(None, None)
        if job and kill_on_close and not self._kill_on_close(job, True):
            self.k32.CloseHandle(job)
            return None
        return job or None

    def _kill_on_close(self, job, on: bool) -> bool:
        info = self.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if on else 0
        return bool(self.k32.SetInformationJobObject(job, self.JobObjectExtendedLimitInformation,
                                                     self.ct.byref(info), self.ct.sizeof(info)))

    def start(self, line: str, cwd: str | None, low: bool, desktop: str | None, env: dict | None = None,
              no_window: bool = False) -> dict:
        """Start `line` suspended on `desktop` (None: this process's own), put it in a new job object that ends
        its tree when closed, then let it run. Only its three standard handles are inherited (an explicit handle
        list), never another inheritable handle of this process. `no_window`: no console window and the first
        window hidden (CREATE_NO_WINDOW, SW_HIDE). Raises OSError (with .winerror) when it cannot start, and
        Uncontained when it cannot be put in its job object (it is ended before it runs)."""
        flags = (BELOW_NORMAL if low else 0) | self.CREATE_SUSPENDED | self.EXTENDED_STARTUPINFO_PRESENT
        if no_window:
            flags |= self.CREATE_NO_WINDOW
        block = self._env_block(env)
        if block is not None:
            flags |= self.CREATE_UNICODE_ENVIRONMENT
        job = self.new_job()
        if not job:
            raise Uncontained(self._err())
        six = self.STARTUPINFOEXW()
        si = six.StartupInfo
        si.cb = self.ct.sizeof(six)
        si.lpDesktop = desktop
        if no_window:
            si.dwFlags |= self.STARTF_USESHOWWINDOW
            si.wShowWindow = self.SW_HIDE
        std = [self._inheritable(n) for n in (self.W.DWORD(-10).value, self.W.DWORD(-11).value,
                                               self.W.DWORD(-12).value)]
        if any(std):
            si.dwFlags |= self.STARTF_USESTDHANDLES
            si.hStdInput, si.hStdOutput, si.hStdError = [h.value if h else None for h in std]
        handles = [h.value for h in std if h]
        arr = (self.W.HANDLE * max(1, len(handles)))(*handles)
        attrs, size = None, self.ct.c_size_t(0)
        pi = self.PROCESS_INFORMATION()
        buf = self.ct.create_unicode_buffer(line)
        try:
            if handles:
                self.k32.InitializeProcThreadAttributeList(None, 1, 0, self.ct.byref(size))
                attrs = self.ct.create_string_buffer(size.value)
                if not self.k32.InitializeProcThreadAttributeList(attrs, 1, 0, self.ct.byref(size)):
                    attrs = None                    # not initialized: nothing to delete
                    raise Uncontained(self._err())
                if not self.k32.UpdateProcThreadAttribute(attrs, 0, self.PROC_THREAD_ATTRIBUTE_HANDLE_LIST, arr,
                                                          self.ct.sizeof(self.W.HANDLE) * len(handles), None, None):
                    self.k32.DeleteProcThreadAttributeList(attrs)
                    attrs = None
                    raise Uncontained(self._err())
                six.lpAttributeList = self.ct.cast(attrs, self.ct.c_void_p)
            ok = self.k32.CreateProcessW(None, buf, None, None, bool(handles), flags, block,
                                         cwd or None, self.ct.byref(six), self.ct.byref(pi))
            if not ok:
                raise self._winerror("CreateProcess")
        except BaseException:
            self.k32.CloseHandle(job)
            raise
        finally:
            if attrs is not None:
                self.k32.DeleteProcThreadAttributeList(attrs)
            for h in std:
                if h:
                    self.k32.CloseHandle(h)
        if not self.k32.AssignProcessToJobObject(job, pi.hProcess):
            why = self._err()
            try:
                self._discard(pi.hProcess, pi.hThread)
            finally:
                self.k32.CloseHandle(job)
            raise Uncontained(why)
        if self.k32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
            err = self._winerror("ResumeThread")
            self.k32.TerminateJobObject(job, 1)
            for h in (pi.hThread, pi.hProcess, job):
                self.k32.CloseHandle(h)
            raise err
        self.k32.CloseHandle(pi.hThread)
        return {"pid": pi.dwProcessId, "tid": pi.dwThreadId, "handle": pi.hProcess, "job": job}

    def _env_block(self, env: dict | None):
        if not env:
            return None
        merged = dict(os.environ, **env)
        text = "".join("%s=%s\0" % (k, v) for k, v in sorted(merged.items(), key=lambda kv: kv[0].upper())) + "\0"
        return (self.ct.c_wchar * len(text))(*text)

    def _suspended(self, line: str, cwd: str | None, low: bool, env: dict | None) -> tuple:
        """(hProcess, hThread) of `line` created suspended on this process's own desktop with no console window,
        its first window hidden and no handle inherited. Its initial thread never runs: the caller ends it.
        Raises OSError (with .winerror) when it cannot be created."""
        flags = (BELOW_NORMAL if low else 0) | self.CREATE_SUSPENDED | self.CREATE_NO_WINDOW
        block = self._env_block(env)
        if block is not None:
            flags |= self.CREATE_UNICODE_ENVIRONMENT
        si = self.STARTUPINFOW()
        si.cb = self.ct.sizeof(si)
        si.dwFlags, si.wShowWindow = self.STARTF_USESHOWWINDOW, self.SW_HIDE
        pi = self.PROCESS_INFORMATION()
        buf = self.ct.create_unicode_buffer(line)
        if not self.k32.CreateProcessW(None, buf, None, None, False, flags, block, cwd or None, self.ct.byref(si),
                                       self.ct.byref(pi)):
            raise self._winerror("CreateProcess")
        return pi.hProcess, pi.hThread

    DISCARD_TRIES = 3

    def _discard(self, hproc, hthread, out=None, pause: float = 0.2) -> bool:
        """End a process created suspended before any of it ran, and close its handles. A failed
        TerminateProcess (a security product denying it) is tried again; when it still fails and the process is
        not gone, a line says so (it never ran, but it stays, suspended, until it is ended by hand or a restart)
        and False is returned. The handles are closed on every path."""
        why = ""
        try:
            for n in range(self.DISCARD_TRIES):
                if self.k32.TerminateProcess(hproc, 1):
                    self.k32.WaitForSingleObject(hproc, 2000)
                    return True
                why = self._err()
                if self.k32.WaitForSingleObject(hproc, 0) == self.WAIT_OBJECT_0:
                    return True                     # already gone
                if n + 1 < self.DISCARD_TRIES and pause:
                    time.sleep(pause)
            print("queue: a program created suspended for a check could not be ended (%s, tried %d times); none "
                  "of it ran, but it stays suspended until it is ended in Task Manager or the computer restarts"
                  % (why, self.DISCARD_TRIES), file=out or sys.stderr, flush=True)
            return False
        finally:
            self.k32.CloseHandle(hthread)
            self.k32.CloseHandle(hproc)

    def start_probe(self, line: str, cwd: str | None, low: bool, env: dict | None = None) -> None:
        """Whether `line` can be started without the hidden desktop, without running it: it is created suspended
        (none of its code runs, so it can show nothing), then ended at once. Raises OSError as `start` would."""
        hp, ht = self._suspended(line, cwd, low, env)
        self._discard(hp, ht)

    def probe_containment(self) -> tuple:
        """(ok, why): whether a job object can hold a process here. A command interpreter is created suspended
        (it never runs), put in a new job object and ended."""
        job = self.new_job()
        if not job:
            return False, "a job object could not be created: " + self._err()
        try:
            try:
                hp, ht = self._suspended('"%s" /c exit' % (os.environ.get("ComSpec") or "cmd.exe"), None, False, None)
            except OSError as e:
                return True, "not tested (%s)" % e
            try:
                if not self.k32.AssignProcessToJobObject(job, hp):
                    return False, "a process could not be put in one: " + self._err()
                return True, ""
            finally:
                self._discard(hp, ht)
        finally:
            self.k32.CloseHandle(job)

    def wait(self, proc: dict, seconds: float):
        """The exit code once the process has ended, else None after waiting up to `seconds`."""
        r = self.k32.WaitForSingleObject(proc["handle"], int(seconds * 1000))
        if r == self.WAIT_TIMEOUT:
            return None
        if r != self.WAIT_OBJECT_0:
            raise self._winerror("WaitForSingleObject")
        code = self.W.DWORD()
        if not self.k32.GetExitCodeProcess(proc["handle"], self.ct.byref(code)):
            raise self._winerror("GetExitCodeProcess")
        return int(code.value)

    def members(self, proc: dict) -> set:
        """The process IDs in the job's job object now (live processes only)."""
        n = 256
        while True:
            class LIST(self.ct.Structure):
                _fields_ = [("assigned", self.W.DWORD), ("listed", self.W.DWORD), ("ids", self.ct.c_size_t * n)]
            lst = LIST()
            ok = self.k32.QueryInformationJobObject(proc["job"], self.JobObjectBasicProcessIdList,
                                                    self.ct.byref(lst), self.ct.sizeof(lst), None)
            if ok:
                return {int(lst.ids[i]) for i in range(min(lst.listed, n))}
            if self.ct.get_last_error() != self.ERROR_MORE_DATA or n >= 65536:
                return set()
            n *= 4

    def owns(self, proc: dict, pid) -> bool:
        """Whether process `pid` is in the job's job object, checked through a handle to it (so a process ID
        reused by another program never counts)."""
        if not pid:
            return False
        h = self.k32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            inside = self.W.BOOL()
            return bool(self.k32.IsProcessInJob(h, proc["job"], self.ct.byref(inside)) and inside.value)
        finally:
            self.k32.CloseHandle(h)

    def end(self, proc: dict) -> None:
        """End every process of the job (its job object), none other."""
        if proc.get("job"):
            self.k32.TerminateJobObject(proc["job"], 1)

    def close_process(self, proc: dict, keep_rest: bool = True) -> bool:
        """Close the job's handles. `keep_rest`: processes it left running keep running (the job object stops
        ending them on close); else closing the job object ends them. False when `keep_rest` was asked and the
        job object could not be told (then they are ended with it)."""
        kept = True
        if proc.get("job"):
            if keep_rest:
                kept = self._kill_on_close(proc["job"], False)
            self.k32.CloseHandle(proc["job"])
        if proc.get("handle"):
            self.k32.CloseHandle(proc["handle"])
        return kept

    def _processes(self) -> list:
        """[(pid, parent pid, exe name)] for every process now."""
        snap = self.k32.CreateToolhelp32Snapshot(self.TH32CS_SNAPPROCESS, 0)
        if not snap or snap == self.W.HANDLE(-1).value:
            return []
        out = []
        try:
            e = self.PROCESSENTRY32W()
            e.dwSize = self.ct.sizeof(e)
            ok = self.k32.Process32FirstW(snap, self.ct.byref(e))
            while ok:
                out.append((int(e.th32ProcessID), int(e.th32ParentProcessID), e.szExeFile))
                ok = self.k32.Process32NextW(snap, self.ct.byref(e))
        finally:
            self.k32.CloseHandle(snap)
        return out

    def process_names(self) -> dict:
        return {pid: exe for pid, _pp, exe in self._processes()}

    def end_window_owners(self, name: str, pids) -> list:
        """End the processes `pids` that own a visible window on desktop `name`: each process is opened first, and
        ended only if, with its handle held (its ID cannot be reused meanwhile), it still owns one there."""
        held = {}
        try:
            for pid in pids:
                h = self.k32.OpenProcess(self.PROCESS_TERMINATE | self.PROCESS_QUERY_LIMITED_INFORMATION, False,
                                         int(pid))
                if h:
                    held[int(pid)] = h
            still = {w["pid"] for w in self.desktop_windows(name, set(held)) if w.get("visible")}
            ended = []
            for pid, h in held.items():
                if pid in still and self.k32.TerminateProcess(h, 1):
                    ended.append(pid)
            return ended
        finally:
            for h in held.values():
                self.k32.CloseHandle(h)

    # windows
    def _windows(self, handle) -> list:
        found = []

        def each(hwnd, _lp):
            pid = self.W.DWORD()
            self.u32.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
            buf = self.ct.create_unicode_buffer(256)
            self.u32.GetWindowTextW(hwnd, buf, 256)
            found.append({"hwnd": int(hwnd or 0), "pid": int(pid.value), "title": buf.value,
                          "visible": bool(self.u32.IsWindowVisible(hwnd))})
            return True

        self.u32.EnumDesktopWindows(handle, self.ENUMPROC(each), 0)
        return found

    def desktop_windows(self, name: str, pids) -> list:
        """Top-level windows on desktop `name` (of the processes `pids`, when given); [] when it is not open."""
        h, _ = self.open_desktop(name, access=self.DESKTOP_READOBJECTS | self.DESKTOP_ENUMERATE)
        if not h:
            return []
        try:
            wins = self._windows(h)
        finally:
            self.close_desktop(h)
        return [w for w in wins if pids is None or w["pid"] in pids]

    def user_desktop_windows(self, pids) -> list:
        """Visible windows of `pids` on the user's desktop (Default) or the input desktop when that differs."""
        seen, out = set(), []
        access = self.DESKTOP_READOBJECTS | self.DESKTOP_ENUMERATE
        handles = [self.u32.OpenDesktopW("Default", 0, False, access), self.u32.OpenInputDesktop(0, False, access)]
        for h in handles:
            if not h:
                continue
            try:
                for w in self._windows(h):
                    if w["visible"] and w["pid"] in pids and w["hwnd"] not in seen:
                        seen.add(w["hwnd"])
                        out.append(w)
            finally:
                self.close_desktop(h)
        return out

    def _on_desktop(self, name: str, fn):
        """Run fn() on a fresh thread attached to desktop `name` (SetThreadDesktop): a thread can only draw or
        post to windows on its own desktop. Never switches the screen."""
        box = {}

        def body():
            h, why = self.open_desktop(name, access=self.GENERIC_ALL)
            if not h:
                box["error"] = why
                return
            try:
                if not self.u32.SetThreadDesktop(h):
                    box["error"] = self._err()
                    return
                box["value"] = fn()
            except Exception as e:  # noqa: BLE001 - reported to the caller
                box["error"] = str(e)
            finally:
                self.close_desktop(h)

        t = threading.Thread(target=body, daemon=True)
        t.start()
        t.join(60)
        if "error" in box:
            raise OSError(box["error"])
        return box.get("value")

    def close_windows(self, name: str, hwnds: list) -> None:
        self._on_desktop(name, lambda: [self.u32.PostMessageW(h, self.WM_CLOSE, 0, 0) for h in hwnds])

    def capture_windows(self, name: str) -> list:
        def grab():
            shots = []
            for w in self._windows(self.u32.GetThreadDesktop(self.k32.GetCurrentThreadId())):
                if not w["visible"]:
                    continue
                r = self.W.RECT()
                self.u32.GetWindowRect(w["hwnd"], self.ct.byref(r))
                width, height = r.right - r.left, r.bottom - r.top
                if width <= 0 or height <= 0:
                    continue
                screen = self.u32.GetDC(None)
                mem = self.gdi.CreateCompatibleDC(screen)
                bmp = self.gdi.CreateCompatibleBitmap(screen, width, height)
                old = self.gdi.SelectObject(mem, bmp)
                selected = True
                try:
                    self.u32.PrintWindow(w["hwnd"], mem, self.PW_RENDERFULLCONTENT)
                    self.gdi.SelectObject(mem, old)          # GetDIBits needs the bitmap not selected
                    selected = False
                    bi = self.BITMAPINFOHEADER()
                    bi.biSize, bi.biWidth, bi.biHeight = self.ct.sizeof(bi), width, -height
                    bi.biPlanes, bi.biBitCount = 1, 32
                    buf = self.ct.create_string_buffer(width * height * 4)
                    self.gdi.GetDIBits(mem, bmp, 0, height, buf, self.ct.byref(bi), 0)
                    shots.append({"width": width, "height": height, "bgra": buf.raw, "pid": w["pid"],
                                  "title": w["title"]})
                finally:
                    if selected:
                        self.gdi.SelectObject(mem, old)
                    self.gdi.DeleteObject(bmp)
                    self.gdi.DeleteDC(mem)
                    self.u32.ReleaseDC(None, screen)
            return shots

        return self._on_desktop(name, grab) or []

    def switch_to(self, name: str) -> None:
        h, why = self.open_desktop(name, access=self.DESKTOP_SWITCHDESKTOP)
        if not h:
            raise OSError("cannot open desktop %s: %s" % (name, why))
        try:
            if not self.u32.SwitchDesktop(h):
                raise OSError("cannot switch to desktop %s: %s" % (name, self._err()))
        finally:
            self.close_desktop(h)

    def in_job(self) -> bool:
        """Whether this process runs inside a job object (a shell tool's, a terminal's)."""
        inside = self.W.BOOL()
        if not self.k32.IsProcessInJob(self.k32.GetCurrentProcess(), None, self.ct.byref(inside)):
            return True                              # unknown: assume it is, so the helper must leave it
        return bool(inside.value)

    def alive(self, pid: int) -> bool:
        h = self.k32.OpenProcess(self.SYNCHRONIZE | self.PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            return self.k32.WaitForSingleObject(h, 0) == self.WAIT_TIMEOUT
        finally:
            self.k32.CloseHandle(h)

    def switch_back_later(self, back: str, after: float, shown: str) -> int:
        """Start a helper process that, `after` seconds from now, switches the screen to `back` if desktop
        `shown` is still on it, safely (start_switch_back: no live parent, out of this process's job object);
        its process ID. Raises OSError when that cannot be done or the helper is not running."""
        pid = start_switch_back(back, after, shown, self.in_job())
        if not self.alive(pid):
            raise OSError("the helper (process %s) is not running" % pid)
        return pid
