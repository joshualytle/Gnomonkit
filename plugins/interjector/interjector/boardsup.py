"""The board server's supervisor: `dispatch board --serve` keeps one board worker running the INSTALLED version.

A plain server keeps the code it was started from. After a plugin update it kept answering from the old
folder (and, if that version read its token only at start, refused every caller once the token file was
rewritten), and ending the scheduled task that started it stopped the launcher but left the server holding the
port. So `board --serve` no longer serves itself: it runs the real server as a worker (`board --serve --worker`)
and supervises it.

- Every `POLL_S` seconds the supervisor compares the version the worker was started from with the version
  Claude Code's record of installed plugins names now, and when they differ it stops the worker and starts the
  installed version's, with no step for anyone. A worker that exits is started again, with a growing wait so a
  crash loop does not spin.
- The worker lives in a kill-on-close job object on Windows and in its own process group elsewhere, so ending the
  supervisor (the task is stopped, the supervisor is killed, or a signal arrives) ends the worker too: the port
  is free for the next start.

Standard library only. `spawn`, `installed`, `sleep` and `now` are parameters so a test drives it with fakes.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

POLL_S = 5.0
STOP_WAIT_S = 10.0          # how long a worker gets to end before it is killed
BACKOFF_MIN_S = 2.0
BACKOFF_MAX_S = 60.0
LOCK_WAIT_S = 10.0         # how long a second supervisor waits for the first to end
HEALTHY_S = 30.0            # a worker that ran this long was healthy: the next failure starts the backoff over

DISPATCH_REL = ("skills", "session-dispatch", "dispatch.py")


# ---- ending the worker with the supervisor ----------------------------------------------------------------
class Job:
    """A Windows job object that kills what is assigned to it when its last handle closes (the supervisor ended,
    however it ended). Not available elsewhere: `assign` and `close` do nothing there."""

    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._k32, self._ct, self._wt = k32, ctypes, wintypes

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class IO(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

            class EXT(ctypes.Structure):
                _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.CreateJobObjectW(None, None)
            if not h:
                return
            info = EXT()
            info.Basic.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(h)
                return
            self.handle = h
        except Exception:  # noqa: BLE001 - without a job the supervisor still stops its worker itself
            self.handle = None

    def assign(self, proc) -> bool:
        if not self.handle:
            return False
        try:
            return bool(self._k32.AssignProcessToJobObject(self.handle, int(proc._handle)))
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        h, self.handle = self.handle, None
        if h:
            try:
                self._k32.CloseHandle(h)
            except Exception:  # noqa: BLE001
                pass


class Worker:
    """One board worker process, and the version it was started from."""

    def __init__(self, proc, version: str, job: Job | None = None):
        self.proc, self.version, self.job, self.started = proc, version, job, time.time()
        self.script = ""

    def running(self) -> bool:
        return self.proc.poll() is None

    def stop(self, wait: float = STOP_WAIT_S) -> None:
        """End the worker (its whole group on posix), then kill it if it will not go."""
        try:
            if self.running():
                if os.name == "nt":
                    self.proc.terminate()
                else:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
                try:
                    self.proc.wait(timeout=wait)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        self.proc.kill()
                    else:
                        os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                    self.proc.wait(timeout=wait)
        except (OSError, ProcessLookupError):
            pass
        finally:
            if self.job:
                self.job.close()


# ---- what to run ---------------------------------------------------------------------------------------------
def installed_script(this_script: str) -> tuple:
    """(dispatch.py to run, version it is) for the installed interjector, else for `this_script` (the one that
    started the supervisor). The installed record is read each time, so an update is seen."""
    from interjector import servers as SV
    root = SV.installed_root()
    if root is not None:
        cand = root.joinpath(*DISPATCH_REL)
        if cand.is_file():
            return str(cand), SV.plugin_version(root) or SV.installed_version()
    if SV.installed_entry():
        return None, SV.installed_version()     # installed, but the folder is not whole yet (an update under way)
    here = Path(this_script).resolve()
    return str(here), SV.plugin_version(here.parents[2])


def spawn_worker(script: str, version: str, port: int, python: str | None = None, announce=print) -> Worker:
    """Start `board --serve --worker` from `script`, hidden, in a job object (Windows) or its own group."""
    argv = [python or sys.executable, script, "board", "--serve", "--worker", "--port", str(port)]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    job = None
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        job = Job()
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen(argv, **kw)
    if job is not None and not job.assign(proc):
        announce("board: warning: the server could not be put in a job object, so it will not end by itself "
                 "if this supervisor is killed")
    return Worker(proc, version, job)


def end_stale(announce=print, running=None, kill=None, port: int | None = None) -> int:
    """End a board server nobody supervises: one an earlier start (a task that was ended, an older version) left
    holding the port. The supervisor has no worker when it calls this, so every recorded board server still
    running is one of those. Returns how many were ended."""
    from interjector import servers as SV
    kill = kill or (lambda pid: os.kill(pid, signal.SIGTERM))
    n = 0
    for rec in (SV.running() if running is None else running()):
        if rec.get("name") != "board" or rec.get("pid") == os.getpid():
            continue
        if port is not None and rec.get("port") not in (None, port):
            continue                    # a board on another port is somebody else's
        try:
            kill(int(rec["pid"]))
            n += 1
            announce(f"board: ended an unsupervised server left running (pid {rec['pid']}, version "
                     f"{rec.get('version') or 'unknown'}) so the port is free")
        except (OSError, ProcessLookupError, ValueError):
            pass
    return n


def lock_path(port: int) -> Path:
    from interjector import servers as SV
    return SV.servers_dir() / "supervisors" / f"board-{int(port)}.json"


def take_lock(port: int):
    """One supervisor per port. Returns (True, "") when this process now holds it, else (False, the holder's pid):
    a second supervisor would end the first one's worker and be ended by it in turn."""
    from interjector import servers as SV
    p = lock_path(port)
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = None
    if isinstance(rec, dict) and isinstance(rec.get("pid"), int) and rec["pid"] != os.getpid():
        procs = SV.GR.process_table()
        if procs and SV._same_process(rec, procs):
            return False, rec["pid"]
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"pid": os.getpid(), "created": SV._created(os.getpid()) or 0, "port": port}),
                     encoding="utf-8")
    except OSError:
        pass
    return True, ""


