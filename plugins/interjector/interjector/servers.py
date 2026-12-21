"""Long-running servers this plugin starts, and whether each still runs the code that is installed.

A server started from one plugin version keeps that version's code in memory until it is restarted: after a
plugin update the board server, for one, keeps answering from the old folder, so a new route (or a fix) is
merged, installed and still not live, with nothing saying so. Each server records itself here when it starts:

    $GNOMONKIT_HOME/dispatch/servers/<name>.json
        {name, pid, created, version, root, started, restart}

`version` and `root` are read from the plugin folder the server's code was loaded from, at start (the folder
may be gone after an update). `created` is the process's start time as the process table gives it, so a
recycled pid is not taken for the server. `restart` is the plain words for how to restart it the intended way.

`outdated()` is what the session health check reads (finding `server-outdated`): a recorded server whose
process still runs and whose version is not the version Claude Code's record of installed plugins
($CLAUDE_CONFIG_DIR/plugins/installed_plugins.json, user scope) names now. A record whose process is gone is
stale and dropped. Standard library only; nothing here raises on a missing or broken file.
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

PLUGIN = "interjector"
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
POSIX_SLACK_S = 120      # ps gives elapsed time to the second; a posix start time is matched within this


def plugin_root() -> Path:
    return Path(__file__).resolve().parents[1]


def plugin_version(root: Path | None = None) -> str:
    """The version in the plugin's .claude-plugin/plugin.json, or "" when it cannot be read."""
    root = plugin_root() if root is None else Path(root)
    try:
        data = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    v = data.get("version") if isinstance(data, dict) else None
    return v if isinstance(v, str) else ""


def installed_entry(plugin: str = PLUGIN) -> dict:
    """The user-scope entry Claude Code's record of installed plugins holds for `plugin` ({} when none)."""
    cfg = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip() or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
            plugins = json.load(fh).get("plugins") or {}
        keys = sorted(k for k in plugins if k.split("@", 1)[0] == plugin)
    except (OSError, ValueError, AttributeError):
        return {}
    for key in keys:
        for entry in plugins.get(key) if isinstance(plugins.get(key), list) else []:
            if isinstance(entry, dict) and entry.get("scope") == "user" and isinstance(entry.get("version"), str):
                return entry
    return {}


def installed_version(plugin: str = PLUGIN) -> str:
    """The user-scope version Claude Code's record of installed plugins names for `plugin`, or ""."""
    return installed_entry(plugin).get("version", "")


def installed_root(plugin: str = PLUGIN) -> Path | None:
    """The folder the installed `plugin` lives in, when the record names one that exists."""
    p = str(installed_entry(plugin).get("installPath") or "")
    return Path(p) if p and os.path.isdir(p) else None


def servers_dir() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "servers"


def _path(name: str) -> Path:
    if not _NAME.match(name or ""):
        raise ValueError(f"bad server name {name!r}")
    return servers_dir() / f"{name}.json"


def _created(pid: int, procs=None) -> float | None:
    procs = GR.process_table() if procs is None else procs
    for p in procs:
        if p.get("pid") == pid:
            return p.get("created") or 0
    return None


def register(name: str, restart: str, pid: int | None = None, root: Path | None = None, procs=None,
             now: float | None = None, port: int | None = None) -> dict:
    """Record the running server `name` (this process unless `pid`). Returns the record; never raises on I/O."""
    pid = os.getpid() if pid is None else int(pid)
    rec = {"name": name, "pid": pid, "created": _created(pid, procs) or 0,
           "version": plugin_version(root), "root": str(plugin_root() if root is None else root),
           "started": time.time() if now is None else now, "restart": restart}
    if port is not None:
        rec["port"] = int(port)
    p = _path(name)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass
    return rec


def unregister(name: str, pid: int | None = None) -> None:
    """Drop the record of `name` when it is this process's (a newer server's record is left alone)."""
    pid = os.getpid() if pid is None else int(pid)
    p = _path(name)
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(rec, dict) and rec.get("pid") == pid:
            p.unlink()
    except (OSError, ValueError):
        pass


def _same_process(rec: dict, procs: list) -> bool:
    got = _created(rec.get("pid"), procs)
    if got is None:
        return False
    want = rec.get("created") or 0
    if not want or not got:
        return True                     # the start time is unknown on one side: the pid is all there is
    if os.name == "nt":
        return got == want
    return abs(float(got) - float(want)) <= POSIX_SLACK_S


def running(procs=None) -> list:
    """The recorded servers whose process still runs. Records of processes that are gone are removed."""
    d = servers_dir()
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return []
    if not files:
        return []
    procs = GR.process_table() if procs is None else procs
    if not procs:
        return []                       # the process table could not be read: say nothing rather than guess
    out = []
    for f in files:
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("pid"), int):
            continue
        if _same_process(rec, procs):
            out.append(rec)
        else:
            try:
                f.unlink()
            except OSError:
                pass
    return out


def outdated(procs=None, installed: str | None = None) -> list:
    """Running servers whose code is not the installed version: [{name, pid, version, installed, restart}]."""
    installed = installed_version() if installed is None else installed
    if not installed:
        return []
    return [dict(r, installed=installed) for r in running(procs)
            if str(r.get("version") or "") != installed]
