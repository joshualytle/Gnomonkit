"""gnomonkit ram: where the memory goes, and a cleanup the user runs.

    gnomonkit ram [--json]                       free memory, on Windows the commit charge (warns below the
                                                 ram.commit_floor_gb floor), the biggest process groups, each
                                                 Claude session's share, and what a cleanup would stop
    gnomonkit ram --clean                        the cleanup plan, as a dry run: nothing changes
    gnomonkit ram --clean --apply                carry it out          from a terminal, or with --yes
    gnomonkit ram --clean --close-vscode ...     also ask the editor to close (its tab sessions end with it)
    gnomonkit ram ... --health                   a commit line (exit 1 when below the floor), then the primaries
                                                 health check (`dispatch.py health`); with --apply it fixes what
                                                 it can (`health --fix`)

What a cleanup stops, and nothing else:
  - background sessions session-dispatch started and is finished with: exactly what `dispatch.py stop-finished`
    stops (finished subs, done subs stuck on a prompt, retired primaries left running whose successor runs, idle
    subs whose primary is retired or gone), read from its dry run, so the two cannot disagree;
  - orphaned helper processes: a language server or MCP server (by name and command line) whose parent process
    is gone. Windows does not end a process's children with it, so these outlive the session that started them;
  - with --close-vscode, the editor, asked to close the normal way (it may ask about unsaved files).
Sessions dispatch did not start, working sessions and live primaries are listed, never stopped. Stopping a session
keeps its transcript, so it can be resumed.

`--apply` runs as is when stdin and stdout are a terminal. An agent's shell is not one: there it needs `--yes`,
which an agent passes only when the user approved this cleanup in the conversation; without it, exit 2 and nothing
changes.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time

from . import _common as C
from . import _plans as PL

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks"))

import gk_grants as GR  # noqa: E402

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GB = 1024 ** 3
TOP_GROUPS = 10
SETTLE_S = 5.0                       # after stopping sessions, how long before looking for their leftovers
EDITOR_NAMES = ("code", "code - insiders", "codium")
HELPER_NAMES = ("dart", "dartaotruntime", "python", "python3", "pythonw", "node", "uv", "uvx", "deno", "bun")
HELPER_PATTERNS = re.compile(r"mcp|language[-_]server|analysis[-_]server|--lsp\b|\blsp\b", re.I)
SHARED_SERVE = re.compile(r"gnomonkit\w*\.py\"?\s+mcp\s+serve\s", re.I)     # `gnomonkit mcp serve NAME`
WORKING = ("working", "busy", "running")


# ---- collecting (each one replaced in tests) -----------------------------------------------------
def memory() -> dict:
    """{"total": bytes, "free": bytes}, plus on Windows "commit_limit" and "commit_free"; empty when this
    platform's numbers cannot be read."""
    if os.name == "nt":
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        ms = _MS()
        ms.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
            # ullTotalPageFile and ullAvailPageFile are the commit limit and the commit still free (RAM plus page
            # files), not the page file: a process that cannot commit fails to start however much RAM is free.
            return {"total": int(ms.ullTotalPhys), "free": int(ms.ullAvailPhys),
                    "commit_limit": int(ms.ullTotalPageFile), "commit_free": int(ms.ullAvailPageFile)}
        return {}
    try:
        info = {}
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                info[k.strip()] = int(v.split()[0]) * 1024
        return {"total": info.get("MemTotal", 0), "free": info.get("MemAvailable", info.get("MemFree", 0))}
    except (OSError, ValueError, IndexError):
        return {}


_PS = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,SessionId,WorkingSetSize,"
       "PrivatePageCount,"
       "@{n='Created';e={if($_.CreationDate){$_.CreationDate.ToFileTimeUtc()}else{0}}},"
       "@{n='Cmd';e={if($_.CommandLine){$_.CommandLine.Substring(0,[Math]::Min(400,$_.CommandLine.Length))}else{''}}}"
       " | ConvertTo-Json -Compress")


