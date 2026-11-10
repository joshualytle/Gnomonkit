"""gnomonkit ram: where the memory goes, and a cleanup the user runs.

    gnomonkit ram [--json]                       free memory, the biggest process groups, each Claude session's
                                                 share, and what a cleanup would stop
    gnomonkit ram --clean                        the cleanup plan, as a dry run: nothing changes
    gnomonkit ram --clean --apply                carry it out          from a terminal, or with --yes
    gnomonkit ram --clean --close-vscode ...     also ask the editor to close (its tab sessions end with it)
    gnomonkit ram ... --health                   then run the primaries health check (`dispatch.py health`);
                                                 with --apply it fixes what it can (`health --fix`)

What a cleanup stops, and nothing else:
  - background sessions that session-dispatch started and that are finished: the subs `stop-finished` would stop,
    retired primaries whose process still runs, and idle subs whose primary is retired or gone;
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

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GB = 1024 ** 3
TOP_GROUPS = 10
SETTLE_S = 5.0                       # after stopping sessions, how long before looking for their leftovers
EDITOR_NAMES = ("code", "code - insiders", "codium")
HELPER_NAMES = ("dart", "dartaotruntime", "python", "python3", "pythonw", "node", "uv", "uvx", "deno", "bun")
HELPER_PATTERNS = re.compile(r"mcp|language[-_]server|analysis[-_]server|--lsp\b|\blsp\b", re.I)
WORKING = ("working", "busy", "running")


# ---- collecting (each one replaced in tests) -----------------------------------------------------
def memory() -> dict:
    """{"total": bytes, "free": bytes}; empty when this platform's numbers cannot be read."""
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
            return {"total": int(ms.ullTotalPhys), "free": int(ms.ullAvailPhys)}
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


_PS = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,WorkingSetSize,"
       "@{n='Created';e={if($_.CreationDate){$_.CreationDate.ToFileTimeUtc()}else{0}}},"
       "@{n='Cmd';e={if($_.CommandLine){$_.CommandLine.Substring(0,[Math]::Min(400,$_.CommandLine.Length))}else{''}}}"
       " | ConvertTo-Json -Compress")


def processes() -> list:
    """[{pid, ppid, name, bytes, created, cmd}] for every process this user can see; [] when unreadable."""
    try:
        if os.name == "nt":
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                               stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            data = json.loads(r.stdout or "[]")
            data = data if isinstance(data, list) else [data]
            return [{"pid": int(d.get("ProcessId") or 0), "ppid": int(d.get("ParentProcessId") or 0),
                     "name": str(d.get("Name") or ""), "bytes": int(d.get("WorkingSetSize") or 0),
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
        g = acc.setdefault(base_name(p["name"]), {"name": base_name(p["name"]), "count": 0, "bytes": 0})
        g["count"] += 1
        g["bytes"] += p["bytes"]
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
        parent = by_pid.get(p["ppid"])
        if p["ppid"] in (0, 4) or (parent is not None and parent.get("created", 0) <= p.get("created", 0)):
            continue
        out.append(p)
    return out


def sessions(procs: list, entries: list, rows: list | None) -> list:
    """Each running Claude Code session: its pid, own and child memory, role from dispatch, and whether a cleanup
    stops it (`stop`: why, or "")."""
    by_pid = {p["pid"]: p for p in procs}
    kids = _children(procs)
    rows = rows or []
    row_by_id = {str(r.get("id") or ""): r for r in rows}
    row_by_name = {}
    for r in rows:
        row_by_name.setdefault(str(r.get("name") or ""), r)
    out = []
    for e in entries:
        pid = int(e.get("pid") or 0)
        if not pid or pid not in by_pid:
            continue
        sid = str(e.get("sessionId") or "")
        sid8 = str(e.get("id") or sid[:8])
        row = row_by_id.get(sid8) or row_by_id.get(sid[:8]) or {}
        role = str(row.get("role") or "")
        state = str(e.get("state") or row.get("state") or "").lower()
        stop = ""
        if e.get("kind") == "background" and state not in WORKING:     # a working session is never stopped
            if role == "retired":
                stop = "retired primary, idle"
            elif role == "sub":
                parent = row_by_name.get(str(row.get("parent") or ""))
                if not parent or parent.get("role") == "retired" or parent.get("state") == "ended":
                    stop = "idle sub whose primary is retired or gone"
        own = by_pid[pid]["bytes"]
        out.append({"pid": pid, "id": sid8, "sessionId": sid, "name": e.get("name") or row.get("name") or "",
                    "kind": e.get("kind") or "", "state": state, "role": role, "bytes": own,
                    "children": subtree_bytes(pid, kids), "stop": stop})
    return sorted(out, key=lambda s: -(s["bytes"] + s["children"]))


def build(mem: dict, procs: list, entries: list, rows, finished, errors: list) -> dict:
    sess = sessions(procs, entries, rows)
    seen = {s["id"] for s in sess if s["stop"]}
    fin = [f for f in (finished or []) if isinstance(f, dict) and f.get("action") == "stop"
           and str(f.get("id") or "") not in seen]
    by_id = {s["id"]: s for s in sess}
    for f in fin:
        s = by_id.get(str(f.get("id") or ""))
        if s is not None:
            s["stop"] = "finished sub (stop-finished)"
    orph = orphans(procs)
    editor = [p for p in procs if base_name(p["name"]) in EDITOR_NAMES]
    stop_bytes = sum(s["bytes"] + s["children"] for s in sess if s["stop"]) + sum(p["bytes"] for p in orph)
    return {"memory": mem, "groups": groups(procs), "sessions": sess, "finished": fin, "orphans": orph,
            "editor": {"count": len(editor), "bytes": sum(p["bytes"] for p in editor)},
            "reclaimable": stop_bytes, "errors": [e for e in errors if e]}


def collect() -> dict:
    procs = processes()
    entries, err1 = agents()
    rows, err2 = dispatch("list", "--all", "--local")
    finished, err3 = dispatch("stop-finished", "--dry-run")
    errors = [err1, err2, err3] + ([] if procs else ["the process list could not be read"])
    return build(memory(), procs, entries, rows if isinstance(rows, list) else None, finished, errors)


# ---- output --------------------------------------------------------------------------------------
def gb(n) -> str:
    return "%.1f GB" % ((n or 0) / GB)


def render(r: dict, clean: bool, close_editor_too: bool) -> str:
    m = r["memory"]
    lines = []
    if m:
        lines.append("Memory: %s free of %s" % (gb(m.get("free")), gb(m.get("total"))))
    lines.append("")
    lines.append("Biggest process groups:")
    for g in r["groups"]:
        lines.append("  %-24s x%-4d %s" % (g["name"], g["count"], gb(g["bytes"])))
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
        print("Stopping finished subs (dispatch.py stop-finished):")
        failed += dispatch_run("stop-finished") != 0
    for s in r["sessions"]:
        if s["stop"] and not s["stop"].startswith("finished sub"):
            print("Stopping %s %s (%s):" % (s["id"], s["name"], s["stop"]))
            failed += dispatch_run("stop", s["sessionId"] or s["id"]) != 0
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


def cmd_ram(args) -> int:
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
        sys.stdout.flush()
        rc = max(rc, dispatch_run("health", *(["--fix"] if args.apply else []),
                                  *(["--yes"] if args.apply and getattr(args, "yes", False) else [])))
    return rc
