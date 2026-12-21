"""Which stored tokens which projects' sessions may read: the owner's list, and what reads it.

The owner keeps service tokens in user-level environment variables so sessions can do work over an API. A
session is refused (or the owner is prompted) when it reads one on its own, so this file says, per variable,
which projects' sessions may use it, and `gnomonkit tokens run` runs a command with the variable injected
into that command's environment only, never printing it. The file is ~/.gnomonkit/token-access.toml
(GNOMONKIT_HOME moves it). Default deny: with no file, a file with a problem, or no entry that matches, a
session is refused.

    version = 1
    session_vars = ["SOME_VAR"]       # copied into every session dispatch starts, when its environment lacks it
    op_var = "SOME_VAR"               # the variable the `op` guard expects (the 1Password service account token)
    [[token]]
    variable = "SOME_VAR"
    projects = ["<folder>", "<folder>/*", "<folder>/**", "*"]

A project pattern is a folder, `<dir>/*` (any folder directly under it), `<dir>/**` (any depth) or `*`
(every project); a worktree counts as the project it was made from. Only the owner changes the file, with
`gnomonkit tokens` in a terminal. This module reads it; it is copied byte for byte into core/hooks and
interjector/hooks, and a test keeps the two equal. Stdlib only. Values are never logged, printed or stored.
"""
from __future__ import annotations

import os
import re
import sys

import gk_grants as G

VERSION = 1
NAME = "token-access.toml"
VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
KEYS = ("version", "session_vars", "op_var", "token")
TOKEN_KEYS = ("variable", "projects")
ANYWHERE = "*"
# Names that are never a token to hand over: they steer the shell, Python or Claude Code itself.
RESERVED = {"PATH", "PATHEXT", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "COMSPEC", "SYSTEMROOT", "HOME",
            "USERPROFILE", "TEMP", "TMP", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CONFIG_DIR",
            "GNOMONKIT_HOME", "NODE_OPTIONS", "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES"}


def tokens_path() -> str:
    return os.path.join(G.gnomonkit_home(), NAME)


def valid_name(name) -> str | None:
    """None when `name` can be the name of a token variable, else why not."""
    if not isinstance(name, str) or not VAR_NAME.match(name):
        return "%r is not a variable name (letters, digits and _, not starting with a digit)" % (name,)
    if name.upper() in RESERVED:
        return "%s steers the shell or Claude Code itself, so it can't be handed to a session" % name
    return None


class Entry:
    __slots__ = ("index", "variable", "projects", "source")

    def __init__(self, index, variable, projects, source):
        self.index, self.variable, self.projects, self.source = index, variable, projects, source


class Loaded:
    __slots__ = ("path", "status", "problems", "entries", "session_vars", "op_var", "data")

    def __init__(self, path, status, problems, entries, session_vars, op_var, data):
        self.path, self.status, self.problems, self.entries = path, status, problems, entries
        self.session_vars, self.op_var, self.data = session_vars, op_var, data

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "missing")


def _pattern(raw, n: int, problems: list):
    if raw == ANYWHERE:
        return G.Pattern(ANYWHERE, "anywhere")
    try:
        p = G.parse_pattern(raw, "projects")
    except ValueError as e:
        problems.append("token %d: %s" % (n, e))
        return None
    if p.kind == "same":
        problems.append("token %d: same-project is not a project" % n)
        return None
    return p


def check(data) -> tuple:
    """(status, problems, entries, session_vars, op_var). status: ok | invalid. A problem anywhere makes the
    whole file refuse everything."""
    problems: list = []
    if not isinstance(data, dict):
        return "invalid", ["the file is not a table"], [], [], None
    for k in data:
        if k not in KEYS:
            problems.append("unknown key %r" % k)
    if data.get("version") != VERSION:
        problems.append("version must be %d" % VERSION)
    names = data.get("session_vars", [])
    if not isinstance(names, list):
        problems.append("session_vars must be a list of variable names")
        names = []
    for n in names:
        why = valid_name(n)
        if why:
            problems.append("session_vars: " + why)
    op_var = data.get("op_var")
    if op_var is not None:
        why = valid_name(op_var)
        if why:
            problems.append("op_var: " + why)
            op_var = None
    tables = data.get("token", [])
    entries = []
    if not isinstance(tables, list):
        problems.append("token must be a list of [[token]] tables")
        tables = []
    for i, t in enumerate(tables, 1):
        if not isinstance(t, dict):
            problems.append("token %d: not a table" % i)
            continue
        for k in t:
            if k not in TOKEN_KEYS:
                problems.append("token %d: unknown key %r" % (i, k))
        var = t.get("variable")
        why = valid_name(var)
        if why:
            problems.append("token %d: %s" % (i, why))
        raw = t.get("projects")
        if not isinstance(raw, list) or not raw:
            problems.append("token %d: projects must be a non-empty list of folders" % i)
            continue
        pats = [p for p in (_pattern(r, i, problems) for r in raw) if p is not None]
        if not why and len(pats) == len(raw):
            entries.append(Entry(i, var, pats, t))
    status = "invalid" if problems else "ok"
    return status, problems, entries, [n for n in names if isinstance(n, str)], op_var


