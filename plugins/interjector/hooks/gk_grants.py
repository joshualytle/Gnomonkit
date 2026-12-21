"""Orchestration grants: which sessions may start, hand off to, message or stop sessions in which projects.

One file, ~/.gnomonkit/grants.toml (GNOMONKIT_HOME moves the folder), which only the user changes, with
`gnomonkit grants` or `gnomonkit setup security` in a terminal. A file that can't be read or has a problem,
an unknown `version`, or no grant that matches means refused.

No file yet means the user hasn't chosen. Then the default grant applies when a projects root is known
(default_root(): GNOMONKIT_PROJECTS_ROOT, the interjector's projects_root option, else the personal
profile's projects.root; never a drive root or the home folder): from `<root>/**` to `<root>/**`, every
action, which is what first-run setup offers. Every decision it makes says so. With no projects root
known either, everything is refused. A file with no grants in it refuses everything: that is how the
user's choice of "none" is kept.

    version = 1

    [[grant]]
    from = "<projects folder>/*"        # where the requesting session runs
    to = ["<projects folder>/*"]        # where it may act; "same-project" = its own project; "*" = anywhere
    except = ["<projects folder>/vault"]   # optional: never these, whatever `to` says
    actions = ["spawn", "handoff", "message", "stop"]
    agents = ["claude"]                 # who asks: "claude" (Claude Code sessions) or "assistant"

`agents` names who the grant is for. Claude Code sessions, and every check made for them (dispatch, the
interjector, the guard hook), ask as "claude". "assistant" is for an assistant runtime outside Claude Code
that asks `gnomonkit grants check --agent assistant` before it acts: a grant for one never covers the other,
and the default grant is for "claude" only. Other names are accepted in the file and refused until supported.

Paths are absolute and compared normalised: `~` expanded, `..` and symlinks resolved, one separator,
case-folded on Windows. `<dir>/*` is any folder directly under <dir>, `<dir>/**` any folder at any depth
under it, a plain path that folder only. A session's folder is its project: its repository root (the main
checkout's top level, so a linked worktree counts as its repository; else the directory, with
`<project>/.claude/worktrees/<name>` and `<project>.worktrees/<name>` read as <project>), on both sides of
a grant.

Inside one project a spawn grant covers more (implied_by_spawn()): a handoff into the same project, stopping
the asking session itself, and messaging or stopping a session dispatch started for the asking session.
Across projects, and for any other session, each action takes its own grant.

Who reads this: session-dispatch (spawn, handoff, stop) and the interjector's say, block and hold
(message) call authorize() before acting; so does the core guard hook, for the `claude` command lines an
agent runs itself (`claude --bg`, `claude stop|kill|rm|attach|respawn`) and for SendMessage to
another session; the core `gnomonkit grants` command shows and changes the file.

The grants apply unless the caller runs where only a person can be: CLAUDECODE absent and stdin and stdout
both a real terminal (in_claude_code()). An agent's tool shell has no terminal, so clearing CLAUDECODE
doesn't turn the checks off.
Each plugin installs on its own, so two byte-identical copies of this module ship, in
plugins/core/hooks/ and plugins/interjector/hooks/; a test fails when they differ.

The audit log is here too, for every caller: audit_append() writes one JSON line per event, append-only,
the file 0600. Orchestration decisions go to ~/.gnomonkit/dispatch/audit.jsonl (audit_path()); another
area passes its own name (audit_path("trust")). Never a brief or a message's text.

None of this is a sandbox. An agent with an unrestricted shell can start `claude` itself or reach the file
by means no check foresees. The checks stop the plain cases, the core guard hook keeps agents from editing
the file, and the log shows what happened.

Standard library only, no work at import time.
"""
from __future__ import annotations

import glob
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import time

VERSION = 1
ACTIONS = ("spawn", "handoff", "message", "stop")
AGENTS_SUPPORTED = ("claude", "assistant")   # other names are accepted in the file and ignored until supported
SAME_PROJECT = "same-project"
ANYWHERE = "*"
GRANT_KEYS = ("from", "to", "except", "actions", "agents")
GIT_TIMEOUT_S = 5
LIST_TIMEOUT_S = 15                  # `claude agents --json --all`, inside a hook's time limit
FIELD_MAX = 400                      # audit values are capped: the log records decisions, not payloads
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_AGENT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}$")


# ---- where things live -------------------------------------------------------------------------
def gnomonkit_home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def grants_path() -> str:
    return os.path.join(gnomonkit_home(), "grants.toml")


def audit_path(area: str = "dispatch") -> str:
    return os.path.join(gnomonkit_home(), re.sub(r"[^A-Za-z0-9_-]", "", area) or "dispatch", "audit.jsonl")


def _console(stream) -> bool:
    """True when `stream` is a real terminal. On Windows isatty() is also true of the NUL device, so a
    console is asked for its mode as well, which NUL has none of."""
    try:
        if stream is None or not stream.isatty():
            return False
        if os.name != "nt":
            return True
        import ctypes
        import msvcrt
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(mode)))
    except Exception:  # noqa: BLE001 - anything odd is not a terminal
        return False


def at_terminal(stdin=None, stdout=None) -> bool:
    """A person at a terminal: stdin and stdout both a real terminal (an agent's tool shell has neither)."""
    return _console(sys.stdin if stdin is None else stdin) and _console(sys.stdout if stdout is None else stdout)


def in_claude_code() -> bool:
    """Whether the grants apply: true unless this runs where only a person can be, which takes both
    CLAUDECODE absent (any value, even empty, means a Claude Code shell) and stdin and stdout a real
    terminal. Clearing CLAUDECODE from an agent's shell doesn't give it a terminal, so the checks still run.
    A person needs no grant from themselves; one who pipes the output gets checked like an agent."""
    return "CLAUDECODE" in os.environ or not at_terminal()


# ---- paths -------------------------------------------------------------------------------------
_MSYS = re.compile(r"^(?:/cygdrive|/mnt)?/([A-Za-z])(?=/|$)(.*)$", re.S | re.I)


def from_msys(p, windows=None) -> str:
    """A Git Bash, Cygwin or WSL drive path (/c/x, /cygdrive/c/x, /mnt/c/x) as Windows writes it (C:/x). Only
    on Windows: there `/c/x` would otherwise become `C:/c/x` (a folder on the current drive); elsewhere it is a
    real path. Every guard that reads a folder from the hook input goes through this before comparing it."""
    p = str(p)
    if not (os.name == "nt" if windows is None else windows):
        return p
    m = _MSYS.match(p.replace("\\", "/"))
    return "%s:%s" % (m.group(1).upper(), m.group(2) or "/") if m else p


def resolve(p) -> str:
    """For storing and showing: absolute, ~ expanded, Git Bash drive paths read as Windows ones, `..` and
    symlinks resolved, forward slashes."""
    p = os.path.realpath(os.path.abspath(os.path.expanduser(from_msys(str(p).strip()))))
    p = p.replace("\\", "/")
    if len(p) > 1 and p.endswith("/") and not re.match(r"^[A-Za-z]:/$", p):
        p = p.rstrip("/")
    return p


def norm(p) -> str:
    """For comparing: resolve(), then case-folded on Windows (its file system ignores case)."""
    p = resolve(p)
    return p.casefold() if os.name == "nt" else p


def _parent(p: str) -> str:
    head = p.rsplit("/", 1)[0] if "/" in p else p
    if head == "":
        return "/"
    if re.match(r"^[A-Za-z]:$", head):
        return head + "/"
    return head


def _under(p: str, base: str) -> bool:
    return p != base and p.startswith(base.rstrip("/") + "/")


_WORKTREE_PATH = re.compile(r"^(.+?)/\.claude/worktrees/[^/]+(?:/.*)?$|^(.+?)\.worktrees/[^/]+(?:/.*)?$", re.I)


def worktree_home(p: str) -> str:
    """The project a worktree path belongs to, by its form alone: `<project>/.claude/worktrees/<name>` and
    `<project>.worktrees/<name>` (and anything under them) are `<project>`; any other path is itself."""
    m = _WORKTREE_PATH.match(p)
    return (m.group(1) or m.group(2)) if m else p


