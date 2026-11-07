"""Other machines dispatch can reach: a hosts list, an ssh transport, and one merged view of every host's sessions.

The user lists their machines in their own settings, never in this repository. Either the profile
(`personal.toml`):

    [[dispatch.hosts]]
    name     = "box"                 # what --host takes; letters, digits, . _ -
    ssh      = "me@example.com"      # or "ssh -p 2222 me@example.com": how to reach it
    dispatch = "python3 ~/.gnomonkit/dispatch.py"   # the command that runs dispatch there (default: dispatch.py)
    claude   = "claude"              # the claude command there (default: claude)
    start    = "~/work"              # optional: the folder the command starts in (the grants there see it)
    shell    = "posix"               # "posix" (default) or "windows": how arguments are quoted for it

or GNOMONKIT_DISPATCH_HOSTS (a JSON list of the same objects), which wins. Nothing here names a machine.

Everything goes over `ssh` with BatchMode on (a password prompt would hang an unattended run). The program is
`ssh`, or the JSON list in GNOMONKIT_DISPATCH_SSH (tests put a fake there). The remote end runs the same
dispatch, so its own trust levels, grants and cap decide: over ssh it has no terminal, so its grants apply
(a session in the folder `start` names, or the login folder, is the asker). Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
LOCAL = "local"
TAKES_VALUE = set("-B -b -c -D -E -e -F -I -i -J -L -l -m -O -o -p -Q -R -S -W -w".split())
TIMEOUT_S = 40.0
CONNECT_S = 10
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class Host:
    name: str
    ssh: tuple          # the ssh options and destination, without the program
    dispatch: str = "dispatch.py"
    claude: str = "claude"
    start: str = ""
    shell: str = "posix"


def ssh_program() -> list:
    raw = (os.environ.get("GNOMONKIT_DISPATCH_SSH") or "").strip()
    if raw:
        try:
            v = json.loads(raw)
        except ValueError:
            v = None
        if isinstance(v, list) and v and all(isinstance(x, str) and x for x in v):
            return list(v)
    return ["ssh"]


def _parse_ssh(spec) -> tuple:
    """The tokens after the program, the destination last; raises ValueError."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("ssh is missing (user@host, or ssh with options)")
    toks = shlex.split(spec, posix=True)
    if toks and Path(toks[0]).stem.lower() == "ssh":
        toks = toks[1:]
    if not toks:
        raise ValueError("ssh names no destination")
    dest = toks[-1]
    if len(toks) > 1 and toks[-2] in TAKES_VALUE:   # `ssh -p 22`: the last word is a port, not a destination
        raise ValueError("ssh names no destination (user@host)")
    if dest.startswith("-") or any(c.isspace() for c in dest):
        raise ValueError("the last word of ssh must be the destination (user@host), not an option")
    return tuple(toks)