def load(path: str | None = None) -> Loaded:
    path = path or tokens_path()
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return Loaded(path, "missing", [], [], [], None, {})
    except OSError as e:
        return Loaded(path, "unreadable", ["could not read the file (%s)" % e.__class__.__name__], [], [], None, {})
    try:
        data = G.parse_toml(raw.decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        return Loaded(path, "invalid", ["not valid TOML (%s)" % e], [], [], None, {})
    status, problems, entries, names, op_var = check(data)
    return Loaded(path, status, problems, entries if status == "ok" else [], names if status == "ok" else [],
                  op_var if status == "ok" else None, data)


class Decision:
    __slots__ = ("allowed", "variable", "project", "entry", "reason", "unchecked")

    def __init__(self, allowed, variable, project, entry=None, reason="", unchecked=False):
        self.allowed, self.variable, self.project = allowed, variable, project
        self.entry, self.reason, self.unchecked = entry, reason, unchecked

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "variable": self.variable, "project": self.project,
                "entry": self.entry, "reason": self.reason, "unchecked": self.unchecked}


def decide(variable: str, project, loaded: Loaded | None = None, checked: bool | None = None) -> Decision:
    """May a session whose project is `project` read `variable`? Default deny. `checked` False (a person at
    a terminal, outside Claude Code) allows without a list: they need no permission from themselves."""
    if checked is None:
        checked = G.in_claude_code()
    proj = G.resolve(project) if project else ""
    if not checked:
        return Decision(True, variable, proj, reason="not checked (run outside a Claude Code session)",
                        unchecked=True)
    why = valid_name(variable)
    if why:
        return Decision(False, variable, proj, reason=why)
    loaded = loaded if loaded is not None else load()
    if not loaded.ok:
        return Decision(False, variable, proj, reason="%s is %s: %s" % (loaded.path, loaded.status,
                                                                     "; ".join(loaded.problems)))
    if not proj:
        return Decision(False, variable, proj, reason="the session's project is not known")
    np = G.norm(proj)
    for e in loaded.entries:
        if e.variable == variable and any(p.matches(np) for p in e.projects):
            return Decision(True, variable, proj, e.index, "token entry %d" % e.index)
    return Decision(False, variable, proj, reason=(
        "%s has no entries yet" % loaded.path if loaded.status == "missing"
        else "no entry lets this project read %s" % variable))


# ---- the values: only ever handed to a process's environment, never printed ---------------------
def user_value(name: str, env=None) -> str | None:
    """The variable's value: the process environment first, else the Windows user-level variable (set after
    this session started, so the session never saw it). None when it is not set or empty."""
    env = os.environ if env is None else env
    v = env.get(name)
    if v:
        return v
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                v, _kind = winreg.QueryValueEx(key, name)
            return v if isinstance(v, str) and v else None
        except (OSError, ImportError):
            return None
    return None


def session_env(loaded: Loaded | None = None, env=None) -> dict:
    """{name: value} for each session_vars entry the environment lacks and the user level has: what dispatch
    adds to the environment of a session it starts or revives. Nothing when there is no usable file."""
    loaded = loaded if loaded is not None else load()
    env = os.environ if env is None else env
    out = {}
    if not loaded.ok:
        return out
    for n in loaded.session_vars:
        if env.get(n):
            continue
        v = user_value(n, env)
        if v:
            out[n] = v
    return out
