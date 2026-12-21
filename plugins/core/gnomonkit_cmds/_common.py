"""Shared helpers for the `gnomonkit` command and for the core hooks that read the personal profile.

Standard library only and cheap to import: SessionStart and UserPromptSubmit hooks load this module,
so nothing here starts a process or imports a large module at import time.

    gnomonkit_home()                         ~/.gnomonkit, or GNOMONKIT_HOME
    parse_toml, read_toml, load_toml         TOML in (tomllib on 3.11+, a small fallback parser below)
    dumps(data, layout, header)              TOML out, in a fixed layout (the standard library has no writer)
    SCHEMA, SCHEMA_BY_KEY, coerce, check_value, validate_profile   the personal profile's one schema
    personal_profile_path, load_personal, profile_value, setting   where the profile is and what it says
    resolve_path, normalise_path, path_within                      paths for storing and for comparing
    require_tty(word), is_terminal()         the confirmation that only a person at a terminal can give
    atomic_write, ensure_dir                 same-folder temp file + os.replace; 0600 files, 0700 folders
    command_modules()                        the subcommand modules gnomonkit.py registers
    machine_kind(), is_personal_machine()    personal | work | unknown (treated as work), from machine.toml
    mempalace_status(cwd, refresh)           {"installed", "mcp", "where", "backends"}: MemPalace, or a tool
                                             named in memory.backends, set up here? cached 1 h
    memory_feature(key, env, cwd)            (on, why) for memory.history / memory.lessons: on, off or auto

Precedence for a setting that is also a plugin option (context_budget, max_compactions, scratch_root,
corrections_repo): the plugin option (CLAUDE_PLUGIN_OPTION_<NAME>, then GNOMONKIT_<NAME>), then the
personal profile, then the default.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

# ---- where things live -------------------------------------------------------------------------
DISCLAIMER_VERSION = "1"   # bump only when DISCLAIMER.md changes in substance: everyone is asked once more
DISCLAIMER_URL = "https://github.com/joshualytle/Gnomonkit/blob/main/DISCLAIMER.md"
MAX_OFFERS = 2             # first-run setup is offered at this many session starts, then one line
MACHINE_KINDS = ("personal", "work", "unknown")   # unknown: the user would rather not say; treated as work
MEMORY_MODES = ("auto", "on", "off")   # memory.history, memory.lessons; auto: off when a memory backend is set up


def gnomonkit_home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def scheduler_refusal() -> str:
    """Why this process may not register, change or remove a scheduled task, systemd unit or launchd agent (an
    empty string when it may): a test run, or a Gnomonkit home or script inside the temporary folder or a test's
    folder, is never the real machine (#815)."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("GK_UNDER_TEST"):
        return "a test run may not change the real scheduler"
    try:
        import tempfile
        tmp = os.path.realpath(tempfile.gettempdir())
        for p in (os.path.realpath(gnomonkit_home()), os.path.realpath(os.path.abspath(__file__))):
            if p == tmp or p.startswith(tmp + os.sep) or any(x.startswith("pytest-of-") for x in p.split(os.sep)):
                return "%s is inside the temporary folder or a test run's folder, so it is not the real one" % p
    except (OSError, ValueError):
        pass
    return ""


def core_dir() -> str:
    """The core plugin's root (the folder holding gnomonkit.py, hooks/ and skills/)."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def gnomonkit_script() -> str:
    return os.path.join(core_dir(), "gnomonkit.py")


def python_name() -> str:
    """The interpreter running now, as a command name: a bare `python` is missing on python3-only systems."""
    return os.path.splitext(os.path.basename(sys.executable or ""))[0] or "python"


def command_line(*args: str) -> str:
    """The full command to run gnomonkit with these arguments, for messages an agent or a person acts on."""
    return " ".join(['%s "%s"' % (python_name(), gnomonkit_script())] + list(args))


def core_version() -> str:
    try:
        with open(os.path.join(core_dir(), ".claude-plugin", "plugin.json"), encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "?")
    except (OSError, ValueError):
        return "?"


class CommandError(Exception):
    """A refusal or a bad argument the person should read. gnomonkit.py prints it and exits with `code`."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


# ---- files and folders -------------------------------------------------------------------------
def ensure_dir(folder: str, mode: int = 0o700) -> str:
    """Create `folder` and any missing parents. On POSIX each folder made here is 0700."""
    folder = os.path.abspath(folder)
    missing, p = [], folder
    while not os.path.isdir(p):
        missing.append(p)
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    for d in reversed(missing):
        try:
            os.mkdir(d, mode)
        except FileExistsError:
            pass
        if os.name != "nt":
            try:
                os.chmod(d, mode)
            except OSError:
                pass
    return folder


def atomic_write(path: str, data, mode: int = 0o600) -> None:
    """Write `data` (str as UTF-8, or bytes) to `path` so a reader sees the old file or the new one, never
    half of one: a temp file in the same folder, flushed, then os.replace. On POSIX the file is `mode`
    (0600 by default; mkstemp creates it that way, so it is never readable by others, even briefly)."""
    import tempfile
    path = os.path.abspath(path)
    folder = ensure_dir(os.path.dirname(path))
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode("utf-8") if isinstance(data, str) else data)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name != "nt":
            os.chmod(tmp, mode)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                # Windows refuses to replace a file another process has open for a moment
                # (an editor, a virus scanner). Retry briefly, then give up loudly.
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---- paths -------------------------------------------------------------------------------------
def resolve_path(p: str) -> str:
    """For storing: absolute, ~ expanded, `..` and symlinks resolved, one separator throughout."""
    p = os.path.realpath(os.path.abspath(os.path.expanduser(str(p).strip())))
    if os.sep == "\\":
        p = p.replace("/", "\\")
    return p


def normalise_path(p: str) -> str:
    """For comparing: resolve_path, then case-folded on Windows (its file system ignores case)."""
    p = resolve_path(p)
    return p.casefold() if os.name == "nt" else p