def _entries() -> tuple:
    """(list of raw host objects, problems)."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_HOSTS") or "").strip()
    if raw:
        try:
            v = json.loads(raw)
        except ValueError:
            return [], ["GNOMONKIT_DISPATCH_HOSTS is not JSON"]
        return (v if isinstance(v, list) else []), ([] if isinstance(v, list) else
                                                    ["GNOMONKIT_DISPATCH_HOSTS is not a list"])
    try:
        import ij_naming as N
        v = N.profile_table("dispatch").get("hosts")
    except Exception:  # noqa: BLE001 - settings are optional; never the reason a command fails
        return [], []
    if v is None:
        return [], []
    return (v if isinstance(v, list) else []), ([] if isinstance(v, list) else ["[dispatch] hosts is not a list"])


def load() -> tuple:
    """(hosts, problems): every valid entry; a bad one is skipped and named in problems."""
    items, problems = _entries()
    hosts, seen = [], set()
    for i, it in enumerate(items):
        label = f"host {i + 1}"
        if not isinstance(it, dict):
            problems.append(f"{label}: not a table")
            continue
        name = str(it.get("name") or "")
        label = f"host {name or i + 1}"
        try:
            if not NAME_RE.match(name) or name.lower() == LOCAL:
                raise ValueError("name must be letters, digits, . _ - (and not 'local')")
            if name.lower() in seen:
                raise ValueError("name is used twice")
            shell = str(it.get("shell") or "posix").lower()
            if shell not in ("posix", "windows"):
                raise ValueError("shell must be posix or windows")
            hosts.append(Host(name=name, ssh=_parse_ssh(it.get("ssh")),
                              dispatch=str(it.get("dispatch") or "dispatch.py"),
                              claude=str(it.get("claude") or "claude"),
                              start=str(it.get("start") or ""), shell=shell))
            seen.add(name.lower())
        except ValueError as e:
            problems.append(f"{label}: {e}")
    return hosts, problems


def find(name: str) -> Host:
    hosts, problems = load()
    for h in hosts:
        if h.name.lower() == str(name).lower():
            return h
    known = ", ".join(h.name for h in hosts) or "none set ([[dispatch.hosts]] in the profile, or GNOMONKIT_DISPATCH_HOSTS)"
    raise LookupError(f"no host named '{name}' (known: {known})" + (f"; problems: {'; '.join(problems)}" if problems else ""))


def _quote(host: Host, word: str) -> str:
    if host.shell == "windows":
        return subprocess.list2cmdline([word])
    return shlex.quote(word)


def remote_line(host: Host, command: str, argv) -> str:
    """The one string the remote shell runs: `command` as the user wrote it (their own setting), then each
    argument quoted for that shell, after a cd to `start` when set."""
    line = command + "".join(" " + _quote(host, str(a)) for a in argv)
    if host.start:
        if host.shell == "posix" and host.start == "~":
            start = "~"
        elif host.shell == "posix" and host.start.startswith("~/"):
            start = "~/" + shlex.quote(host.start[2:])
        else:
            start = _quote(host, host.start)
        line = f"cd {start} && {line}"
    return line


def ssh_argv(host: Host, line: str) -> list:
    return [*ssh_program(), *host.ssh[:-1], "-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_S}",
            host.ssh[-1], line]


def run(host: Host, command: str, argv, stdin: str | None = None, timeout: float = TIMEOUT_S) -> tuple:
    """(returncode, stdout, stderr). 255 with a reason in stderr when ssh could not run or timed out."""
    cmd = ssh_argv(host, remote_line(host, command, argv))
    try:
        r = subprocess.run(cmd, input=stdin if stdin is not None else None,
                           stdin=None if stdin is not None else subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return 255, "", f"{host.name}: no answer within {int(timeout)} s"
    except OSError as e:
        return 255, "", f"{host.name}: ssh could not start ({e.__class__.__name__})"
    return r.returncode, r.stdout or "", r.stderr or ""


def fetch_agents(host: Host) -> tuple:
    """(entries, error) of `claude agents --json --all` on the host."""
    rc, out, err = run(host, host.claude, ["agents", "--json", "--all"])
    if rc != 0:
        tail = (err.strip().splitlines() or [""])[-1][:160]
        return [], f"ssh to {host.name} exited {rc}" + (f": {tail}" if tail else "")
    try:
        data = json.loads(out or "[]")
    except ValueError:
        return [], f"{host.name}: claude agents printed something that is not JSON"
    if not isinstance(data, list):
        return [], f"{host.name}: claude agents did not print a JSON array"
    return [d for d in data if isinstance(d, dict)], None


def revive_status(host: Host) -> tuple:
    """(rows, summary, error): what the host's last revive run did, from `dispatch revive --status --json`."""
    rc, out, err = run(host, host.dispatch, ["revive", "--status", "--json"])
    if rc != 0:
        return [], "", f"revive status on {host.name}: exited {rc}"
    try:
        data = json.loads(out or "{}")
    except ValueError:
        return [], "", f"revive status on {host.name}: not JSON"
    if not isinstance(data, dict):
        return [], "", f"revive status on {host.name}: not an object"
    rows = [r for r in data.get("rows") or [] if isinstance(r, dict)]
    return rows, str(data.get("summary") or ""), None


def gather(only: str | None = None, with_revive: bool = True) -> list:
    """Every host's sessions and revive report, one dict per host:
    {host, entries, error, revived: [rows], revive_summary, revive_error}. Hosts are asked in parallel."""
    from concurrent.futures import ThreadPoolExecutor
    hosts, _ = load()
    if only:
        hosts = [find(only)]
    if not hosts:
        return []

    def one(h: Host) -> dict:
        entries, error = fetch_agents(h)
        out = {"host": h.name, "entries": entries, "error": error, "revived": [], "revive_summary": "",
               "revive_error": None}
        if with_revive and not error:
            out["revived"], out["revive_summary"], out["revive_error"] = revive_status(h)
        return out

    with ThreadPoolExecutor(max_workers=min(8, len(hosts))) as pool:
        return list(pool.map(one, hosts))


def app_route(host: Host | None, entry: dict) -> str:
    """How the user opens a running background primary from the Claude app (phone, desktop) or a terminal."""
    name = entry.get("name") or entry.get("id") or "the session"
    sid = entry.get("id") or "<id>"
    if host is None:
        return f"Claude app > Code > '{name}', or `claude attach {sid}`"
    return (f"Claude app > Code > '{name}' (on {host.name}), or `ssh -t {' '.join(host.ssh)} {host.claude} "
            f"attach {sid}`")