def processes() -> list:
    """[{pid, ppid, name, bytes, created, cmd}] for every process this user can see, plus on Windows "private" (its
    private commit, PrivatePageCount, in bytes); [] when unreadable."""
    try:
        if os.name == "nt":
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                               stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            data = json.loads(r.stdout or "[]")
            data = data if isinstance(data, list) else [data]
            return [{"pid": int(d.get("ProcessId") or 0), "ppid": int(d.get("ParentProcessId") or 0),
                     "name": str(d.get("Name") or ""), "bytes": int(d.get("WorkingSetSize") or 0),
                     "private": int(d.get("PrivatePageCount") or 0),
                     "session": int(d["SessionId"]) if d.get("SessionId") is not None else None,
                     "created": int(d.get("Created") or 0), "cmd": str(d.get("Cmd") or "")}
                    for d in data if isinstance(d, dict)]
        r = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,etimes=,comm=,args="], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, stdin=subprocess.DEVNULL)
        now, out = time.time(), []
        for line in (r.stdout or "").splitlines():
            parts = line.split(None, 5)
            if len(parts) < 5:
                continue
            out.append({"pid": int(parts[0]), "ppid": int(parts[1]), "bytes": int(parts[2]) * 1024,
                        "created": int(now - int(parts[3])), "name": os.path.basename(parts[4]),
                        "cmd": parts[5][:400] if len(parts) > 5 else ""})
        return out
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


_PF = ("[pscustomobject]@{auto=(Get-CimInstance Win32_ComputerSystem).AutomaticManagedPagefile;"
       "settings=@(Get-CimInstance Win32_PageFileSetting | Select-Object Name,InitialSize,MaximumSize);"
       "usage=@(Get-CimInstance Win32_PageFileUsage | Select-Object Name,AllocatedBaseSize,CurrentUsage)}"
       " | ConvertTo-Json -Compress -Depth 4")


def pagefile() -> dict:
    """The page file setting (Windows), read only: see parse_pagefile. {} elsewhere or when unreadable."""
    if os.name != "nt":
        return {}
    data, _ = _run_json(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PF], timeout=60)
    return parse_pagefile(data)


def _mb(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def parse_pagefile(data) -> dict:
    """{"automatic": bool|None, "files": [{path, initial_mb, max_mb, system_sized, allocated_mb, used_mb}]} from
    the CIM query. automatic is the system-managed switch for every drive; initial and max are a size set by hand
    for one file, system_sized a file listed with no size (Windows sizes it), allocated the file's size now and
    used what is in it. The two classes may spell one path in different case: it is one file."""
    if not isinstance(data, dict):
        return {}

    def rows(v):
        v = v if isinstance(v, list) else [v] if isinstance(v, dict) else []
        return [x for x in v if isinstance(x, dict) and x.get("Name")]

    def new(name):
        return {"path": name, "initial_mb": None, "max_mb": None, "system_sized": False, "allocated_mb": None,
                "used_mb": None}

    files = {}
    for u in rows(data.get("usage")):
        f = files.setdefault(str(u["Name"]).lower(), new(str(u["Name"])))
        f["allocated_mb"], f["used_mb"] = _mb(u.get("AllocatedBaseSize")), int(u.get("CurrentUsage") or 0)
    for st in rows(data.get("settings")):
        f = files.setdefault(str(st["Name"]).lower(), new(str(st["Name"])))
        f["initial_mb"], f["max_mb"] = _mb(st.get("InitialSize")), _mb(st.get("MaximumSize"))
        f["system_sized"] = f["max_mb"] is None
    auto = data.get("auto")
    return {"automatic": auto if isinstance(auto, bool) else None, "files": list(files.values())}


def commit_floor() -> int:
    """The free-commit floor in bytes, from the ram.commit_floor_gb setting (an unreadable value falls back to
    the default); 0 turns the warning off."""
    default = C.SCHEMA_BY_KEY["ram.commit_floor_gb"].default
    try:
        v = float(C.setting("ram.commit_floor_gb")[0])
    except (TypeError, ValueError):
        v = default
    if v != v or v in (float("inf"), float("-inf")):
        v = default
    return int(max(v, 0) * GB)


def _run_json(cmd: list, timeout: int = 120):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return None, "%s could not run (%s)" % (os.path.basename(cmd[min(1, len(cmd) - 1)]), e.__class__.__name__)
    try:
        return json.loads(r.stdout or "null"), None
    except ValueError:
        return None, "%s did not print JSON (exit %s)" % (" ".join(cmd[1:3]), r.returncode)


def agents() -> tuple:
    """(Claude Code's session list with pids, error)."""
    data, err = _run_json(["claude", "agents", "--json", "--all"])
    return ([d for d in data if isinstance(d, dict)] if isinstance(data, list) else []), err


def dispatch(*args: str, timeout: int = 300) -> tuple:
    """(JSON printed by `dispatch.py <args> --json`, error). No interjector plugin is an error, not a crash."""
    script = PL.dispatch_script()
    if not script:
        return None, "the interjector plugin's dispatch.py was not found, so sessions are not sorted by role"
    return _run_json([sys.executable, script, *args, "--json"], timeout=timeout)


def dispatch_run(*args: str) -> int:
    """Run `dispatch.py <args>` with its output on this terminal; its exit code."""
    script = PL.dispatch_script()
    if not script:
        print("  skipped: the interjector plugin's dispatch.py was not found")
        return 2
    return subprocess.call([sys.executable, script, *args])


def kill(pid: int, tree: bool = True) -> str | None:
    """Stop one process (and on Windows its children). None when done, else why not."""
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/PID", str(pid), *(["/T"] if tree else []), "/F"], capture_output=True,
                               text=True, errors="replace", timeout=30, creationflags=NO_WINDOW)
            return None if r.returncode == 0 else (r.stderr or r.stdout or "taskkill failed").strip()[:200]
        import signal
        os.kill(pid, signal.SIGTERM)
        return None
    except (OSError, subprocess.SubprocessError) as e:
        return e.__class__.__name__