def drop_lock(port: int) -> None:
    try:
        p = lock_path(port)
        if json.loads(p.read_text(encoding="utf-8")).get("pid") == os.getpid():
            p.unlink()
    except (OSError, ValueError, AttributeError):
        pass


# ---- the loop --------------------------------------------------------------------------------------------------
def supervise(port: int, this_script: str, announce=print, spawn=spawn_worker, resolve=installed_script,
              sleep=time.sleep, now=time.time, poll: float = POLL_S, stop=lambda: False,
              end_old=end_stale) -> int:
    """Keep a worker running the installed version until `stop()` is true or the process is interrupted."""
    worker: Worker | None = None
    wait = BACKOFF_MIN_S
    next_start = 0.0
    good: tuple | None = None       # (script, version) of a worker that ran healthy: where to go back to
    bad: set = set()                # versions that failed at start while a good one was known

    def on_signal(_n, _f):
        raise KeyboardInterrupt

    ok, holder = take_lock(port)
    for _ in range(int(LOCK_WAIT_S)):               # a task restart overlaps: let the old supervisor finish dying
        if ok:
            break
        sleep(1.0)
        ok, holder = take_lock(port)
    if not ok:
        announce(f"board: another supervisor (pid {holder}) already keeps the server on port {port}; this one stops")
        return 1
    old = {}
    for name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                old[sig] = signal.signal(sig, on_signal)
            except (ValueError, OSError):       # not the main thread (a test): the loop's own stop still works
                pass
    try:
        while not stop():
            try:
                script, version = resolve(this_script)
            except Exception as e:  # noqa: BLE001 - a broken resolve must not take the board down
                announce(f"board: could not tell the installed version ({e.__class__.__name__}); "
                         "keeping the server as it is")
                script, version = None, worker.version if worker is not None else ""
            if script is None:          # the install record names a folder that is not whole yet: change nothing
                if worker is not None:
                    version = worker.version
                else:
                    script, version = good if good else (str(this_script), "")
            if worker is not None and worker.running() and now() - worker.started >= HEALTHY_S:
                good = (worker.script, worker.version)
            if version in bad and good:
                script, version = good
            if worker is not None and worker.running() and worker.version != version:
                announce(f"board: the installed version is {version}, the server runs "
                         f"{worker.version or 'an unknown version'}; restarting it on {version}")
                worker.stop()
                worker, next_start, wait = None, 0.0, BACKOFF_MIN_S
            elif worker is not None and not worker.running():
                ran = now() - worker.started
                wait = BACKOFF_MIN_S if ran >= HEALTHY_S else min(wait * 2, BACKOFF_MAX_S)
                announce(f"board: the server ended (exit {worker.proc.poll()}) after {int(ran)} s; "
                         f"starting it again in {int(wait if ran < HEALTHY_S else 0)} s")
                if ran < HEALTHY_S and good and worker.version != good[1]:
                    bad.add(worker.version)
                    announce(f"board: version {worker.version or 'unknown'} would not stay up; going back to "
                             f"{good[1] or 'the last working version'}")
                worker.stop(0)
                next_start = now() + (0 if ran >= HEALTHY_S else wait)
                worker = None
            if worker is None and now() >= next_start:
                try:
                    if end_old(announce, port=port):
                        sleep(1.0)              # the port is released a moment after the process ends
                    worker = spawn(script, version, port)
                    worker.script = script
                    announce(f"board: server started (version {version or 'unknown'}, pid {worker.proc.pid})")
                except Exception as e:  # noqa: BLE001 - OSError, or an import gone with a pruned plugin folder
                    announce(f"board: the server could not be started ({e.__class__.__name__}); trying again")
                    next_start = now() + wait
                    wait = min(wait * 2, BACKOFF_MAX_S)
            sleep(poll)
    except KeyboardInterrupt:
        pass
    finally:
        drop_lock(port)
        if worker is not None:
            worker.stop()
        for sig, h in old.items():
            try:
                signal.signal(sig, h)
            except (ValueError, OSError):
                pass
    return 0