def repo_root(folder) -> str:
    """The project `folder` belongs to, resolved for showing: the main checkout's top level, so a linked
    worktree counts as the repository it was made from; else the git top level; without git, the folder,
    with a worktree path (`<project>/.claude/worktrees/<name>`, `<project>.worktrees/<name>`) read as its
    project."""
    folder = str(folder)
    try:
        r = subprocess.run(["git", "-C", folder, "rev-parse", "--path-format=absolute", "--show-toplevel",
                            "--git-common-dir"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT_S, creationflags=NO_WINDOW)
        lines = [x.strip() for x in (r.stdout or "").splitlines()] if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        lines = []
    top = lines[0] if lines else ""
    common = lines[1] if len(lines) > 1 else ""
    if top and common and os.path.basename(common.rstrip("/\\")).lower() == ".git":
        main = os.path.dirname(common.rstrip("/\\"))
        if main and norm(main) != norm(top) and os.path.isdir(main):
            return resolve(main)
    if top:
        return resolve(top)
    return worktree_home(resolve(folder))


def session_entry(entries, session_id: str):
    """The `claude agents --json --all` entry for a session: exact id or sessionId, else a unique sessionId
    prefix of at least 8 characters (what `dispatch.py list` shows). None when there is none."""
    sid = str(session_id or "").strip()
    if not sid or not entries:
        return None
    rows = [e for e in entries if isinstance(e, dict)]
    for e in rows:
        if sid in (str(e.get("id") or ""), str(e.get("sessionId") or "")):
            return e
    if len(sid) >= 8:
        hits = [e for e in rows if str(e.get("sessionId") or "").startswith(sid)]
        if len(hits) == 1:
            return hits[0]
    return None


def session_folder(entries, session_id: str) -> str | None:
    e = session_entry(entries, session_id)
    cwd = e.get("cwd") if e else None
    return cwd if isinstance(cwd, str) and cwd.strip() else None


def _key(e: dict) -> str:
    return str(e.get("sessionId") or e.get("id") or "")


def find_requester(entries=None, session_id=None, pid=None, fallback=None) -> tuple:
    """(folder, problem) for the requesting session: its own folder as the session list reports it, found
    by its session id (CLAUDE_CODE_SESSION_ID unless given) and by its process (CLAUDE_PID), so a `cd` in its
    shell doesn't change it. When both are found and name different sessions, the folder is None and
    `problem` says why: one of the two was borrowed. When neither is listed, `fallback`, else the current
    folder."""
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID") if session_id is None else session_id
    pid = str((os.environ.get("CLAUDE_PID") if pid is None else pid) or "").strip()
    by_sid = session_entry(entries, sid or "")
    by_pid = None
    if pid.isdigit() and entries:
        hits = [e for e in entries if isinstance(e, dict) and str(e.get("pid")) == pid]
        by_pid = hits[0] if len(hits) == 1 else None
    if by_sid is not None and by_pid is not None and _key(by_sid) != _key(by_pid):
        return None, "the session id and the session's process name different sessions"
    e = by_sid if by_sid is not None else by_pid
    cwd = e.get("cwd") if e else None
    if isinstance(cwd, str) and cwd.strip() and os.path.isdir(cwd):
        return cwd, None
    return (fallback or os.getcwd()), None


def requester_dir(entries=None) -> str:
    """find_requester()'s folder, the current folder when it has none."""
    return find_requester(entries)[0] or os.getcwd()


CLAUDE_MISSING = "the claude command was not found on PATH or in VS Code's extensions folder"


def vscode_claude():
    """The newest Claude Code VS Code extension's own CLI binary, or None. With only the extension installed
    there is no `claude` on PATH, but the extension ships one under resources/native-binary."""
    roots = [os.environ.get("VSCODE_EXTENSIONS", "")]
    roots += [os.path.join(os.path.expanduser("~"), d, "extensions")
              for d in (".vscode", ".vscode-insiders", ".vscode-server")]
    found = []
    for root in filter(None, roots):
        for ext in glob.glob(os.path.join(root, "anthropic.claude-code-*")):
            m = re.match(r"anthropic\.claude-code-(\d+(?:\.\d+)*)", os.path.basename(ext))
            for name in ("claude.exe", "claude"):
                exe = os.path.join(ext, "resources", "native-binary", name)
                if m and os.path.isfile(exe) and os.access(exe, os.X_OK):
                    found.append((tuple(int(n) for n in m.group(1).split(".")), exe))
                    break
    return max(found)[1] if found else None


def claude_command():
    """The claude CLI as a command list: GNOMONKIT_CLAUDE_CMD (a JSON list, for tests and odd installs), else
    `claude` on PATH, else the VS Code extension's binary. None when there is none."""
    raw = os.environ.get("GNOMONKIT_CLAUDE_CMD")
    if raw:
        try:
            cmd = json.loads(raw)
        except ValueError:
            return None
        return [str(c) for c in cmd] if isinstance(cmd, list) and cmd else None
    exe = shutil.which("claude") or vscode_claude()
    return [exe] if exe else None


def fetch_sessions(timeout: float = LIST_TIMEOUT_S):
    """The `claude agents --json --all` listing, a list of dicts; None when it can't be had."""
    cmd = claude_command()
    if not cmd:
        return None
    try:
        r = subprocess.run([*cmd, "agents", "--json", "--all"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        rows = json.loads(r.stdout or "[]") if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return [e for e in rows if isinstance(e, dict)] if isinstance(rows, list) else None


def target_entries(entries, ref, partial: bool = False) -> list:
    """Every listing entry `ref` could name: an id or sessionId, a unique sessionId prefix of 8 or more, a
    name (any case), `name [ref]`; with `partial` (what `claude attach` accepts) also any entry whose name
    contains it or whose id starts with it. A caller that must be sure checks them all."""
    ref = str(ref or "").strip()
    rows = [e for e in (entries or []) if isinstance(e, dict)]
    if not ref or not rows:
        return []
    out = []
    m = re.match(r"^(.*?)\s*\[([^\[\]]+)\]$", ref)
    refs = [ref] + ([m.group(1).strip(), m.group(2).strip()] if m else [])
    for r in [x for x in refs if x]:
        e = session_entry(rows, r)
        if e is not None:
            out.append(e)
        low = r.casefold()
        for e in rows:
            name = str(e.get("name") or "").casefold()
            ids = [str(e.get(k) or "").casefold() for k in ("id", "sessionId")]
            if name == low or (partial and ((low in name) or any(i and i.startswith(low) for i in ids))):
                out.append(e)
    seen, uniq = set(), []
    for e in out:
        if id(e) not in seen:
            seen.add(id(e))
            uniq.append(e)
    return uniq


# ---- patterns ----------------------------------------------------------------------------------
class Pattern:
    """One `from`, `to` or `except` entry. kind: exact | children (/*) | descendants (/**) | anywhere (*) |
    same (same-project)."""

    __slots__ = ("raw", "kind", "base")

    def __init__(self, raw: str, kind: str, base: str = ""):
        self.raw, self.kind, self.base = raw, kind, base

    def matches(self, target: str, origin: str = "") -> bool:
        """`target` and `origin` are norm()ed folders."""
        if self.kind == "anywhere":
            return True
        if self.kind == "same":
            return bool(origin) and target == origin
        if self.kind == "exact":
            return target == self.base
        if self.kind == "children":
            return target != self.base and _parent(target) == self.base
        return _under(target, self.base)


def parse_pattern(raw, field: str) -> Pattern:
    """ValueError says what is wrong. `*` and `same-project` are valid only in `to`."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("%s entries must be folder paths (text)" % field)
    s = raw.strip()
    if s in (ANYWHERE, SAME_PROJECT):
        if field != "to":
            raise ValueError("%r is allowed only in `to`" % s)
        return Pattern(s, "anywhere" if s == ANYWHERE else "same")
    t = s.replace("\\", "/")
    kind = "exact"
    if t.endswith("/**"):
        kind, t = "descendants", t[:-3]
    elif t.endswith("/*"):
        kind, t = "children", t[:-2]
    t = t or "/"
    if re.match(r"^[A-Za-z]:$", t):
        t += "/"
    if any(ch in t for ch in "*?["):
        raise ValueError("%s: %r: a wildcard may only end a path, as /* or /**" % (field, s))
    if not os.path.isabs(os.path.expanduser(t)):
        raise ValueError("%s: %r is not an absolute path" % (field, s))
    return Pattern(s, kind, norm(t))


def pattern_text(folder, kind: str = "exact") -> str:
    """A folder as a pattern for the file: resolved, forward slashes, with /* or /** for those kinds."""
    base = resolve(folder)
    if kind == "children":
        return base.rstrip("/") + "/*"
    if kind == "descendants":
        return base.rstrip("/") + "/**"
    return base


# ---- TOML in -----------------------------------------------------------------------------------
def parse_toml(text: str) -> dict:
    """tomllib on Python 3.11+. Older Pythons get a small reader for the layout `gnomonkit grants` writes
    (tables, arrays of tables, strings, integers, booleans, arrays); anything else is a ValueError, which
    a caller treats as a malformed file: refused."""
    try:
        import tomllib
    except ModuleNotFoundError:
        return _small_toml(text)
    return tomllib.loads(text)


_ESC = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}


def _gap(s: str, i: int) -> int:
    """Past spaces, newlines and comments (inside an array)."""
    while i < len(s) and (s[i] in " \t\r\n" or s[i] == "#"):
        if s[i] == "#":
            while i < len(s) and s[i] != "\n":
                i += 1
        else:
            i += 1
    return i


def _scalar(s: str, i: int):
    while i < len(s) and s[i] in " \t":
        i += 1
    if i >= len(s) or s[i] in "\r\n":
        raise ValueError("missing value")
    ch = s[i]
    if ch in "\"'":
        if s.startswith(ch * 3, i):
            raise ValueError("multi-line strings need Python 3.11+")
        out, i = [], i + 1
        while i < len(s) and s[i] != ch:
            if s[i] == "\n":
                raise ValueError("unterminated string")
            if ch == '"' and s[i] == "\\":
                nxt = s[i + 1:i + 2]
                if nxt in _ESC:
                    out.append(_ESC[nxt])
                    i += 2
                    continue
                if nxt in ("u", "U"):
                    n = 4 if nxt == "u" else 8
                    out.append(chr(int(s[i + 2:i + 2 + n], 16)))
                    i += 2 + n
                    continue
                raise ValueError("bad escape")
            out.append(s[i])
            i += 1
        if i >= len(s):
            raise ValueError("unterminated string")
        return "".join(out), i + 1
    if ch == "[":
        items, i = [], i + 1
        while True:
            i = _gap(s, i)
            if i < len(s) and s[i] == "]":
                return items, i + 1
            v, i = _scalar(s, i)
            items.append(v)
            i = _gap(s, i)
            if i < len(s) and s[i] == ",":
                i += 1
            elif i >= len(s) or s[i] != "]":
                raise ValueError("bad or unterminated array")
    m = re.match(r"[A-Za-z0-9_+.-]+", s[i:])
    if not m:
        raise ValueError("bad value")
    tok = m.group(0)
    if tok in ("true", "false"):
        return tok == "true", i + m.end()
    if re.match(r"[+-]?\d[\d_]*$", tok):
        return int(tok.replace("_", "")), i + m.end()
    raise ValueError("unsupported value %r" % tok[:20])


def _small_toml(text: str) -> dict:
    data: dict = {}
    cur = data
    body = text.replace("\r\n", "\n")
    i = 0
    while i < len(body):
        nl = body.find("\n", i)
        line = body[i:nl if nl >= 0 else len(body)].strip()
        start, i = i, (nl + 1 if nl >= 0 else len(body))
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[\[\s*([A-Za-z0-9_-]+)\s*\]\]\s*(#.*)?$", line) or None
        if m:
            lst = data.setdefault(m.group(1), [])
            if not isinstance(lst, list):
                raise ValueError("%s is not an array of tables" % m.group(1))
            cur = {}
            lst.append(cur)
            continue
        m = re.match(r"^\[\s*([A-Za-z0-9_-]+)\s*\]\s*(#.*)?$", line)
        if m:
            cur = data.setdefault(m.group(1), {})
            if not isinstance(cur, dict):
                raise ValueError("%s is not a table" % m.group(1))
            continue
        m = re.match(r'^\s*([A-Za-z0-9_-]+|"[^"\\\n]*")\s*=', body[start:])
        if not m:
            raise ValueError("a line is not key = value")
        key = m.group(1).strip('"')
        value, end = _scalar(body, start + m.end())
        rest = body[end:body.find("\n", end) if body.find("\n", end) >= 0 else len(body)].strip()
        if rest and not rest.startswith("#"):
            raise ValueError("unexpected text after the value of %s" % key)
        if key in cur:
            raise ValueError("%s is set twice" % key)
        cur[key] = value
        nl = body.find("\n", end)
        i = nl + 1 if nl >= 0 else len(body)
    return data


# ---- the file ----------------------------------------------------------------------------------
class Grant:
    __slots__ = ("index", "source", "from_", "to", "except_", "actions", "agents")

    def __init__(self, index, source, from_, to, except_, actions, agents):
        self.index, self.source = index, source
        self.from_, self.to, self.except_, self.actions, self.agents = from_, to, except_, actions, agents

    def describe(self) -> str:
        to = ", ".join(p.raw for p in self.to)
        out = "from %s to %s" % (self.from_.raw, to)
        if self.except_:
            out += " except %s" % ", ".join(p.raw for p in self.except_)
        return out + ": %s (%s)" % (", ".join(self.actions), ", ".join(self.agents))


class Loaded:
    """The grants file, checked. status: ok | missing | unreadable | malformed | version. `ok` allows what
    its grants say; `missing` allows what the default grant says when there is one (`default` is the
    projects root it covers, `grants` that one grant, numbered 0); anything else allows nothing. `data` is
    the parsed file (for rewriting; [[trust]] tables stay there), `problems` one line each."""

    __slots__ = ("path", "status", "problems", "grants", "data", "default")

    def __init__(self, path, status, problems=(), grants=(), data=None, default=None):
        self.path, self.status = path, status
        self.problems, self.grants, self.data = list(problems), list(grants), data
        self.default = default

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def usable(self) -> bool:
        """Whether its grants are read at all: a checked file, or no file and a default grant."""
        return self.ok or (self.status == "missing" and bool(self.grants))


# ---- the default grant, while there is no file ------------------------------------------------------------
DEFAULT_REASON = "Gnomonkit's default projects-root grant (there is no grants file yet)"


def _personal_profile() -> str:
    """The personal profile's path, found as core's _common finds it (this module can't import that)."""
    p = (os.environ.get("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE") or "").strip()
    if p:
        return os.path.expanduser(p)
    try:
        with open(os.path.join(gnomonkit_home(), "onboarding.json"), encoding="utf-8") as fh:
            rec = json.load(fh).get("profile_option")
        if isinstance(rec, str) and rec.strip():
            return os.path.expanduser(rec.strip())
    except (OSError, ValueError, AttributeError):
        pass
    p = (os.environ.get("GNOMONKIT_PERSONAL_PROFILE") or "").strip()
    return os.path.expanduser(p) if p else os.path.join(gnomonkit_home(), "personal.toml")


def _profile_root():
    try:
        with open(_personal_profile(), encoding="utf-8-sig") as fh:
            data = parse_toml(fh.read())
        v = (data.get("projects") or {}).get("root")
        return v if isinstance(v, str) else None
    except Exception:  # noqa: BLE001 - no profile, or one that can't be read: no root from it
        return None


_SHARE_ROOT = re.compile(r"^//[^/]+(?:/[^/]+)?/?$")   # //host or //host/share: a network share's root


def root_ok(raw) -> str | None:
    """`raw` as a projects root, resolved, or None: it must be an absolute, existing folder, and neither a
    drive root, a network share's root (//host/share) nor the home folder (a grant over those would cover far
    more than projects)."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = os.path.expanduser(raw.strip())
    if not os.path.isabs(p) or not os.path.isdir(p):
        return None
    r = resolve(p)
    if (norm(r) == norm(os.path.expanduser("~")) or norm(_parent(r)) == norm(r) or re.match(r"^[A-Za-z]:/?$", r)
            or _SHARE_ROOT.match(r.replace("\\", "/"))):
        return None
    return r


def default_root() -> str | None:
    """The projects root the default grant covers: GNOMONKIT_PROJECTS_ROOT, the interjector's projects_root
    option (CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT), else the personal profile's projects.root; the first that
    root_ok() accepts. None when none is set."""
    for raw in (os.environ.get("GNOMONKIT_PROJECTS_ROOT"), os.environ.get("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT")):
        r = root_ok(raw)
        if r:
            return r
    return root_ok(_profile_root())


def default_source(root: str) -> dict:
    """The default grant as a [[grant]] table: from <root>/** to <root>/**, every action."""
    pat = pattern_text(root, "descendants")
    return {"from": pat, "to": [pat], "actions": list(ACTIONS), "agents": ["claude"]}


def default_grant(root: str):
    g = default_source(root)
    return Grant(0, g, parse_pattern(g["from"], "from"), [parse_pattern(g["to"][0], "to")], [], list(ACTIONS),
                 ["claude"])


def _str_list(v, field: str, n: int, problems: list) -> list:
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and x.strip() for x in v):
        problems.append("grant %d: %s must be a non-empty list of text" % (n, field))
        return []
    return [x.strip() for x in v]


def check(data) -> tuple:
    """(status, problems, grants) for a parsed file."""
    if not isinstance(data, dict):
        return "malformed", ["the file is not a TOML document"], []
    version = data.get("version")
    if "version" not in data:
        return "malformed", ["`version = %d` is missing" % VERSION], []
    if type(version) is not int or version != VERSION:
        return "version", ["version %r is not one this Gnomonkit reads (it reads %d)" % (version, VERSION)], []
    raw = data.get("grant", [])
    if not isinstance(raw, list) or not all(isinstance(g, dict) for g in raw):
        return "malformed", ["`grant` must be [[grant]] tables"], []
    problems: list = []
    grants: list = []
    for n, g in enumerate(raw, 1):
        before = len(problems)
        unknown = sorted(k for k in g if k not in GRANT_KEYS)
        if unknown:
            problems.append("grant %d: unknown key %s (keys: %s)" % (n, ", ".join(unknown), ", ".join(GRANT_KEYS)))
        pats: dict = {}
        for field in ("from", "to", "except"):
            if field == "from":
                if not isinstance(g.get("from"), str):
                    problems.append("grant %d: from must be one folder path (text)" % n)
                    continue
                items = [g["from"]]
            elif field == "except" and "except" not in g:
                pats["except"] = []
                continue
            else:
                items = _str_list(g.get(field), field, n, problems)
            out = []
            for item in items:
                try:
                    out.append(parse_pattern(item, field))
                except ValueError as e:
                    problems.append("grant %d: %s" % (n, e))
            pats[field] = out
        actions = _str_list(g.get("actions"), "actions", n, problems)
        bad = [a for a in actions if a not in ACTIONS]
        if bad:
            problems.append("grant %d: unknown action %s (actions: %s)" % (n, ", ".join(bad), ", ".join(ACTIONS)))
        agents = _str_list(g.get("agents"), "agents", n, problems)
        bad = [a for a in agents if not _AGENT_NAME.match(a)]
        if bad:
            problems.append("grant %d: agent names are lower-case words, not %s" % (n, ", ".join(bad)))
        if len(problems) == before:
            grants.append(Grant(n, g, pats["from"][0], pats["to"], pats["except"], actions, agents))
    if problems:
        return "malformed", problems, []
    return "ok", [], grants


def load(path: str | None = None) -> Loaded:
    """Never raises: every failure is a status that refuses."""
    path = path or grants_path()
    try:
        with open(path, encoding="utf-8-sig") as fh:    # a BOM (Notepad, PowerShell) is no error
            text = fh.read()
    except FileNotFoundError:
        root = default_root()
        if root:
            return Loaded(path, "missing", ["there is no grants file yet"], [default_grant(root)], default=root)
        return Loaded(path, "missing", ["there is no grants file yet, and no projects root is set for the default "
                                        "grant"])
    except (OSError, UnicodeDecodeError) as e:
        return Loaded(path, "unreadable", ["the file can't be read (%s)" % type(e).__name__])
    try:
        data = parse_toml(text)
    except Exception as e:  # noqa: BLE001 - any parse failure refuses
        return Loaded(path, "malformed", ["the file is not valid TOML (%s)" % str(e)[:200]])
    try:
        status, problems, grants = check(data)
    except Exception as e:  # noqa: BLE001 - a checker bug refuses too
        return Loaded(path, "malformed", ["the file could not be checked (%s)" % type(e).__name__], data=data)
    return Loaded(path, status, problems, grants, data)


# ---- the orchestrator project, as the grants name it ----------------------------------------------
ORCHESTRATES = ("spawn", "message")      # what the orchestrator project's grants let it do in other projects


def _reaches_others(g: Grant) -> bool:
    """Whether a grant's `to` covers a project other than its own `from` (same-project never does)."""
    return any(p.kind in ("anywhere", "children", "descendants") or (p.kind == "exact" and p.base != g.from_.base)
               for p in g.to)


def orchestrator_from_grants(loaded: Loaded | None = None) -> tuple:
    """(project, why): the one project the grants file names as allowed to start and message sessions in other
    projects, or ("", why not). The grants file is written by the user only (the core guard keeps agents off it),
    so it can name the orchestrator project when the owner has picked none on the board. A grant counts only
    when its `from` is one exact folder (a `/*` or `/**` from names no project) for the claude agent and its
    `to` reaches other projects; spawn and message may come from separate grants. No file (the default grant
    names no project), a file with a problem, no such project or more than one: no project."""
    loaded = loaded if loaded is not None else load()
    if loaded.status == "missing":
        return "", ("there is no orchestration grants file, so no project is named as the one that starts and "
                    "messages the others")
    if not loaded.ok:
        return "", ("the orchestration grants file has a problem (%s), so it names no orchestrator project"
                    % ("; ".join(loaded.problems) or loaded.status))
    named = grant_candidates(loaded)
    if len(named) == 1:
        return named[0], ("the orchestration grants name it as the one project that may start and message other "
                          "projects' sessions")
    if not named:
        return "", "no orchestration grant names one project that may start and message other projects' sessions"
    return "", ("the orchestration grants name %d projects that may start and message other projects' sessions "
                "(%s), so none is taken as the orchestrator" % (len(named), ", ".join(named)))


def grant_candidates(loaded: Loaded | None = None) -> list:
    """Every project the grants let start and message other projects' sessions (see orchestrator_from_grants),
    sorted; [] with no file or a file with a problem. The board offers these as one-tap picks when there is
    not exactly one."""
    loaded = loaded if loaded is not None else load()
    if not loaded.ok or loaded.status == "missing":
        return []
    found: dict = {}
    for g in loaded.grants:
        if g.from_.kind != "exact" or "claude" not in g.agents or not _reaches_others(g):
            continue
        rec = found.setdefault(g.from_.base, {"project": resolve(g.from_.raw), "actions": set()})
        rec["actions"].update(a for a in g.actions if a in ORCHESTRATES)
    return sorted(r["project"] for r in found.values() if set(ORCHESTRATES) <= r["actions"])


# ---- the caller: which session runs this process, by process ancestry ------------------------------
# Environment variables say which session a process belongs to, but a script can set them. The process's
# ancestors can't be changed by the process itself: the nearest one the runtime's session list names (by pid,
# with the parent's creation time checked so a reused pid never counts) is the session that started it. The
# variables are then hints only: one that disagrees with the ancestry makes the caller unknown. A process with
# any Claude ancestor is an agent, never the owner at a terminal, whatever its terminal looks like. Not a
# sandbox: a process the same user starts can be given any parent on purpose, and the session list and the
# records can be rewritten through a path the guard can't see; the audit log is what catches those.
CLAUDE_EXES = {"claude", "claude.exe"}
HINT_VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDECODE")


def _win_processes() -> list:
    import ctypes
    from ctypes import wintypes

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.OpenProcess.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(2, 0)                  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    out = []
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(PE)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append({"pid": int(e.th32ProcessID), "ppid": int(e.th32ParentProcessID), "name": e.szExeFile,
                        "created": 0})
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)

    def created(pid: int) -> int:
        h = k.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return 0
        try:
            t = [wintypes.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return 0
            return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
        finally:
            k.CloseHandle(h)

    def image(pid: int) -> str:
        h = k.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = wintypes.DWORD(len(buf))
            return buf.value if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
        finally:
            k.CloseHandle(h)

    for p in out:
        p["created"] = created(p["pid"])
        p["exe"] = image(p["pid"])
    return out


_ETIME = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)$")


def _etime(s: str):
    """`ps`'s elapsed time ([[dd-]hh:]mm:ss, the field both BSD and Linux have) in seconds; None if not one."""
    m = _ETIME.match(s.strip())
    if not m:
        return None
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + se


def parse_ps(text: str, now: float) -> list:
    """Rows of `ps -axo pid=,ppid=,etime=,comm=,args=`. A macOS app's comm is its full path and may hold a
    space; that only blurs the names of apps, and every terminal root is one word."""
    out = []
    for line in (text or "").splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        el = _etime(parts[2])
        if el is None:
            continue
        out.append({"pid": int(parts[0]), "ppid": int(parts[1]), "created": int(now - el),
                    "name": os.path.basename(parts[3]), "cmd": parts[4] if len(parts) > 4 else "",
                    "exe": parts[3] if parts[3].startswith("/") else ""})
    return out


def _posix_processes() -> list:
    r = subprocess.run(["ps", "-axo", "pid=,ppid=,etime=,comm=,args="], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)
    rows = parse_ps(r.stdout, time.time())
    for p in rows:
        if not p.get("exe"):
            try:
                p["exe"] = os.readlink("/proc/%d/exe" % p["pid"])      # Linux: the real binary
            except OSError:
                pass
    return rows


def process_table() -> list:
    """[{pid, ppid, name, created}] for the processes this user can see; [] when they can't be read. `created`
    only orders processes (a parent starts before its child); 0 is unknown."""
    try:
        return _win_processes() if os.name == "nt" else _posix_processes()
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return []


def ancestors(pid: int, procs: list) -> list:
    """The process `pid` and its ancestors, nearest first. A parent that started after its child (its pid was
    reused) or that is the process itself ends the chain."""
    by_pid = {p.get("pid"): p for p in procs}
    p, chain, seen = by_pid.get(pid), [], set()
    while p is not None and p.get("pid") not in seen and len(chain) < 64:
        chain.append(p)
        seen.add(p.get("pid"))
        q = by_pid.get(p.get("ppid"))
        if q is None or q.get("pid") == p.get("pid"):
            break
        if q.get("created") and p.get("created") and q["created"] > p["created"]:
            break
        p = q
    return chain


# Where a person's terminal starts: the desktop shell, a terminal window the system starts itself (Windows
# Terminal's parent is a system service), an ssh login, a text-console login, or a terminal emulator. A detached
# tmux or screen server is not one: an agent can start one, and its processes have no agent ancestor. Neither is
# init, launchd, the user's systemd or a service host: an orphan is handed to those.
INTERACTIVE_ROOTS = {"explorer.exe", "windowsterminal.exe", "sshd.exe", "sshd-session.exe", "sshd", "sshd-session",
                     "login", "terminal", "iterm2", "gnome-terminal-server", "gnome-terminal-", "konsole", "xterm",
                     "xfce4-terminal", "alacritty", "kitty", "wezterm-gui", "foot", "tilix", "mate-terminal",
                     "lxterminal", "terminator", "ptyxis", "ghostty", "kgx", "mosh-server", "dropbear", "urxvt",
                     "rxvt", "st", "sakura", "terminology", "qterminal", "deepin-terminal", "cool-retro-term",
                     "hyper", "wezterm", "code", "code-insiders", "code helper", "code - insiders", "cursor",
                     "windsurf", "codium", "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "code.exe",
                     "code - insiders.exe", "cursor.exe", "windsurf.exe"}
# What can still not be told apart from a person's terminal: a program started through the desktop shell
# (explorer, a launcher) by a script, and a terminal multiplexer's server, which an agent can start detached.
# Anything refused for that reason has the board and the phone as its route.


def _names(p: dict) -> set:
    out = {str(p.get("name") or "").lower()}
    cmd = str(p.get("cmd") or "").strip()
    if cmd:
        out.add(os.path.basename(cmd.split()[0].replace("\\", "/")).lower())
    return out - {""}


_BASES = None


def _windows_bases() -> list:
    """The folders Windows keeps programs in (the system folder, Program Files and its variants), from the machine
    hive of the registry, which only an administrator writes, never from an environment variable, which the
    process being checked controls. Empty where the registry is not there (not Windows): then nothing is accepted."""
    global _BASES
    if _BASES is None:
        out = []
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                out.append(str(winreg.QueryValueEx(k, "SystemRoot")[0]))
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion") as k:
                for name in ("ProgramFilesDir", "ProgramFilesDir (x86)", "ProgramW6432Dir"):
                    try:
                        out.append(str(winreg.QueryValueEx(k, name)[0]))
                    except OSError:
                        pass
        except (ImportError, OSError):
            pass
        _BASES = [b for b in out if b]
    return _BASES


def _system_exe(exe, windows=None) -> bool:
    """Whether `exe` is where the system or an installer puts programs, not a place an ordinary process of the
    same user writes: Windows, under the system folder or Program Files; elsewhere a path whose every folder
    is owned by root and not writable by others. A folder this user can't read belongs to someone else
    (accepted on POSIX, refused on Windows); an empty or relative path is unknown (refused)."""
    exe = str(exe or "").strip()
    if not exe or not (exe.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", exe)):
        return False
    if (os.name == "nt") if windows is None else windows:
        low = exe.replace("/", "\\").lower()
        return any(b and low.startswith(b.replace("/", "\\").lower().rstrip("\\") + "\\") for b in _windows_bases())
    d = os.path.dirname(exe)
    while d and d != os.path.dirname(d):
        try:
            st = os.stat(d)
        except PermissionError:
            return True
        except OSError:
            return False
        if st.st_uid != 0 or st.st_mode & 0o022:
            return False
        d = os.path.dirname(d)
    return True


def interactive_root(chain: list):
    """The known interactive root `chain` (nearest first) reaches, or None. Every link up to and including the
    root needs a known start time no later than its child's, and the root is an ancestor, never the process
    itself, whose own executable sits where the system keeps programs (_system_exe), so a same-named program
    a script copied somewhere writable is no root. A chain that ends first (a missing parent, pid 0 or 1, an
    unreadable start time, an unknown top) has no root: nothing shows a person started it."""
    for i in range(1, len(chain)):
        child, parent = chain[i - 1], chain[i]
        if parent.get("pid") in (0, 1) or not child.get("created") or not parent.get("created"):
            return None
        if parent["created"] > child["created"]:
            return None
        if _names(parent) & INTERACTIVE_ROOTS and _system_exe(parent.get("exe")):
            return parent
    return None


def _is_claude(p: dict) -> bool:
    name = str(p.get("name") or "").lower()
    if name in CLAUDE_EXES:
        return True
    cmd = str(p.get("cmd") or "").lower().replace("\\", "/")
    return name.startswith("node") and ("@anthropic-ai/claude-code" in cmd or "/claude-code/cli" in cmd)


def runtime_sessions(exe=None):
    """The runtime's own session list (`claude agents --json --all`), asked of `exe`: the executable of the
    nearest Claude ancestor, which a script can't swap for a `claude` it planted on PATH. Without one (a node
    install has no executable of its own, or the caller is no agent) the claude command found on PATH or in
    VS Code. Never the GNOMONKIT_CLAUDE_CMD test override (a variable a script can set); None when it can't be
    had."""
    exe = exe or shutil.which("claude") or vscode_claude()
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "agents", "--json", "--all"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=LIST_TIMEOUT_S,
                           creationflags=NO_WINDOW)
        rows = json.loads(r.stdout or "[]") if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return [e for e in rows if isinstance(e, dict)] if isinstance(rows, list) else None


# What a session is told when its own call lost its parent. Said once here so every refusal that carries it
# names the cause and the way out, and a session stops retrying the same wrapped command.
DETACHED_HINT = ("A command the session itself ran can end up here when its parent process is gone: it was "
                 "wrapped in `timeout`, `nohup`, `setsid` or `start`, run with run_in_background, or left "
                 "running as a loop script. Run the call again as an ordinary foreground command (give the "
                 "shell tool its own timeout instead of wrapping the command); to retry later, end the turn "
                 "and let `poll` wake you rather than looping in a script.")


def _isatty() -> bool:
    try:
        return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def caller(procs=None, entries=None, pid=None, env=None, terminal=None, board=False) -> dict:
    """Who runs this process: {"session", "role", "project", "via", "problem"}. `via` is "board" when the
    caller passed the board server's proof (`board`), "agent" when any ancestor is a Claude process or a
    session the runtime lists, "terminal" only with no such ancestor, no agent variable and a real terminal,
    else "agent" with a problem. `session` is the nearest listed ancestor's session id, "" when there is none
    or an agent variable disagrees with it (`problem` says which). `role` and `project` come from
    session-dispatch's record of that session (roles.json), "" when it has none."""
    env = os.environ if env is None else env
    procs = process_table() if procs is None else procs
    chain = ancestors(os.getpid() if pid is None else pid, procs)
    out = {"session": "", "role": "", "project": "", "via": "agent", "problem": "", "folder": "",
           "anonymous": False}
    if board:
        out["via"] = "board"
        return out
    if not chain:
        out["problem"] = "this process's parents can't be read, so the session that runs it is unknown"
        return out
    hints = {v: str(env.get(v) or "").strip() for v in HINT_VARS}
    up = chain[1:] or chain
    if not any(_is_claude(p) for p in chain):
        if entries is None and not any(hints.values()):
            entries = []                     # no Claude ancestor and no hint: no need to ask the runtime
    if entries is None:
        up_claude = next((p for p in up if _is_claude(p)), None)
        own = str((up_claude or {}).get("exe") or "")
        entries = runtime_sessions(own if own and os.path.isfile(own) and
                                   str((up_claude or {}).get("name") or "").lower() in CLAUDE_EXES else None)
    listed = {str(e.get("pid")): e for e in entries or [] if str(e.get("pid") or "").isdigit()}
    hit = next(((p, listed[str(p.get("pid"))]) for p in chain if str(p.get("pid")) in listed), None)
    claude_up = hit is not None or any(_is_claude(p) for p in up)
    if not claude_up:
        if not any(hints.values()) and not (terminal if terminal is not None else _isatty()):
            out["anonymous"] = True          # a scheduler or a detached process: no agent, no person
        if any(hints.values()):
            out["problem"] = ("an agent session's variables are set, but no Claude session started this process, "
                              "so it is not taken as the owner at a terminal. " + DETACHED_HINT)
        elif not (terminal if terminal is not None else _isatty()):
            out["problem"] = ("no Claude session started this process, and no one is typing at it. "
                              + DETACHED_HINT)
        elif interactive_root(chain) is None:
            out["problem"] = ("this process's parents don't lead back to an interactive terminal or desktop (a parent "
                              "is gone, a start time can't be read, or the chain ends at a service or scheduler), so "
                              "it is not taken as the owner at a terminal")
        else:
            out["via"] = "terminal"
        return out
    if hit is None:
        out["problem"] = ("a Claude process started this one, but the runtime's session list (%s) names none of its "
                          "parents. " % ("unreadable" if entries is None else "%d sessions" % len(entries))
                          + DETACHED_HINT)
        return out
    proc, e = hit
    sid = str(e.get("sessionId") or e.get("id") or "")
    ids = {sid, str(e.get("id") or ""), str(e.get("sessionId") or "")} - {""}
    if hints["CLAUDE_CODE_SESSION_ID"] and hints["CLAUDE_CODE_SESSION_ID"] not in ids:
        out["problem"] = ("the session id in this process's environment is not the session that started it, so the "
                          "caller is unknown")
        return out
    if hints["CLAUDE_PID"] and hints["CLAUDE_PID"] != str(proc.get("pid")):
        out["problem"] = ("the session process named in this process's environment is not the one that started it, "
                          "so the caller is unknown")
        return out
    out["session"] = sid
    cwd = e.get("cwd")
    out["folder"] = cwd if isinstance(cwd, str) and cwd.strip() else ""
    rec = _record_of(roles_store(), [sid, e.get("id"), e.get("sessionId")])
    if rec is not None:
        out["role"] = "retired" if rec.get("retired") else str(rec.get("role") or "")
        out["project"] = str(rec.get("project") or "")
    return out


# ---- one identity per process, and what the grants make of it -------------------------------------
_WHO = None


_PROVEN = None                 # whether this process held the board's proof, decided once by settle_proof()
PROOF_NAMES = ("GNOMONKIT_BOARD_ACTION", "GNOMONKIT_DISPATCH_BOARD_TOKEN")


def settle_proof() -> None:
    """Called first by every entry point that accepts the board's proof: decide, once, whether this process holds it,
    keep that answer for the life of the process, then remove the proof's names from os.environ, so no child of any
    kind (an editor, git, a watcher, a `claude` call) can inherit it. A command the board runs still counts as the
    board for its own checks, through the kept answer; only the board runner hands the proof to a child."""
    global _PROVEN
    if any(os.environ.get(n) for n in PROOF_NAMES):
        _PROVEN = board_proven(os.environ)
    for n in PROOF_NAMES:
        os.environ.pop(n, None)


def forget_caller() -> None:
    """Drop the cached identity (tests, and a long-running process that wants it read again)."""
    global _WHO, _PROVEN
    _WHO = None
    _PROVEN = None


def board_token() -> str:
    """The board server's token, read from its file (interjector/board_token) only: the server writes its
    token there whatever its source, and an environment variable a script can set is never the reference."""
    try:
        with open(os.path.join(gnomonkit_home(), "interjector", "board_token"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def board_proven(env=None) -> bool:
    """True only with the board server's token in GNOMONKIT_BOARD_ACTION: the proof that the owner's paired
    phone asked, not a session. The token never appears on a command line."""
    if env is None and _PROVEN is not None:
        return _PROVEN                  # settled at the entry point: the proof is no longer in the environment
    env = os.environ if env is None else env
    have, want = str(env.get("GNOMONKIT_BOARD_ACTION") or "").strip(), board_token()
    return bool(have and want and hmac.compare_digest(have.encode("utf-8"), want.encode("utf-8")))


def who() -> dict:
    """caller() for this process, worked out once: with the board's proof, with a real terminal as the system
    sees it, and the runtime's session list. Every role-based check asks this one function."""
    global _WHO
    if _WHO is None:
        _WHO = caller(terminal=at_terminal(), board=board_proven())
    return _WHO


def is_owner(c: dict | None = None) -> bool:
    """Whether the caller is the owner: at a proven terminal, or the board's button."""
    c = c or who()
    return c.get("via") in ("terminal", "board")


def requester_of(c: dict | None = None, entries=None) -> tuple:
    """(folder, problem) for the grants check, from the caller: the owner (terminal or board) acts from the
    current folder; an agent from the folder the session list gives its session (the current folder when it
    lists none); a process no agent and no person started (a scheduler) from the current folder, as before; any
    other problem refuses. A `cd` in a shell never changes an agent's folder."""
    c = c or who()
    if c.get("via") in ("terminal", "board") or c.get("anonymous"):
        return os.getcwd(), None
    if c.get("problem") or not c.get("session"):
        return None, c.get("problem") or "the session that runs this can't be told"
    folder = c.get("folder") or session_folder(entries, c["session"]) or ""
    return (folder if folder and os.path.isdir(folder) else os.getcwd()), None


# ---- the orchestrator, as the board's pick and the grants name it ----------------------------------
def usage_orders_path() -> str:
    return os.path.join(gnomonkit_home(), "usage-orders.json")


def orchestrator_pick() -> dict:
    """{"project", "session"} the owner picked on the board (usage-orders.json), "" for each when none."""
    out = {"project": "", "session": ""}
    try:
        with open(usage_orders_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        for k in out:
            if isinstance(data.get(k), str):
                out[k] = data[k].strip()
    return out


def orchestrator_project(store: dict | None = None, loaded: Loaded | None = None) -> tuple:
    """(project, source): the project the owner picked on the board, source "board" (an older switch file's
    named session is read as that session's recorded project); else the one project the orchestration grants
    name, source "grants"; else ("", None)."""
    pick = orchestrator_pick()
    if pick["project"]:
        return pick["project"], "board"
    if pick["session"]:
        rec = _record_of(roles_store() if store is None else store, [pick["session"]])
        if rec and rec.get("project"):
            return str(rec["project"]), "board"
    project, _why = orchestrator_from_grants(loaded)
    return (project, "grants") if project else ("", None)


def _same_project(a, b) -> bool:
    """The same project folder, by full normalised path (a worktree counts as its project); a bare name never
    matches."""
    if not a or not b or not os.path.isabs(os.path.expanduser(str(a))) or not os.path.isabs(os.path.expanduser(str(b))):
        return False
    return norm(worktree_home(resolve(a))) == norm(worktree_home(resolve(b)))


def holds_orchestrator(session: str, store: dict | None = None, entries=None) -> bool:
    """Whether `session` is a live primary of the orchestrator project (orchestrator_project). The project
    comes from the board's pick and the grants file, never from a command or an environment variable."""
    store = roles_store() if store is None else store
    project, _src = orchestrator_project(store)
    sid = str(session or "").strip()
    if not project or not sid:
        return False
    e = session_entry(entries, sid) if entries else None
    rec = _record_of(store, [sid] + ([e.get("id"), e.get("sessionId")] if e else []))
    if rec is None and e and e.get("name"):
        rec = store.get("name:" + str(e["name"]))
    return bool(rec and rec.get("role") == "primary" and not rec.get("retired") and not rec.get("stopped")
                and _same_project(str(rec.get("project") or ""), project))


# ---- decisions ---------------------------------------------------------------------------------
class Decision:
    """allowed, and why. decision: allow | deny | unchecked (run outside Claude Code). grant: the 1-based
    number of the grant that allowed it."""

    __slots__ = ("decision", "action", "agent", "from_dir", "to_dir", "grant", "reason", "status", "path")

    def __init__(self, decision, action, agent, from_dir, to_dir, grant=None, reason="", status="", path=""):
        self.decision, self.action, self.agent = decision, action, agent
        self.from_dir, self.to_dir, self.grant = from_dir, to_dir, grant
        self.reason, self.status, self.path = reason, status, path

    @property
    def allowed(self) -> bool:
        return self.decision != "deny"

    def as_dict(self) -> dict:
        return {"decision": self.decision, "action": self.action, "agent": self.agent, "from": self.from_dir,
                "to": self.to_dir, "grant": self.grant, "reason": self.reason, "grants_file": self.path}


def decide(from_dir, to_dir, action: str, agent: str = "claude", loaded: Loaded | None = None) -> Decision:
    """May a session whose project is `from_dir` do `action` in `to_dir`? Both are folders (repository roots
    already, or the caller doesn't care). Default deny."""
    loaded = loaded if loaded is not None else load()
    f = resolve(from_dir) if from_dir else ""
    t = resolve(to_dir) if to_dir else ""

    def deny(reason, status):
        return Decision("deny", action, agent, f, t, None, reason, status, loaded.path)

    if not loaded.usable:
        return deny("; ".join(loaded.problems) or loaded.status, loaded.status)
    if action not in ACTIONS:
        return deny("%r is not an action (actions: %s)" % (action, ", ".join(ACTIONS)), "action")
    if agent not in AGENTS_SUPPORTED:
        return deny("agent %r is not supported yet" % agent, "agent")
    if not t:
        return deny("the folder of the session to act on is not known", "target")
    nf, nt = norm(f), norm(t)
    for g in loaded.grants:
        if grant_matches(g, nf, nt, action, agent):
            if not loaded.ok:
                return Decision("allow", action, agent, f, t, 0, "%s, which covers %s/**" % (
                    DEFAULT_REASON, loaded.default), "default", loaded.path)
            return Decision("allow", action, agent, f, t, g.index, "grant %d" % g.index, "ok", loaded.path)
    if not loaded.ok:
        return deny("there is no grants file yet, and the default grant covers only %s/**" % loaded.default,
                    "missing")
    return deny("no grant allows it", "no-grant")


def grant_matches(g, nf: str, nt: str, action: str, agent: str = "claude") -> bool:
    """Whether grant `g` allows `action` from norm()ed folder `nf` to `nt`."""
    return (agent in g.agents and action in g.actions and g.from_.matches(nf)
            and any(p.matches(nt, nf) for p in g.to) and not any(p.matches(nt, nf) for p in g.except_))


def _deeper(p: Pattern) -> Pattern:
    """A `<dir>/*` pattern as `<dir>/**`; any other pattern as it is."""
    return Pattern(p.raw[:-2] + "/**", "descendants", p.base) if p.kind == "children" else p


def depth_fix(d: Decision, loaded: Loaded | None = None):
    """When a refusal was only because a grant's `<dir>/*` stops one level down (a project in a group
    folder, `<dir>/<group>/<project>`): (that grant, the same grant with every `/*` made `/**`, as a
    [[grant]] table). None otherwise."""
    if d.decision != "deny" or d.status != "no-grant" or not d.from_dir or not d.to_dir:
        return None
    loaded = loaded if loaded is not None else load()
    if not loaded.ok:
        return None
    nf, nt = norm(d.from_dir), norm(d.to_dir)
    for g in loaded.grants:
        if not any(p.kind == "children" for p in [g.from_] + g.to):
            continue
        wide = Grant(g.index, g.source, _deeper(g.from_), [_deeper(p) for p in g.to], g.except_, g.actions, g.agents)
        if grant_matches(wide, nf, nt, d.action, d.agent):
            src = {"from": wide.from_.raw, "to": [p.raw for p in wide.to]}
            if g.except_:
                src["except"] = [p.raw for p in g.except_]
            src.update(actions=list(g.actions), agents=list(g.agents))
            return g, src
    return None


def depth_command(src: dict, prog: str = "gnomonkit") -> str:
    """The `grants add` line for depth_fix()'s widened grant."""
    out = '%s grants add --from "%s"' % (prog, src["from"])
    out += "".join(' --to "%s"' % t for t in src["to"])
    out += "".join(' --except "%s"' % x for x in src.get("except") or [])
    actions = src["actions"]
    return (out + " --actions %s" % ("all" if list(actions) == list(ACTIONS) else ",".join(actions))
            + agents_flag(src.get("agents") or ["claude"]))


def agents_flag(agents) -> str:
    """The `--agents` part of a `grants add` line: none for claude alone (the command's default), else the
    names, so a grant offered to an agent is a grant for that agent."""
    agents = [agents] if isinstance(agents, str) else list(agents)
    return "" if agents == ["claude"] else " --agents %s" % ",".join(agents)


def root_command(root: str, prog: str = "gnomonkit", agent: str = "claude") -> str:
    """The one grant that covers every project under `root`, at any depth: the default grant, written down
    (for `agent`)."""
    pat = pattern_text(root, "descendants")
    return '%s grants add --from "%s" --to "%s" --actions all%s' % (prog, pat, pat, agents_flag(agent))


def _root_for(d: Decision) -> str | None:
    """The projects root, when both sides of `d` sit under it."""
    root = default_root()
    if not root or not d.from_dir or not d.to_dir:
        return None
    base = norm(root)
    return root if _under(norm(d.from_dir), base) and _under(norm(d.to_dir), base) else None


# ---- what the spawn grant implies inside one project ---------------------------------------------------
def roles_store() -> dict:
    """session-dispatch's record of the sessions it started ($GNOMONKIT_HOME/dispatch/roles.json), read
    only; {} when there is none or it can't be read."""
    try:
        with open(os.path.join(gnomonkit_home(), "dispatch", "roles.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _record_of(store: dict, ids) -> dict | None:
    ids = [i for i in ids if i]
    for i in ids:
        if i in store:
            return store[i]
    for rec in store.values():
        if rec.get("sessionId") and rec.get("sessionId") in ids:
            return rec
    return None


def implied_by_spawn(action: str, target, entries=None, requester_id: str | None = None,
                     store: dict | None = None) -> str | None:
    """Why the spawn grant covers `action` too, inside one project (the caller has checked both sides are the
    same project), else None: a handoff into the same project; stopping the requesting session itself (a
    handoff retiring its own session); messaging or stopping a session dispatch started for this session
    (its record's parent_id is the requester's session id). Anything else needs its own grant."""
    if action == "handoff":
        return "a handoff inside the same project"
    if action not in ("message", "stop"):
        return None
    me = str(requester_id or os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if not me or not target:
        return None
    e = target if isinstance(target, dict) else session_entry(entries, str(target))
    ids = [str(e.get(k) or "") for k in ("id", "sessionId")] if isinstance(e, dict) else [str(target)]
    if me in ids:
        return "this session itself" if action == "stop" else None
    rec = _record_of(roles_store() if store is None else store, ids)
    if rec and str(rec.get("parent_id") or "") == me:
        return "a session this session started"
    return None


def suggestion_toml(d: Decision) -> str:
    return "\n".join(["[[grant]]", 'from = "%s"' % d.from_dir, 'to = ["%s"]' % (d.to_dir or "<folder>"),
                      'actions = ["%s"]' % d.action, 'agents = ["%s"]' % d.agent])


def add_command(d: Decision, prog: str = "gnomonkit") -> str:
    return '%s grants add --from "%s" --to "%s" --actions %s%s' % (prog, d.from_dir, d.to_dir or "<folder>", d.action,
                                                                   agents_flag(d.agent))


REFUSED_BY = "refused by orchestration grants (Gnomonkit's grants check, not Claude Code)"
_WHAT = {"spawn": "start a session","handoff": "hand off to a fresh session", "message": "message the session",
         "stop": "stop the session"}


def core_script() -> str | None:
    """Core's gnomonkit.py: beside this file's plugin (core's copy), core beside interjector (a checkout),
    else core's user-scope install in Claude Code's record of installed plugins. None when not found."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for p in (os.path.join(here, "gnomonkit.py"), os.path.join(os.path.dirname(here), "core", "gnomonkit.py")):
        if os.path.isfile(p):
            return p
    cfg = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip() or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(cfg, "plugins", "installed_plugins.json"), encoding="utf-8") as fh:
            plugins = json.load(fh).get("plugins") or {}
        keys = sorted((k for k in plugins if k.split("@", 1)[0] == "core"), key=lambda k: (k != "core@gnomonkit", k))
    except (OSError, ValueError, AttributeError):
        return None
    for key in keys:
        for entry in plugins.get(key) if isinstance(plugins.get(key), list) else []:
            if isinstance(entry, dict) and entry.get("scope") == "user" and isinstance(entry.get("installPath"), str):
                p = os.path.join(entry["installPath"], "gnomonkit.py")
                if os.path.isfile(p):
                    return p
    return None


LAUNCHER_FILES = ("gnomonkit", "gnomonkit.cmd", "gnomonkit_launch.py")   # what `install-launcher` writes


def launcher_on_path() -> bool:
    """True when `install-launcher` has written its launcher to $GNOMONKIT_HOME/bin and that folder is on
    PATH. The launcher finds core's current install folder each time it runs, so `gnomonkit ...` keeps
    working after core updates; `python "<core>/gnomonkit.py"` names one version's folder."""
    folder = os.path.join(gnomonkit_home(), "bin")
    if not all(os.path.isfile(os.path.join(folder, n)) for n in LAUNCHER_FILES):
        return False
    want = os.path.normcase(os.path.abspath(folder)).rstrip("\\/")
    for entry in (os.environ.get("PATH") or "").split(os.pathsep):
        entry = entry.strip().strip('"')
        try:
            if entry and os.path.normcase(os.path.abspath(os.path.expanduser(entry))).rstrip("\\/") == want:
                return True
        except (OSError, ValueError):
            continue
    return False


def gnomonkit_prog() -> str:
    """How the user runs core's command in a terminal: plain `gnomonkit` when the launcher is installed and
    on PATH (or core's script can't be found), else `python "<core>/gnomonkit.py"`, resolved now."""
    if launcher_on_path():
        return "gnomonkit"
    script = core_script()
    return 'python "%s"' % script if script else "gnomonkit"


def _version_note(prog: str) -> list:
    """For the `python "<core>/gnomonkit.py"` form: that folder changes when core updates."""
    if not prog.startswith('python "'):
        return []
    return ["That path is the installed core version's folder, so a command copied from an earlier message stops "
            "working after core updates. `%s install-launcher` puts a plain `gnomonkit` command on PATH that "
            "keeps working." % prog]


def _tag(text: str) -> str:
    """`text` plus the sentence that says whose check refused and how it is switched off (gk_blocks)."""
    try:
        import gk_blocks as B
        return text + "\n" + B.footer("grants")
    except Exception:  # noqa: BLE001 - no registry next to this file: the text as it was
        return text


def refusal_text(d: Decision, prog: str | None = None) -> str:
    return _tag(_refusal_text(d, prog))


_ROUTE = ("The owner answers on the board (Switches: grants, on the phone). An agent files the step with "
          "session-dispatch's `dispatch.py needs-owner --title \"...\" --command \"<the command>\"` instead of "
          "pasting a command at the user; a sub tells the orchestrator with `say`.")


def _refusal_text(d: Decision, prog: str | None = None) -> str:
    """What a refused caller prints: what was refused and why, the grant that would allow it, and the
    command the user runs to add it. The agent can't run that command; it gives it to the user."""
    prog = prog or gnomonkit_prog()
    head = "%s: a session in %s may not %s in %s (%s)." % (
        REFUSED_BY, d.from_dir or "?", _WHAT.get(d.action, d.action), d.to_dir or "an unknown folder", d.reason)
    if d.status in ("malformed", "unreadable", "version"):
        return "\n".join([head + "\nNothing is allowed until the grants file %s is fixed (`%s grants list` shows "
                                 "the problems). %s" % (d.path, prog, _ROUTE)] + _version_note(prog))
    if d.status in ("action", "agent", "target", "requester"):
        return head
    fix = depth_fix(d)
    if fix is not None:
        g, src = fix
        lines = [head, "Grant %d (%s) uses `/*`, which covers only folders directly under its folder; this project "
                       "sits deeper (in a group folder). Only the user can allow it. One grant with `/**` (any depth) "
                       "covers this and every other nested project, so no further grant is needed for them:"
                 % (g.index, g.describe()), "", "    " + depth_command(src, prog),
                 "", "The command refuses to run for an agent, so the owner runs it; `%s grants remove %d` then "
                     "drops the old one. %s" % (prog, g.index, _ROUTE)]
        return "\n".join(lines + _version_note(prog))
    lines = [head, "Only the user can allow it. The grant that would, in %s:" % d.path, ""]
    lines += ["    " + ln for ln in suggestion_toml(d).splitlines()]
    lines += ["", "The command that adds it refuses to run for an agent, so the owner runs it. " + _ROUTE,
              "    " + add_command(d, prog)]
    root = _root_for(d)
    if root:
        lines += ["or, to cover every project under %s at once, at any depth (%s):"
                  % (root, "the grant first-run setup offers" if d.agent == "claude"
                     else "that grant for the %s agent" % d.agent), "    " + root_command(root, prog, d.agent)]
    if d.status == "missing":
        lines.append("or sets grants up with `%s setup security`, which explains the choices." % prog)
    return "\n".join(lines + _version_note(prog))


def _told_path(requester_id: str) -> str:
    return os.path.join(gnomonkit_home(), "dispatch", "told", re.sub(r"[^A-Za-z0-9_-]", "", requester_id)[:80]
                        + ".json")


def refusal_once(d: Decision, requester_id: str | None = None, prog: str | None = None) -> str:
    """refusal_text() the first time a session meets this missing grant; after that, one line saying it was
    named already, so a session that keeps trying doesn't hand the user the same command again and again.
    Remembered in $GNOMONKIT_HOME/dispatch/told/<session>.json. Without a session id, the full text."""
    full = refusal_text(d, prog)
    me = str(requester_id or os.environ.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if not me or d.status not in ("no-grant", "missing"):
        return full
    key = "%s|%s|%s" % (d.action, norm(d.from_dir) if d.from_dir else "", norm(d.to_dir) if d.to_dir else "")
    path = _told_path(me)
    try:
        with open(path, encoding="utf-8") as fh:
            told = json.load(fh)
        told = told if isinstance(told, list) else []
    except (OSError, ValueError):
        told = []
    if key in told:
        return _tag("%s: a session in %s may not %s in %s. The missing grant was named earlier in this session, with "
                "the command that adds it; don't ask the user again until they have added it."
                % (REFUSED_BY, d.from_dir or "?", _WHAT.get(d.action, d.action), d.to_dir or "an unknown folder"))
    if told and depth_fix(d) is None:
        # A second, different refusal: one grant per refusal is the wrong answer; say what covers them all.
        full += ("\nThis session has been refused before for another project. Rather than one grant per project, "
                 "find why: `%s grants list` shows the grants. When the projects share a folder, one grant with "
                 "`<folder>/**` (any depth) covers all of them" % (prog or gnomonkit_prog()))
        root = _root_for(d)
        full += (": " + root_command(root, prog or gnomonkit_prog()) + "." if root else ".")
    try:
        _private_dir(os.path.dirname(path))
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump((told + [key])[-200:], fh)
        os.replace(tmp, path)
    except OSError:
        pass
    return full


def authorize(action: str, to_dir, entries=None, session: str | None = None, agent: str = "claude",
              log: bool = True, loaded: Loaded | None = None, requester=None, checked: bool | None = None,
              via: str | None = None, target=None, requester_id: str | None = None,
              caller: dict | None = None) -> Decision:
    """The check dispatch, the interjector and the guard hook run before acting. When the grants apply
    (in_claude_code(), or `checked`): decide() between the requesting session's repository root and
    `to_dir`'s (None when the target's folder is unknown, which refuses). Otherwise (a person at a terminal):
    `unchecked`. `requester` is find_requester()'s (folder, problem), worked out here when not given; a
    problem refuses. Inside one project, a spawn grant also allows what implied_by_spawn() says it covers;
    `target` is the session acted on (an id or a listing entry) and `requester_id` the asking session's id
    (default CLAUDE_CODE_SESSION_ID). Every decision goes to the audit log unless `log` is false (dry runs);
    `via` names the caller there."""
    if requester is not None:
        folder, problem = requester
    else:
        me = caller if caller is not None else who()
        folder, problem = requester_of(me, entries)
        requester_id = requester_id or me.get("session") or None
        if checked is None:
            checked = not is_owner(me)
    from_dir = repo_root(folder) if folder else ""
    to_root = repo_root(to_dir) if to_dir else ""
    if checked or (checked is None and in_claude_code()):
        if problem:
            d = Decision("deny", action, agent, from_dir, to_root, None, problem, "requester",
                         (loaded.path if loaded is not None else grants_path()))
        else:
            loaded = loaded if loaded is not None else load()
            d = decide(from_dir, to_root, action, agent, loaded)
            if d.status == "no-grant" and from_dir and to_root and norm(from_dir) == norm(to_root):
                why = implied_by_spawn(action, target, entries, requester_id)
                spawn = decide(from_dir, to_root, "spawn", agent, loaded) if why else None
                if spawn is not None and spawn.decision == "allow":
                    d = Decision("allow", action, agent, from_dir, to_root, spawn.grant,
                                 "grant %d (spawn; %s)" % (spawn.grant, why), "ok", loaded.path)
    else:
        d = Decision("unchecked", action, agent, from_dir, to_root, None,
                     "run outside a Claude Code session: no grant needed", "unchecked", grants_path())
    if log:
        audit_decision(d, session, via)
    return d


# ---- the audit log -----------------------------------------------------------------------------
def _cap(v):
    if isinstance(v, str):
        return v if len(v) <= FIELD_MAX else v[:FIELD_MAX] + "..."
    if isinstance(v, (list, tuple)):
        return [_cap(x) for x in list(v)[:50]]
    if isinstance(v, dict):
        return {str(k)[:60]: _cap(x) for k, x in list(v.items())[:50]}
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return _cap(str(v))


def _private_dir(folder: str) -> None:
    missing, p = [], os.path.abspath(folder)
    while not os.path.isdir(p):
        missing.append(p)
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    for d in reversed(missing):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        if os.name != "nt":
            os.chmod(d, 0o700)


def audit_append(record: dict, path: str | None = None) -> bool:
    """Append one event to an audit log as one JSON line: never rewritten, the file 0600 and new folders
    0700 on POSIX, a symlink at the path refused where the OS can tell. "time" (UTC) is added when absent;
    values are capped at FIELD_MAX characters. Never raises: False when nothing was written."""
    try:
        path = path or audit_path()
        _private_dir(os.path.dirname(path))
        rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        rec.update({str(k): _cap(v) for k, v in dict(record).items()})
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            view = memoryview(line)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        return True
    except Exception:  # noqa: BLE001 - logging must never take the caller down
        return False


def audit_decision(d: Decision, session: str | None = None, via: str | None = None) -> bool:
    rec = {"event": "decision", "action": d.action, "agent": d.agent, "from": d.from_dir, "to": d.to_dir,
           "decision": d.decision, "grant": d.grant, "session": session,
           "requester": os.environ.get("CLAUDE_CODE_SESSION_ID") or None, "reason": d.reason}
    if via:
        rec["via"] = via
    return audit_append(rec)