CLOSE_TRIES = 12                     # a graceful taskkill closes one editor window per call
CLOSE_WAIT_S = 2.0


def _taskkill_editor():
    return subprocess.run(["taskkill", "/IM", "Code.exe"], capture_output=True, text=True, errors="replace",
                          timeout=30, creationflags=NO_WINDOW)


def close_editor(run=None, wait=None, tries: int = CLOSE_TRIES) -> str | None:
    """Ask the editor to close the normal way (no force), one window per request, until none is left or
    `tries` requests were sent (a window that asks about unsaved files stays). None when asked, else why
    not."""
    if os.name != "nt" and run is None:
        return "closing the editor is only automated on Windows; close it yourself"
    run = run or _taskkill_editor
    wait = wait or time.sleep
    asked = 0
    for _ in range(max(1, tries)):
        r = run()
        if r.returncode != 0:
            break                    # 128: no editor process left to ask
        asked += 1
        wait(CLOSE_WAIT_S)
    else:
        return None                  # still windows after every try: some asked about unsaved files
    if asked:
        return None
    return (r.stderr or r.stdout or "taskkill failed").strip()[:200]


# ---- analysis (pure) -----------------------------------------------------------------------------
def base_name(name: str) -> str:
    n = str(name or "").strip().lower()
    return n[:-4] if n.endswith(".exe") else n


def groups(procs: list, top: int = TOP_GROUPS) -> list:
    acc = {}
    for p in procs:
        g = acc.setdefault(base_name(p["name"]), {"name": base_name(p["name"]), "count": 0, "bytes": 0,
                                                   "private": 0})
        g["count"] += 1
        g["bytes"] += p["bytes"]
        g["private"] += p.get("private") or 0
    return sorted(acc.values(), key=lambda g: -g["bytes"])[:top]


def _children(procs: list) -> dict:
    by_pid = {p["pid"]: p for p in procs}
    kids = {}
    for p in procs:
        parent = by_pid.get(p["ppid"])
        if parent is not None and parent["pid"] != p["pid"] and parent.get("created", 0) <= p.get("created", 0):
            kids.setdefault(p["ppid"], []).append(p)
    return kids


def subtree_bytes(pid: int, kids: dict) -> int:
    total, seen, todo = 0, set(), [pid]
    while todo:
        q = todo.pop()
        for c in kids.get(q, ()):
            if c["pid"] not in seen:
                seen.add(c["pid"])
                total += c["bytes"]
                todo.append(c["pid"])
    return total


def orphans(procs: list) -> list:
    """Helper processes (language and MCP servers, by name and command line) whose parent is gone: the parent pid
    is not running, or the process holding it now started after the child (the pid was reused)."""
    by_pid = {p["pid"]: p for p in procs}
    out = []
    for p in procs:
        if base_name(p["name"]) not in HELPER_NAMES or not HELPER_PATTERNS.search(p.get("cmd") or ""):
            continue
        if SHARED_SERVE.search(p.get("cmd") or ""):
            continue                     # a shared MCP copy a relay started outlives that relay on purpose
        parent = by_pid.get(p["ppid"])
        if p["ppid"] in (0, 4) or (parent is not None and parent.get("created", 0) <= p.get("created", 0)):
            continue
        out.append(p)
    return out


