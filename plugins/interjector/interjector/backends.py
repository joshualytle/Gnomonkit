"""Session backends: where dispatch reads its sessions from.

The default backend is Claude Code itself (`claude agents --json --all`), and nothing here changes it. A
second backend can be switched on for another tool that runs Claude Code agents and keeps its own session
registry; the first one is `beluga`, which reads Beluga's folder on disk and never writes to it.

A backend is an object with:

    name        short id, the prefix of its session ids ("claude", "beluga")
    writable    whether spawn / message / stop can reach it (False: list only)
    list()      -> (entries, error): rows shaped like one `claude agents --json` entry, plus "backend": name
    stop(id)    -> error string or None
    message(id, text) -> error string or None

`list` and the board show every enabled backend's rows with the same states (waiting / busy / idle / ended).
Actions that need a session the backend cannot reach are refused with a sentence saying where to do it.

Enable extra backends with GNOMONKIT_DISPATCH_BACKENDS (a JSON list, e.g. ["beluga"]) or, in the profile,
`[dispatch] backends = ["beluga"]`. Beluga's folder is $BELUGA_HOME, else ~/.beluga, or `beluga_home` in the
same table / GNOMONKIT_DISPATCH_BELUGA_HOME. Nothing is enabled by default, and nothing here runs a program.
Standard library only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

CLAUDE = "claude"
BELUGA = "beluga"
KNOWN = (BELUGA,)           # the optional backends; "claude" is always on
MAX_BYTES = 8 * 1024 * 1024  # a registry file larger than this is not read


def _table() -> dict:
    try:
        import ij_naming as N
        return N.profile_table("dispatch")
    except Exception:  # noqa: BLE001 - settings are optional; never the reason a command fails
        return {}


def enabled_names() -> tuple:
    """(names of the extra backends switched on, problems)."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_BACKENDS") or "").strip()
    problems: list = []
    if raw:
        try:
            v = json.loads(raw)
        except ValueError:
            return [], ["GNOMONKIT_DISPATCH_BACKENDS is not JSON"]
    else:
        v = _table().get("backends")
    if v is None:
        return [], []
    if not isinstance(v, list):
        return [], ["backends is not a list"]
    names = []
    for item in v:
        n = str(item).strip().lower()
        if n == CLAUDE or n in names:
            continue
        if n not in KNOWN:
            problems.append("unknown backend %r (known: %s)" % (n, ", ".join(KNOWN)))
            continue
        names.append(n)
    return names, problems


def beluga_home() -> Path:
    raw = (os.environ.get("GNOMONKIT_DISPATCH_BELUGA_HOME") or str(_table().get("beluga_home") or "")
           or os.environ.get("BELUGA_HOME") or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".beluga"


def _read_json(path: Path):
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class BelugaBackend:
    """Beluga's sessions, read from its folder. Read-only by design.

    Beluga keeps each agent's workspace in `workspaces.json` (path, branch, name, the Claude session it
    resumes, archived or not). What an agent is doing right now (running, waiting for you) lives in the
    running daemon's memory and is reachable only through its token-gated local socket, which this backend
    does not open. So a workspace that is not archived shows as `idle`, and an archived one as `ended`;
    "waiting" needs the live adapter (docs/specs/beluga-integration.md, phase 2).
    """
    name = BELUGA
    writable = False

    def __init__(self, home: Path | None = None):
        self.home = Path(home) if home else beluga_home()

    def list(self) -> tuple:
        path = self.home / "workspaces.json"
        if not path.exists():
            return [], None if not self.home.exists() else None
        data = _read_json(path)
        recs = data.get("workspaces") if isinstance(data, dict) else None
        if not isinstance(recs, list):
            return [], "Beluga's workspaces.json is not in the shape this version reads"
        out = []
        for r in recs:
            if not isinstance(r, dict) or not r.get("id") or not r.get("path"):
                continue
            created = r.get("createdAt")
            row = {"id": "%s:%s" % (BELUGA, r["id"]), "backend": BELUGA, "kind": BELUGA, "source": "registry",
                   "name": r.get("name") or str(r["id"]), "cwd": str(r["path"]),
                   "sessionId": r.get("sessionId") or None, "branch": r.get("branch") or None}
            if isinstance(created, (int, float)):
                row["startedAt"] = created
            if not r.get("archived"):
                row["status"] = "idle"
            out.append(row)
        return out, None

    def stop(self, session_id: str) -> str | None:
        return "Beluga session %s: stop its agent in Beluga (dispatch only reads Beluga's sessions)" % session_id

    def message(self, session_id: str, text: str) -> str | None:
        return "Beluga session %s: send the message in Beluga (dispatch only reads Beluga's sessions)" % session_id


def make(name: str):
    return BelugaBackend() if name == BELUGA else None


def extra_entries() -> tuple:
    """(entries of every enabled extra backend, error text or None). A broken backend adds an error, never
    hides the Claude Code sessions."""
    names, problems = enabled_names()
    entries, errors = [], list(problems)
    for n in names:
        b = make(n)
        try:
            rows, err = b.list()
        except Exception as e:  # noqa: BLE001 - one backend's failure is not the session list's failure
            rows, err = [], "%s backend failed (%s)" % (n, type(e).__name__)
        entries.extend(rows)
        if err:
            errors.append("%s: %s" % (n, err))
    return entries, ("; ".join(errors) or None)


def for_entry(entry) -> object | None:
    """The backend an entry belongs to, or None for a Claude Code session."""
    n = entry.get("backend") if isinstance(entry, dict) else None
    return make(n) if n in KNOWN else None


def for_id(entries, raw) -> object | None:
    """The extra backend that owns the session `raw` names (its id), or None."""
    s = str(raw or "").strip()
    for e in entries or ():
        if isinstance(e, dict) and s and s == str(e.get("id") or ""):
            return for_entry(e)
    return None
