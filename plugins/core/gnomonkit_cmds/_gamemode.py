"""Game mode: is the user playing a game now, and does a command show a window that would take focus from it?

One reading shared by the memory watch (`gnomonkit ramwatch`), the heavy-job queue (`gnomonkit queue`), the
game-mode guard (hooks/game_guard.py), `ramwatch status`, `dispatch.py list` and the board.

PLAY is seen by any of these sources, in this order:
  - manual: `gnomonkit ramwatch game on [--hours H]` (ram/game.json);
  - games list: a process named in `ram.game_processes` runs;
  - game library: a running program is installed under a launcher's game library (Steam's library folders,
    Epic's install locations, the Xbox app's .GamingRoot folders, plus `game.library_roots`), so play is seen
    with nothing configured (`game.detect_libraries`);
  - load: one process, the foreground one or one installed under a game library, holds sustained high GPU or CPU
    use (`game.detect_load`; `game.load_gpu_pct`, `game.load_cpu_pct` over `game.load_window_seconds`; process
    names on `game.load_ignore` and `game.fullscreen_ignore` never count). This is what the machine is doing,
    so an idle launcher window, full screen or not, is not play. The state file names the process and the
    reading ("load: examplegame (GPU 78% for 90 s)");
  - full screen and launcher: the foreground window covers its whole monitor, or a launcher on `game.launchers`
    reports a running game (Steam's running-app value is built in). These count on their own only with
    `game.window_alone_counts` (off by default): a window alone is never enough, and `game.fullscreen_ignore`
    stays as the list those two sources skip when the setting is on.
Game mode stays on `game.linger_minutes` after a source last saw play, so a loading screen or a quick switch to
the desktop does not let every held window job start at once. On entering game mode the memory watch also
unloads the models a local Ollama-style server holds on the GPU (`game.unload_models`, `game.model_server`;
quiet when no server runs), and checks again on every reading while play lasts, unloading any model that came
back and naming the process that asked for it where it can be found. The result is kept in ram/game-state.json
(GNOMONKIT_HOME moves it), which readers without these probes (the board, `dispatch.py list`) read.

FAILURE DIRECTION. Every probe that fails reports nothing, so a broken probe reads as "not playing": the guard
then lets the command through and the queue runs the job, rather than holding work for ever on a reading that
cannot be had. Off Windows the full-screen and launcher probes report nothing; manual and the games list work.

A WINDOW-SHOWING command is one that starts a launch in WINDOW_LAUNCHES (a game engine, an app run to a desktop
device, a headed browser, an emulator; each with its own no-window flags), names words from
`game.window_commands`, or a project recipe's `match`, unless it carries a hidden-run mark (--headless,
-WindowStyle Hidden). On Windows the queue runs such jobs on the agents' hidden desktop (_hiddendesk.py), so game
mode does not hold them there; the recipes below are for where there is no hidden desktop. A project's recipes live in
.claude/gnomonkit-hidden-runs.json, committed with the project:

    {"recipes": [{"match": "example-tool drive", "hidden": "example-tool drive --headless"},
                 {"match": "example-app.exe", "start": "minimized"}]}

`hidden` replaces the matched words, so the job runs without a window; `start: minimized` starts the process
minimized and not activated (argv commands only). With `game.window_jobs = hidden`, the queue runs a window job
that way during play; with `wait` (the default), or with no recipe, the job waits until play ends.
Standard library only; nothing here starts a window or a game, and tests pass a fake probe.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time

from . import _common as C

STATE_FILE = "game-state.json"
RECIPE_FILE = os.path.join(".claude", "gnomonkit-hidden-runs.json")
WRITE_EVERY_S = 30                # an unchanged state is rewritten at most this often (it carries the time)
HIDDEN_MARKS = ("--headless", "-windowstyle hidden", "--no-window", "-no-window")
SHELL_CLASSES = ("progman", "workerw", "shell_traywnd", "shell_secondarytraywnd")
QUNS_FULLSCREEN = (3, 4)          # SHQueryUserNotificationState: a full-screen Direct3D app, presentation mode
LOAD_EVERY_S = 15                 # at most one load sample this often
LOAD_CPU_SPAN_S = 1.0             # CPU use is the change in a process's CPU time over this span
QUEUE_ROUTE = re.compile(r"\bqueue(?:\.py)?[\"']?\s+[\"']?(?:run|rerun)\b", re.I)


# ---- settings ------------------------------------------------------------------------------------------
def _list(key: str) -> list:
    raw = C.setting(key)[0]
    items = raw if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip() for x in items if str(x).strip()]


def _num(key: str) -> float:
    try:
        v = float(C.setting(key)[0])
    except (TypeError, ValueError):
        v = float(C.SCHEMA_BY_KEY[key].default or 0)
    return v if v == v and v >= 0 and v != float("inf") else float(C.SCHEMA_BY_KEY[key].default or 0)


def _bool(key: str) -> bool:
    raw = C.setting(key)[0]
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


def _names(items) -> list:
    return [str(n).strip().lower().removesuffix(".exe") for n in items if str(n).strip()]


def settings() -> dict:
    mode = str(C.setting("game.window_jobs")[0] or "wait").strip().lower()
    return {"detect_fullscreen": _bool("game.detect_fullscreen"),
            "fullscreen_ignore": _names(_list("game.fullscreen_ignore")),
            "launchers": _names(_list("game.launchers")),
            "linger": _num("game.linger_minutes") * 60,
            "window_jobs": mode if mode in ("wait", "hidden") else "wait",
            "memory_share": _num("game.memory_share_pct"), "heavy_slots": int(_num("game.heavy_slots")),
            "window_kinds": [k.lower() for k in _list("game.window_kinds")],
            "window_commands": _list("game.window_commands"), "gpu_commands": _list("game.gpu_commands"),
            "report": _num("game.report_hours") * 3600,
            "game_processes": _names(_list("ram.game_processes")),
            "detect_libraries": _bool("game.detect_libraries"),
            "library_roots": _list("game.library_roots"),
            "detect_load": _bool("game.detect_load"), "window_alone": _bool("game.window_alone_counts"),
            "load_gpu": _num("game.load_gpu_pct"), "load_cpu": _num("game.load_cpu_pct"),
            "load_window": _num("game.load_window_seconds"), "load_ignore": _names(_list("game.load_ignore")),
            "unload_models": _bool("game.unload_models"),
            "model_server": str(C.setting("game.model_server")[0] or "").strip()}


def defaults() -> dict:
    """The settings as shipped, for callers (and tests) that have no profile."""
    d = {s.key: s.default for s in C.SCHEMA if s.key.startswith("game.") or s.key == "ram.game_processes"}
    return {"detect_fullscreen": bool(d["game.detect_fullscreen"]),
            "fullscreen_ignore": _names(d["game.fullscreen_ignore"]), "launchers": _names(d["game.launchers"]),
            "linger": float(d["game.linger_minutes"]) * 60, "window_jobs": d["game.window_jobs"],
            "memory_share": float(d["game.memory_share_pct"]), "heavy_slots": int(d["game.heavy_slots"]),
            "window_kinds": list(d["game.window_kinds"]),
            "window_commands": list(d["game.window_commands"]), "gpu_commands": list(d["game.gpu_commands"]),
            "report": float(d["game.report_hours"]) * 3600,
            "game_processes": _names(d["ram.game_processes"]),
            "detect_libraries": bool(d["game.detect_libraries"]), "library_roots": list(d["game.library_roots"]),
            "detect_load": bool(d["game.detect_load"]), "window_alone": bool(d["game.window_alone_counts"]),
            "load_gpu": float(d["game.load_gpu_pct"]), "load_cpu": float(d["game.load_cpu_pct"]),
            "load_window": float(d["game.load_window_seconds"]), "load_ignore": _names(d["game.load_ignore"]),
            "unload_models": bool(d["game.unload_models"]), "model_server": str(d["game.model_server"] or "")}


# ---- where the state lives -----------------------------------------------------------------------------
def state_path() -> str:
    return os.path.join(C.gnomonkit_home(), "ram", STATE_FILE)


def _read(path: str):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def read_state() -> dict:
    return _read(state_path()) or {}


def _write(rec: dict) -> None:
    try:
        C.atomic_write(state_path(), json.dumps(rec, indent=1), mode=0o644)
    except OSError:
        pass                      # an unwritable state costs the linger and the board line, never the caller


# ---- the probes (Windows; each replaced in tests) ------------------------------------------------------
def probes_off() -> bool:
    """GNOMONKIT_GAME_PROBE=off silences the live probes (the test suite sets it, so no test reads the desktop);
    the hand switch and a given process list still work."""
    return (os.environ.get("GNOMONKIT_GAME_PROBE") or "").strip().lower() in ("off", "0", "none", "false")


class Probe:
    """Live reads of the desktop. Each returns None (or []) when it cannot tell; none of them raises."""

    def foreground(self):
        """{"name", "fullscreen", "quns"} for the foreground window, or None."""
        if os.name != "nt" or probes_off():
            return None
        try:
            return _foreground()
        except Exception:  # noqa: BLE001 - no reading is "not playing", never an error
            return None

    def launcher(self, names: list) -> str:
        """"steam" when a listed launcher reports a running game, else ""."""
        if os.name != "nt" or "steam" not in names or probes_off():
            return ""
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                v, _ = winreg.QueryValueEx(k, "RunningAppID")
            return "steam" if int(v or 0) else ""
        except (OSError, ValueError, TypeError, ImportError):
            return ""

    def library_roots(self, extra=()) -> list:
        """The game library folders the installed launchers keep, plus `game.library_roots`; [] when none."""
        roots = list(extra or [])
        if probes_off():
            return roots
        try:
            roots += steam_roots(_steam_path())
            roots += epic_roots(os.path.join(os.environ.get("PROGRAMDATA") or r"C:\ProgramData", "Epic",
                                             "EpicGamesLauncher", "Data", "Manifests"))
            roots += xbox_roots(_drives())
        except Exception:  # noqa: BLE001 - a library that cannot be read adds nothing
            pass
        return roots

    def process_paths(self) -> list:
        """Full image paths of the running processes; [] when they cannot be read."""
        if os.name != "nt" or probes_off():
            return []
        try:
            return _process_paths_nt()
        except Exception:  # noqa: BLE001
            return []

    def unload_models(self, server: str) -> list:
        """Unload every model the local model server holds on the GPU; the names unloaded ([] when none or no
        server)."""
        if probes_off():
            return []
        return unload_models(server)

    def loaded_models(self, server: str):
        """The models the local model server holds ([{"name", "vram"}]), or None when it cannot tell."""
        if probes_off():
            return None
        return loaded_models(server)

    def model_clients(self, server: str) -> list:
        """Names of the processes connected to the model server now (who asked for a model); [] when unknown."""
        if probes_off():
            return []
        try:
            return model_clients(server)
        except Exception:  # noqa: BLE001 - naming the asker is a courtesy
            return []

    def load(self, cfg: dict):
        """The eligible process under the highest load now: {"name", "cpu", "gpu"} (percent; name "" when none is
        eligible), or None when the load cannot be read. Eligible: the foreground process or one installed under a
        game library, never one on the ignore lists. Takes about a second (CPU use is a time difference)."""
        if os.name != "nt" or probes_off():
            return None
        try:
            return _load_nt(cfg, self)
        except Exception:  # noqa: BLE001 - no reading is "not playing"
            return None

    def process_names(self) -> list:
        """Lower-case process names without .exe; [] when they cannot be read."""
        if probes_off():
            return []
        try:
            if os.name == "nt":
                return _process_names_nt()
            r = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=10,
                               stdin=subprocess.DEVNULL)
            return _names(os.path.basename(x) for x in (r.stdout or "").splitlines())
        except Exception:  # noqa: BLE001
            return []


def _foreground():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MONITORINFO))
    quns = None
    try:
        q = ctypes.c_int()
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(q)) == 0:
            quns = int(q.value)
    except Exception:  # noqa: BLE001
        pass
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {"name": "", "fullscreen": False, "quns": quns, "pid": 0}
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    name = ""
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    h = k32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            size = wintypes.DWORD(1024)
            path = ctypes.create_unicode_buffer(1024)
            if k32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                name = os.path.basename(path.value)
        finally:
            k32.CloseHandle(h)
    if buf.value.lower() in SHELL_CLASSES:
        return {"name": name, "fullscreen": False, "quns": quns, "pid": pid.value}
    rect, mi = wintypes.RECT(), MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    mon = user32.MonitorFromWindow(hwnd, 2)                 # MONITOR_DEFAULTTONEAREST
    if not (user32.GetWindowRect(hwnd, ctypes.byref(rect)) and mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi))):
        return {"name": name, "fullscreen": False, "quns": quns, "pid": pid.value}
    m = mi.rcMonitor
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = ctypes.c_long
    style = user32.GetWindowLongW(hwnd, -16)                # GWL_STYLE
    full = covers_screen((rect.left, rect.top, rect.right, rect.bottom), (m.left, m.top, m.right, m.bottom), style)
    return {"name": name, "fullscreen": bool(full), "quns": quns, "pid": pid.value}


WS_CAPTION = 0x00C00000


def covers_screen(rect, monitor, style: int = 0) -> bool:
    """Whether a window at `rect` (left, top, right, bottom) fills `monitor` as a full-screen app does. A window
    with a title bar never counts: a maximized window also reaches past every edge of a monitor that shows no
    taskbar, and it is ordinary work, not play."""
    if (int(style or 0) & WS_CAPTION) == WS_CAPTION:
        return False
    return rect[0] <= monitor[0] and rect[1] <= monitor[1] and rect[2] >= monitor[2] and rect[3] >= monitor[3]


def _process_names_nt() -> list:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PE))
    k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PE))
    snap = k32.CreateToolhelp32Snapshot(2, 0)                # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    out = []
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(PE)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append(e.szExeFile)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return _names(out)


def _process_paths_nt() -> list:
    return list(_process_table_nt().values())


def _process_table_nt() -> dict:
    """{pid: full image path} of the processes whose path can be read."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    pids = (wintypes.DWORD * 4096)()
    got = wintypes.DWORD()
    if not psapi.EnumProcesses(ctypes.byref(pids), ctypes.sizeof(pids), ctypes.byref(got)):
        return {}
    out = {}
    buf = ctypes.create_unicode_buffer(1024)
    for pid in pids[:got.value // ctypes.sizeof(wintypes.DWORD)]:
        h = k32.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue
        try:
            size = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                out[int(pid)] = buf.value
        finally:
            k32.CloseHandle(h)
    return out


# ---- load: what the machine is doing -------------------------------------------------------------------
def _cpu_times_nt(pids) -> dict:
    """{pid: CPU time in 100 ns units (kernel + user)} for the pids that can be read."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    out = {}
    for pid in pids:
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        try:
            ft = [wintypes.FILETIME() for _ in range(4)]
            if k32.GetProcessTimes(h, *[ctypes.byref(x) for x in ft]):
                out[pid] = sum((x.dwHighDateTime << 32) | x.dwLowDateTime for x in ft[2:])
        finally:
            k32.CloseHandle(h)
    return out


_GPU_PID = re.compile(r"pid_(\d+)_")


def gpu_by_pid(text: str) -> dict:
    """{pid: highest engine use in percent} from `typeperf "\\GPU Engine(*)\\Utilization Percentage" -sc 1` output."""
    import csv
    rows = [r for r in csv.reader(l for l in str(text or "").splitlines() if l.startswith('"')) if r]
    if len(rows) < 2:
        return {}
    out: dict = {}
    for head, val in zip(rows[0][1:], rows[1][1:]):
        m = _GPU_PID.search(head)
        try:
            v = float(val)
        except (TypeError, ValueError):
            continue
        if m:
            pid = int(m.group(1))
            out[pid] = max(out.get(pid, 0.0), v)
    return out


def _gpu_by_pid_nt() -> dict:
    r = subprocess.run(["typeperf", r"\GPU Engine(*)\Utilization Percentage", "-sc", "1"], capture_output=True,
                       text=True, timeout=8, stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return gpu_by_pid(r.stdout)


def eligible(table: dict, fg_pid: int, roots, cfg: dict) -> dict:
    """{pid: name} of the processes whose load may count as play: the foreground one, or one installed under a game
    library root, never a name on `game.load_ignore` or `game.fullscreen_ignore` (browsers showing video, local model
    runtimes, the agents' own tools, launcher helpers). `table` is {pid: image path}."""
    skip = set(cfg.get("load_ignore") or []) | set(cfg.get("fullscreen_ignore") or [])
    elig = {}
    for pid, path in table.items():
        name = _names([os.path.basename(str(path))])
        if not name or name[0] in skip or name[0].endswith("webhelper"):
            continue
        if pid == fg_pid or (roots and library_hit([path], roots)):
            elig[pid] = name[0]
    return elig


def best_load(elig: dict, cpu_before: dict, cpu_after: dict, gpu: dict, cores: int, span: float, cfg: dict) -> dict:
    """The one eligible process nearest its threshold: {"name", "cpu", "gpu"} in percent (the whole machine's CPU,
    one engine's GPU). The load comes from one process, never the total."""
    gthr, cthr = float(cfg.get("load_gpu") or 0), float(cfg.get("load_cpu") or 0)
    best, top = {"name": "", "cpu": 0.0, "gpu": 0.0}, -1.0
    for pid, name in elig.items():
        cpu = max(0.0, (cpu_after.get(pid, 0) - cpu_before.get(pid, 0)) / (span * 1e7) / max(cores, 1) * 100)
        g = float(gpu.get(pid, 0.0))
        score = max(g / gthr if gthr > 0 else 0.0, cpu / cthr if cthr > 0 else 0.0)
        if score > top:
            top, best = score, {"name": name, "cpu": round(cpu, 1), "gpu": round(g, 1)}
    return best


def _load_nt(cfg: dict, probe) -> dict:
    fg = probe.foreground() or {}
    roots = probe.library_roots(cfg.get("library_roots") or []) if cfg.get("detect_libraries", True) else []
    elig = eligible(_process_table_nt(), int(fg.get("pid") or 0), roots, cfg)
    if not elig:
        return {"name": "", "cpu": 0.0, "gpu": 0.0}
    before = _cpu_times_nt(list(elig))
    time.sleep(LOAD_CPU_SPAN_S)
    after = _cpu_times_nt(list(elig))
    try:
        gpu = _gpu_by_pid_nt()
    except (OSError, subprocess.SubprocessError):
        gpu = {}
    return best_load(elig, before, after, gpu, os.cpu_count() or 1, LOAD_CPU_SPAN_S, cfg)


def sustained(samples, cfg: dict, now: float) -> str:
    """"name (GPU 78% for 90 s)" when one process held the load across the window (the trailing samples all above
    a threshold, same process, at least two, spanning most of `game.load_window_seconds`, the last one recent), else "".
    A loading-screen dip is the linger's job, not this one's."""
    win = float(cfg.get("load_window") or 0)
    gthr, cthr = float(cfg.get("load_gpu") or 0), float(cfg.get("load_cpu") or 0)
    if win <= 0 or not isinstance(samples, list):
        return ""

    def hot(x):
        return isinstance(x, dict) and x.get("name") and (
            (gthr > 0 and float(x.get("gpu") or 0) >= gthr) or (cthr > 0 and float(x.get("cpu") or 0) >= cthr))

    run = []
    for x in reversed(samples):
        if not hot(x) or (run and x["name"] != run[-1]["name"]):
            break
        run.append(x)
    run.reverse()
    if len(run) < 2 or now - float(run[-1]["t"]) > 3 * LOAD_EVERY_S:
        return ""
    span = float(run[-1]["t"]) - float(run[0]["t"])
    if span < win * 0.9:
        return ""
    gpu = sum(float(x.get("gpu") or 0) for x in run) / len(run)
    cpu = sum(float(x.get("cpu") or 0) for x in run) / len(run)
    use_gpu = gthr > 0 and gpu / gthr >= (cpu / cthr if cthr > 0 else 0)
    return "%s (%s %d%% for %d s)" % (run[0]["name"], "GPU" if use_gpu else "CPU", round(gpu if use_gpu else cpu),
                                      round(span))


# ---- game libraries: where the installed launchers put their games ------------------------------------
_VDF_PATH = re.compile(r'"path"\s+"((?:[^"\\]|\\.)*)"', re.I)


def _steam_path() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            v, _ = winreg.QueryValueEx(k, "SteamPath")
        return str(v or "")
    except (OSError, ImportError):
        return ""


def _drives() -> list:
    if os.name != "nt":
        return []
    return ["%s:\\" % chr(c) for c in range(ord("C"), ord("Z") + 1) if os.path.isdir("%s:\\" % chr(c))]


def steam_roots(steam_path: str) -> list:
    """Each Steam library's games folder (steamapps/common), read from steamapps/libraryfolders.vdf."""
    if not steam_path:
        return []
    libs = [steam_path]
    try:
        with open(os.path.join(steam_path, "steamapps", "libraryfolders.vdf"), encoding="utf-8",
                  errors="replace") as fh:
            libs += [m.group(1).replace("\\\\", "\\") for m in _VDF_PATH.finditer(fh.read())]
    except OSError:
        pass
    out = []
    for lib in libs:
        p = os.path.join(lib, "steamapps", "common")
        if p not in out:
            out.append(p)
    return out


def epic_roots(manifest_dir: str) -> list:
    """Each installed Epic game's folder, read from the launcher's *.item manifests (InstallLocation)."""
    out = []
    try:
        names = sorted(os.listdir(manifest_dir))
    except OSError:
        return out
    for n in names:
        if not n.lower().endswith(".item"):
            continue
        d = _read(os.path.join(manifest_dir, n))
        loc = str((d or {}).get("InstallLocation") or "").strip()
        if loc and loc not in out:
            out.append(loc)
    return out


def xbox_roots(drives) -> list:
    """Each drive's Xbox app games folder, named by the drive's .GamingRoot file (a 'RGBX' header, a count,
    then UTF-16 folder names relative to the drive)."""
    out = []
    for drive in drives or []:
        try:
            with open(os.path.join(drive, ".GamingRoot"), "rb") as fh:
                raw = fh.read(4096)
        except OSError:
            continue
        if raw[:4] != b"RGBX":
            continue
        for part in raw[8:].decode("utf-16-le", errors="ignore").split("\x00"):
            part = part.strip().strip("\\/")
            if part:
                out.append(os.path.join(drive, part))
    return out


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(str(p))).rstrip("\\/")


def library_hit(paths, roots, ignore=()) -> str:
    """The name of the first running program installed under a game library root, else ""."""
    rs = [_norm(r) for r in roots or [] if str(r).strip()]
    if not rs:
        return ""
    skip = set(ignore or [])
    for p in paths or []:
        np_ = _norm(p)
        if any(np_.startswith(r + os.sep) for r in rs):
            name = _names([os.path.basename(str(p))])
            if name and name[0] not in skip:
                return name[0]
    return ""


# ---- local models: free the GPU on entering game mode --------------------------------------------------
def _http(server: str, path: str, body=None, timeout: float = 3.0):
    import urllib.request
    url = server.rstrip("/") + path
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # a local server, never a proxy
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def on_gpu(m) -> bool:
    """A model entry from /api/ps holds GPU memory: its size_vram is above 0, or the server does not say."""
    try:
        return float(m.get("vram")) > 0
    except (TypeError, ValueError):
        return True


def loaded_models(server: str):
    """[{"name", "vram"}] for every model an Ollama-style server holds (GET /api/ps; vram None when it does not
    say), or None when no server is set or none answers. Never raises."""
    if not str(server or "").strip():
        return None
    try:
        held = _http(server, "/api/ps").get("models") or []
    except Exception:  # noqa: BLE001 - no server running is the usual case
        return None
    out = []
    for m in held if isinstance(held, list) else []:
        if not isinstance(m, dict):
            continue
        name = str(m.get("model") or m.get("name") or "").strip()
        if name:
            out.append({"name": name, "vram": m.get("size_vram")})
    return out


def unload_models(server: str, held=None) -> list:
    """Ask an Ollama-style server which models it holds (GET /api/ps) and unload each one on the GPU (POST
    /api/generate with keep_alive 0; a model the `cpu` mode runs with no GPU memory stays). Quiet when no server
    answers: returns the names unloaded, [] on any failure. `held` is a listing already read."""
    held = loaded_models(server) if held is None else held
    done = []
    for m in held or []:
        if not on_gpu(m):
            continue
        try:
            _http(server, "/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=15.0)
            done.append(m["name"])
        except Exception:  # noqa: BLE001
            continue
    return done


def clients_from_netstat(text: str, port: int) -> list:
    """PIDs whose TCP connection goes to `port` on this machine (the client side), from `netstat -ano` output."""
    pids = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        host, _, rport = parts[2].rpartition(":")
        if rport != str(port) or host.strip("[]") not in ("127.0.0.1", "::1", "localhost"):
            continue
        try:
            pid = int(parts[-1])
        except ValueError:
            continue
        if pid and pid != os.getpid() and pid not in pids:
            pids.append(pid)
    return pids


def model_clients(server: str) -> list:
    """The process names connected to the local model server now, best effort (Windows: netstat); [] else."""
    if os.name != "nt" or not str(server or "").strip():
        return []
    from urllib.parse import urlparse
    port = urlparse(server).port or 80
    r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=10,
                       stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    pids = clients_from_netstat(r.stdout or "", port)
    if not pids:
        return []
    table = _process_table_nt()
    return sorted({os.path.splitext(os.path.basename(table.get(p) or "pid %d" % p))[0] for p in pids})


MODEL_EVENTS_KEEP = 10


def _look(probe, server: str):
    """The probe's /api/ps listing, or None when it cannot list or the server does not answer."""
    look = getattr(probe, "loaded_models", None)
    if look is None:
        return None
    try:
        return look(server)
    except Exception:  # noqa: BLE001
        return None


def free_gpu(probe, server: str, first: bool, now: float, prev_left=None) -> dict:
    """One check of the local model server during play: every model on the GPU is unloaded, naming the processes
    connected to the server when there are any, and /api/ps is read again afterwards. Returns the state fields:
    models_checked (when a /api/ps read answered, else None), models_left (on the GPU at the read after the
    unload; None when no read answered), server_answered, unloaded_now, and model_event ({"time", "kind": "game
    start" | "came back" | "still loaded", "models", "by", "left"}) when anything was unloaded or failed to unload.
    `prev_left` is what the last check left on the GPU: unloading it again is "still loaded", not "came back"."""
    out = {"models_checked": None, "models_left": None, "server_answered": None, "model_event": None,
           "unloaded_now": []}
    if not str(server or "").strip():
        return out
    can_list = getattr(probe, "loaded_models", None) is not None
    gpu = None                                     # None: this probe cannot list, so the unload reads /api/ps
    if can_list:
        held = _look(probe, server)
        out["server_answered"] = held is not None
        if held is None:
            return out                             # no answer is no reading: nothing is claimed either way
        gpu = [m for m in held if on_gpu(m)]
        if not gpu:
            out.update(models_checked=now, models_left=[])
            return out
    by = []
    if gpu:
        try:
            by = list(getattr(probe, "model_clients", lambda s: [])(server) or [])
        except Exception:  # noqa: BLE001
            by = []
    try:
        done = list(probe.unload_models(server) or [])
    except Exception:  # noqa: BLE001 - a failed unload never changes the reading
        done = []
    left = None
    if can_list:
        after = _look(probe, server)               # what the server holds now, not what the unload said
        if after is not None:
            left = [m["name"] for m in after if on_gpu(m)]
            out.update(models_checked=now, server_answered=True)
    out.update(models_left=left, unloaded_now=done)
    if done or left:
        if first:
            kind = "game start"
        elif done and set(done) <= set(prev_left or []):
            kind = "still loaded"
        else:
            kind = "came back"
        out["model_event"] = {"time": now, "kind": kind, "models": done, "by": by, "left": left or []}
    return out


# ---- the decision (pure, given the readings) -----------------------------------------------------------
def source_now(cfg: dict, probe, manual=None, now: float | None = None, procs=None, samples=None) -> str:
    """The source that sees play now ("" for none): manual, games list, full screen or launcher. `procs`
    (process names, or ram.processes() dicts) replaces the probe's listing for the games list."""
    now = time.time() if now is None else now
    if isinstance(manual, dict) and manual.get("on"):
        until = manual.get("until")
        try:
            if not until or float(until) > now:
                return "manual"
        except (TypeError, ValueError):
            return "manual"
    games = set(cfg.get("game_processes") or [])
    if games:
        if procs is None:
            names = probe.process_names()
        else:
            names = _names((p.get("name") if isinstance(p, dict) else p) or "" for p in procs)
        hit = sorted(games.intersection(names))
        if hit:
            return "games list: %s" % hit[0]
    if cfg.get("detect_libraries", True) and hasattr(probe, "library_roots"):
        roots = probe.library_roots(cfg.get("library_roots") or [])
        if roots:
            hit = library_hit(probe.process_paths(), roots, cfg.get("fullscreen_ignore") or [])
            if hit:
                return "game library: %s" % hit
    if cfg.get("detect_load", True):
        hit = sustained(samples, cfg, now)
        if hit:
            return "load: %s" % hit
    if cfg.get("detect_fullscreen", True) and cfg.get("window_alone", False):
        fg = probe.foreground()
        if isinstance(fg, dict):
            name = _names([fg.get("name") or ""])
            name = name[0] if name else ""
            # A launcher's own helper window (a store client's embedded browser, an overlay) is not a game: the
            # ignore list names the known ones, and any web helper process is one whatever the launcher.
            ignored = name in set(cfg.get("fullscreen_ignore") or []) or name.endswith("webhelper")
            if fg.get("fullscreen") and not ignored:
                return "full screen: %s" % (name or "the foreground app")
            if fg.get("quns") in QUNS_FULLSCREEN and not ignored:
                return "full screen: %s" % (name or "a full-screen app")
    who = probe.launcher(cfg.get("launchers") or []) if cfg.get("window_alone", False) else ""
    if who:
        return "launcher: %s" % who
    return ""


SAMPLES_MAX = 40                  # the state file keeps at most this many load samples
_sleep = time.sleep               # tests replace it, so a burst takes no real time


def _hot(x, cfg: dict) -> bool:
    gthr, cthr = float(cfg.get("load_gpu") or 0), float(cfg.get("load_cpu") or 0)
    return bool(isinstance(x, dict) and x.get("name") and (
        (gthr > 0 and float(x.get("gpu") or 0) >= gthr) or (cthr > 0 and float(x.get("cpu") or 0) >= cthr)))


def _read_one(cfg: dict, probe, t: float):
    try:
        got = probe.load(cfg)
    except Exception:  # noqa: BLE001 - no reading is "not playing"
        got = None
    if not isinstance(got, dict):
        return None
    return {"t": t, "name": str(got.get("name") or ""), "cpu": float(got.get("cpu") or 0),
            "gpu": float(got.get("gpu") or 0)}


def take_sample(cfg: dict, probe, prev, now: float, mode: str = "one") -> list:
    """The load samples kept in the state file: the old ones inside twice the window, plus new ones by `mode`:
    "none" reads the state only (the guard and the queue, which evaluate irregularly and must stay quick); "one"
    adds a sample when the last is `LOAD_EVERY_S` old; "burst" (the memory watch, which runs every few minutes)
    adds one and, while it is hot, keeps sampling every `LOAD_EVERY_S` until the window is covered, so one pass
    can tell sustained load from a spike and an idle machine costs a single sample. A probe without a load
    reading adds none, so nothing counts as load."""
    win = float(cfg.get("load_window") or 0)
    keep = [x for x in (prev if isinstance(prev, list) else [])
            if isinstance(x, dict) and isinstance(x.get("t"), (int, float)) and 0 <= now - x["t"] <= 2 * win + 60]
    if mode == "none" or not cfg.get("detect_load", True) or not hasattr(probe, "load"):
        return keep
    if keep and now - keep[-1]["t"] < LOAD_EVERY_S:
        return keep
    t = now
    while True:
        x = _read_one(cfg, probe, t)
        if x is None:
            break
        keep.append(x)
        if mode != "burst" or not _hot(x, cfg):
            break
        run_from = len(keep) - 1
        while run_from > 0 and _hot(keep[run_from - 1], cfg) and keep[run_from - 1]["name"] == x["name"]:
            run_from -= 1
        if x["t"] - keep[run_from]["t"] >= win * 0.9:
            break
        _sleep(LOAD_EVERY_S)
        t += LOAD_EVERY_S
    return keep[-SAMPLES_MAX:]


def evaluate(cfg: dict | None = None, probe=None, now: float | None = None, procs=None, write: bool = True,
             unload: bool = False, sample: str = "none") -> dict:
    """Game mode now: {"on", "source", "since", "last_seen", "linger_until", "ended", "time"}. Reads the probes,
    applies the linger and keeps the result in ram/game-state.json. Never raises: any failure is "off".
    With `unload` (the memory watch, and the hand switch), every pass during play reads the local model server's
    /api/ps and unloads any model on the GPU (`game.unload_models`, free_gpu): the first pass of a spell frees what
    was loaded before play, later ones unload a model that came back and name who asked for it (#855). `sample` says how the load is
    read (see take_sample): the default only reads what the memory watch kept, so the guard and the queue never
    pay for a reading."""
    now = time.time() if now is None else now
    try:
        cfg = cfg or settings()
        probe = probe or Probe()
        prev = read_state()
        manual = _read(os.path.join(C.gnomonkit_home(), "ram", "game.json"))
        samples = take_sample(cfg, probe, prev.get("load_samples"), now, sample)
        if samples and samples[-1]["t"] > now:
            now = samples[-1]["t"]            # a burst took time: the reading is as of its last sample
        src = source_now(cfg, probe, manual, now, procs, samples)
    except Exception as e:  # noqa: BLE001 - "not playing", see FAILURE DIRECTION
        return {"on": False, "source": "", "error": e.__class__.__name__, "time": now}
    linger = float(cfg.get("linger") or 0)
    was_on = bool(prev.get("on"))
    rec = {"time": now, "since": prev.get("since") if was_on else None, "ended": prev.get("ended"),
           "last_seen": prev.get("last_seen"), "seen_source": prev.get("seen_source"),
           "report": float(cfg.get("report") or 0),      # for the interjector's readers, which read no settings
           "heavy_slots": int(cfg.get("heavy_slots") or 0),
           "unloaded_for": prev.get("unloaded_for") if was_on else None, "unloaded": prev.get("unloaded"),
           "models_checked": prev.get("models_checked") if was_on else None,
           "models_left": prev.get("models_left") if was_on else None,
           "server_answered": prev.get("server_answered") if was_on else None,
           "model_events": prev.get("model_events") or [],
           "load_samples": samples}
    if src:
        rec.update(on=True, source=src, last_seen=now, seen_source=src, since=rec["since"] or now,
                   linger_until=now + linger)
    else:
        try:
            seen = float(prev.get("last_seen") or 0)
        except (TypeError, ValueError):
            seen = 0.0
        if was_on and seen and now - seen < linger:
            rec.update(on=True, source="lingering after %s" % (prev.get("seen_source") or "play"),
                       linger_until=seen + linger)
        else:
            rec.update(on=False, source="", linger_until=None)
            if was_on:
                rec["ended"] = now
    event = None
    if unload and write and rec["on"] and cfg.get("unload_models", True):
        first = rec["unloaded_for"] != rec["since"]
        got = free_gpu(probe, cfg.get("model_server") or "", first, now,
                       prev_left=None if first else rec.get("models_left"))
        rec.update(models_checked=got["models_checked"], models_left=got["models_left"],
                   server_answered=got["server_answered"])
        if first:
            rec["unloaded"] = got["unloaded_now"]
            rec["unloaded_for"] = rec["since"]
        event = got["model_event"]
        if event:
            rec["model_events"] = (list(rec.get("model_events") or []) + [event])[-MODEL_EVENTS_KEEP:]
    changed = (rec["on"], rec["source"], rec["unloaded_for"], rec.get("models_left"), bool(event)) != (
        was_on, prev.get("source") or "", prev.get("unloaded_for"), prev.get("models_left"), False)
    if samples != (prev.get("load_samples") or []):
        changed = True                    # a new load sample is kept, or the next pass would lose its history
    try:
        due = now - float(prev.get("time") or 0) >= WRITE_EVERY_S
    except (TypeError, ValueError):
        due = True
    if write and (changed or due):
        _write(rec)
    if event:
        rec = dict(rec, model_event=event)      # this pass's unload, for the memory watch's log; not kept
    return rec


def end_now(now: float | None = None) -> None:
    """`ramwatch game off`: play ended now, with no linger."""
    now = time.time() if now is None else now
    prev = read_state()
    try:
        report = float(settings().get("report") or 0)
    except Exception:  # noqa: BLE001
        report = float(prev.get("report") or 0)
    _write({"time": now, "on": False, "source": "", "since": None, "linger_until": None, "last_seen": None,
            "seen_source": prev.get("seen_source"), "ended": now if prev.get("on") else prev.get("ended"),
            "report": report})


def is_on(cfg: dict | None = None, probe=None, now: float | None = None) -> bool:
    return bool(evaluate(cfg, probe, now).get("on"))


def describe(rec: dict, now: float | None = None) -> str:
    """One line: "on (full screen: examplegame) for 12 min" / "off" / "off (play ended 3 min ago)"."""
    now = time.time() if now is None else now
    if not isinstance(rec, dict):
        return "off"
    if rec.get("on"):
        out = "on (%s)" % rec.get("source")
        if rec.get("since"):
            out += " for %d min" % ((now - float(rec["since"])) // 60)
        if str(rec.get("source") or "").startswith("lingering") and rec.get("linger_until"):
            out += ", ends in %d min unless play is seen again" % max(0, (float(rec["linger_until"]) - now) // 60 + 1)
        return out
    if rec.get("ended"):
        return "off (play ended %d min ago)" % ((now - float(rec["ended"])) // 60)
    return "off"


# ---- recipes and window-showing commands ---------------------------------------------------------------
def project_root(cwd: str | None) -> str | None:
    """The nearest folder at or above `cwd` with a recipe file or a .git entry, or None."""
    d = os.path.abspath(cwd or os.getcwd())
    for _ in range(40):
        if os.path.isfile(os.path.join(d, RECIPE_FILE)) or os.path.exists(os.path.join(d, ".git")):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up
    return None


def recipes(cwd: str | None) -> list:
    """The project's recipes, each {"match", "hidden"?, "start"?}; [] when there are none or the file is bad."""
    root = project_root(cwd)
    data = _read(os.path.join(root, RECIPE_FILE)) if root else None
    out = []
    for r in (data or {}).get("recipes") or []:
        if not isinstance(r, dict) or not str(r.get("match") or "").strip():
            continue
        rec = {"match": str(r["match"]).strip()}
        if isinstance(r.get("hidden"), str) and r["hidden"].strip():
            rec["hidden"] = r["hidden"].strip()
        if str(r.get("start") or "").strip().lower() == "minimized":
            rec["start"] = "minimized"
        out.append(rec)
    return out


def _pattern(words: str):
    return re.compile(r"(?<![\w.-])" + re.escape(words.strip()) + r"(?![\w-])", re.I)


def _hidden_marked(text: str) -> bool:
    low = re.sub(r"\s+", " ", text.lower())
    return any(m in low for m in HIDDEN_MARKS)


# Launches that open a window, by the program a simple command starts: (what it is, the program pattern, the
# flags that make it run without one). Matched against the program a command really starts (its file name, after
# environment assignments and runners such as npx, cmd /c, sudo, timeout, start), never against text inside a
# quoted argument, a here-document or a -m message, so a program name merely mentioned does not count. A listed
# flag among the command's arguments makes it no window, and so does an information flag (INFO_FLAGS). To add one
# here, add a row and a synthetic case to tests/test_hidden_desktop.py; a project adds its own with a recipe that
# has only a `match`.
HANDOFF = "opens a link or document"
WINDOW_LAUNCHES = (
    ("game engine run", r"godot[\w.-]*", ("--headless",)),
    ("game engine run", r"unity(?:[\w.-]*editor)?", ("-batchmode", "-nographics")),
    ("game engine run", r"unrealeditor[\w-]*|ue4editor[\w-]*", ("-nullrhi",)),
    ("app run", r"flutter\s+(?:run|drive)", ("-d web-server", "--device-id=web-server", "-d flutter-tester")),
    ("browser automation", r"cypress\s+open|playwright\s+(?:codegen|open)", ()),
    ("headed browser", r"chrome|google-chrome[\w-]*|chromium[\w-]*|msedge|firefox|brave", ("--headless", "-headless")),
    ("emulator start", r"emulator", ("-no-window",)),
    ("desktop app run", r"electron|tauri\s+dev", ()),
    (HANDOFF, r"explorer|xdg-open|open|invoke-item|ii|<link>|python[\d.]*\s+-m\s+webbrowser|py\s+-m\s+webbrowser",
     ()),
    ("new window", r"start|start-process|saps", ("-nonewwindow",)),
)
INFO_FLAGS = ("--version", "-version", "--help", "-help", "-list-avds", "-accel-check", "/?")
# `-h` asks for help only when it is the whole of what follows the launch words (`flutter drive -h`); anywhere
# else, or with anything after it, it is an ordinary value (`flutter drive --target -h`, `chrome -h https://x.test`).
# A bare `help` counts only for the app-run row (`flutter run help`), where it is a subcommand word, never for a
# launch that takes a path or link. A launch that hands a link or document to another program never qualifies.
HELP_HELP_ROWS = ("app run",)
HELP_NEVER = (HANDOFF, "new window")


def _help_first(args: list, consumed: int, word_ok: bool = False) -> bool:
    """Whether what follows the `consumed` arguments that belong to the launch words is exactly -h (or help)."""
    rest = [a.lower() for a in args[consumed:]]
    return len(rest) == 1 and (rest[0] == "-h" or word_ok and rest[0] == "help")
_LAUNCHES = [(what, re.compile(r"^(?:" + prog + r")(?=\s|$)"), tuple(f.lower() for f in flags))
             for what, prog, flags in WINDOW_LAUNCHES]
_ASSIGN = re.compile(r"^[A-Za-z_]\w*=")
_LINK = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|www\.|mailto:)|\.(?:html?|pdf|png|jpe?g|gif|svg|txt|md|docx?|xlsx?)$",
                   re.I)
_PLAIN_RUNNERS = {"npx", "bunx", "pnpx", "sudo", "doas", "nohup", "time", "exec", "call", "&", "nice", "env",
                  "timeout", "cargo", "dotnet"}
_SCRIPT_TOOLS = {"npm", "pnpm", "yarn", "bun"}
_SHELLS = {"sh", "bash", "zsh", "dash"}
_KEYWORDS = {"if", "then", "else", "elif", "while", "until", "do", "!"}      # a compound command's first word
_PYTHON = re.compile(r"^(?:python[\d.]*|py|pythonw)$")
# xargs options that take a value as the next word (xargs -n 1 electron .)
_XARGS_VALUE_OPTS = {"-I", "-n", "-P", "-L", "-d", "-a", "-E", "-s", "--delimiter", "--arg-file", "--max-args",
                     "--max-procs", "--max-lines", "--max-chars"}
# PowerShell commands whose script block `{ ... }` runs commands (gci | ForEach-Object { Start-Process $_ })
_PS_BLOCK_CMDS = {"foreach-object", "%", "foreach", "where-object", "?", "invoke-command", "icm", "start-job",
                  "sajb", "start-threadjob", "measure-command"}
# Programs that read, search or print text and never open a window: a word from `game.window_commands` among
# their arguments is a search term or text (`grep -rn Start-Process`, `git log -S --headed`), never a launch.
READ_TOOLS = frozenset((
    "grep", "egrep", "fgrep", "rg", "ag", "ack", "findstr", "select-string", "sls", "git", "man", "info",
    "get-help", "help", "get-command", "gcm", "echo", "printf", "write-output", "write-host", "cat", "type",
    "less", "more", "head", "tail", "ls", "dir", "get-childitem", "gci", "get-content", "gc", "find", "wc",
    "sort", "uniq", "sed", "awk", "jq", "which", "where", "whereis", "test", "diff"))
_OFF_VALUES = ("false", "0", "no", "off")


def _base(token: str) -> str:
    """A program's file name, lower case, with no folder or .exe/.cmd/.bat/.ps1/.com."""
    name = token.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.(?:exe|cmd|bat|ps1|com)$", "", name)


def _in_arith(text: str, i: int) -> bool:
    """Whether position `i` is inside an arithmetic `$(( ))` or `(( ))` on its line (there `<<` is a shift, not a
    here-document)."""
    start = text.rfind("\n", 0, i) + 1
    return text.count("((", start, i) > text.count("))", start, i)


def simple_commands(text: str) -> list:
    """The simple commands of a shell line (Bash, cmd or PowerShell): a list of [(value, quoted)] tokens each.
    Split at && || ; | & and line ends outside quotes; a here-document or here-string body is dropped and a
    comment line skipped, so text inside quotes or a body never starts a command. A `&` that starts a command
    (PowerShell's call operator) is kept as a token; `2>&1` and `&>` stay redirections."""
    cmds, toks, cur = [], [], []
    state = {"quoted": False, "has": False}
    pending = []                                    # here-document terminators to skip after this line
    i, n = 0, len(text or "")

    def end_tok():
        if state["has"]:
            toks.append(("".join(cur), state["quoted"]))
        cur.clear()
        state.update(quoted=False, has=False)

    def end_cmd():
        end_tok()
        if toks:
            cmds.append(list(toks))
        toks.clear()

    while i < n:
        c = text[i]
        if c in "\"'":
            if cur == ["@"] and re.match(r"[ \t\r]*\n", text[i + 1:]):          # a PowerShell here-string
                m = re.search(r"\n" + re.escape(c) + "@", text[i + 1:])
                i = i + 1 + m.end() if m else n
                cur.clear()
                state.update(quoted=True, has=True)
                continue
            j, out = i + 1, []
            while j < n and text[j] != c:
                if c == '"' and text[j] == "\\" and j + 1 < n and text[j + 1] in '"\\$`':
                    out.append(text[j + 1])
                    j += 2
                    continue
                out.append(text[j])
                j += 1
            cur.extend(out)
            state.update(quoted=True, has=True)
            i = j + 1
            continue
        if c == "\\" and text[i + 1:i + 2] == "\n" or c == "`" and text[i + 1:i + 2] == "\n":
            i += 2                                  # a line continuation
            continue
        if c == "\n":
            end_cmd()
            i += 1
            while pending:                          # skip each here-document body in turn
                term, dash = pending.pop(0)
                while i < n:
                    j = text.find("\n", i)
                    line = text[i:] if j < 0 else text[i:j]
                    i = n if j < 0 else j + 1
                    if (line.lstrip("\t") if dash else line).rstrip("\r") == term:
                        break
            continue
        if c in " \t\r":
            end_tok()
            i += 1
            continue
        if text.startswith("&&", i) or text.startswith("||", i):
            end_cmd()
            i += 2
            continue
        if c in ";|":
            end_cmd()
            i += 1
            continue
        if c == "&":
            if (cur and cur[-1] in "<>") or text[i + 1:i + 2] == ">":
                cur.append(c)
                state["has"] = True
            elif not toks and not state["has"]:
                toks.append(("&", False))
            else:
                end_cmd()
            i += 1
            continue
        if text.startswith("<<", i) and not text.startswith("<<<", i) and not _in_arith(text, i):
            m = re.match(r"<<(-?)\s*(['\"]?)([\w.-]+)\2", text[i:])
            if m:
                end_tok()
                pending.append((m.group(3), bool(m.group(1))))
                i += m.end()
                continue
        if c == "#" and not state["has"] and not toks:
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        cur.append(c)
        state["has"] = True
        i += 1
    end_cmd()
    return cmds


def _skip_opts(vals: list, i: int, numbers: bool = False) -> int:
    while i < len(vals) and (vals[i].startswith("-") or vals[i].startswith("/") and len(vals[i]) <= 3
                             or _ASSIGN.match(vals[i]) or numbers and re.match(r"^\d+(?:\.\d+)?[smhd]?$", vals[i])):
        i += 1
    return i


def _block(toks: list, k: int) -> str:
    """The text of the PowerShell script block that starts at token `k` (`{ ... }`), quoted arguments kept quoted;
    "" when there is none."""
    while k < len(toks) and not (not toks[k][1] and toks[k][0].startswith("{")):
        k += 1
    out = []
    for v, q in toks[k:]:
        if q:
            out.append('"%s"' % v.replace('"', '\\"'))
            continue
        end = v.endswith("}")
        out.append(v.rstrip("}") if end else v)
        if end:
            break
    if out:
        out[0] = out[0][1:] if out[0].startswith("{") else out[0]
    return " ".join(out).strip()


def launch_of(toks: list, depth: int = 0, starts: list | None = None) -> tuple:
    """(program, args, via_script, inner) for one simple command: the program it starts after environment
    assignments and runners, by file name; `via_script` when a package manager runs a script of that name (then
    only a launch of more than one word counts); `inner`: the simple commands of a command line handed to a shell
    (cmd /c, sh -c, powershell -Command) or of a PowerShell script block (ForEach-Object { ... }), read in its
    place. ("", [], False, None) when it starts nothing. `starts`, when given, receives the index of every token
    read as a program on the way (each runner, the program, and a module after python -m), so a configured
    entry can name the command with or without its runner."""
    vals = [v for v, _q in toks]
    i, via_script = 0, False
    while i < len(vals):
        raw = vals[i].lstrip("({") if toks[i][1] else vals[i].lstrip("({").rstrip(")}")
        if not raw or (not toks[i][1] and (_ASSIGN.match(raw) or raw.lower() in _KEYWORDS)):
            i += 1
            continue
        if starts is not None:
            starts.append(i)
        b, nxt = _base(raw), (vals[i + 1].lower() if i + 1 < len(vals) else "")
        if b in _PLAIN_RUNNERS:
            i = _skip_opts(vals, i + 1, numbers=b in ("timeout", "nice"))
            continue
        if b == "xargs":
            i += 1
            while i < len(vals) and vals[i].startswith("-"):
                i += 2 if vals[i] in _XARGS_VALUE_OPTS else 1
            continue
        if depth < 3 and b in _PS_BLOCK_CMDS:
            block = _block(toks, i + 1)
            if block:
                return b, vals[i + 1:], via_script, simple_commands(block)
        if b in _SCRIPT_TOOLS:
            if nxt in ("exec", "x", "dlx"):
                i += 2
                continue
            if nxt in ("run", "run-script") or b in ("yarn", "pnpm") and nxt and not nxt.startswith("-"):
                i += 2 if nxt in ("run", "run-script") else 1
                via_script = True
                continue
            return b, vals[i + 1:], via_script, None
        if b in ("uv", "poetry", "pipenv", "pdm", "hatch") and nxt == "run":
            i += 2
            continue
        rest = vals[i + 1:]
        if depth < 3 and (b == "cmd" and nxt in ("/c", "/k", "/s", "/q") or b in _SHELLS and re.match(r"^-\w*c$", nxt)
                          or b in ("powershell", "pwsh") and any(v.lower() in ("-command", "-c") for v in rest)):
            j = i + 1
            while j < len(vals) and vals[j].startswith(("-", "/")) and vals[j].lower() not in ("-command", "-c"):
                j += 1
            if j < len(vals) and vals[j].lower() in ("-command", "-c", "/c", "/k"):
                j += 1
            line = " ".join(vals[j:]) if b != "cmd" and b not in _SHELLS else (
                vals[j] if j < len(vals) and toks[j][1] else " ".join(vals[j:]))
            return b, rest, via_script, simple_commands(line)
        if b == "start":                            # cmd's start: a new window unless /b
            j = i + 1
            if j < len(vals) and toks[j][1]:
                j += 1                              # the window title
            opts = []
            while j < len(vals) and vals[j].startswith("/"):
                opts.append(vals[j].lower())
                j += 1
                if opts[-1] == "/d" and j < len(vals):
                    j += 1
            if j < len(vals) and _LINK.search(vals[j]):
                return "<link>", vals[j:], via_script, None
            if "/b" in opts and j < len(vals):
                i = j
                continue
            return "start", vals[j:], via_script, None
        if b in ("start-process", "saps"):
            j = i + 1
            if j < len(vals) and vals[j].lower() == "-filepath":
                j += 1
            if j < len(vals) and _LINK.search(vals[j]):
                return "<link>", vals[j:], via_script, None
            return b, vals[j:], via_script, None
        if starts is not None and _PYTHON.match(b):
            j = i + 1
            while j < len(vals) and vals[j].startswith("-") and vals[j] != "-m":
                j += 1
            if j + 1 < len(vals) and vals[j] == "-m":
                starts.append(j + 1)
        return b, rest, via_script, None
    return "", [], via_script, None


def _masked(toks: list) -> str:
    """The command as text with the contents of quoted arguments left out (the program keeps its file name)."""
    out = []
    for k, (v, q) in enumerate(toks):
        out.append(v.replace("\\", "/").rsplit("/", 1)[-1] if k == 0 else ('""' if q else v))
    return " ".join(out)


def _word_hit(words: str, prog: str, arg_toks: list, toks: list = (), starts: list = ()) -> bool:
    """Whether a `game.window_commands` entry names the launch of this simple command. A flag (`--headed`) counts
    as a whole unquoted argument of any program (`--headed=false` and the like do not); any other entry
    (`Start-Process`, `electron .`, `npm run dev`, `npx playwright test`) must be the leading words of the program
    and its arguments, read from the program itself or from any runner before it (`starts`, see launch_of: npx,
    env, sudo, timeout, npm run, xargs, a module after python -m), so a program merely named as an argument
    (`git log -S Start-Process`, `Get-Help Start-Process`, `python tool.py electron .`) never counts. Quoted
    arguments never match a word."""
    w = words.strip()
    if not w or not prog:
        return False
    if w.startswith("-"):
        args = " ".join('""' if q else v for v, q in arg_toks)
        off = "|".join(_OFF_VALUES)
        return bool(re.search(r"(?<![\w.-])" + re.escape(w) + r"(?![\w-])(?!=(?:%s)(?![\w-]))" % off, args, re.I))
    pat = re.compile(r"\s+".join(re.escape(p) for p in w.split()) + r"(?![\w-])", re.I)
    cands = [" ".join([prog] + ['""' if q else v for v, q in arg_toks])]
    for s in starts:
        v, q = toks[s]
        first = _base(v.lstrip("({") if q else v.lstrip("({").rstrip(")}"))
        cands.append(" ".join([first] + ['""' if q2 else v2 for v2, q2 in toks[s + 1:]]))
    return any(pat.match(c) for c in cands)


def command_launch(toks: list, cfg: dict, recs: list = (), depth: int = 0) -> tuple:
    """(words, what) for one simple command: what makes it window-showing and which kind of launch it is
    (a row of WINDOW_LAUNCHES, "recipe" or "words"); ("", "") when it shows none. A program that only reads or
    searches text (READ_TOOLS: grep, git, Get-Help, echo, ...) is never matched by a recipe or the word list:
    what follows it is a search term or text."""
    vals = [v for v, _q in toks]
    low = " ".join(v.lower() for v in vals)
    masked = _masked(toks)
    if _hidden_marked(low) or QUEUE_ROUTE.search(masked):
        return "", ""
    starts: list = []
    prog, args, via_script, inner = launch_of(toks, depth, starts)
    reader = prog in READ_TOOLS and inner is None
    for r in () if reader else recs:
        if r["match"].strip() and _pattern(r["match"]).search(masked):
            return r["match"].strip(), "recipe"
    if inner is not None:
        for sub in inner:
            hit = command_launch(sub, cfg, recs, depth + 1)
            if hit[0]:
                return hit
    if prog:
        cand = " ".join([prog] + [a.lower() for a in args])
        info = any(a.lower() in INFO_FLAGS for a in args)
        for what, pat, flags in _LAUNCHES:
            m = pat.match(cand)
            if not m or via_script and " " not in m.group(0):
                continue
            if (what not in HELP_NEVER and not re.search(r"\$\(|`", low)
                    and _help_first(args, len(m.group(0).split()) - 1, what in HELP_HELP_ROWS)):
                info = True
            if info or any(f in low for f in flags):
                return "", ""
            return m.group(0), what
    if reader:
        return "", ""
    arg_toks = list(toks[len(toks) - len(args):]) if args else []
    low_args = [a for a, _q in arg_toks]
    for words in list(cfg.get("window_commands") or []):
        if _word_hit(str(words), prog, arg_toks, toks, starts):
            w = str(words).strip()
            if not w.startswith("-") and w.split()[0].lower() not in ("start-process", "saps", "start"):
                # a configured launch asked for help or a version only prints text
                last = w.split()[-1].lower()
                at = [k for k, a in enumerate(low_args) if a.lower() == last]
                if not re.search(r"\$\(|`", low) and (
                        len(w.split()) == 1 and _help_first(low_args, 0)
                        or at and _help_first(low_args, at[0] + 1)):
                    return "", ""
            return w, "words"
    return "", ""


def _commands_of(cmd) -> list:
    """The simple commands of a queued command or a shell line: one string is a shell line; an argv is one simple
    command whose arguments are kept whole."""
    if isinstance(cmd, str):
        return simple_commands(cmd)
    parts = [str(c) for c in (cmd or [])]
    if len(parts) == 1:
        return simple_commands(parts[0])
    return [[(p, " " in p) for p in parts]] if parts else []


def launch_words(text) -> tuple:
    """(words, headless): the launch from WINDOW_LAUNCHES that `text` starts, and whether it is given a no-window
    or information flag (then it shows none); ("", False) when it starts none."""
    for toks in _commands_of(text):
        prog, args, via_script, inner = launch_of(toks)
        cand = " ".join([prog] + [a.lower() for a in args]) if prog else ""
        for _what, pat, flags in _LAUNCHES:
            m = pat.match(cand) if cand else None
            if m and not (via_script and " " not in m.group(0)):
                low = " ".join(v.lower() for v, _q in toks)
                return m.group(0), (any(f in low for f in flags) or any(a.lower() in INFO_FLAGS for a in args))
    return "", False


def window_launch(cmd, cfg: dict, recs: list = ()) -> tuple:
    """(words, what) for the first simple command of `cmd` that shows a window; ("", "") when none does."""
    for toks in _commands_of(cmd):
        hit = command_launch(toks, cfg, recs)
        if hit[0]:
            return hit
    return "", ""


def window_words(text, cfg: dict, recs: list = ()) -> str:
    """The words that make `text` a window-showing command, or "" when it is not one. Per simple command: the
    project's recipes first, then the launch table (whose no-window flags win over the word list), then
    `game.window_commands`. Quoted text, here-document bodies and commands started through `queue run` never
    count."""
    return window_launch(text, cfg, recs)[0] if text else ""


def hands_off(cmd, cfg: dict, recs: list = ()) -> bool:
    """Whether `cmd` hands a link or document to a program already running outside it (a browser, explorer): the
    hidden desktop cannot keep that window off the screen, so such a job needs the user's screen."""
    return window_launch(cmd, cfg, recs)[1] == HANDOFF


def shows_window(cmd, kind: str | None, cfg: dict, recs: list = (), flag: bool = False) -> bool:
    """Whether a queued job shows a window: --window, a window kind, or window words in its command (an argv's
    program is read by its file name, so a folder with a space in it does not hide it)."""
    if flag or (kind or "").lower() in set(cfg.get("window_kinds") or []):
        return True
    return bool(window_words(cmd, cfg, recs))


_WRAPPERS = {"bash": ("-c",), "sh": ("-c",), "zsh": ("-c",), "dash": ("-c",), "cmd": ("/c", "/k"),
             "powershell": ("-command", "-c"), "pwsh": ("-command", "-c")}
_PREFIXES = {"env", "npx", "sudo", "nice", "time", "uv", "poetry"}


def gpu_entry_problem(entry) -> str:
    """Why a `game.gpu_commands` entry is refused ("" when it is fine): an entry with no literal character
    (`*`, `* *`) would mark every command as a GPU job and hold all queue work for the whole of play."""
    text = str(entry or "").strip()
    if not text:
        return "an empty entry"
    if not any(ch not in "*?[]! " for ch in text):
        return "`%s` has no literal character, so it would hold every job while the user plays" % text
    import fnmatch
    words = text.lower().split()
    if all(any(ch in w for ch in "*?[") and any(fnmatch.fnmatchcase(s, w) for s in _ORDINARY) for w in words):
        return "`%s` matches ordinary commands (git, pytest, -q), so it would hold nearly every job" % text
    return ""


_ORDINARY = ("git", "pytest", "python", "npm", "make", "build", "-q", "--verbose")
_OPTION_VALUE = {"sudo": ("-u", "--user", "-g", "--group"), "nice": ("-n", "--adjustment"),   # options that take
                 "env": ("-u", "--unset", "-C", "--chdir"), "uv": ("--with", "-p", "--python", "--package")}  # a value


def _command_words(cmd) -> list:
    """The words of the command a job runs: a shell wrapper's command string (`bash -c "..."`, `cmd /c`,
    `powershell -Command`) is read as that command, leading `env VAR=x`, `npx`, `sudo` and the like are skipped.
    Argument text is never split further, so a message or a path holding a tool's name is not that tool. A single
    word is split again only when that changes it (a Windows split keeps the quotes of `"C:/Program Files/x"`)."""
    try:
        words = shlex.split(cmd, posix=(os.name != "nt")) if isinstance(cmd, str) else [str(w) for w in cmd]
    except ValueError:
        words = str(cmd).split()
    if len(words) == 1 and " " in words[0] and words[0] != cmd:
        return _command_words(words[0])
    i = 0
    lead = ""                                                      # the prefix whose options are being read
    while i < len(words):
        w, prev = words[i], (words[i - 1] if i else "")
        if _prog(w) in _PREFIXES:
            lead = _prog(w)
        elif not (("=" in w and not w.startswith("-"))
                  or (i and w.startswith("-"))                     # a prefix's own option: npx --yes, sudo -E
                  or (i and prev in _OPTION_VALUE.get(lead, ()))   # its value: sudo -u someone, nice -n 10
                  or (lead in ("uv", "poetry") and _prog(prev) == lead and w in ("run", "exec"))):
            break
        i += 1
    words = words[i:]
    if words and _prog(words[0]) in _WRAPPERS:
        flags = _WRAPPERS[_prog(words[0])]
        for k, w in enumerate(words[1:-1], 1):
            if w.lower() in flags:
                return _command_words(" ".join(words[k + 1:]))
    return words


def _prog(word) -> str:
    return os.path.splitext(os.path.basename(str(word).strip('"').replace("\\", "/")))[0].lower()


def gpu_words(cmd, cfg: dict) -> str:
    """The `game.gpu_commands` entry that marks `cmd` as using the GPU ("" for none). An entry is a run of word
    patterns (`*` matches any characters). Its first word is matched against the program the job runs (read by
    file name, no extension: `C:\\tools\\ollama.exe run` matches `ollama run`), unless it is a flag (`-hwaccel
    cuda`) or a pattern (`*_nvenc`), which match the command's own arguments anywhere; an argument holding a path
    (`tests/test_nvenc.py`) is never matched by a pattern. A shell wrapper's command string is read as the
    command. Entries refused by gpu_entry_problem are skipped. A command that cannot be read this way is not a
    GPU job: classifying never stops `queue run` or `queue rerun`."""
    try:
        return _gpu_words(cmd, cfg)
    except Exception:  # noqa: BLE001 - RecursionError included
        return ""


def _gpu_words(cmd, cfg: dict) -> str:
    import fnmatch
    if not cmd:
        return ""
    words = _command_words(cmd)
    if not words:
        return ""
    raw = [w.lower() for w in words]
    for entry in cfg.get("gpu_commands") or []:
        if gpu_entry_problem(entry):
            continue
        want = [w.lower() for w in str(entry).split()]
        first = want[0]
        anywhere = first.startswith("-") or any(ch in first for ch in "*?[")
        starts = range(len(words) - len(want) + 1) if anywhere else ([0] if len(words) >= len(want) else [])
        for i in starts:
            ok = True
            for k, w in enumerate(want):
                word = raw[i + k]
                if i + k == 0 and not anywhere:
                    ok = fnmatch.fnmatchcase(_prog(words[0]), w)
                elif any(ch in w for ch in "*?[") and ("/" in word or "\\" in word):
                    ok = False
                else:
                    ok = fnmatch.fnmatchcase(word, w)
                if not ok:
                    break
            if ok:
                return str(entry)
    return ""


def hidden_run(cmd: list, recs: list):
    """(command, start_minimized) that runs `cmd` without a window by the project's recipe, or None."""
    # quoted as the shell needs it: the result is run as one command line, so an argument holding a space or a
    # shell character must stay one argument
    text = subprocess.list2cmdline([str(c) for c in cmd]) if os.name == "nt" else shlex.join(str(c) for c in cmd)
    for r in recs:
        pat = _pattern(r["match"])
        if not pat.search(text):
            continue
        if r.get("hidden"):
            return [pat.sub(lambda _m: r["hidden"], text, count=1)], False
        if r.get("start") == "minimized" and len(cmd) > 1:
            return list(cmd), True
    return None


def unqueued_window(cmd: str, cfg: dict, recs: list = ()) -> str:
    """For the guard: the window words of the first part of a shell command line that shows a window and is not
    started through `gnomonkit queue run`; "" when every such part goes through the queue (or there is none).
    Only the program each simple command starts counts (see simple_commands), never text inside quotes, a
    here-document or a commit message."""
    return window_words(cmd or "", cfg, recs)