def sessions(procs: list, entries: list, rows: list | None) -> list:
    """Each running Claude Code session: its pid, own and child memory, and role from dispatch. Whether a
    cleanup stops it (`stop`) is not decided here: build() takes it from `stop-finished --dry-run`."""
    by_pid = {p["pid"]: p for p in procs}
    kids = _children(procs)
    row_by_id = {str(r.get("id") or ""): r for r in rows or []}
    out = []
    for e in entries:
        pid = int(e.get("pid") or 0)
        if not pid or pid not in by_pid:
            continue
        sid = str(e.get("sessionId") or "")
        sid8 = str(e.get("id") or sid[:8])
        row = row_by_id.get(sid8) or row_by_id.get(sid[:8]) or {}
        state = str(e.get("state") or row.get("state") or "").lower()
        out.append({"pid": pid, "id": sid8, "sessionId": sid, "name": e.get("name") or row.get("name") or "",
                    "kind": e.get("kind") or "", "state": state, "role": str(row.get("role") or ""),
                    "bytes": by_pid[pid]["bytes"], "children": subtree_bytes(pid, kids), "stop": ""})
    return sorted(out, key=lambda s: -(s["bytes"] + s["children"]))


def commit(mem: dict, procs: list, floor: int | None = None) -> dict:
    """Commit charge (Windows): used, limit, free, the processes' private commit, the rest no process accounts
    for (kernel pools, drivers, shared sections, processes this user cannot read), and whether free is below
    the floor. {} when the platform gives no commit numbers."""
    if not mem or not mem.get("commit_limit"):
        return {}
    limit, free = int(mem["commit_limit"]), int(mem.get("commit_free") or 0)
    used = max(limit - free, 0)
    private = sum(p.get("private") or 0 for p in procs)
    floor = commit_floor() if floor is None else max(int(floor), 0)
    return {"used": used, "limit": limit, "free": free, "processes": private,
            "unaccounted": max(used - private, 0), "floor": floor, "low": bool(floor) and free < floor}


def build(mem: dict, procs: list, entries: list, rows, finished, errors: list, pagefile=None,
          floor: int | None = None, repeated=None) -> dict:
    """`finished`: the rows of `dispatch.py stop-finished --dry-run`, the one classifier (roles.stop_reason) of
    what dispatch stops on its own. A session is marked to stop only when that says "would stop", and never
    one this snapshot shows working (the two lists are read moments apart)."""
    sess = sessions(procs, entries, rows)
    fin = [f for f in (finished or []) if isinstance(f, dict) and f.get("action") == "would stop"]
    by_id = {}
    for s in sess:
        for k in (s["id"], s["sessionId"]):
            if k:
                by_id.setdefault(k, s)
    for f in fin:
        s = by_id.get(str(f.get("id") or "")) or by_id.get(str(f.get("key") or ""))
        if s is not None and s["state"] not in WORKING:
            s["stop"] = "%s (stop-finished): %s" % (f.get("kind") or "finished", f.get("reason") or "")
    orph = orphans(procs)
    editor = [p for p in procs if base_name(p["name"]) in EDITOR_NAMES]
    stop_bytes = sum(s["bytes"] + s["children"] for s in sess if s["stop"]) + sum(p["bytes"] for p in orph)
    return {"memory": mem, "commit": commit(mem, procs, floor), "pagefile": pagefile or {},
            "groups": groups(procs), "sessions": sess, "finished": fin, "orphans": orph,
            "mcp_repeated": list(repeated or []),
            "editor": {"count": len(editor), "bytes": sum(p["bytes"] for p in editor)},
            "reclaimable": stop_bytes, "errors": [e for e in errors if e]}


def collect() -> dict:
    procs = processes()
    entries, err1 = agents()
    rows, err2 = dispatch("list", "--all", "--local")
    finished, err3 = dispatch("stop-finished", "--dry-run")
    errors = [err1, err2, err3] + ([] if procs else ["the process list could not be read"])
    mem = memory()
    from . import mcp
    try:
        repeated = mcp.candidates(procs, mcp.servers())
    except Exception as e:                       # a broken mcp.toml must not cost the whole report
        repeated, errors = [], errors + ["repeated MCP servers were not read (%s)" % e.__class__.__name__]
    r = build(mem, procs, entries, rows if isinstance(rows, list) else None, finished, errors,
              pagefile=pagefile() if mem.get("commit_limit") else {}, repeated=repeated)
    try:
        from . import _ramwhy, ramwatch
        r["watch_cause"] = _ramwhy.cause_lines((ramwatch.read_json("pressure.json") or {}).get("why"))
    except Exception:                            # the watch's record is a hint; the cleanup list stands without it
        r["watch_cause"] = []
    return r