def path_within(path: str, root: str) -> bool:
    """True when `path` is `root` or anything under it, after normalising both."""
    a, b = normalise_path(path), normalise_path(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


# ---- TOML in -----------------------------------------------------------------------------------
def parse_toml(text: str) -> dict:
    """tomllib on Python 3.11+. Older Pythons get a small parser for what these files use: tables,
    arrays of tables, dotted and quoted keys, strings (basic and literal), integers, floats, booleans,
    and arrays (also over several lines). Raises ValueError on what it can't read."""
    try:
        import tomllib  # Python 3.11+
        return tomllib.loads(text)
    except ModuleNotFoundError:
        pass
    return _fallback_loads(text)


def load_toml(path: str) -> dict:
    """The file's tables. OSError when it can't be read, ValueError when it isn't TOML."""
    with open(path, encoding="utf-8") as fh:
        return parse_toml(fh.read())


def read_toml(path: str) -> dict | None:
    """Like load_toml, but None instead of an error: for hooks, which must never fail."""
    try:
        return load_toml(path)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


_ESC = {"b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r", '"': '"', "\\": "\\"}
_NUM = re.compile(r"[+-]?(\d[\d_]*)(\.\d[\d_]*)?([eE][+-]?\d+)?$")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([Tt ][\d:.]+([Zz]|[+-]\d{2}:\d{2})?)?$|\d{2}:\d{2}(:\d{2}(\.\d+)?)?$")


class _More(ValueError):
    """An array is still open at the end of the text: the caller appends the next line."""


def _skip(s: str, i: int, newlines: bool) -> int:
    while i < len(s):
        if s[i] in " \t" or (newlines and s[i] in "\r\n"):
            i += 1
        elif newlines and s[i] == "#":
            while i < len(s) and s[i] != "\n":
                i += 1
        else:
            break
    return i


def _string(s: str, i: int):
    q = s[i]
    if s.startswith(q * 3, i):
        raise ValueError("multi-line strings are not supported without Python 3.11")
    i += 1
    out = []
    while i < len(s):
        ch = s[i]
        if ch == q:
            return "".join(out), i + 1
        if ch == "\n":
            break
        if q == '"' and ch == "\\":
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
        out.append(ch)
        i += 1
    raise ValueError("unterminated string")


def _value(s: str, i: int):
    i = _skip(s, i, False)
    if i >= len(s):
        raise ValueError("missing value")
    ch = s[i]
    if ch in "\"'":
        return _string(s, i)
    if ch == "[":
        items, i = [], i + 1
        while True:
            i = _skip(s, i, True)
            if i >= len(s):
                raise _More("open array")
            if s[i] == "]":
                return items, i + 1
            v, i = _value(s, i)
            items.append(v)
            i = _skip(s, i, True)
            if i >= len(s):
                raise _More("open array")
            if s[i] == ",":
                i += 1
            elif s[i] != "]":
                raise ValueError("bad array")
    m = re.match(r"[^\s,\]#]+", s[i:])
    if not m:
        raise ValueError("bad value")
    tok, end = m.group(0), i + m.end()
    if tok in ("true", "false"):
        return tok == "true", end
    if tok in ("inf", "+inf", "-inf", "nan", "+nan", "-nan"):
        return float(tok), end
    if _NUM.match(tok):
        t = tok.replace("_", "")
        return (float(t) if any(c in t for c in ".eE") else int(t)), end
    if _DATE.match(tok):
        return tok, end   # dates stay text here; nothing in these files compares them
    raise ValueError("unsupported value %r" % tok[:20])


def _split_key(text: str) -> list:
    parts, i, s = [], 0, text.strip()
    while i < len(s):
        i = _skip(s, i, False)
        if s[i] in "\"'":
            k, i = _string(s, i)
        else:
            m = re.match(r"[A-Za-z0-9_-]+", s[i:])
            if not m:
                raise ValueError("bad key")
            k, i = m.group(0), i + m.end()
        parts.append(k)
        i = _skip(s, i, False)
        if i < len(s):
            if s[i] != ".":
                raise ValueError("bad key")
            i += 1
    if not parts:
        raise ValueError("empty key")
    return parts


def _descend(root: dict, parts: list) -> dict:
    cur = root
    for p in parts:
        nxt = cur.setdefault(p, {})
        if isinstance(nxt, list) and nxt and isinstance(nxt[-1], dict):
            nxt = nxt[-1]
        if not isinstance(nxt, dict):
            raise ValueError("key %r is not a table" % p)
        cur = nxt
    return cur


def _key_end(line: str) -> int:
    """Index of the `=` that ends the key, outside any quotes; -1 when there is none."""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "=":
            return i
    return -1


def _fallback_loads(text: str) -> dict:
    data: dict = {}
    cur = data
    lines = text.splitlines()
    n = 0
    while n < len(lines):
        line = lines[n].strip()
        n += 1
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            arr = line.startswith("[[")
            close = line.find("]]" if arr else "]")
            rest = line[close + (2 if arr else 1):].strip() if close > 0 else "x"
            if close < 0 or (rest and not rest.startswith("#")):
                raise ValueError("bad table header on line %d" % n)
            parts = _split_key(line[2 if arr else 1:close])
            if arr:
                parent = _descend(data, parts[:-1])
                lst = parent.setdefault(parts[-1], [])
                if not isinstance(lst, list):
                    raise ValueError("line %d: %s is not an array of tables" % (n, parts[-1]))
                cur = {}
                lst.append(cur)
            else:
                cur = _descend(data, parts)
            continue
        eq = _key_end(line)
        if eq < 0:
            raise ValueError("line %d is not key = value" % n)
        parts = _split_key(line[:eq])
        chunk = line[eq + 1:]
        while True:
            try:
                value, end = _value(chunk, 0)
                break
            except _More:
                if n >= len(lines):
                    raise ValueError("unterminated array") from None
                chunk += "\n" + lines[n]
                n += 1
        tail = chunk[end:].strip()
        if tail and not tail.startswith("#"):
            raise ValueError("line %d: unexpected text after the value" % n)
        _descend(cur, parts[:-1])[parts[-1]] = value
    return data


# ---- TOML out ----------------------------------------------------------------------------------
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+$")


def _toml_str(s: str) -> str:
    out = ['"']
    for ch in s:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch in "\b\t\n\f\r":
            out.append({"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out) + '"'


def _toml_key(k) -> str:
    k = str(k)
    return k if _BARE_KEY.match(k) else _toml_str(k)


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return "nan"
        if v in (float("inf"), float("-inf")):
            return "inf" if v > 0 else "-inf"
        return repr(v)
    if isinstance(v, str):
        return _toml_str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join("%s = %s" % (_toml_key(k), _toml_value(x)) for k, x in v.items()) + " }"
    if hasattr(v, "isoformat"):   # date, time, datetime (from tomllib, kept as they were)
        return v.isoformat()
    raise TypeError("can't write %s to TOML" % type(v).__name__)


def _is_table_array(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


def _ordered(table: dict, known) -> list:
    keys = [k for k in known if k in table] + [k for k in table if k not in known]
    return [(k, table[k]) for k in keys]


def _blank(out: list) -> None:
    if out and out[-1] != "":
        out.append("")


def _dotted(path: list) -> str:
    return ".".join(_toml_key(p) for p in path)


def _is_leaf(v) -> bool:
    return not isinstance(v, dict) and not _is_table_array(v)


def _emit_body(out: list, path: list, table: dict, known=(), child_known=None) -> None:
    """The key = value lines of one table, then its sub-tables and arrays of tables."""
    items = _ordered(table, known)
    for k, v in items:
        if _is_leaf(v):
            out.append("%s = %s" % (_toml_key(k), _toml_value(v)))
    for k, v in items:
        if isinstance(v, dict):
            _emit_table(out, path + [k], v, (child_known or {}).get(k, ()))
        elif _is_table_array(v):
            for item in v:
                _blank(out)
                out.append("[[%s]]" % _dotted(path + [k]))
                _emit_body(out, path + [k], item)


def _emit_table(out: list, path: list, table: dict, known=()) -> None:
    # A table holding only sub-tables needs no header of its own; an empty one keeps its header.
    if any(_is_leaf(v) for v in table.values()) or not table:
        _blank(out)
        out.append("[%s]" % _dotted(path))
    _emit_body(out, path, table, known)


def dumps(data: dict, layout=(), header: str = "") -> str:
    """TOML text in a fixed layout. `layout` is [(table, [keys...]), ...]: those tables in that order,
    their known keys first in that order, then whatever else each holds; tables the layout doesn't
    name follow, in the order they appear. Table "" is the top level (its keys come before any
    table, as TOML requires). Writes strings, integers, floats, booleans, lists, sub-tables, arrays
    of tables and (unchanged) dates. Comments are not kept: the caller says so and keeps a backup."""
    order = {t: list(keys) for t, keys in layout}
    out: list = [("# " + line).rstrip() for line in header.splitlines()]
    if out:
        out.append("")
    known_top = order.get("", []) + [t for t, _ in layout if t]
    _emit_body(out, [], data, known_top, child_known=order)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


# ---- the personal profile schema ---------------------------------------------------------------
class Setting:
    """One key of the profile. kind: choice | int | number | bool | list | text | path | repo | tracker (a repo, or an Azure DevOps project).
    store: where `gnomonkit profile set` writes it (personal | machine | plan: the plan status file).
    option: the plugin option that, when set, wins over the profile (CLAUDE_PLUGIN_OPTION_<option>,
    then GNOMONKIT_<option>)."""

    __slots__ = ("key", "kind", "label", "default", "choices", "group", "option", "store", "max_len", "minimum",
                 "max_items")

    def __init__(self, key, kind, label, default=None, choices=(), group="default", option=None,
                 store="personal", max_len=120, minimum=0, max_items=20):
        self.key, self.kind, self.label, self.default = key, kind, label, default
        self.choices, self.group, self.option, self.store, self.max_len = tuple(choices), group, option, store, max_len
        self.minimum, self.max_items = minimum, max_items  # int: lowest valid value; list: most items

    @property
    def table(self) -> str:
        return self.key.split(".", 1)[0]

    @property
    def name(self) -> str:
        return self.key.split(".", 1)[1]


DEFAULT_ALWAYS_CONFIRM = ("deleting data", "force-pushes and history rewrites", "publishing anything")
# List settings that profiles written by hand before the key was in the schema hold as one comma-separated
# string; their readers accept both forms, so the check does too.
LIST_OR_TEXT = frozenset({"dispatch.paused_projects"})
# Model settings take what the interjector's roles.valid_model takes, so a stored value never reaches a command line
# it could change the meaning of.
MODEL_KEYS = frozenset({"dispatch.primary_model"})
_MODEL_NAME = re.compile(r"[a-z0-9][a-z0-9.\[\]-]{0,63}$")

SCHEMA = (
    # The default set: asked in one message at first-run setup, each with its default shown.
    Setting("communication.decisions", "choice", "How decisions are presented", "numbered", ("numbered", "prose")),
    Setting("communication.reply_length", "choice", "Reply length", "normal", ("short", "normal", "detailed")),
    Setting("working.ask_before_acting", "choice", "Ask before acting", "risky", ("always", "risky", "rarely")),
    Setting("working.remote", "choice", "Work remotely or from the phone a lot (yes: sessions start with Remote "
            "Control; saved by `setup remote on`)", "no", ("yes", "no")),
    Setting("context.context_budget", "int", "Context budget in tokens (0 = off)", 250000, option="CONTEXT_BUDGET"),
    Setting("context.orchestrator_budget", "int", "An orchestrating primary's context budget in tokens, lower so it "
            "works from a small context (0 = the ordinary budget; the project's "
            "GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET wins)", 150000),
    Setting("context.max_compactions", "int", "Automatic compactions before the handoff is written (0 = off)", 2,
            option="MAX_COMPACTIONS"),
    Setting("context.manual_compactions", "int",
            "Manual /compact runs allowed after that before a fresh session is advised", 1,
            option="MANUAL_COMPACTIONS"),
    Setting("context.auto_handoff", "bool",
            "When a primary past its budget does not hand off, dispatch starts its successor from its handoff file "
            "(needs the interjector and your grants)", True, group="advanced"),
    Setting("context.hard_line", "int",
            "A primary's hard line in tokens: past its budget it hands off at the next task boundary, past this "
            "line the hand-off is forced (0 = automatic: 30% over the budget, under the compaction window)", 0,
            group="advanced"),
    Setting("context.orchestrator_start", "choice",
            "What the orchestrating primary is given at session start (lean leaves out the skill routing map and "
            "the always-load lessons other than pinned ones)", "lean", ("lean", "full"), group="advanced"),
    Setting("machine.shell", "choice", "Shell that commands are written for (asked only when several exist)",
            None, store="machine"),
    Setting("machine.kind", "choice", "Personal or work machine (unknown, for rather not say, counts as work)",
            None, MACHINE_KINDS, store="machine"),
    Setting("delivery.commit_email", "choice", "Commit e-mail", "noreply", ("noreply", "any")),
    Setting("delivery.prs", "choice", "Pull requests", "always", ("always", "direct-ok")),
    Setting("delivery.test_style", "choice", "Tests", "match-repo", ("test-first", "tests-after", "match-repo")),
    Setting("delivery.merge", "choice", "Merging green pull requests", "agent", ("agent", "ask", "ask-for")),
    Setting("delivery.merge_ask_for", "list",
            "With merge ask-for: what still needs you (path globs, or label:<name>)", [], group="advanced"),
    Setting("safety.always_confirm", "list", "Always confirm before", list(DEFAULT_ALWAYS_CONFIRM)),
    Setting("memory.lessons", "choice",
            "Lessons from past sessions (auto: on unless a memory backend is set up here)", "auto", MEMORY_MODES),
    Setting("orchestrator.mode", "choice",
            "Skill orchestrator: a model reads the last few messages and suggests skills (needs the interjector "
            "plugin; claude uses your login, api sends the messages to Anthropic, ollama stays on this machine)",
            "off", ("off", "claude", "api", "ollama")),
    # The advanced set: shown when the user asks for it.
    Setting("communication.explanation_level", "choice", "Explanations", "standard", ("brief", "standard", "teach"),
            group="advanced"),
    Setting("working.subagents", "choice", "Subagents", "normal", ("sparing", "normal", "liberal"), group="advanced"),
    Setting("dispatch.primary_client", "choice", "How a primary session dispatch starts opens (terminal: a "
            "background process, always on the phone, joined at the desk by its claude.ai/code link or claude attach, "
            "pinned in agent view for running many sessions from one list; "
            "vscode: a VS Code tab, on the phone only while it is open; any: a tab where the code command is found, "
            "else terminal)",
            "any", ("any", "terminal", "vscode"), group="advanced"),
    Setting("dispatch.primary_model", "text", "Model a primary session dispatch starts runs on (a Claude Code alias "
            "or model id; unset: a handoff keeps the retiring primary's model, else your own default)", "",
            group="advanced", max_len=64),
    Setting("dispatch.cleanup", "choice", "Session cleanup when a sub-session settles (safe: remove the merged, clean, labelled ones and report "
            "the rest; off: report the leftovers only; ask: list everything for you to approve)", "safe", ("off", "safe", "ask"), group="advanced"),
    Setting("dispatch.sub_remote_control", "choice", "Whether the sub-sessions dispatch starts get Remote Control "
            "(follow: as Claude Code's remoteControlAtStartup says, each then leaving an entry in the Claude app's "
            "list that only you can archive; off: never). Primaries are not affected", "follow", ("follow", "off"),
            group="advanced"),
    Setting("dispatch.branch_limit", "int", "How many branches a project may hold (local or on origin, the default "
            "branch left out) before the close-out pass names it (0 = no limit)", 30, group="advanced"),
    Setting("dispatch.paused_projects", "list", "Paused projects: no session in them is resumed after a usage "
            "limit, and a planning session puts them last (folder names, or absolute folders)", [],
            group="advanced", max_len=260),
    Setting("orchestrator.model", "text", "Orchestrator model (empty: haiku for claude and api; required for ollama)",
            None, group="advanced", max_len=80),
    Setting("plan.label", "text", "Claude plan name (written to the plan status file; unset: unknown)", None,
            group="advanced", store="plan", max_len=60),
    Setting("plan.monthly_usd", "number", "Plan price per month in USD (plan status file; unset: from the plan table)",
            None, group="advanced", store="plan"),
    Setting("plan.bill_day", "int", "Day of the month the plan is billed, 1-31 (plan status file; unset: unknown)",
            None, group="advanced", store="plan"),
    Setting("plan.api_credit_usd", "number", "API credit the plan includes each cycle in USD, 0 for none (plan status "
            "file; unset: unknown, never taken from a table)", None, group="advanced", store="plan"),
    Setting("delivery.ci", "choice", "CI", None, ("self-hosted", "hosted", "none"), group="advanced"),
    Setting("delivery.ci_runner_label", "text", "Self-hosted runner label", None, group="advanced", max_len=60),
    Setting("delivery.ci_runner_projects", "list", "Projects that may use CI runners (folders or names); in any "
            "other a runner job, runner start or workflow run is refused unless you approve a request with "
            "`gnomonkit ci allow` (empty: the CI-runner guard is off)", [], group="advanced", option="CI_RUNNER_PROJECTS"),
    Setting("delivery.hosted_minutes_budget", "int", "Hosted CI minutes per month", None, group="advanced"),
    Setting("delivery.hosted_ci_account", "text", "Account the hosted CI minutes are billed to (a user name, or "
            "org:<name>), whose usage report the hosted-CI shares are checked against", None, group="advanced",
            max_len=80),
    Setting("delivery.hosted_ci_shares", "list", "Reserved hosted CI minutes per project per month, as "
            "<repository>=<minutes>; past its share a project's new hosted runs are refused (empty: off)", [],
            group="advanced", max_len=260),
    Setting("delivery.hosted_ci_warn_pct", "int", "Share of a project's hosted CI minutes (percent) from which "
            "its sessions are warned", 80, group="advanced"),
    Setting("code.style", "text", "Code style, in one short line", None, group="advanced", max_len=200),
    Setting("paths.scratch_root", "path", "Scratch folder", "~/.gnomonkit/scratch", group="advanced",
            option="SCRATCH_ROOT"),
    Setting("alerts.destination", "choice", "Where alerts go", None, ("slack", "email", "none"), group="advanced"),
    Setting("alerts.issues_only", "bool", "Alerts only for issues", False, group="advanced"),
    Setting("corrections.repo", "tracker", "Private repo (owner/name) or Azure DevOps project "
            "(dev.azure.com/org/project) for learned-trigger issues", None,
            group="advanced", option="CORRECTIONS_REPO"),
    Setting("memory.history", "choice",
            "Gnomonkit's own history index (auto: on unless a memory backend is set up here)",
            "auto", MEMORY_MODES, group="advanced"),
    Setting("memory.backends", "list", "Other memory tools that count as a memory backend, so auto turns "
            "Gnomonkit's own off (words in an MCP server's name or command line; MemPalace always counts)", [],
            group="advanced"),
    Setting("memory.exclude_projects", "list", "Projects the history index never reads (names or folders)", [],
            group="advanced"),
    Setting("memory.history_keep_days", "int", "Days of past sessions the history index keeps (0 = all)", 365,
            group="advanced"),
    Setting("memory.history_max_mb", "int", "Largest the history index grows, in MB (0 = no cap)", 1024,
            group="advanced"),
    Setting("work.repo", "tracker", "Private repo (owner/name) or Azure DevOps project (dev.azure.com/org/project) "
            "for work items that cross projects", None,
            group="advanced", option="WORK_REPO"),
    Setting("work.allow_public", "list", "Public repos (owner/name) where work items may still be kept", [],
            group="advanced"),
    Setting("ado.work_item_type", "text", "Azure DevOps work item type to file (default: read from the project)",
            None, group="advanced", option="ADO_WORK_ITEM_TYPE", max_len=60),
    Setting("ado.closed_state", "text", "Azure DevOps state that means done (default: the project's first "
            "Completed state)", None, group="advanced", option="ADO_CLOSED_STATE", max_len=60),
    Setting("projects.reference_repo", "repo", "Repo (owner/name) that `project new` copies settings, labels, "
            "templates and plugins from", None, group="advanced"),
    Setting("projects.root", "path", "Folder where project clones live (`project new` and `project sync`)", None,
            group="advanced"),
    Setting("projects.repos", "list", "Repos (owner/name) that `project sync --all` keeps cloned", [],
            group="advanced"),
    Setting("ram.commit_floor_gb", "number", "Free commit in GB below which `gnomonkit ram` warns (Windows; "
            "0 = off)", 4, group="advanced", option="RAM_COMMIT_FLOOR_GB"),
    Setting("ram.watch_minutes", "int", "Minutes between memory watch passes (`gnomonkit ramwatch`; the task "
            "takes a new value at `ramwatch install`)", 5, group="advanced"),
    Setting("ram.trim_used_pct", "number", "Physical memory in use, in percent, at which the memory watch trims "
            "(0 = never)", 85, group="advanced", option="RAM_TRIM_USED_PCT"),
    Setting("ram.commit_hold_pct", "number", "Commit charge, in percent of its limit, at which heavy jobs hold "
            "(0 = off; the ram.commit_floor_gb floor still holds them)", 92, group="advanced",
            option="RAM_COMMIT_HOLD_PCT"),
    Setting("ram.trim_steps", "list", "What a trim empties, in order (working_sets, modified, standby, "
            "standby_low)", ["working_sets", "modified", "standby"], group="advanced"),
    Setting("ram.trim_cooldown_minutes", "int", "Minutes between two trims by the memory watch", 15,
            group="advanced"),
    Setting("ram.alert_cooldown_minutes", "int", "Minutes between two memory alerts", 60, group="advanced"),
    Setting("ram.reap", "choice", "Leftover helper processes the memory watch finds: off, dry-run (logged, never "
            "stopped) or on (stopped)", "dry-run", ("off", "dry-run", "on"), group="advanced"),
    Setting("ram.reap_names", "list", "Process names the memory watch may stop once provably left over",
            ["flutter_tester", "dart", "dartaotruntime", "node"], group="advanced"),
    Setting("ram.reap_min_age_minutes", "int", "Minutes a process must have run before the memory watch may "
            "stop it", 30, group="advanced"),
    Setting("ram.worktree_roots", "list", "Folders holding worktrees, besides .claude/worktrees (a helper whose "
            "worktree is gone is left over)", [], group="advanced"),
    Setting("ram.game_processes", "list", "Your games list: process names that turn game mode on while they run "
            "(window-showing jobs wait, one trim)", [], group="advanced"),
    Setting("ram.explain_margin_points", "number", "Percentage points under the commit hold line from which the "
            "memory watch records why commit is high (the breakdown)", 5, group="advanced"),
    Setting("ram.explain_large_gb", "number", "GB of commit no process holds, or of kernel pool, from which the "
            "breakdown also records the pool's top tags (0 = never)", 4, group="advanced"),
    Setting("ram.trim_overdue_hours", "int", "Hours over a memory line with no trim after which the watch reports "
            "it (0 = off)", 24, group="advanced"),
    Setting("ram.history_minutes", "int", "Minutes between samples in the memory watch's rolling history "
            "(`ram/history.jsonl`: what grows, how fast, since when; 0 = no history)", 5, group="advanced"),
    Setting("ram.history_keep_hours", "int", "Hours of memory history the watch keeps", 168, group="advanced"),
    Setting("ram.growth_alert_gb_per_hour", "number", "GB per hour at which a steadily growing program, pool tag "
            "or unheld remainder raises an alert before the commit line is reached (0 = off)", 1,
            group="advanced"),
    Setting("ram.growth_alert_share_pct", "number", "Percent of the commit limit one climber may take in an hour "
            "before the watch alerts (0 = off)", 5, group="advanced"),
    Setting("ram.burst_jump_points", "number", "Percentage points physical memory or commit may rise between two "
            "watch passes before the watch records who the top growers are (`ram/bursts.jsonl`, with command lines "
            "and owning sessions; memory over a line or an alert always records; 0 = only those)", 8,
            group="advanced"),
    Setting("ram.burst_cooldown_minutes", "int", "Minutes between two burst records (an alert always records)", 10,
            group="advanced"),
    Setting("ram.burst_groups", "int", "Programs a burst record names, biggest first", 5, group="advanced"),
    Setting("ram.burst_procs", "int", "Processes a burst record lists per program, biggest first", 3,
            group="advanced"),
    Setting("game.detect_fullscreen", "bool", "Game mode turns on while the foreground app fills its whole screen "
            "(full screen or borderless)", True, group="advanced"),
    Setting("game.detect_libraries", "bool", "Game mode turns on while a program installed in a launcher's game "
            "library runs (Steam, Epic and Xbox app folders, found with nothing set)", True, group="advanced"),
    Setting("game.detect_load", "bool", "Game mode turns on while one process (the foreground one, or one installed "
            "in a game library) holds sustained high GPU or CPU use", True, group="advanced"),
    Setting("game.load_gpu_pct", "number", "GPU use in percent one process must hold for game mode (0 = ignore "
            "the GPU)", 40, group="advanced"),
    Setting("game.load_cpu_pct", "number", "Share of the whole CPU in percent one process must hold for game "
            "mode (0 = ignore the CPU)", 25, group="advanced"),
    Setting("game.load_window_seconds", "number", "Seconds the load must hold before game mode turns on",
            60, group="advanced"),
    Setting("game.load_ignore", "list", "Process names whose load never counts as play (browsers and players "
            "showing video, local model runtimes, the agents' own tools)",
            ["chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "vlc", "mpv", "obs64", "ollama",
             "llama-server", "lms", "python", "pythonw", "node", "claude", "git", "dwm", "code"],
            group="advanced"),
    Setting("game.window_alone_counts", "bool", "A full-screen window, or a launcher's running-game report, "
            "turns game mode on without any load (off: a window alone is never play)", False, group="advanced"),
    Setting("game.library_roots", "list", "More folders whose running programs count as play (each a games "
            "folder; the launchers' own libraries are found by themselves)", [], group="advanced"),
    Setting("game.unload_models", "bool", "During game mode, unload the models a local model server holds "
            "on the GPU (skipped quietly when no server runs)", True, group="advanced"),
    Setting("game.model_server", "text", "Address of the local Ollama-style model server game mode unloads "
            "(empty = none)", "http://127.0.0.1:11434", group="advanced", max_len=200),
    Setting("game.fullscreen_ignore", "list", "Process names whose full-screen window never counts as play",
            ["explorer", "lockapp", "searchhost", "shellexperiencehost", "startmenuexperiencehost", "steamwebhelper", "steamservice", "epicwebhelper", "epicgameslauncher", "eadesktop", "eabackgroundservice", "ubisoftconnect", "galaxyclient", "riotclientservices", "riotclientux", "riotclientuxrender", "battle.net", "overwolf"],
            group="advanced"),
    Setting("game.launchers", "list", "Game launchers whose running-game report turns game mode on (steam)",
            ["steam"], group="advanced"),
    Setting("game.linger_minutes", "number", "Minutes game mode stays on after play was last seen", 10,
            group="advanced"),
    Setting("game.local_models", "choice", "What a local-model call from a shipped path does while game mode is on: skip it, or run on the CPU only (never on the GPU)", "skip", ("skip", "cpu"), group="advanced"),
    Setting("game.window_jobs", "choice", "What a queued job that shows a window does during play: wait until "
            "play ends, or run hidden where the project's recipe says how (else wait)", "wait",
            ("wait", "hidden"), group="advanced"),
    Setting("game.memory_share_pct", "number", "Percent of physical memory the queue's jobs may hold together "
            "during play (0 = no share limit)", 30, group="advanced"),
    Setting("game.heavy_slots", "number", "Heavy queue jobs that may run at once during play (0 = the normal "
            "queue.heavy_slots); running jobs and new ones also drop to below-normal priority", 1, group="advanced"),
    Setting("game.session_throttle", "bool", "During play, every process in an agent session's tree (language "
            "servers, helpers, tools started outside the queue) drops to below-normal priority and keeps off the "
            "cores left to the game; back to normal when play ends", True, group="advanced"),
    Setting("game.cores_for_game", "int", "Logical processors the session throttle leaves to the game during "
            "play (-1 = a quarter of them, at least 2; 0 = priority only, no core change)", -1, group="advanced",
            minimum=-1),
    Setting("game.session_names", "list", "Process names that also count as an agent session for the session "
            "throttle (for agent tools that keep no Claude Code session record); everything below one is throttled",
            [], group="advanced"),
    Setting("game.throttle_never", "list", "Process names the session throttle never touches, nor anything they start "
            "unless an agent session runs below them (system, audio, input, game launcher and stream host "
            "processes)",
            ["system", "smss", "csrss", "wininit", "winlogon", "services", "lsass", "svchost", "dwm", "explorer",
             "audiodg", "fontdrvhost", "ctfmon", "sihost", "conhost", "taskmgr", "init", "systemd", "launchd",
             "pulseaudio", "pipewire", "wireplumber", "xorg", "xwayland", "windowserver",
             "steam", "steamwebhelper", "steamservice", "gameoverlayui", "epicgameslauncher", "epicwebhelper",
             "eadesktop", "eabackgroundservice", "ubisoftconnect", "galaxyclient", "riotclientservices",
             "battle.net", "xboxpcapp", "gamebar", "gamebarftserver", "sunshine", "parsecd", "nvcontainer",
             "obs64", "obs", "textinputhost", "tabtip"], group="advanced", max_items=80),
    Setting("ram.vm_cpu", "bool", "Read the CPU virtual machines use from the hypervisor counters on every "
            "memory watch pass (one short read; Windows with Hyper-V, else it says not measured)", True,
            group="advanced"),
    Setting("game.vm_cpu_pct", "number", "When play starts, a virtual machine using more than this percent of "
            "the host CPU is reported as a finding and throttled by the commands below (0 = off)", 25,
            group="advanced"),
    Setting("game.vm_throttle_command", "text", "Command that caps a busy virtual machine during play; {vm} is "
            "its name (empty: report only)", None, group="advanced", max_len=300),
    Setting("game.vm_undo_command", "text", "Command that lifts the cap again, run when play ends (or by "
            "`ramwatch game vm-release`); {vm} is its name; without it no cap is applied", None, group="advanced",
            max_len=300),
    Setting("game.window_kinds", "list", "Queue job kinds that show a window or take focus", ["drive", "emulator"],
            group="advanced"),
    Setting("game.gpu_commands", "list", "Words in a command that mean it computes or renders on the GPU: the "
            "queue holds such a job while the user plays (as it holds `--gpu` and `--kind gpu` jobs); `*` matches any "
            "characters",
            ["ollama run", "ollama serve", "llama-server", "llama-cli", "-hwaccel cuda", "*_nvenc"], group="advanced"),
    Setting("game.window_commands", "list", "Words in a command that mean it shows a window or takes focus (the "
            "game-mode guard and the queue read them; a project's recipes add more)",
            ["flutter run", "flutter drive", "flutter emulators --launch", "emulator -avd", "--headed",
             "Start-Process", "playwright codegen", "playwright open", "electron ."], group="advanced"),
    Setting("game.report_hours", "number", "Hours the board and the session list show which held jobs started "
            "after play ended", 4, group="advanced"),
    Setting("ram.log_keep", "int", "Samples the memory watch log keeps (`ram/watch.jsonl`)", 2000,
            group="advanced"),
    Setting("queue.floor_gb", "number", "Free memory in GB a heavy job may not take the machine under "
            "(`gnomonkit queue`; empty: ram.commit_floor_gb; 0 = no memory gate)", None, group="advanced",
            option="QUEUE_FLOOR_GB"),
    Setting("queue.heavy_slots", "int", "Heavy jobs that may run at once (`gnomonkit queue`; 0 = no limit)", 2,
            group="advanced", option="QUEUE_HEAVY_SLOTS"),
    Setting("queue.estimates", "list", "Usual memory of each job kind for `gnomonkit queue --kind` (kind=GB)",
            ["test=4", "build=6", "emulator=6", "drive=4", "agent=1", "light=0.5"], group="advanced"),
    Setting("queue.default_gb", "number", "Estimate in GB for a queued job with no --est and no known kind", 2,
            group="advanced"),
    Setting("queue.poll_seconds", "int", "Seconds between a waiting job's looks at the queue", 15,
            group="advanced", option="QUEUE_POLL_SECONDS"),
    Setting("queue.settle_seconds", "int", "Seconds a just-started job's estimate stays reserved (it has not "
            "allocated yet)", 120, group="advanced"),
    Setting("queue.alone_after_minutes", "int", "Minutes after which the first job in an otherwise idle queue "
            "starts at the floor, its estimate aside", 10, group="advanced"),
    Setting("queue.max_wait_minutes", "int", "Minutes after which a waiting job ranks with the top tier, so "
            "every project's jobs work through (0 = never)", 30, group="advanced"),
    Setting("queue.lease_minutes", "int", "Minutes a turn taken with `queue acquire` and no --pid is held", 120,
            group="advanced"),
    Setting("queue.log_keep", "int", "Finished jobs the queue log keeps (`queue/log.jsonl`), for history and "
            "dashboards", 2000, group="advanced"),
    Setting("queue.plan_ceiling_pct", "number", "Plan limit window percent at which new agent work (--usage) "
            "waits (0 = off)", 90, group="advanced", option="QUEUE_PLAN_CEILING_PCT"),
    Setting("queue.stopped_running", "choice", "A running job of a session stop enforcement stopped: let it "
            "finish, or cancel it (its waiting jobs are always cancelled)", "finish", ("finish", "cancel"),
            group="advanced"),
    Setting("queue.hidden_desktop", "choice", "Which queued jobs run on the agents' hidden desktop (Windows), where "
            "their windows never reach the user's screen: all, window (only jobs that show one) or off", "all",
            ("all", "window", "off"), group="advanced"),
    Setting("plan_session.projects", "list", "Project folders a planning session covers (`gnomonkit plan-session`; "
            "none: the usage shares' folders)", [], group="advanced"),
    Setting("plan_session.paused_mode", "choice", "Paused projects in a planning session: last, with one question, "
            "or left out", "last", ("last", "omit"), group="advanced"),
    Setting("plan_session.max_questions", "int", "Questions per project in a planning session (2 to 5)", 5,
            group="advanced"),
    Setting("plan_session.followups", "int", "Follow-up questions the meeting page may ask after an answer "
            "(0 to 2; 0 = off)", 1, group="advanced"),
    Setting("plan_session.voice", "choice", "Voice the meeting page reads questions in", "buttery",
            ("buttery", "airy", "glassy", "rounded"), group="advanced"),
    Setting("plan_session.speak", "bool", "The meeting page reads each question aloud where it can", True,
            group="advanced"),
    Setting("plan_session.since_days", "int", "Days of shipped work the first planning session looks back over",
            14, group="advanced"),
    Setting("plan_session.speakers", "list", "Your name as meeting transcripts write it (`plan-session outcome "
            "--transcript`)", [], group="advanced"),
    Setting("journal.planning_every_hours", "int", "Hours between a project's planning passes (the tick asks its "
            "primary to plan when one is due; 0 = off)", 24, group="advanced"),
    Setting("orch.check_hours", "int", "Hours until a new orchestrator work-log line is due a check when it is "
            "added without --check (the tick lists lines past their check)", 24, group="advanced"),
    Setting("journal.silent_hours", "int", "Hours a session may work in a day with nothing written to the journal "
            "before the tick reports it", 3, group="advanced"),
    Setting("browser.plugins", "list", "Browser automation plugins (name@marketplace) a session enables for its "
            "project when a task needs a browser", ["playwright@claude-plugins-official"], group="advanced"),
    Setting("notices.whats_new", "choice", "What is new after an update, told once at the next session start: all, "
            "attention (only behaviour changes, new refusals, steps you must take, and new settings to choose) "
            "or off", "all", ("all", "attention", "off"), group="advanced"),
    Setting("notices.tool_notes_max", "int", "Most rule notes the hooks add to tool calls in one session (skill "
            "rules, lessons that name a file; each shown once); refusals and guard notes are never capped "
            "(0 = no cap)", 12, group="advanced"),
    Setting("work.stale_hours", "int", "Hours with no comment before a claimed work item shows as stale", 24,
            group="advanced"),
    Setting("blocks.interlock", "choice", "Destructive-command interlock: keep (block until the target is listed), "
            "warn (tell Claude, don't block) or off (a terminal sets it: `gnomonkit blocks setup`)", "keep",
            ("keep", "warn", "off"), group="advanced"),
    Setting("blocks.game_mode", "choice", "Game-mode window guard: keep (refuse a window-showing command started "
            "outside the queue during play), warn or off (a terminal sets it)", "keep", ("keep", "warn", "off"),
            group="advanced"),
    Setting("blocks.heredoc", "choice", "Heredoc guard: keep, warn or off (a terminal sets it)", "keep",
            ("keep", "warn", "off"), group="advanced"),
    Setting("blocks.history_check", "choice", "History check on questions to you: keep (hold a question your "
            "history answers), warn (pass the match on, don't hold) or off (a terminal sets it)", "keep",
            ("keep", "warn", "off"), group="advanced"),
    Setting("blocks.reply_check", "choice", "Reply check: keep or off (a terminal sets it)", "keep",
            ("keep", "off"), group="advanced"),
    Setting("blocks.turn_end_nudge", "choice", "Dispatch turn-end nudge: keep or off (a terminal sets it; the older "
            "dispatch.turn_end_nudge = false still turns it off)", "keep", ("keep", "off"), group="advanced"),
    Setting("blocks.worktree_guard", "choice", "EnterWorktree guard in dispatched sessions: keep or off (a "
            "terminal sets it)", "keep", ("keep", "off"), group="advanced"),
    Setting("blocks.retired_forward", "choice", "Forward what is typed into a retired primary to its successor: "
            "keep or off (a terminal sets it)", "keep", ("keep", "off"), group="advanced"),
    Setting("work.approval_watch", "choice", "Approvals and deferrals in chat become work items (on: a reminder "
            "per prompt and one check before a turn that deferred something ends; remind: the reminder only)",
            "on", ("on", "remind", "off"), group="advanced"),
    Setting("work.approval_phrases", "list", "Your own phrases that approve something (added to the built-in ones)",
            [], group="advanced"),
    Setting("work.deferral_phrases", "list", "Your own phrases that defer something (added to the built-in ones)",
            [], group="advanced"),
    Setting("agent_jobs.folder", "path", "Folder of job definitions `gnomonkit agent-jobs` runs as Managed Agents "
            "sessions (empty: none)", None, group="advanced", option="AGENT_JOBS_DIR"),
    Setting("search.provider", "choice", "Web search provider for the web_search tool (off: the tool reports off)",
            "seltz", ("seltz", "off"), group="advanced", option="SEARCH_PROVIDER"),
    Setting("search.key_source", "text", "Where web_search reads its provider key: op://<vault>/<item>/<field>, "
            "env:<VARIABLE> or file:<path> (unset: search is off)", None, group="advanced",
            option="SEARCH_KEY_SOURCE", max_len=300),
    Setting("search.order", "choice", "Which web search sessions are told to use first: the built-in one (web_search is an optional second source) or web_search", "builtin-first",
            ("builtin-first", "web-search-first"), group="advanced"),
    Setting("search.max_results", "int", "Results a web_search call returns when it names no number (at most 10)",
            5, group="advanced"),
    # Recorded by setup, not asked as a question.
    Setting("acknowledged.disclaimer", "choice", "Disclaimer acknowledged (version)", None, (DISCLAIMER_VERSION,),
            group="record"),
)
SCHEMA_BY_KEY = {s.key: s for s in SCHEMA}


def personal_layout() -> list:
    """[(table, [keys])] for the personal profile file, in schema order."""
    out: dict = {}
    for s in SCHEMA:
        if s.store == "personal":
            out.setdefault(s.table, []).append(s.name)
    return list(out.items())


PERSONAL_HEADER = ("Gnomonkit personal profile. See docs/PROFILES.md.\n"
                   "Written by `gnomonkit profile set`, which checks every value. Comments are not kept;\n"
                   "the previous version is saved beside this file as personal.toml.bak.")

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ADO = re.compile(r"dev\.azure\.com/[A-Za-z0-9][A-Za-z0-9._-]*/[^/#?\s]+$", re.I)
_TRUE, _FALSE = ("true", "yes", "on", "1"), ("false", "no", "off", "0")


def _choices_text(s: Setting) -> str:
    return " | ".join(s.choices)


def coerce(s: Setting, raw: str, choices=None):
    """A command-line value for `s`, as the type the file stores. ValueError says what is valid."""
    raw = str(raw).strip()
    kind = s.kind
    if kind == "choice":
        allowed = tuple(choices) if choices is not None else s.choices
        v = raw.lower()
        if v not in allowed:
            raise ValueError("%s must be one of: %s" % (s.key, " | ".join(allowed) or "(none found)"))
        return v
    if kind == "int":
        t = raw.lower().replace("_", "").replace(",", "")
        mult = 1000 if t.endswith("k") else 1
        t = t[:-1] if mult > 1 else t
        neg = t.startswith("-") and s.minimum < 0
        digits = t[1:] if neg else t
        if not digits.isdigit() or (-int(digits) * mult if neg else 0) < s.minimum:
            raise ValueError("%s must be a whole number, %d or more (for example 250000 or 250k)" % (s.key, s.minimum))
        return (-1 if neg else 1) * int(digits) * mult
    if kind == "number":
        t = raw.lstrip("$").replace(",", "")
        try:
            v = float(t)
        except ValueError:
            v = -1.0
        if not (v >= 0) or v == float("inf"):
            raise ValueError("%s must be a number, 0 or more (for example 20 or 19.99)" % s.key)
        return int(v) if v == int(v) else v
    if kind == "bool":
        if raw.lower() in _TRUE:
            return True
        if raw.lower() in _FALSE:
            return False
        raise ValueError("%s must be true or false" % s.key)
    if kind == "list":
        if raw.startswith("["):
            try:
                items = json.loads(raw)
            except ValueError:
                raise ValueError('%s: a list is items separated by commas, or JSON such as ["a", "b"]' % s.key) from None
            if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
                raise ValueError("%s must be a list of text items" % s.key)
        else:
            items = raw.split(",")
        items = [x.strip() for x in items if x.strip()]
        v = items
    elif kind == "path":
        if not raw:
            raise ValueError("%s must be a folder path" % s.key)
        v = resolve_path(raw)
    else:  # text, repo
        v = raw
    problem = check_value(s, v)
    if problem:
        raise ValueError(problem)
    return v


def check_value(s: Setting, v) -> str | None:
    """None when `v` is a valid stored value for `s`, else what is wrong with it."""
    kind = s.kind
    if kind == "choice":
        if s.store == "machine" and not s.choices:   # machine.shell: the choices are what is installed
            return None if isinstance(v, str) and v else "%s must be a shell name" % s.key
        return None if v in s.choices else "%s must be one of: %s" % (s.key, _choices_text(s))
    if kind == "int":
        ok = isinstance(v, int) and not isinstance(v, bool) and v >= s.minimum
        return None if ok else "%s must be a whole number, %d or more" % (s.key, s.minimum)
    if kind == "number":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return None if ok else "%s must be a number, 0 or more" % s.key
    if kind == "bool":
        return None if isinstance(v, bool) else "%s must be true or false" % s.key
    if kind == "list":
        if s.key in LIST_OR_TEXT and isinstance(v, str):
            v = [x.strip() for x in v.split(",") if x.strip()]
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            return "%s must be a list of text items" % s.key
        if len(v) > s.max_items or any(len(x) > s.max_len or _CONTROL.search(x) for x in v):
            return "%s: at most %d items, each one line of up to %d characters" % (s.key, s.max_items, s.max_len)
        return None
    if not isinstance(v, str):
        return "%s must be text" % s.key
    if _CONTROL.search(v) or len(v) > (400 if kind == "path" else s.max_len):
        return "%s must be one line of up to %d characters" % (s.key, 400 if kind == "path" else s.max_len)
    if kind == "repo" and not _REPO.match(v):
        return "%s must look like owner/name" % s.key
    if kind == "tracker" and not (_REPO.match(v) or _ADO.match(v)):
        return "%s must look like owner/name, or dev.azure.com/org/project for Azure DevOps" % s.key
    if kind == "path":
        if not os.path.isabs(os.path.expanduser(v)):
            return "%s must be an absolute folder path" % s.key
        r = resolve_path(v)
        if os.path.dirname(r) == r:
            return "%s can't be a drive or file-system root" % s.key
        if normalise_path(r) == normalise_path(os.path.expanduser("~")):
            return "%s can't be the home folder itself" % s.key
    if s.key in MODEL_KEYS and v == "":
        return None                      # "" is the default: the user's own model (dispatch reads it the same way)
    if kind == "text" and not v.strip():
        return "%s can't be empty" % s.key
    if s.key in MODEL_KEYS and not _MODEL_NAME.match(v.strip().lower()):
        return "%s must be a model alias or id (letters, digits, dots, dashes, brackets)" % s.key
    return None


def validate_profile(data) -> list:
    """Problems with a loaded personal profile, one line each; [] when it passes the schema. Keys and
    tables the schema doesn't know are allowed (they are kept when the file is rewritten)."""
    if not isinstance(data, dict):
        return ["the profile is not a TOML document"]
    problems = []
    for table in {s.table for s in SCHEMA if s.store == "personal"}:
        if table in data and not isinstance(data[table], dict):
            problems.append("[%s] must be a table" % table)
    for s in SCHEMA:
        if s.store != "personal":
            continue
        t = data.get(s.table)
        if isinstance(t, dict) and s.name in t:
            problem = check_value(s, t[s.name])
            if problem:
                problems.append(problem)
    return problems


# ---- where the profile is, and what it says ----------------------------------------------------
def onboarding_path() -> str:
    return os.path.join(gnomonkit_home(), "onboarding.json")


def read_onboarding() -> dict:
    """First-run state: {"state": "done"|"skipped", "offers": n, "profile_option": path}. {} if none."""
    try:
        with open(onboarding_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_onboarding(state: dict) -> None:
    state = dict(state, updated=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    atomic_write(onboarding_path(), json.dumps(state, indent=1, sort_keys=True) + "\n")


def default_personal_path() -> str:
    return os.path.join(gnomonkit_home(), "personal.toml")


def personal_profile_path(use_record: bool = True) -> tuple:
    """(path, source). In order: the core plugin's personal_profile option; the option as the profile
    hook last saw it (plugin options reach hooks but not the agent's shell, so the hook records it in
    onboarding.json); GNOMONKIT_PERSONAL_PROFILE; then ~/.gnomonkit/personal.toml."""
    p = (os.environ.get("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE") or "").strip()
    if p:
        return os.path.expanduser(p), "plugin option personal_profile"
    if use_record:
        rec = read_onboarding().get("profile_option")
        if isinstance(rec, str) and rec.strip():
            return os.path.expanduser(rec.strip()), "plugin option personal_profile (recorded at session start)"
    p = (os.environ.get("GNOMONKIT_PERSONAL_PROFILE") or "").strip()
    if p:
        return os.path.expanduser(p), "GNOMONKIT_PERSONAL_PROFILE"
    return default_personal_path(), "default location"


_CACHE: dict = {}


def load_personal() -> dict | None:
    """The personal profile's tables, or None when there is none or it can't be read. Never raises."""
    try:
        path, _ = personal_profile_path()
    except Exception:
        return None
    if path not in _CACHE:
        _CACHE[path] = read_toml(path)
    return _CACHE[path]


def lookup(data, key: str):
    cur = data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def profile_value(key: str):
    """What the personal profile says for a dotted key, or None. Never raises: hooks call this."""
    try:
        return lookup(load_personal(), key)
    except Exception:
        return None


def checked_profile_value(key: str):
    """profile_value(key) when the value passes the schema, else None. Never raises: for hooks and
    scripts that fall back to the profile when their plugin option is unset."""
    try:
        v = profile_value(key)
        return v if v is not None and check_value(SCHEMA_BY_KEY[key], v) is None else None
    except Exception:
        return None


def setting(key: str) -> tuple:
    """(value, source) with the precedence every reader uses: plugin option, profile, default."""
    s = SCHEMA_BY_KEY[key]
    if s.option:
        for name in ("CLAUDE_PLUGIN_OPTION_" + s.option, "GNOMONKIT_" + s.option):
            raw = (os.environ.get(name) or "").strip()
            if raw:
                return raw, name
    v = profile_value(key)
    if v is not None:
        return v, "personal profile"
    return s.default, "default"


# ---- this machine: its kind, and the memory backend set up here ------------------------------
MEMPALACE_URL = "https://github.com/MemPalace/mempalace"
MEMPALACE_CACHE_SECONDS = 3600


def machine_path() -> str:
    return os.path.join(gnomonkit_home(), "machine.toml")


def machine_kind() -> str | None:
    """This machine's kind from the machine profile (never the personal one: one person can have both
    kinds): "personal", "work", "unknown", or None when it hasn't been asked yet. Anything but
    "personal" is treated as a work machine. Never raises."""
    try:
        v = (read_toml(machine_path()) or {}).get("kind")
        return v if v in MACHINE_KINDS else None
    except Exception:
        return None


def is_personal_machine() -> bool:
    return machine_kind() == "personal"


def claude_home() -> str:
    """Claude Code's config folder: CLAUDE_CONFIG_DIR, else ~/.claude."""
    return (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip() or os.path.join(os.path.expanduser("~"), ".claude")


def claude_json_path() -> str:
    """Claude Code's user config with its MCP servers: .claude.json in CLAUDE_CONFIG_DIR, else ~/.claude.json."""
    d = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return os.path.join(d, ".claude.json") if d else os.path.join(os.path.expanduser("~"), ".claude.json")


def memory_backend_path() -> str:
    return os.path.join(gnomonkit_home(), "memory-backend.json")


def _read_json(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def memory_backend_words() -> list:
    """The words that mark an MCP server as a memory backend, in lower case: "mempalace" always, then
    each entry of memory.backends in the personal profile. Never raises."""
    words = ["mempalace"]
    try:
        extra = checked_profile_value("memory.backends") or []
    except Exception:  # noqa: BLE001 - hooks call this
        extra = []
    for w in extra if isinstance(extra, list) else []:
        w = str(w).strip().lower()
        if w and w not in words:
            words.append(w)
    return words


def _mempalace_servers(servers, words=("mempalace",), hit=None) -> list:
    """The names of the MCP servers in `servers` ({name: config}) whose name or command line (command,
    args or url) contains one of `words`, in any case. Each word that matched is added to `hit`."""
    found = []
    if not isinstance(servers, dict):
        return found
    for name, cfg in servers.items():
        parts = [str(name)]
        if isinstance(cfg, dict):
            parts += [str(cfg.get(k) or "") for k in ("command", "url")]
            if isinstance(cfg.get("args"), list):
                parts += [str(a) for a in cfg["args"]]
        text = " ".join(parts).lower()
        word = next((w for w in words if w in text), None)
        if word:
            found.append(str(name))
            if hit is not None:
                hit.add(word)
    return found


def _repo_root(folder: str) -> str | None:
    d = folder
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _detect_mempalace(cwd: str, words=("mempalace",)) -> dict:
    import shutil
    where, hit = [], set()
    exe = shutil.which("mempalace")
    if exe:
        where.append("on PATH: %s" % exe)
        hit.add("mempalace")

    def servers_in(servers):
        return _mempalace_servers(servers, words, hit)
    mcp = []
    cfg_path = claude_json_path()
    cfg = _read_json(cfg_path)
    if isinstance(cfg, dict):
        mcp += ["%s: mcpServers.%s" % (cfg_path, n) for n in servers_in(cfg.get("mcpServers"))]
        projects = cfg.get("projects")
        for proj, pcfg in (projects.items() if isinstance(projects, dict) else ()):
            if isinstance(pcfg, dict):
                mcp += ["%s: projects[%s].mcpServers.%s" % (cfg_path, proj, n)
                        for n in servers_in(pcfg.get("mcpServers"))]
    folders, root = [cwd], _repo_root(cwd)
    if root and normalise_path(root) != normalise_path(cwd):
        folders.append(root)
    for folder in folders:
        p = os.path.join(folder, ".mcp.json")
        d = _read_json(p)
        if isinstance(d, dict):
            mcp += ["%s: %s" % (p, n) for n in servers_in(d.get("mcpServers"))]
    record = _read_json(os.path.join(claude_home(), "plugins", "installed_plugins.json"))
    plugins = record.get("plugins") if isinstance(record, dict) else None
    seen = set()
    for key, entries in (plugins.items() if isinstance(plugins, dict) else ()):
        for e in entries if isinstance(entries, list) else [entries]:
            path = e.get("installPath") if isinstance(e, dict) else None
            if not isinstance(path, str) or path in seen:
                continue
            seen.add(path)
            # A plugin declares servers in .mcp.json (wrapped in mcpServers or not) or inline in plugin.json.
            d = _read_json(os.path.join(path, ".mcp.json"))
            if isinstance(d, dict):
                servers = d["mcpServers"] if isinstance(d.get("mcpServers"), dict) else d
                mcp += ["plugin %s (.mcp.json): %s" % (key, n) for n in servers_in(servers)]
            m = _read_json(os.path.join(path, ".claude-plugin", "plugin.json"))
            if isinstance(m, dict):
                mcp += ["plugin %s (plugin.json): %s" % (key, n) for n in servers_in(m.get("mcpServers"))]
    return {"installed": bool(exe), "mcp": bool(mcp), "where": where + mcp,
            "backends": [w for w in words if w in hit]}


def mempalace_status(cwd: str | None = None, refresh: bool = False) -> dict:
    """Whether a memory backend is set up here:
    {"installed": bool, "mcp": bool, "where": [str, ...], "backends": [word, ...]}.

    installed: a `mempalace` executable is on PATH. mcp: an MCP server whose name or command line
    contains "mempalace", or a word from memory.backends (memory_backend_words), is registered with
    Claude Code, in .claude.json (CLAUDE_CONFIG_DIR, else
    ~/.claude.json: the top-level mcpServers and every projects[*].mcpServers), in a .mcp.json at `cwd`
    or its repository root, or by an installed plugin (installed_plugins.json installPaths). where:
    one line per thing found. backends: the words that matched. Hooks are not looked at: they may be off on purpose on a machine that
    still uses MemPalace for recall.

    Cached per folder for an hour in ~/.gnomonkit/memory-backend.json so per-prompt hooks stay cheap;
    refresh=True looks again. Never raises: on any failure it says nothing was found."""
    try:
        cwd = os.path.abspath(cwd or os.getcwd())
        key, now = normalise_path(cwd), time.time()
        cache = _read_json(memory_backend_path())
        entries = cache.get("entries") if isinstance(cache, dict) and cache.get("version") == 1 else None
        entries = entries if isinstance(entries, dict) else {}
        words = memory_backend_words()
        hit = entries.get(key)
        if not refresh and isinstance(hit, dict) and isinstance(hit.get("at"), (int, float)) \
                and 0 <= now - hit["at"] < MEMPALACE_CACHE_SECONDS and isinstance(hit.get("status"), dict) \
                and hit.get("words") == words:   # memory.backends changed since: look again
            st = hit["status"]
            where, found = st.get("where"), st.get("backends")
            return {"installed": st.get("installed") is True, "mcp": st.get("mcp") is True,
                    "where": [str(w) for w in where] if isinstance(where, list) else [],
                    "backends": [str(w) for w in found] if isinstance(found, list) else []}
        status = _detect_mempalace(cwd, words)
        entries[key] = {"at": now, "words": words, "status": status}
        if len(entries) > 32:   # keep the file small: the folders checked most recently
            keep = sorted(entries, key=lambda k: entries[k].get("at", 0) if isinstance(entries[k], dict) else 0)[-32:]
            entries = {k: entries[k] for k in keep}
        try:
            atomic_write(memory_backend_path(), json.dumps({"version": 1, "entries": entries}, indent=1) + "\n")
        except Exception:
            pass
        return status
    except Exception:
        return {"installed": False, "mcp": False, "where": [], "backends": []}


def backend_label(status: dict) -> str:
    """The memory backend a status found, for messages: "MemPalace" when it is among them, else the
    memory.backends words that matched (or "a memory backend" when none is recorded)."""
    found = [w for w in (status.get("backends") or []) if isinstance(w, str)]
    if not found or "mempalace" in found:
        return "MemPalace"
    return ", ".join(found)


# ---- Gnomonkit's own memory: on, off, or auto ----------------------------------------------------
_ON_WORDS = ("on", "1", "true", "yes")
_OFF_WORDS = ("off", "0", "false", "no")


def memory_feature(key: str, env: str, cwd: str | None = None) -> tuple:
    """(on, why) for one of Gnomonkit's own memory features: "memory.history" (the history index,
    env GNOMONKIT_HISTORY) or "memory.lessons" (the lessons hook, env GNOMONKIT_LESSONS).

    The first of these that says on or off decides: the environment variable (also 1/0, true/false,
    yes/no), then `key` in the personal profile. Otherwise (unset, or auto, the default) it is auto:
    off when a memory backend is set up here (mempalace_status(cwd): a `mempalace` on PATH, or an MCP
    server for MemPalace or for a tool named in memory.backends), so two memory tools don't both record
    and inject, and on anywhere else. why is a few words for status lines. Never raises: a detection
    that fails counts as no backend, so the feature stays on."""
    try:
        raw = (os.environ.get(env) or "").strip().lower()
        if raw in _ON_WORDS or raw in _OFF_WORDS:
            return raw in _ON_WORDS, "%s=%s" % (env, raw)
        v = checked_profile_value(key)
        if v in ("on", "off"):
            return v == "on", "%s = %s in the personal profile" % (key, v)
    except Exception:  # noqa: BLE001 - a hook calls this: never raise
        return True, "auto"
    try:
        st = mempalace_status(cwd)
        found = bool(st.get("installed") or st.get("mcp"))
        label = backend_label(st) if found else ""
    except Exception:  # noqa: BLE001
        found = False
    return (False, "auto, and %s is set up here" % label) if found \
        else (True, "auto, and no memory backend is set up here")


# ---- a person at a terminal --------------------------------------------------------------------
# On Windows isatty() is True for the NUL device too (`< NUL`, `> NUL`), so a redirected agent shell would
# pass it: there a terminal must also be a console, which GetConsoleMode tells.
_CHECK_CONSOLE = os.name == "nt"


def _is_console(stream) -> bool:
    """Windows: whether the stream's handle is a console. Any failure means it is not."""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = wintypes.DWORD()
        return bool(ctypes.windll.kernel32.GetConsoleMode(wintypes.HANDLE(handle), ctypes.byref(mode)))
    except Exception:
        return False


def is_terminal(stdin=None, stdout=None) -> bool:
    """Whether stdin and stdout are both a terminal: isatty() on each, and on Windows a console as well."""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    try:
        if not (stdin and stdout and stdin.isatty() and stdout.isatty()):
            return False
    except (AttributeError, ValueError, OSError):
        return False
    return not _CHECK_CONSOLE or (_is_console(stdin) and _is_console(stdout))


# The route every refusal of an owner-only change names: the board where it has a form, else the owner step the
# agent files (so it never pastes a command at the user).
OWNER_ROUTE = ("The owner makes the change on the board (Switches, on the phone); an agent files the step with "
               "session-dispatch's `dispatch.py needs-owner --title \"...\" --command \"<the exact command>\"` "
               "rather than pasting a command at the user.")


def require_tty(confirm_word: str, prompt: str | None = None, stdin=None, stdout=None) -> None:
    """Go on only when stdin and stdout are both a terminal and the person types `confirm_word`.
    Otherwise raise CommandError (exit 2) and change nothing. For permission changes (orchestration
    grants, folder trust): an agent's shell has no terminal, so it can't answer this."""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    if not is_terminal(stdin, stdout):
        raise CommandError("refused: this changes a permission, so only a person who types the answer themselves "
                           "may make the change (stdin and stdout must both be a terminal; an agent's shell is "
                           "not). Nothing was changed. " + OWNER_ROUTE)
    stdout.write(prompt if prompt is not None else "Type %s to confirm: " % confirm_word)
    stdout.flush()
    answer = stdin.readline()
    if answer.strip() != confirm_word:
        raise CommandError("not confirmed (the word was %s); nothing was changed." % confirm_word)


# ---- an Administrator shell (Windows) ------------------------------------------------------------
def is_elevated() -> bool:
    """Windows: whether this process holds an elevated (Administrator) token. Elsewhere, and on any
    failure to tell, False."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def refuse_elevated(what: str) -> None:
    """Raise CommandError when running elevated on Windows. Files written from an Administrator terminal
    are owned by the Administrators group, so the user's normal sessions can't read them."""
    if is_elevated():
        raise CommandError("refused: %s is running from an Administrator terminal. What it writes would be "
                           "owned by Administrators, and your normal sessions could not read it. Run it again "
                           "from a normal (not elevated) terminal; nothing was changed." % what)


# What the elevated helper runs: the real command, with its output written to a file the caller reads back.
# An elevated process started through UAC can't hand its output to its non-elevated parent any other way.
_ELEVATED_RUNNER = ("import subprocess,sys;"
                    "r=subprocess.run(sys.argv[2:],capture_output=True,text=True,errors='replace');"
                    "open(sys.argv[1],'w',encoding='utf-8').write((r.stdout or '')+(r.stderr or ''));"
                    "sys.exit(r.returncode)")


def elevated_launch(args: list, out_file: str, verb: str = "RunAs") -> list:
    """The powershell command that runs `args` with administrator rights through one UAC prompt, writing its
    output to `out_file`. The arguments go to Start-Process as ONE string quoted by Windows' own rules
    (subprocess.list2cmdline). Windows PowerShell 5.1 joins an -ArgumentList array with bare spaces, so an
    array splits any argument that holds a space ('Gnomonkit RAM watch' arrived as three words).
    `verb` is for tests: an empty verb starts the same command without elevation."""
    import subprocess
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):
        py = py[:-len("pythonw.exe")] + "python.exe"
    line = subprocess.list2cmdline(["-I", "-c", _ELEVATED_RUNNER, out_file, *args])
    ps = ("$p = Start-Process -FilePath '%s' -ArgumentList '%s'%s -WindowStyle Hidden -Wait -PassThru; "
          "exit $p.ExitCode" % (py.replace("'", "''"), line.replace("'", "''"),
                                (" -Verb " + verb) if verb else ""))
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps]


def run_elevated(args: list, run=None) -> tuple:
    """(exit code, output) of `args` run with administrator rights: directly when this process is elevated,
    else through one UAC prompt. A declined prompt gives a non-zero code and output saying so."""
    import subprocess
    import tempfile
    why = scheduler_refusal() if run is None else ""
    if why:
        return 1, "nothing was changed: " + why
    run = run or subprocess.run
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if is_elevated():
        r = run(list(args), capture_output=True, text=True, errors="replace", creationflags=flags)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    fd, out = tempfile.mkstemp(prefix="gk-elevated-", suffix=".txt")
    os.close(fd)
    os.remove(out)                     # the elevated helper writes it; still absent afterwards = it never ran
    try:
        rc = run(elevated_launch(args, out), creationflags=flags).returncode
        try:
            with open(out, encoding="utf-8", errors="replace") as fh:
                text = fh.read().strip()
        except OSError:
            text = "the administrator prompt was declined, or the elevated command did not start"
            rc = rc or 1
        return rc, text
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


# ---- subcommand discovery ----------------------------------------------------------------------
def command_modules() -> list:
    """[(name, module or None, error or None)] for every module in this package not starting with "_",
    sorted by name. A module that fails to import is reported, not raised, so one broken area never
    takes the others down."""
    import importlib
    import pkgutil
    pkg_name = __package__ or "gnomonkit_cmds"
    pkg = importlib.import_module(pkg_name)
    out = []
    for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        try:
            out.append((info.name, importlib.import_module(pkg_name + "." + info.name), None))
        except Exception as e:  # noqa: BLE001 - reported to the person, never fatal
            out.append((info.name, None, "%s: %s" % (type(e).__name__, e)))
    return out