# ---- output --------------------------------------------------------------------------------------
def gb(n) -> str:
    return "%.1f GB" % ((n or 0) / GB)


def _mbgb(mb) -> str:
    return gb((mb or 0) * 2 ** 20)


def render_pagefile(pf: dict) -> str:
    """One line for the page file setting; "" when it was not read."""
    if not pf:
        return ""
    if not pf.get("files"):
        return "Page file: none (the commit limit is RAM alone)"
    how = {True: "system managed", False: "set by hand"}.get(pf.get("automatic"), "setting unread")
    parts = []
    for f in pf["files"]:
        size = (" %.1f-%.1f GB" % ((f.get("initial_mb") or 0) / 1024, f["max_mb"] / 1024)) if f.get("max_mb") \
            else " system-sized" if f.get("system_sized") else ""
        use = (["%s allocated" % _mbgb(f["allocated_mb"])] if f.get("allocated_mb") else []) + \
            (["%s in use" % _mbgb(f["used_mb"])] if f.get("used_mb") is not None else [])
        parts.append("%s%s%s" % (f["path"], size, (", " + ", ".join(use)) if use else ""))
    return "Page file: %s; %s" % (how, "; ".join(parts))


def commit_warning(c: dict) -> str:
    if not c.get("low"):
        return ""
    return ("warning: free commit %s is below the %s floor: a new process can fail to start even with RAM free "
            "(see 'Commit charge' in docs/RAM.md)" % (gb(c["free"]), gb(c["floor"])))


def health_line(r: dict) -> str:
    """The commit line the --health run prints; "" when there are no commit numbers."""
    c = r.get("commit") or {}
    if not c:
        return ""
    return "health: commit %s, %s free of %s%s" % ("LOW" if c["low"] else "ok", gb(c["free"]), gb(c["limit"]),
                                                  " (floor %s)" % gb(c["floor"]) if c["floor"] else " (no floor)")


def render(r: dict, clean: bool, close_editor_too: bool) -> str:
    m = r["memory"]
    c = r.get("commit") or {}
    lines = []
    if m:
        lines.append("Memory: %s free of %s" % (gb(m.get("free")), gb(m.get("total"))))
    if c:
        lines.append("Commit: %s used of %s limit, %s free" % (gb(c["used"]), gb(c["limit"]), gb(c["free"])))
        lines.append("  processes' private commit: %s; not accounted to any process: %s"
                     % (gb(c["processes"]), gb(c["unaccounted"])))
        pf = render_pagefile(r.get("pagefile") or {})
        if pf:
            lines.append("  " + pf)
        if c["low"]:
            lines.append(commit_warning(c))
    lines.append("")
    lines.append("Biggest process groups (working set%s):" % (", private commit" if c else ""))
    for g in r["groups"]:
        lines.append("  %-24s x%-4d %s%s" % (g["name"], g["count"], gb(g["bytes"]),
                                           ("  private %s" % gb(g.get("private"))) if c else ""))
    lines.append("")
    lines.append("Claude sessions (own + child processes):")
    for s in r["sessions"]:
        tag = ("STOP: " + s["stop"]) if s["stop"] else (s["role"] or "not started by dispatch")
        kind = "bg" if s["kind"] == "background" else "tab" if s["kind"] == "interactive" else s["kind"][:4]
        lines.append("  %-9s %-4s %-8s %-34s %8s  %s" % (s["id"], kind, s["state"][:8], (s["name"] or "-")[:34],
                                                   gb(s["bytes"] + s["children"]), tag))
    if not r["sessions"]:
        lines.append("  none found")
    lines.append("")
    lines.append("Orphaned helpers (parent gone): %d, %s" % (len(r["orphans"]), gb(sum(p["bytes"] for p in r["orphans"]))))
    for p in r["orphans"][:15]:
        lines.append("  %-7d %-12s %8s  %s" % (p["pid"], base_name(p["name"]), gb(p["bytes"]), p["cmd"][:70]))
    for line in r.get("watch_cause") or []:
        lines.append("memory watch " + line)
    rep = r.get("mcp_repeated") or []
    if rep:
        n = sum(x["copies"] for x in rep)
        lines.append("MCP servers running once per session: %d command%s, %d copies, %s; `gnomonkit mcp status "
                     "--candidates` lists them" % (len(rep), "" if len(rep) == 1 else "s", n,
                                                   gb(sum(x["bytes"] for x in rep))))
    lines.append("Editor: %d processes, %s%s" % (r["editor"]["count"], gb(r["editor"]["bytes"]),
                                               " (will be asked to close)" if close_editor_too else
                                               " (add --close-vscode to close it; its tab sessions end with it)"))
    lines.append("")
    lines.append("A cleanup frees about %s%s." % (gb(r["reclaimable"] + (r["editor"]["bytes"] if close_editor_too else 0)),
                                              "" if clean else " (`gnomonkit ram --clean` shows the plan)"))
    for e in r["errors"]:
        lines.append("note: " + e)
    return "\n".join(lines)


def _is_terminal() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def apply(r: dict, close_editor_too: bool) -> int:
    failed = 0
    if r["finished"]:
        # The same pass the watch loop runs, which reads each session again just before it stops it.
        print("Stopping the sessions dispatch is finished with (dispatch.py stop-finished):")
        failed += dispatch_run("stop-finished") != 0
    if any(s["stop"] for s in r["sessions"]):
        time.sleep(SETTLE_S)                 # their helper processes are orphans now; find them on a fresh list
    for p in orphans(processes()):
        why = kill(p["pid"])
        print("  %s %d %s%s" % ("stopped" if not why else "could not stop", p["pid"], base_name(p["name"]),
                                "" if not why else " (%s)" % why))
        failed += bool(why)
    if close_editor_too:
        why = close_editor()
        print("Editor: %s" % ("asked to close" if not why else why))
        failed += bool(why)
    after = memory()
    if after:
        print("Memory now: %s free of %s" % (gb(after.get("free")), gb(after.get("total"))))
    return 1 if failed else 0


def register(sub) -> None:
    p = sub.add_parser("ram", help="where the memory goes, and a cleanup you run (--clean, --apply)",
                       description=__doc__.split("\n\n")[0])
    p.add_argument("--clean", action="store_true", help="show the cleanup plan (a dry run unless --apply)")
    p.add_argument("--apply", action="store_true", help="carry out the cleanup (from a terminal, or with --yes)")
    p.add_argument("--yes", action="store_true", help="with --apply off a terminal: the user approved this run (an "
                   "agent passes it only when the user said so in the conversation)")
    p.add_argument("--close-vscode", action="store_true", help="also ask the editor to close")
    p.add_argument("--health", action="store_true", help="then run the primaries health check (dispatch.py health)")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.set_defaults(func=cmd_ram)


def _caller() -> tuple:
    """(label, role) of the session running this command, from session-dispatch's record of what it started;
    role is "" for a person's own terminal (no session id) and "sub" for a session with no record, since only a
    recorded primary is trusted. The check follows the session's own record; a caller that clears its
    environment reads as a person (item 536 moves every check to process ancestry)."""
    me = (os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if not me:
        return "a terminal", ""
    for k, r in GR.roles_store().items():
        if me in (k, str(r.get("sessionId") or "")):
            return str(r.get("name") or k), str(r.get("role") or "sub")
    return me, "sub"


def cmd_ram(args) -> int:
    if args.apply and getattr(args, "yes", False):
        who, role = _caller()
        GR.audit_append({"event": "yes", "command": "ram --apply --yes", "caller": who})
        if role == "sub":
            raise C.CommandError(f"--yes on --apply is the orchestrator's to pass (on the owner's order); {who} is "
                                 "a sub (or has no session record), so nothing was stopped. Ask the orchestrator to run the cleanup.", 2)
    if args.apply and not args.clean:
        args.clean = True
    if args.apply and not _is_terminal() and not getattr(args, "yes", False):
        raise C.CommandError("--apply stops processes, so off a terminal it needs --yes, given only when the user "
                             "approved this cleanup: run `gnomonkit ram --clean --apply` yourself, or say so to the "
                             "agent. `gnomonkit ram --clean` shows the plan without changing anything.", 2)
    r = collect()
    if args.json:
        print(json.dumps(r, indent=2, default=str))
        return 0
    print(render(r, args.clean, args.close_vscode))
    rc = 0
    if args.clean and args.apply:
        print("")
        rc = apply(r, args.close_vscode)
    elif args.clean:
        print("\nDry run: nothing changed. Run `gnomonkit ram --clean --apply` in a terminal to do it.")
    if args.health:
        print("")
        line = health_line(r)
        if line:
            print(line)
            rc = max(rc, 1 if r["commit"]["low"] else 0)
        sys.stdout.flush()
        rc = max(rc, dispatch_run("health", *(["--fix"] if args.apply else []),
                                  *(["--yes"] if args.apply and getattr(args, "yes", False) else [])))
    return rc
