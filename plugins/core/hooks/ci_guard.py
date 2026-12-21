#!/usr/bin/env python3
"""PreToolUse hook: CI runners only in the projects the user listed.

WHY. Most checks a coding agent wants on a pull request (lint, unit tests, a secret scan) run on the machine
in seconds. A job bound to a CI runner costs runner time and, when the runner is down or busy, holds a merge
for hours. Agents add such jobs and lean on them by habit, so a written rule is not enough: this check asks
for a reason each time, outside the projects the user has said really need a runner.

THE SETTING. `delivery.ci_runner_projects` in the personal profile (or the core plugin's `ci_runner_projects`
option, which wins): project folders, or bare folder names, that may use CI runners freely. Empty or unset,
this check is off and nothing is refused. A worktree counts as the project it was made from.

WHAT IT REFUSES, in any other project:
  workflow    a Write, Edit or MultiEdit of a CI config (.github/workflows/*.yml, .gitea / .forgejo workflows,
              .gitlab-ci.yml, azure-pipelines.yml, .circleci/config.yml, bitbucket-pipelines.yml,
              .buildkite/pipeline.yml) that leaves a job in it (`runs-on:` for the GitHub-style ones, any
              content for the others; a GitHub-style file the strict reader below cannot read counts as one,
              and the path is read the way Windows and links resolve it); deleting a workflow is never refused.
  shell-write a shell command that writes into one of those folders (a redirect, tee, sed -i, cp, mv).
  runner      registering or starting a runner: actions-runner's config / run / svc scripts, `gh api` calls
              that change .../actions/runners, a Hyper-V or VirtualBox VM start, or a docker run / start /
              compose up, whose name says runner.
  trigger     `gh workflow run|enable`, `gh run rerun`, and `gh api` dispatches or reruns.
  runner-var  `gh variable|secret set|delete` of a runner-selection variable (a name with RUNNER in it).
  allow-list  an agent changing the allow list itself: only the owner changes it, on the board or in a terminal.

THE ANSWER IS NO. Nothing an agent writes lets a refused call through (an old `ci-justification:` line is
ignored). The refusal says to run the checks locally, naming the repo's gate script when there is one, and
gives the request command for a project that truly needs a runner: `gnomonkit ci request --project <dir>
--reason "<why>"` files one owner-queue item per project. Only the owner answers it, on the board (Switches: CI runners) or in a terminal:
`gnomonkit ci allow <dir>` adds the project to ~/.gnomonkit/ci-runners.toml (the approved list this check
reads besides the setting) and closes the request; `gnomonkit ci deny <dir>`, or no answer, keeps it blocked.
The grants guard keeps agents from editing ci-runners.toml and from running `ci allow` / `ci deny`.

HOSTED-CI SHARES (#839), on whatever the allow list says. With `delivery.hosted_ci_shares` set (each project's
reserved monthly share of the hosted CI minutes, gk_cibudget.py), a shell command that would start hosted runs
in a project that has used up its share is refused (rule hosted-share): a `git push` or `gh pr create|ready|
reopen` in a repository whose GitHub workflows hold a hosted job (a ubuntu-, windows- or macos- label, or one an
expression chooses), and a workflow run or rerun. A push whose head commit carries [skip ci] starts no workflow
and passes. Near the share (delivery.hosted_ci_warn_pct), the command passes with a note to the session. A
project without a share draws on the pool the shares leave of delivery.hosted_minutes_budget. When this
month's use can't be read, nothing is refused: the account's own spending limit is the hard stop behind it.
The shares, the total and the billing account are the owner's settings: an agent changing them is refused
like the allow list.

Exit 2 refuses the call. Any failure inside this hook lets the call through: a broken check must not take
the shell down.

WHAT IT IS NOT. A cost speed bump for an agent working in good faith, not a security boundary: it reads the
tool calls above, and a determined writer can still reach a workflow file another way (a patch tool, a git
checkout of a file, a script that writes it). Do not rely on it to keep a workflow out of a repository.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001 - no registry: the check still runs
    B = None

BLOCK = "ci_runners"
SETTING = "delivery.ci_runner_projects"
KEY = "ci_runner_projects"
# The owner's settings an agent may not change: the allow list, and the hosted-CI shares behind it (#839).
PROTECTED = (KEY, "hosted_ci_shares", "hosted_minutes_budget", "hosted_ci_account", "hosted_ci_warn_pct")
SHARE_SETTING = "delivery.hosted_ci_shares"

GH_STYLE = re.compile(r"(^|/)\.(github|gitea|forgejo)/workflows/[^/]+\.ya?ml$", re.I)
OTHER_CI = re.compile(r"(^|/)(\.gitlab-ci\.ya?ml|azure-pipelines\.ya?ml|\.circleci/config\.ya?ml|"
                      r"bitbucket-pipelines\.ya?ml|\.buildkite/pipeline\.ya?ml)$", re.I)
CI_DIR = r"\.(?:github|gitea|forgejo)[\\/]+workflows[\\/]"
# `[ \t]`, never `\s`, after a line anchor: `\s*` runs across blank lines and made a search quadratic, long
# enough on padded text to outlast the hook, which then lets the call through. `[^\S\r\n]` keeps every other blank
# (a no-break space), and a lone CR also starts a line, as the old `\s` saw them (#949 review).
JOB = re.compile(r"(?:^|\r)[^\S\r\n]*runs-on[^\S\r\n]*:", re.M)
APPROVED_NAME = "ci-runners.toml"
# A project's own local gate, first found wins: named in the refusal so the agent runs that instead.
GATE_SCRIPTS = ("scripts/ci_local.sh", "scripts/ci-local.sh", "scripts/ci_local.ps1", "scripts/validate.sh",
                "scripts/validate.ps1", "scripts/gates.sh", "scripts/gates.ps1", "scripts/check.sh",
                "scripts/check.ps1", "scripts/leakcheck.py", "scripts/test.sh")

SEG_END = r"[^|;&\n]*"   # the rest of one simple command
SHELL_RULES = (
    ("shell-write", re.compile(r"(?:>>?|\btee\b|\bsed\s+-i|Set-Content|Add-Content|Out-File)" + SEG_END + CI_DIR,
                               re.I)),
    ("trigger", re.compile(r"\bgh\b" + SEG_END + r"\b(?:workflow\s+(?:run|enable)|run\s+rerun)\b", re.I)),
    ("trigger", re.compile(r"\bgh\s+api\b" + SEG_END + r"actions/(?:workflows/[^\s/]+/dispatches|runs/\d+/rerun)",
                           re.I)),
    ("runner-var", re.compile(r"\bgh\b" + SEG_END + r"\b(?:variable|secret)\s+(?:set|delete|remove)\s+"
                              r"[\"']?[A-Za-z0-9_]*RUNNER", re.I)),
    ("runner", re.compile(r"\b(?:Start|Resume)-VM\b" + SEG_END + r"runner", re.I)),
    ("runner", re.compile(r"\bVBoxManage\s+startvm\b" + SEG_END + r"runner", re.I)),
    ("runner", re.compile(r"\bdocker\b(?=" + SEG_END + r"runner)" + SEG_END + r"\b(?:run|start|restart|up)\b",
                          re.I)),
)
# Each rule above is a start (`gh`, `>`, `docker` ...), the rest of one simple command, then what makes it a
# rule. A plain search tries every start again to the end of its command: on one command holding thousands of
# starts that is quadratic, long enough to outlast the hook, which then lets the call run (time-out fix review 4).
# `_seg_iter` tries only the first start of each simple command (a later one finds nothing the first does not,
# as the middle takes any character of the command) and so reads the text once.
_SEG_SEP = re.compile(r"[|;&\n]")


def _seg_iter(start, full, text: str):
    """Each match of `full` (start + [^|;&\\n]* + tail) in `text`, at most one per simple command, in linear
    time. `start` is `full`'s opening, compiled alone with the same flags."""
    pos = 0
    while True:
        a = start.search(text, pos)
        if not a:
            return
        m = full.match(text, a.start())
        if m:
            yield m
        s = _SEG_SEP.search(text, a.start())
        if not s:
            return
        # a start whose own blanks run over the line break (`gh\napi`) begins in this command but is not
        # covered by the first: try the one that holds the break
        if text[s.start()] == "\n" and not m:
            j = s.start()
            while j > a.start() + 1 and text[j - 1].isspace():
                j -= 1
            b = start.search(text, max(a.start() + 1, j - 24))
            while b and b.start() < s.start():
                if b.end() > s.start():
                    m2 = full.match(text, b.start())
                    if m2:
                        yield m2
                    break
                b = start.search(text, b.start() + 1)
        pos = s.end()


def _seg_search(start, full, text: str):
    return next(_seg_iter(start, full, text), None)


# The start of each SHELL_RULES pattern, in the same order: the rule itself is searched unchanged.
_SHELL_STARTS = (r"(?:>>?|\btee\b|\bsed\s+-i|Set-Content|Add-Content|Out-File)", r"\bgh\b", r"\bgh\s+api\b",
                 r"\bgh\b", r"\b(?:Start|Resume)-VM\b", r"\bVBoxManage\s+startvm\b", r"\bdocker\b")
SHELL_SEG = tuple((rule, re.compile(head, re.I), rx) for (rule, rx), head in zip(SHELL_RULES, _SHELL_STARTS))
RUNNER_SCRIPT = re.compile(r"(?:^|[\s\\/\"'])(?:config|run|svc)\.(?:cmd|sh|ps1)\b", re.I)
GH_API_RUNNERS = re.compile(r"\bgh\s+api\b(" + SEG_END + r")actions/runner", re.I)
_GH_API = re.compile(r"\bgh\s+api\b", re.I)
CHANGING = re.compile(r"(?:-X|--method)\s*['\"]?(?:POST|PUT|PATCH|DELETE)|registration-token|remove-token|"
                      r"generate-jitconfig|\s-[fF]\s|--(?:raw-)?field\b|--input\b", re.I)
COPY_MOVE = re.compile(r"(?:^|[\s;&|(])(?:cp|mv|copy|move|Copy-Item|Move-Item)\s+([^|;&\n]+)", re.I)
# `[^\S\n]` is white space except the line break: still linear on blank lines, and it sees a `cd` after a no-break
# space, a form feed or a lone CR, which PowerShell reads as blanks (#949 review, must-fix 1).
CD = re.compile(r"(?:^|[;&|(`][^\S\n]*|\n[^\S\n]*)(?:cd|Set-Location|pushd)\s+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")
REPO_FLAG = re.compile(r"(?:--repo|-R)[\s=]+[\"']?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


# ---- the allow list ---------------------------------------------------------------------------------------
def allow_list() -> list:
    """The projects that may use CI runners; [] means this check is off."""
    raw = (os.environ.get("CLAUDE_PLUGIN_OPTION_CI_RUNNER_PROJECTS") or "").strip()
    if raw:
        items = re.split(r"[;,\n]", raw)
    else:
        t = B._profile_table().get("delivery") if B else None
        v = t.get(KEY) if isinstance(t, dict) else None
        items = v if isinstance(v, list) else re.split(r"[;,\n]", v) if isinstance(v, str) else []
    return [str(x).strip().strip("\"'") for x in items if str(x).strip().strip("\"'")]


def _win(p: str) -> str:
    """A Git Bash, Cygwin or WSL drive path (/c/x, /cygdrive/c/x, /mnt/c/x) in its Windows form on Windows,
    through the shared helper; anything else unchanged. Without it abspath reads /c/x as C:/c/x (#705)."""
    try:
        import gk_grants as GR
        return GR.from_msys(p)
    except Exception:  # noqa: BLE001
        return p


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(os.path.expanduser(_win(p)))))


def approved_path() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    home = os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return os.path.join(home, APPROVED_NAME)


def approved_entries() -> list:
    """[{folder, state, ...}] from ci-runners.toml: the user's answers to CI-runner requests. [] when missing
    or unreadable (an unreadable file approves nothing)."""
    try:
        import gk_grants as GR
        with open(approved_path(), encoding="utf-8-sig") as fh:
            data = GR.parse_toml(fh.read())
    except Exception:  # noqa: BLE001
        return []
    rows = data.get("project") if isinstance(data, dict) else None
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("folder"), str)] if isinstance(rows, list) \
        else []


def approved_folders() -> list:
    return [r["folder"] for r in approved_entries() if r.get("state") == "allowed"]


def gate_script(root: str) -> str:
    """The project's local gate script (relative path), or ''."""
    for rel in GATE_SCRIPTS:
        if root and os.path.isfile(os.path.join(root, *rel.split("/"))):
            return rel
    return ""


def project_root(path: str) -> str:
    """The main checkout holding `path` (a worktree maps to the repo it was made from), else `path` itself."""
    cur = os.path.normpath(os.path.abspath(os.path.expanduser(_win(path or "."))))
    if re.match(r"^[a-z]:", cur):
        cur = cur[0].upper() + cur[1:]      # named the way Windows writes it: C:\x, not c:\x
    start = cur
    for _ in range(64):
        dot = os.path.join(cur, ".git")
        if os.path.isdir(dot):
            return cur
        if os.path.isfile(dot):
            try:
                with open(dot, encoding="utf-8", errors="replace") as fh:
                    line = fh.read().strip()
            except OSError:
                return cur
            gitdir = line[len("gitdir:"):].strip() if line.lower().startswith("gitdir:") else ""
            g = gitdir.replace("\\", "/")
            i = g.lower().rfind("/.git/worktrees/")
            if i > 0:
                return os.path.normpath(g[:i])
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return start


def origin_repo(root: str) -> str:
    """The repository name (`<name>` of owner/<name>) the checkout's `origin` remote points at, lower case, or ''.
    Read from .git/config as text: no git process, and a worktree's root is already its main checkout."""
    try:
        with open(os.path.join(root, ".git", "config"), encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    m = re.search(r'^\s*\[remote\s+"origin"\]\s*$(.*?)(?=^\s*\[|\Z)', text, re.M | re.S)
    u = re.search(r"^\s*url\s*=\s*(\S+)", m.group(1), re.M) if m else None
    if not u:
        return ""
    return re.sub(r"\.git$", "", re.split(r"[/:]", u.group(1).rstrip("/"))[-1]).lower()


def allowed(entries: list, root: str = "", repo_name: str = "") -> bool:
    if repo_name:
        # `--repo owner/<name>`: allowed by an entry of that name, or by an allowed folder (the session's own
        # project, or a folder on the list) whose `origin` is that repository: a checkout's folder name need not
        # be its GitHub name (#860).
        want = repo_name.lower()
        folders = [e for e in entries if re.search(r"[\\/]|^~|^[A-Za-z]:", e)]
        if any(re.split(r"[\\/]", e.rstrip("\\/"))[-1].lower() == want for e in entries):
            return True
        if any(origin_repo(_norm(e)) == want for e in folders):
            return True
        return bool(root) and allowed(entries, root) and origin_repo(root) == want
    for e in entries:
        name = re.split(r"[\\/]", e.rstrip("\\/"))[-1].lower()
        if re.search(r"[\\/]|^~|^[A-Za-z]:", e):
            if _norm(e) == _norm(root):
                return True
        elif name == os.path.basename(root.rstrip("\\/")).lower():
            return True
    return False


# ---- what a call does --------------------------------------------------------------------------------------
def _rel(path: str) -> str:
    return path.replace("\\", "/")


def is_ci_file(path: str) -> str:
    """'gh' for a GitHub-style workflow file, 'other' for another CI config, '' otherwise."""
    p = _rel(path)
    return "gh" if GH_STYLE.search(p) else "other" if OTHER_CI.search(p) else ""


def _spellings(path: str, cwd: str) -> list:
    """The file a Write or Edit of `path` reaches, under every name that may tell what it is: as given, joined to
    the session folder with `.`, `..` and doubled slashes folded, with what Windows drops from a name (trailing
    dots and spaces, a `::$DATA` suffix) dropped, and with links resolved (time-out fix review)."""
    full = os.path.join(cwd, _win(path)) if cwd else _win(path)
    folded = "/".join(c.rstrip(". ") if c not in (".", "..") else c
                      for c in _rel(re.sub(r"::\$data$", "", full, flags=re.I)).split("/"))
    out = [path, full, os.path.normpath(folded)]
    try:
        out.append(os.path.realpath(folded))
    except (OSError, ValueError):
        pass
    return out


def ci_kind(path: str, cwd: str) -> str:
    """is_ci_file over every spelling of the path: a GitHub-style workflow wins over another CI config."""
    kinds = {is_ci_file(p) for p in _spellings(path, cwd)}
    return "gh" if "gh" in kinds else "other" if "other" in kinds else ""


def has_job(kind: str, text: str) -> bool:
    """Whether a CI config holds a job. A GitHub-style workflow has none only when the strict reader reads it and
    its `jobs` is empty: a quoted or flow-style `runs-on` (which the line pattern misses) or text the reader
    does not follow counts as a job (time-out fix review)."""
    if kind != "gh":
        return bool((text or "").strip())
    # The size first, before any pattern runs: a text too large to read in the hook's time counts as a job, so
    # it is refused here rather than let through when the hook is cut off (time-out fix review 3).
    if len(text or "") > MAX_WORKFLOW:
        return True
    if JOB.search(text or ""):
        return True
    if not (text or "").strip():
        return False
    try:
        doc = _Yaml(text, time.monotonic() + 3.0).document()
    except Exception:  # noqa: BLE001 - unreadable: judged as a job
        return True
    return not isinstance(doc, dict) or "jobs" not in doc or doc["jobs"] not in ({}, None, "")


class _Unreadable(Exception):
    """A workflow text the strict reader below does not follow: the edit is judged as new runner use."""


_PLAIN_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./ -]*")
_NOT_PLAIN = "&*!|>%@`{[]},?<\"'"
# Control characters but tab, CR and LF; C1 controls (U+0085, a YAML 1.1 line break, among them); the Unicode
# line and paragraph separators; and a byte order mark. The reader refuses a text holding any of them.
_ODD_CHAR = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\ufeff]")
MAX_LINE = 4096             # characters in one line
MAX_LINES = 20000           # lines in one workflow
STEPS_PER_LINE = 50         # reader steps per line before the budget is spent


def _strip_comment(s: str) -> str:
    """A plain value without a trailing ` # comment`."""
    m = re.search(r"(^|\s)#", s)
    return (s[:m.start()] if m else s).strip()


def _quoted(s: str):
    """(text, rest) for a quoted scalar at the start of s; refused when the quote does not close on this line."""
    q = s[0]
    i, out = 1, []
    while i < len(s):
        c = s[i]
        if q == "'" and c == "'":
            if s[i + 1:i + 2] == "'":
                out.append("'")
                i += 2
                continue
            return "".join(out), s[i + 1:]
        if q == '"' and c == "\\":
            if i + 1 >= len(s):
                raise _Unreadable("escape")
            out.append(s[i:i + 2])
            i += 2
            continue
        if q == '"' and c == '"':
            return "".join(out), s[i + 1:]
        out.append(c)
        i += 1
    raise _Unreadable("quote not closed on its line")


def _flow(s: str, i: int = 0):
    """(value, next index) of a one-line flow collection or flow scalar starting at s[i]."""
    while i < len(s) and s[i] == " ":
        i += 1
    if i >= len(s):
        raise _Unreadable("flow ends early")
    c = s[i]
    if c in "[{":
        close, items, keys = ("]" if c == "[" else "}"), [], {}
        i += 1
        while True:
            while i < len(s) and s[i] == " ":
                i += 1
            if i < len(s) and s[i] == close:
                return (items if c == "[" else keys), i + 1
            if c == "[":
                v, i = _flow(s, i)
                items.append(v)
            else:
                k, i = _flow(s, i)
                if not isinstance(k, str) or k in keys or "\\" in k:     # an escape a YAML reader decodes
                    raise _Unreadable("flow key")
                while i < len(s) and s[i] == " ":
                    i += 1
                if s[i:i + 1] != ":":
                    raise _Unreadable("flow mapping without a value")
                keys[k], i = _flow(s, i + 1)
            while i < len(s) and s[i] == " ":
                i += 1
            if i < len(s) and s[i] == ",":
                i += 1
            elif not (i < len(s) and s[i] == close):
                raise _Unreadable("flow collection not closed on its line")
    if c in "\"'":
        text, rest = _quoted(s[i:])
        return text, len(s) - len(rest)
    if c in _NOT_PLAIN:
        raise _Unreadable("anchor, alias, tag or other indicator")
    j = i
    while j < len(s) and s[j] not in ",[]{}" and not (s[j] == ":" and (j + 1 == len(s) or s[j + 1] == " ")):
        j += 1
    return s[i:j].strip(), j


class _Yaml:
    """A strict reader for the plain block YAML GitHub workflows are written in. It builds dicts, lists and
    strings, and refuses (raises _Unreadable) whatever it does not follow exactly: anchors, aliases, tags,
    merge keys, duplicate keys, a second document, tabs, a flow collection or quoted value left open at the
    end of its line, and a plain value continued on the lines below. Block scalars (`|`, `>`) are kept as text.

    It also refuses a byte order mark, a control character other than tab and a line break, and the line breaks
    only some YAML readers honour (U+0085, U+2028, U+2029): a reader that breaks a line there would see a job
    this one reads as part of a comment. Its work is bounded by line length, line count and a step budget, and
    it stops at `deadline` (time.monotonic()) between steps: no single step outlasts a line, so the limit holds
    where a thread's timeout could not interrupt a slow regular expression (time-out fix review)."""

    def __init__(self, text: str, deadline: float = 0.0):
        text = text or ""
        if _ODD_CHAR.search(text):
            raise _Unreadable("control character, byte order mark or unusual line break")
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        count = len(self.lines) - (self.lines[-1] == "")      # a final line break opens no new line
        if count > MAX_LINES or any(len(ln) > MAX_LINE for ln in self.lines):
            raise _Unreadable("too many lines or a line too long")
        self.i = 0
        self.deadline = deadline or time.monotonic() + 3.0
        self.steps = STEPS_PER_LINE * len(self.lines) + 1000

    def _skip(self):
        while self.i < len(self.lines):
            s = self.lines[self.i].strip()
            if s and not s.startswith("#"):
                return
            self.i += 1

    def _cur(self):
        self.steps -= 1
        if self.steps < 0 or time.monotonic() >= self.deadline:     # >=: a coarse clock may not move
            raise _Unreadable("over the reader's work budget")
        self._skip()
        if self.i >= len(self.lines):
            return None, ""
        ln = self.lines[self.i]
        body = ln.lstrip(" ")
        if body.startswith("\t"):
            raise _Unreadable("tab in indentation")
        return len(ln) - len(body), body.rstrip()

    def document(self):
        ind, body = self._cur()
        if body.startswith("%"):
            raise _Unreadable("directive")
        if ind == 0 and (body == "---" or body.startswith("--- #")):
            self.i += 1
            ind, body = self._cur()
        if ind != 0:
            raise _Unreadable("no top-level mapping")
        root = self._mapping(0)
        if self._cur()[0] is not None:
            raise _Unreadable("text after the document (a second document?)")
        return root

    def _node(self, parent: int, seq_ok: bool):
        """The value under a key or dash whose own value was empty."""
        ind, body = self._cur()
        if ind is None or ind < parent or (ind == parent and not (seq_ok and _is_item(body))):
            return None
        if ind == parent or _is_item(body):
            return self._sequence(ind)
        return self._mapping(ind)

    def _mapping(self, ind: int) -> dict:
        out = {}
        while True:
            cur, body = self._cur()
            if cur is None or cur < ind:
                return out
            if cur > ind:
                raise _Unreadable("unexpected indent")
            if _is_item(body):
                return out
            key, rest = _key(body)
            if key in out or key == "<<":
                raise _Unreadable("duplicate or merge key")
            self.i += 1
            out[key] = self._value(rest, ind, True)

    def _sequence(self, ind: int) -> list:
        out = []
        while True:
            cur, body = self._cur()
            if cur is None or cur < ind or not _is_item(body):
                if cur is not None and cur > ind:
                    raise _Unreadable("unexpected indent")
                return out
            if cur > ind:
                raise _Unreadable("unexpected indent")
            rest = body[1:]
            pad = len(rest) - len(rest.lstrip(" "))
            rest = rest.strip()
            if not rest or rest.startswith("#"):
                self.i += 1
                out.append(self._node(ind, False))
                continue
            inner = ind + 1 + pad
            if _is_item(rest) or _is_key(rest):
                self.lines[self.i] = " " * inner + rest       # a compact entry: read it as if on its own line
                out.append(self._sequence(inner) if _is_item(rest) else self._mapping(inner))
                continue
            self.i += 1
            out.append(self._value(rest, ind, False))

    def _value(self, rest: str, ind: int, seq_ok: bool):
        rest = rest.strip()
        if not rest or rest.startswith("#"):
            return self._node(ind, seq_ok)
        c = rest[0]
        if c in "|>":
            if not re.fullmatch(r"[|>][+-]?[1-9]?[+-]?(?:\s+#.*)?", rest):
                raise _Unreadable("block scalar header")
            text = []
            while self.i < len(self.lines):
                ln = self.lines[self.i]
                if ln.strip() and len(ln) - len(ln.lstrip(" ")) <= ind:
                    break
                text.append(ln.strip())
                self.i += 1
            return "\n".join(text).strip()
        if c in "[{\"'":
            value, end = _flow(rest)
            if _strip_comment(rest[end:]):
                raise _Unreadable("text after a flow value")
        else:
            if c in _NOT_PLAIN or rest.startswith("- ") or rest == "-":
                raise _Unreadable("anchor, alias, tag or other indicator")
            value = _strip_comment(rest)
        nxt, _ = self._cur()
        if nxt is not None and nxt > ind:
            raise _Unreadable("a value continued on the lines below")
        return value


def _is_item(body: str) -> bool:
    return body == "-" or body.startswith("- ")


def _key(body: str):
    """(key, rest of the line) of a block mapping entry; refused when the line is not one."""
    if body[:1] in "\"'":
        key, rest = _quoted(body)
        if "\\" in key:
            # Kept raw here, but a YAML reader decodes `"str\x61tegy"` to `strategy` (time-out fix review 3).
            raise _Unreadable("escape in a quoted key")
        rest = rest.lstrip(" ")
        if not rest.startswith(":") or rest[1:2] not in ("", " "):
            raise _Unreadable("quoted key without a colon")
        return key, rest[1:]
    # A scan, not a regular expression: a backtracking pattern here took seconds on one long line (time-out fix review).
    j = body.find(":")
    if j < 0 or "#" in body[:j] or not (j + 1 == len(body) or body[j + 1].isspace()):
        raise _Unreadable("not a mapping entry")
    key = body[:j].rstrip()
    if not _PLAIN_KEY.fullmatch(key):
        raise _Unreadable("not a mapping entry")
    return key, body[j + 2:]


def _is_key(body: str) -> bool:
    try:
        _key(body)
        return True
    except _Unreadable:
        return False


# A GitHub-style workflow past this size is not read: it counts as a job (has_job), so a padded text is
# refused at once rather than let through when the hook runs past its time limit (time-out fix review 3).
MAX_WORKFLOW = 512 * 1024


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def edited_text(tool: str, ti: dict) -> str:
    """The file's text after this Write, Edit or MultiEdit."""
    path = str(ti.get("file_path") or "")
    if tool == "Write":
        return str(ti.get("content") or "")
    text = _read(path)
    edits = ti.get("edits") if tool == "MultiEdit" else [ti]
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        old, new = str(e.get("old_string") or ""), str(e.get("new_string") or "")
        if not old:
            text = new + text
        elif e.get("replace_all"):
            text = text.replace(old, new)
        else:
            text = text.replace(old, new, 1)
    return text


# The text options of gh and git (a comment, a title, a commit message): what they quote is words, not a command,
# so `gh issue comment 9 --body 'gh run rerun was refused'` triggers nothing. A value that runs something
# (`$(...)`, a backtick) is kept and checked.
_TEXT_OPT = re.compile(r"(?<=\s)(--body|--title|--message|--notes|--subject|-b|-t|-m)(\s+|=)"
                       r"('[^']*'|\"(?:[^\"\\]|\\.)*\")")


def without_text_values(cmd: str) -> str:
    """`cmd` with the quoted value of each gh / git text option blanked, when it runs nothing."""
    def blank(m):
        val = m.group(3)
        if "$(" in val or "`" in val:
            return m.group(0)
        before = cmd[:m.start()]
        seg = re.split(r"[;&|\n(]", before)[-1]
        if not re.match(r"\s*(?:[\w.~-]*[\\/])*(?:gh|git)(?:\.exe)?\s", seg):
            return m.group(0)
        return m.group(1) + m.group(2) + "''"
    return _TEXT_OPT.sub(blank, cmd)


def shell_rule(cmd: str) -> str:
    """The first rule a shell command breaks, or ''."""
    cmd = without_text_values(cmd)
    for rule, start, rx in SHELL_SEG:
        if _seg_search(start, rx, cmd):
            return rule
    for m in COPY_MOVE.finditer(cmd):
        args = m.group(1).split()
        if args and re.search(CI_DIR, args[-1] + "/") and not args[-1].startswith("-"):
            return "shell-write"
    if RUNNER_SCRIPT.search(cmd) and re.search(r"actions-runner|--url\b|--token\b", cmd, re.I):
        return "runner"
    for m in _seg_iter(_GH_API, GH_API_RUNNERS, cmd):
        tail = cmd[m.start():].split("\n", 1)[0]
        if CHANGING.search(" " + tail + " "):
            return "runner"
    return ""


# ssh options that take a value (OpenSSH): `-p 22`, `-i key`, `-o Opt=x` ... the next word is not the host.
_SSH_VALUE_OPTS = set("BbcDEeFIiJLlmOoPpQRSWw")
_SSH_PROG = re.compile(r"^(?:[\w.~-]*[\\/])*ssh(?:\.exe)?$", re.I)
_SEP = re.compile(r";|&&|\|\||\||&|\n|\(|\)")


def _quote_end(cmd: str, j: int, ps: bool = False) -> int:
    """The index just past the quote that closes the one at j, or -1 when it never closes. Inside "..." a
    backslash (PowerShell: a backtick) escapes the next character; inside $'...' a backslash does too."""
    q, n = cmd[j], len(cmd)
    if q == '"':
        esc = "`" if ps else "\\"
    else:
        esc = "\\" if (not ps and j > 0 and cmd[j - 1] == "$") else ""
    k = j + 1
    while k < n and cmd[k] != q:
        k += 2 if esc and cmd[k] == esc else 1
    return k + 1 if k < n else -1


def _words(cmd: str, ps: bool = False) -> list:
    """[(start, end, text)] of the shell words and separators in `cmd`, quotes kept whole (a quoted remote
    command with `;` or `&&` in it is one word). A quote that never closes is read as a plain character, so the
    rest of the line is still split into words rather than swallowed as one."""
    out, i, n = [], 0, len(cmd)
    while i < n:
        if cmd[i] in " \t\r":
            i += 1
            continue
        m = _SEP.match(cmd, i)
        if m:
            out.append((i, m.end(), m.group(0)))
            i = m.end()
            continue
        j = i
        while j < n and cmd[j] not in " \t\r" and not _SEP.match(cmd, j):
            if cmd[j] in "\"'":
                close = _quote_end(cmd, j, ps)
                j = j + 1 if close < 0 else close
            elif cmd[j] == "\\" and j + 1 < n:
                j += 2
            else:
                j += 1
        out.append((i, j, cmd[i:j]))
        i = j
    return out


def local_part(cmd: str) -> str:
    """`cmd` with every ssh remote command blanked out: the words after `ssh [options] host [--]` up to the end of
    that simple command run on another machine, so a `cd` or a path in them says nothing about which project on
    this machine wants the runner. The rest of the line keeps its place."""
    chars = list(cmd)
    words = _words(cmd)
    start = True
    k = 0
    while k < len(words):
        a, b, t = words[k]
        if _SEP.fullmatch(t):
            start = True
            k += 1
            continue
        if start and t in ("sudo", "exec", "command", "time", "nohup"):
            k += 1
            continue
        if start and _SSH_PROG.match(t.strip("\"'")):
            k += 1
            # Never step over a separator as a value or the host: `ssh -V; cd X` has no host, and the `cd` after
            # the `;` runs here.
            def word_here(j):
                return j < len(words) and not _SEP.fullmatch(words[j][2])
            while word_here(k) and words[k][2].startswith("-") and words[k][2] != "--":
                opt = words[k][2]
                k += 1
                if len(opt) == 2 and opt[1] in _SSH_VALUE_OPTS and word_here(k):
                    k += 1          # its value
            if word_here(k) and words[k][2] == "--":
                k += 1
            if word_here(k):
                k += 1              # the host
            if word_here(k) and words[k][2] == "--":
                k += 1
            while k < len(words) and not _SEP.fullmatch(words[k][2]):
                a2, b2, wt = words[k]
                # A `$(...)` or backtick in an ssh argument runs HERE, before ssh starts (only single quotes stop
                # it): such a word is kept, so a `cd` in it still names the local project.
                if "$(" not in wt and "`" not in wt:
                    chars[a2:b2] = " " * (b2 - a2)
                k += 1
            start = False
            continue
        start = False
        k += 1
    return "".join(chars)


# What a shell command must contain before naming the setting can change it: `profile set`, a redirect (not
# one into /dev/null or a stream merge), an in-place or copying tool, or an interpreter that could write.
_DISCARD = re.compile(r"\d?>>?\s*(?:/dev/null|\$null|nul\b)|\d>&\d|&>\s*/dev/null", re.I)
# A program name counts only as a word of its own: `grep x file.py` names a .py file, not the interpreter `py`,
# and only reads it; `python`, `C:\...\python.exe`, `"...\pwsh.exe"` or `FOO=1 node` still count.
_WRITES = re.compile(r"(?:profile|pref)\s+(?:un)?set|>|\btee\b|\bsed\b[^|;&\n]*\s-i|Set-Content|Add-Content|"
                     r"Out-File|WriteAll|(?<![\w.])(?:cp|mv|copy|move|Copy-Item|Move-Item|python[0-9.]*|py|node|"
                     r"perl|ruby|pwsh|powershell|bash|sh|cmd|jq|awk|ed|ex|vi|vim|nano|notepad|code)(?:\.exe)?"
                     r"(?![\w.])", re.I)
# A script run as the command itself (`./set.py`, `.\set.ps1`, `tools/w.sh`): the shell or the file association
# starts its interpreter, which may write whatever the script says; so does a runner that starts it (`uv run x.py`,
# `pipx run`, `start x.py`, `Start-Process x.py`).
# `[^\S\n]`, not `[ \t]`: a script run after any other blank, or after an assignment word holding one, still counts
# (#949 review, must-fix 2).
_SCRIPT_RUN = re.compile(r"(?:^|[;&|(\n{]|\b(?:then|do|else)\b)[^\S\n]*(?:[A-Za-z_]\w*=\S*[^\S\n]+)*(?:sudo\s+|exec\s+)?"
                         r"(?:(?:uv|uvx|pipx|poetry|pdm|hatch|rye|pipenv)\s+run\s+(?:-\S+\s+)*|start\s+|"
                         r"Start-Process\s+(?:-FilePath\s+)?)?"
                         r"[\"']?[^\s;&|\"'<>]*\.(?:py|pyw|sh|bash|ps1|js|mjs|cjs|rb|pl|cmd|bat)[\"']?(?=\s|$|[;&|)])",
                         re.I)


_WRITES_READ = 8 * 1024


def _writes(cmd: str) -> bool:
    if len(cmd) > _WRITES_READ:
        # _SCRIPT_RUN tries every `(` or `a=` again to the end of its word: past this size a command counts as one
        # that can write, so it is refused when it names the profile, never let through by a timeout (time-out fix review).
        return True
    cmd = _DISCARD.sub(" ", cmd)
    return bool(_WRITES.search(cmd) or _SCRIPT_RUN.search(cmd))


_PROTECTED_LOW = {k.lower() for k in PROTECTED}


def _protected_values(text: str, json_file: bool):
    """{key path: value} of every protected setting in a TOML or JSON file's text, at any depth, found in any case
    of the key but kept in its own spelling (the reader is case-sensitive: re-casing a key removes the setting);
    None when the text does not parse (or no TOML reader is available)."""
    try:
        if json_file:
            data = json.loads(text) if text.strip() else {}
        else:
            import tomllib
            data = tomllib.loads(text)
    except Exception:  # noqa: BLE001 - unreadable: the caller decides conservatively
        return None
    out = {}

    def walk(node, at):
        if isinstance(node, dict):
            for k, v in node.items():
                key = "%s.%s" % (at, k) if at else str(k)
                if str(k).rsplit(".", 1)[-1].lower() in _PROTECTED_LOW:
                    out[key] = json.dumps(v, sort_keys=True, default=str)
                else:
                    walk(v, key)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, "%s[%d]" % (at, i))
    walk(data, "")
    return out


def touches_allow_list(tool: str, ti: dict, cwd: str = "") -> bool:
    if tool in ("Bash", "PowerShell"):
        cmd = str(ti.get("command") or "")
        # A command that can write (outside the text of a commit message, title or body) and names the personal
        # profile while it holds a protected setting: an in-place edit can change a share by its value alone
        # (`sed -i s/=100/=9999/ personal.toml`). The profile is only looked up for such a command.
        if _writes(without_text_values(cmd)):
            try:
                import gk_grants as GR
                prof = GR._personal_profile()
            except Exception:  # noqa: BLE001 - no profile reader: the key-name check below still stands
                prof = ""
            if prof and os.path.basename(prof).lower() in cmd.lower() and any(k in _read(prof) for k in PROTECTED):
                return True
        if not any(k in cmd for k in PROTECTED) or not re.search(
                r"(?:profile|pref)\s+(?:un)?set|personal\.toml|settings(?:\.local)?\.json|onboarding\.json|\.toml\b",
                cmd, re.I):
            return False
        return _writes(cmd)   # a plain grep or cat only reads it
    # Windows drops trailing dots and spaces and reads `name::$DATA` as the file itself.
    path = re.sub(r"::\$data$", "", _rel(str(ti.get("file_path") or "")).lower().rstrip(". "))
    if not re.search(r"(\.toml|settings(?:\.local)?\.json|onboarding\.json)$", path) and not re.search(
            r"(?:^|/)[a-z0-9_-]{1,6}~\d+\.(?:tom|jso)$", path):
        return False
    if not isinstance(ti.get("edits") or [], list):
        return True     # a malformed edit list on a settings file: refuse rather than guess
    # The file before and after the call, compared setting by setting: raising, emptying, renaming or deleting a
    # protected setting changes it, whatever words the edit itself holds; other parts of the file are free.
    full = os.path.expanduser(str(ti.get("file_path") or ""))
    if full and not os.path.isabs(full) and cwd:
        full = os.path.join(cwd, full)
    if os.name == "nt":     # the same file to Windows: read what it will write
        full = re.sub(r"::\$data$", "", full, flags=re.I).rstrip(". ")
    before_text = _read(full)
    after_text = edited_text(tool, dict(ti, file_path=full))
    json_file = path.endswith((".json", ".jso"))
    before, after = _protected_values(before_text, json_file), _protected_values(after_text, json_file)
    if before is not None and after is not None:
        return before != after
    # A side that does not parse: refused when a protected setting is named on disk or in the call's text.
    texts = [before_text, str(ti.get("content") or ""), str(ti.get("new_string") or ""),
             str(ti.get("old_string") or "")]
    for e in (ti.get("edits") or []):
        if isinstance(e, dict):
            texts += [str(e.get("new_string") or ""), str(e.get("old_string") or "")]
    return any(k in t.lower() for t in texts for k in _PROTECTED_LOW)


def reason_ok(reason: str) -> str:
    """A request's reason, scrubbed of token-like text and cut short, or '' when none (or only a placeholder)."""
    r = " ".join(str(reason or "").split()).strip().strip("\"'").strip()
    r = re.sub(r"[A-Za-z0-9+/_=-]{24,}", "[redacted]", r)[:300]
    return r if len(r) >= 10 and not r.startswith("<") else ""


def _gk() -> str:
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gnomonkit.py")
    return 'python "%s"' % script


# ---- the hosted-CI shares (#839) ---------------------------------------------------------------------------------
# A command that starts hosted runs: a push or a pull request (their workflows start; a merge is a push to the
# base branch), a workflow run or rerun, a job rerun, a dispatch or a release. The line is read one simple command
# at a time, word by word and quote-aware, so a commit message or a grep that only mentions the words is not one;
# past what only wraps a command (VAR=x, sudo, timeout 120, nice, xargs, `!`, `{`, then/do); and into the command
# strings that shells and launchers run (bash -c, cmd /c, pwsh -Command or -EncodedCommand, Start-Process,
# Invoke-Expression, `$(...)` and backticks), up to _MAX_DEPTH strings deep. Each flag (-R, --repo, a remote) is
# read inside its own command only.
_MAX_DEPTH = 4
_MAX_FOLDER = 4096          # characters in a folder path a `cd` can reach (PATH_MAX on Linux)
_PREFIX_WORDS = {"!", "{", "}", "then", "do", "else", "elif", "if", "while", "until", "time", "exec", "command",
                 "builtin", "noglob", "nocorrect", "nohup", "setsid", "env", "sudo", "doas", "timeout", "nice",
                 "stdbuf", "xargs", "ionice", "chrt", "taskset", "caffeinate", "unbuffer", "winpty", "watch",
                 "flock"}
# Wrapper options that take the next word as their value (`sudo -u x`, `env -u NAME`, `timeout -s KILL`).
_WRAPPER_VALUE = {"sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-U", "-r", "-t", "-T"}, "doas": {"-u", "-C"},
                  "env": {"-u", "-C", "-S", "--unset", "--chdir"}, "timeout": {"-s", "-k", "--signal", "--kill-after"},
                  "nice": {"-n", "--adjustment"}, "stdbuf": {"-i", "-o", "-e"}, "time": {"-f", "-o"},
                  "exec": {"-a"}, "ionice": {"-c", "-n", "-p"}, "chrt": {"-p"}, "watch": {"-n", "--interval"},
                  "flock": {"-w", "--timeout", "-E", "--conflict-exit-code"},
                  "xargs": {"-I", "-n", "-L", "-P", "-s", "-d", "-E", "-a", "--max-args", "--max-procs",
                            "--delimiter", "--arg-file", "--replace", "--max-lines"}}
_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "ash", "fish", "busybox"}
_PWSH = {"pwsh", "powershell"}
_CD_PROGS = {"cd", "pushd", "set-location", "sl", "chdir"}
_REDIRECT = re.compile(r"^(?:\d*(?:>>?|<<?<?)|&>>?)$")      # an operator whose target is the next word
_REDIRECT_JOINED = re.compile(r"^\d*[<>]")                   # `>file`, `2>&1`, `</dev/null`
_GH_VALUE = {"-R", "--repo", "-X", "--method", "-H", "--header", "-f", "-F", "--field", "--raw-field", "--input",
             "-q", "--jq", "-t", "--template", "-p", "--preview", "--hostname", "--cache", "--title", "--body", "-b",
             "--body-file", "--notes", "-n", "--notes-file", "--head", "--base", "-B", "--subject", "-m",
             "--message", "--ref", "-r", "--json", "--label", "-l", "--assignee", "-a", "--reviewer", "--milestone",
             "--project", "--target", "--branch", "--match-head-commit", "--author-email", "-j", "--job"}
_GIT_GLOBAL_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}
_PUSH_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
_PUSH_BROAD = {"--all", "--mirror", "--tags", "--follow-tags", "--branches"}
_API_TRIGGER = re.compile(r"actions/(?:workflows/[^\s/]+/dispatches|runs/\d+/rerun|jobs/\d+/rerun)|"
                          r"^/?repos/[^/]+/[^/]+/dispatches/?$", re.I)
# Counted only with a changing method or fields: these endpoints also answer plain reads.
_API_TRIGGER_CHANGING = re.compile(r"/releases/?$|/check-(?:suites|runs)/\d+/rerequest/?$|"
                                   r"actions/workflows/[^/]+/enable/?$", re.I)
_API_PUSH = re.compile(r"/pulls/\d+/merge/?$|/merges/?$|/git/refs(?:/|$)|/pulls/?$|/merge-upstream/?$|"
                       r"/contents/", re.I)
_API_REPO = re.compile(r"^/?repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:[/?#]|$)")
_GRAPHQL_PUSH = re.compile(r"\b(?:mergePullRequest|createPullRequest|enablePullRequestAutoMerge|reopenPullRequest|"
                           r"markPullRequestReadyForReview|createCommitOnBranch|mergeBranch|createRef|updateRefs?)\b")
_GRAPHQL_TRIGGER = re.compile(r"\b(?:rerequestCheckSuite|createCheckSuite)\b")
# The raw-text reading, for what the word reader can't read: a git push, or a gh command that starts runs.
# Each is read with _seg_search, so the start of each pattern is compiled alone as well.
_RAW_GIT = re.compile(r"\bgit(?:\.exe)?[\"']?\s", re.I)
_RAW_GH = re.compile(r"\bgh(?:\.exe)?[\"']?\s", re.I)
_RAW_PUSH = re.compile(_RAW_GIT.pattern + r"(?:[^;&|\n]*\s)?push\b", re.I)
_RAW_PR = re.compile(_RAW_GH.pattern + r"(?:[^;&|\n]*\s)?(?:pr\s+(?:create|merge|ready|reopen)|repo\s+sync)\b",
                     re.I)
_RAW_TRIGGER = re.compile(r"\bgh(?:\.exe)?[\"']?\s(?:[^;&|\n]*\s)?(?:workflow\s+(?:run|enable)|run\s+rerun|"
                          r"release\s+(?:create|edit)|api)\b", re.I)
RUNS_ON = re.compile(r"^(\s*)runs-on\s*:\s*(.*)$")
USES_JOB = re.compile(r"^[ \t]{2,}uses[ \t]*:[ \t]*\S+\.ya?ml@", re.M)     # a job that calls a reusable workflow
HOSTED_LABEL = re.compile(r"\b(?:ubuntu|windows|macos)-", re.I)
EXPRESSION = re.compile(r"\$\{\{")
PUSH_EVENTS = re.compile(r"\b(?:push|pull_request(?:_target)?)\b")
SKIP_CI = re.compile(r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]", re.I)


def _prog_name(word: str) -> str:
    """A command word's program, lower case, without its folder or .exe: `"C:/x/gh.exe"` -> gh."""
    w = _unquote(word).replace("\\", "/").rsplit("/", 1)[-1].lower()
    return w[:-4] if w.endswith(".exe") else w


def slug_of(url: str) -> str:
    """`owner/name` of a remote URL (https, ssh, scp-like), or `name` alone for a local path; '' for nothing."""
    u = _unquote(str(url or "").strip()).replace("\\", "/").rstrip("/")
    if not u:
        return ""
    name = re.sub(r"\.git$", "", u.rsplit("/", 1)[-1].rsplit(":", 1)[-1], flags=re.I)
    m = re.search(r"(?:://[^/]+/|^[\w.-]+@[\w.-]+:|^[\w.-]{2,}:(?!/))(?:.*/)?([A-Za-z0-9_.-]+)/[^/]+$", u)
    return ("%s/%s" % (m.group(1), name)) if m and name else name


def _same_repo(a: str, b: str) -> bool:
    """Whether two `owner/name` or `name` strings name the same repository (an owner unknown on one side matches)."""
    pa, pb = a.lower().split("/"), b.lower().split("/")
    if pa[-1] != pb[-1]:
        return False
    return len(pa) < 2 or len(pb) < 2 or pa[-2] == pb[-2]


def _decode_ps(b64: str) -> str:
    try:
        import base64
        return base64.b64decode(_unquote(b64) + "===", validate=False).decode("utf-16-le", "replace")
    except Exception:  # noqa: BLE001 - not a command we can read
        return ""


def _strip_redirects(words: list) -> list:
    out, skip = [], False
    for w in words:
        if skip:
            skip = False
            continue
        if _REDIRECT.match(w):
            skip = True
            continue
        if _REDIRECT_JOINED.match(w):
            continue
        out.append(w)
    return out


def _git_push(args: list, where: str, ctx: dict):
    """The push `git <args>` makes, or None: {rule, where, repo, local, may_skip}; a shell alias's text to read as
    ('text', ...)."""
    i, aliases, folder = 0, {}, where
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a in _GIT_GLOBAL_VALUE and i + 1 < len(args):
            v = _unquote(args[i + 1])
            if a == "-C":
                folder = os.path.normpath(os.path.join(folder, _win(v)))
            elif a == "-c":
                # The shell removes every quote in the word: `alias.p='!git push'` is alias.p=!git push.
                m = re.match(r"alias\.([^=]+)=(.*)$", re.sub(r"[\"']", "", args[i + 1]), re.I | re.S)
                if m:
                    aliases[m.group(1).lower()] = m.group(2)
            i += 2
            continue
        i += 1
    if i >= len(args):
        return None
    sub, rest = _unquote(args[i]).lower(), args[i + 1:]
    if sub in aliases:
        val = aliases[sub].strip()
        if val.startswith("!"):          # a shell alias: its text runs, with the rest of the words after it
            return ("text", val[1:] + " " + " ".join(rest), folder)
        vw = val.split()
        if vw and vw[0].lower() == "push":
            sub, rest = "push", vw[1:] + rest
    if sub != "push":
        return None
    positional, repo_opt, dry, delete, broad, k = [], "", False, False, False, 0
    while k < len(rest):
        a = rest[k]
        if a == "--":
            positional += rest[k + 1:]
            break
        if a.startswith("-"):
            name = a.split("=", 1)[0]
            if name in ("-n", "--dry-run"):
                dry = True
            elif name in ("-d", "--delete"):
                delete = True
            elif name in _PUSH_BROAD:
                broad = True
            if name in _PUSH_VALUE:
                val = a.split("=", 1)[1] if "=" in a else (rest[k + 1] if k + 1 < len(rest) else "")
                if name == "--repo":
                    repo_opt = _unquote(val)
                k += 1 if "=" in a else 2
                continue
            k += 1
            continue
        positional.append(_unquote(a))
        k += 1
    refspecs = positional[1:]
    if dry or delete or (refspecs and all(r.lstrip("+").startswith(":") for r in refspecs)):
        return None                       # a dry run, or only deletes: starts nothing
    remote = positional[0] if positional else repo_opt
    target = _push_target(folder, remote)
    may_skip = not broad
    if may_skip and refspecs:
        src = refspecs[0].lstrip("+").split(":", 1)[0]
        cur = _git(folder, "branch", "--show-current").strip()
        may_skip = len(refspecs) == 1 and src in ("HEAD", "@") + ((cur, "refs/heads/" + cur) if cur else ())
    return {"rule": "push", "where": folder, "repo": target, "local": True, "may_skip": may_skip}


def _push_target(folder: str, remote: str) -> str:
    """`owner/name` (or `name`) of the repository a push goes to: a URL or path as given, a remote by its URL, no
    remote the branch's push remote; '' when it can't be told (the checkout's own repository is judged)."""
    if remote and re.search(r"[/\\:]", remote):
        return slug_of(remote)
    if not remote:
        up = _git(folder, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{push}").strip()
        remote = up.split("/", 1)[0] if up else "origin"
    url = _git(folder, "remote", "get-url", "--push", remote).strip()     # where it pushes, not where it fetches
    return slug_of(url) if url else ""


def _gh_spend(args: list, where: str, ctx: dict, env: dict):
    positional, flags, repo, k = [], {}, "", 0
    while k < len(args):
        a = args[k]
        if a.startswith("-") and len(a) > 1:
            name, eq, val = a.partition("=")
            if name in _GH_VALUE:
                if not eq:
                    val = args[k + 1] if k + 1 < len(args) else ""
                    k += 1
                flags.setdefault(name, _unquote(val))
            else:
                flags.setdefault(name, "")
            k += 1
            continue
        positional.append(_unquote(a))
        k += 1
    repo = flags.get("-R") or flags.get("--repo") or ""
    p0 = positional[0].lower() if positional else ""
    p1 = positional[1].lower() if len(positional) > 1 else ""
    rule, may_skip = "", False
    joined = " ".join(_unquote(a) for a in args)
    if p0 == "pr" and p1 in ("create", "ready", "reopen", "merge"):
        if p1 == "merge" and "--disable-auto" in flags:
            return None
        rule = "push"
        may_skip = p1 == "create" and "--head" not in flags and "-H" not in flags
    elif (p0 == "workflow" and p1 in ("run", "enable")) or (p0 == "run" and p1 == "rerun") or \
            (p0 == "release" and p1 == "create"):
        rule = "trigger"
    elif p0 == "release" and p1 == "edit" and re.search(r"--draft(?:=|\s+)false\b", joined, re.I):
        rule = "trigger"                                 # publishing a draft starts its release workflows
    elif p0 == "repo" and p1 == "sync":
        rule = "push"
        if len(positional) > 2 and "/" in positional[2]:
            repo = repo or positional[2]
    elif p0 == "api" and p1:
        method = (flags.get("-X") or flags.get("--method") or "").upper()
        changing = method in ("POST", "PUT", "PATCH") or (not method and any(
            f in flags for f in ("-f", "-F", "--field", "--raw-field", "--input")))
        ep = re.sub(r"^https?://[^/]+/", "", positional[1])      # a full URL names the same endpoint
        if p1 == "graphql":
            rule = "push" if _GRAPHQL_PUSH.search(joined) else "trigger" if _GRAPHQL_TRIGGER.search(joined) else ""
        elif _API_TRIGGER.search(ep) or (changing and _API_TRIGGER_CHANGING.search(ep)):
            rule = "trigger"
        elif changing and _API_PUSH.search(ep):
            rule = "push"
        m = _API_REPO.match(ep)
        if rule and m and not m.group(1).startswith("{"):
            repo = repo or "%s/%s" % (m.group(1), m.group(2))
    if not rule:
        return None
    repo = repo or env.get("GH_REPO", "")
    return {"rule": rule, "where": where, "repo": repo, "local": None, "may_skip": may_skip}


def _start_process(args: list) -> str:
    """The command line a PowerShell Start-Process runs: its -FilePath and -ArgumentList, named or by place."""
    file, argv, places, k = "", [], [], 0
    while k < len(args):
        a = args[k]
        low = a.lower()
        if low.startswith("-") and len(low) > 1:
            if "-filepath".startswith(low) or low in ("-path",):
                file = args[k + 1] if k + 1 < len(args) else ""
                k += 2
                continue
            if "-argumentlist".startswith(low) or low == "-args":
                k += 1
                while k < len(args):
                    argv.append(args[k])
                    k += 1
                    if not argv[-1].endswith(","):
                        break
                continue
            if low in ("-nonewwindow", "-wait", "-passthru", "-usenewenvironment", "-loaduserprofile"):
                k += 1
                continue
            k += 2                              # an option with a value: -WorkingDirectory x, -Verb RunAs ...
            continue
        places.append(a)
        k += 1
    if not file and places:
        file, places = places[0], places[1:]
    if not argv:
        argv = places[:1]
    parts = []
    for a in argv:
        parts += [_unquote(x.strip()) for x in a.split(",")]
    return " ".join([_unquote(file)] + [p for p in parts if p])


def spend_commands(cmd: str, cwd: str, ps: bool = False) -> list:
    """Every command in the shell line `cmd` that starts hosted CI runs, in line order: [{rule ('push' or
    'trigger'), where (the folder it runs in), repo (the `owner/name` or `name` it acts on, '' for the checkout's
    own), local (whether the checkout's workflows and head describe it; None: when repo names the checkout),
    may_skip (whether the head's [skip ci] can hold), prior (the commands before it, as word lists)}]."""
    out: list = []
    ctx = {"env": {"GH_REPO": os.environ.get("GH_REPO", "")}, "prior": []}
    _scan(cmd, cwd, ps, 0, ctx, out)
    return out


def _raw_spend(text: str):
    """'push' or 'trigger' when `text` plainly names a git push or a gh command that starts runs, read as raw text
    (for what the word reader cannot read: nesting past _MAX_DEPTH, or a reader that failed), else ''."""
    if _seg_search(_RAW_GIT, _RAW_PUSH, text) or _seg_search(_RAW_GH, _RAW_PR, text):
        return "push"
    return "trigger" if _seg_search(_RAW_GH, _RAW_TRIGGER, text) else ""


# Programs whose heredoc body runs as commands: a shell, or a program that hands its input to one.
_FED = {"bash", "sh", "zsh", "dash", "ksh", "ash", "fish", "busybox", "pwsh", "powershell", "cmd", "ssh", "su",
        "wsl"}
_DELIM_STOP = set(" \t\r\n;&|()<>")


def _fed(words: list) -> bool:
    names = [w.replace("\\", "/").rsplit("/", 1)[-1].lower() for w in words]
    names = [n[:-4] if n.endswith(".exe") else n for n in names]
    return any(n in _FED for n in names) or ("sudo" in names and any(w in ("-s", "-i") for w in words))


def _drop_heredoc_bodies(text: str) -> str:
    """`text` with each heredoc body blanked (the lines after `<<WORD` up to the line that is WORD): a body is data
    fed to the command (a commit message, a file's text), so a line in it that names a push runs nothing.

    One pass, left to right, that knows quotes ('', "", $''), backslashes, comments, `$(...)`, backticks and
    arithmetic (`$((...))`, `((...))`): `<<` counts only as an unquoted operator in a command, never inside quotes,
    a comment or arithmetic, and never as `<<<`. When in doubt the text is read, not blanked: a delimiter that is
    not a plain word, a body whose closing line never comes (and every heredoc after it), and a body fed to a
    shell (`bash <<EOF`, `ssh host <<EOF`, `cat <<EOF | sh`: its lines run). Linear in the length of the text."""
    if "<<" not in text:
        return text
    n = len(text)
    chars = list(text)
    stack = [["cmd", 0]]          # contexts: cmd, sub ($( ) with its paren depth), bt, ", ', $', arith (depth)
    pipe: list = []               # the words of the current pipeline (a `|` keeps it, other separators end it)
    word: list = []
    saved: list = []              # the pipeline and word of each enclosing command context
    pending: list = []            # heredocs started on this line: (delimiter, strip tabs, pipeline words)
    stop = False
    i = 0

    def end_word():
        if word:
            pipe.append("".join(word))
            word.clear()

    while i < n:
        c = text[i]
        kind = stack[-1][0]
        if kind == "'":
            if c == "'":
                stack.pop()
            else:
                word.append(c)
            i += 1
            continue
        if kind == "$'":
            if c == "\\":
                i += 2
                continue
            if c == "'":
                stack.pop()
            i += 1
            continue
        if kind == "arith":
            if c == "(":
                stack[-1][1] += 1
            elif c == ")":
                stack[-1][1] -= 1
                if stack[-1][1] <= 0:
                    stack.pop()
            i += 1
            continue
        if kind == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                stack.pop()
                i += 1
                continue
            if text.startswith("$((", i):
                stack.append(["arith", 2])
                i += 3
                continue
            if text.startswith("$(", i) or c == "`":
                saved.append((pipe, list(word)))
                pipe, word[:] = [], []
                stack.append(["sub", 1] if c == "$" else ["bt", 0])
                i += 2 if c == "$" else 1
                continue
            word.append(c)
            i += 1
            continue
        # a command context: cmd, sub or bt
        if c == "\\":
            if i + 1 < n and text[i + 1] != "\n":
                word.append(text[i + 1])
            i += 2
            continue
        if c == "'":
            if word and word[-1] == "$":
                word.pop()
                stack.append(["$'", 0])
            else:
                stack.append(["'", 0])
            i += 1
            continue
        if c == '"':
            stack.append(['"', 0])
            i += 1
            continue
        if c == "`" and kind == "bt":
            stack.pop()
            pipe, prev = saved.pop()
            word[:] = prev
            i += 1
            continue
        if text.startswith("$((", i) or (c == "(" and text.startswith("((", i) and not word):
            stack.append(["arith", 2])
            i += 3 if c == "$" else 2
            continue
        if text.startswith("$(", i) or c == "`":
            saved.append((pipe, list(word)))
            pipe, word[:] = [], []
            stack.append(["sub", 1] if c == "$" else ["bt", 0])
            i += 2 if c == "$" else 1
            continue
        if c == "#" and not word:
            while i < n and text[i] != "\n":
                i += 1
            continue
        if kind == "sub" and c in "()":
            stack[-1][1] += 1 if c == "(" else -1
            if stack[-1][1] <= 0:
                end_word()
                stack.pop()
                pipe, prev = saved.pop()
                word[:] = prev
                i += 1
                continue
        if text.startswith("<<<", i):
            end_word()
            i += 3
            continue
        if text.startswith("<<", i):
            end_word()
            j = i + 2
            strip = j < n and text[j] == "-"
            j += 1 if strip else 0
            while j < n and text[j] in " \t":
                j += 1
            delim, plain, q = [], True, ""
            while j < n and (q or text[j] not in _DELIM_STOP):
                ch = text[j]
                if q:
                    if ch == q:
                        q = ""
                    else:
                        delim.append(ch)
                elif ch in "\"'":
                    q = ch
                elif ch == "\\" and j + 1 < n:
                    j += 1
                    delim.append(text[j])
                elif ch in "$`":
                    plain = False
                    delim.append(ch)
                else:
                    delim.append(ch)
                j += 1
            d = "".join(delim)
            if not q and plain and d and not stop:
                pending.append((d, strip, pipe))
            i = j
            continue
        if c == "\n":
            end_word()
            pipe = []
            i += 1
            if pending and not stop:
                pos = i
                for d, strip, words in pending:
                    k = pos
                    found = -1
                    while k <= n:
                        e = text.find("\n", k)
                        e = n if e < 0 else e
                        line = text[k:e].rstrip("\r")
                        if (line.lstrip("\t") if strip else line) == d:
                            found = e
                            break
                        if e >= n:
                            break
                        k = e + 1
                    if found < 0:
                        stop = True                      # never closed: read the rest as it is
                        break
                    if not _fed(words):
                        for x in range(pos, k):
                            if chars[x] != "\n":
                                chars[x] = " "
                    pos = found + 1
                i = pos if not stop else i
            pending = []
            continue
        if c in " \t\r":
            end_word()
            i += 1
            continue
        if c == "&" and ((i > 0 and text[i - 1] in "<>") or text.startswith("&>", i)):
            word.append(c)                               # a redirect (2>&1, &>log), not a separator
            i += 1
            continue
        if c in ";&()" or (c == "|" and text.startswith("||", i)):
            end_word()
            pipe = []
            i += 2 if text.startswith(("&&", "||"), i) else 1
            continue
        if c == "|":
            end_word()
            i += 1
            continue
        word.append(c)
        i += 1
    return "".join(chars)


def _scan(text: str, where: str, ps: bool, depth: int, ctx: dict, out: list) -> str:
    """Read the commands of `text` (see spend_commands) into `out`; the folder the last one leaves."""
    if not text:
        return where
    if depth > _MAX_DEPTH:
        rule = _raw_spend(text)                          # too deep to read: judged on its raw text
        if rule:
            out.append({"rule": rule, "where": where, "repo": "", "local": True, "may_skip": False,
                        "prior": list(ctx["prior"])})
        return where
    # A line continuation (`\` or, in PowerShell, a backtick before the newline) joins the next line to this one.
    text = re.sub(r"`\r?\n" if ps else r"\\\r?\n", " ", text)
    if not ps:
        text = _drop_heredoc_bodies(text)
    if not ps and "`" in text:
        for seg in re.findall(r"`([^`]*)`", text):      # a backtick substitution runs a command of its own
            _scan(seg, where, ps, depth + 1, ctx, out)
    previous = where
    for words in _commands(text, ps):
        raw = words
        ctx["prior"].append(raw)
        for w in words:          # `"$(git push)"`, `x="$(git push)"`: a substitution in double quotes runs too
            if "$(" in w and '"' in w:
                for seg in re.findall(r'"((?:[^"\\]|\\.)*)"', w):
                    if "$(" in seg:
                        _scan(seg, where, ps, depth + 1, ctx, out)

        def before():
            return [p for p in ctx["prior"] if p is not raw]
        words = _strip_redirects(words)
        env = dict(ctx["env"])
        i = 0
        while i < len(words):
            w = words[i]
            m = re.match(r"^([A-Za-z_]\w*)=(.*)$", w, re.S)
            if m:
                env[m.group(1)] = _unquote(m.group(2))
                i += 1
                continue
            name = _prog_name(w)
            if name in _PREFIX_WORDS or w in ("!", "{"):
                i += 1
                values = _WRAPPER_VALUE.get(name, set())
                while i < len(words) and (words[i].startswith("-") or re.fullmatch(r"\d+(?:\.\d+)?[smhd]?",
                                                                                     words[i])):
                    i += 2 if words[i] in values else 1
                if name == "flock" and i < len(words):
                    i += 1                               # its lock file
                continue
            break
        if i >= len(words):
            continue
        prog, args = _prog_name(words[i]), words[i + 1:]
        if prog in _CD_PROGS:
            target = next((_unquote(a) for a in args if not a.startswith("-") or a == "-"), "")
            if target == "-":
                where, previous = previous, where
            elif target and (len(where) <= _MAX_FOLDER or os.path.isabs(_win(target))):
                # past _MAX_FOLDER no folder exists: a thousand `cd a` in a row stop growing the path, which made
                # each join slower than the last (time-out fix review 4); a full path still moves
                where, previous = os.path.normpath(os.path.join(where, _win(target))), where
            continue
        if prog == "popd":
            where, previous = previous, where
            continue
        if prog in ("export", "set") and args:
            m = re.match(r"^([A-Za-z_]\w*)=(.*)$", _unquote(args[-1]), re.S)
            if m and m.group(1) == "GH_REPO":
                ctx["env"]["GH_REPO"] = _unquote(m.group(2))
            continue
        m = re.match(r"^\$env:GH_REPO(?:=(.*))?$", words[i], re.I | re.S)
        if m:
            val = m.group(1) if m.group(1) is not None else (args[1] if len(args) > 1 and args[0] == "=" else "")
            ctx["env"]["GH_REPO"] = _unquote(val or "")
            continue
        if prog == "git":
            got = _git_push(args, where, ctx)
            if isinstance(got, tuple):
                _scan(got[1], got[2], False, depth + 1, ctx, out)
            elif got:
                got["prior"] = before()
                out.append(got)
        elif prog == "gh":
            got = _gh_spend(args, where, ctx, env)
            if got:
                got["prior"] = before()
                out.append(got)
        elif prog in _SHELLS:
            k = next((j for j, a in enumerate(args) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), -1)
            if 0 <= k < len(args) - 1:
                _scan(_unquote(args[k + 1]), where, False, depth + 1, ctx, out)
        elif prog == "cmd":
            k = next((j for j, a in enumerate(args) if a.lower() in ("/c", "/k")), -1)
            if k >= 0:
                _scan(" ".join(_unquote(a) for a in args[k + 1:]), where, False, depth + 1, ctx, out)
        elif prog in _PWSH:
            for j, a in enumerate(args):
                low = a.lower()
                if j + 1 < len(args) and (low in ("-e", "-ec") or (len(low) > 3 and
                                                                  "-encodedcommand".startswith(low))):
                    _scan(_decode_ps(args[j + 1]), where, True, depth + 1, ctx, out)
                    break
                if low == "-c" or (len(low) > 2 and "-command".startswith(low)):
                    _scan(" ".join(_unquote(x) for x in args[j + 1:]), where, True, depth + 1, ctx, out)
                    break
        elif prog in ("start-process", "saps", "start"):
            _scan(_start_process(args), where, ps, depth + 1, ctx, out)
        elif prog in ("invoke-expression", "iex"):
            vals = [a for a in args if not a.startswith("-")]
            if vals:
                _scan(" ".join(_unquote(v) for v in vals), where, True, depth + 1, ctx, out)
        elif prog == "eval":
            _scan(" ".join(_unquote(a) for a in args), where, False, depth + 1, ctx, out)
        elif prog in ("invoke-command", "icm"):
            body = " ".join(args)
            a, b = body.find("{"), body.rfind("}")
            if 0 <= a < b:
                _scan(body[a + 1:b], where, True, depth + 1, ctx, out)
    return where


def spend_rule(cmd: str) -> str:
    """'push' or 'trigger' for a command line that starts hosted CI runs, else ''."""
    found = spend_commands(cmd, os.getcwd())
    return found[0]["rule"] if found else ""


def _runs_on_value(lines: list, i: int) -> str:
    """The runs-on value at line i: inline, a block list or a mapping (group:, labels:) on the lines below."""
    m = RUNS_ON.match(lines[i])
    value = m.group(2).split("#", 1)[0]
    if value.strip():
        return value
    indent = len(m.group(1))
    for nxt in lines[i + 1:]:
        s = nxt.strip()
        if not s or s.startswith("#"):
            continue
        if len(nxt) - len(nxt.lstrip()) <= indent and not s.startswith("-"):
            break
        value += " " + s.lstrip("-").split("#", 1)[0]
    return value


def hosted_jobs(folder: str, rule: str = "push") -> bool | None:
    """Whether the checkout's GitHub workflows hold a job on a hosted runner (a ubuntu-, windows- or macos- label;
    a label an expression chooses, or a job calling a reusable workflow, counts as hosted); for a push, only
    workflows a push or pull request starts. None when it has no workflows folder."""
    wf = os.path.join(folder or "", ".github", "workflows")
    if not os.path.isdir(wf):
        return None
    for name in sorted(os.listdir(wf)):
        if not re.search(r"\.ya?ml$", name, re.I):
            continue
        text = _read(os.path.join(wf, name))
        if rule == "push" and not PUSH_EVENTS.search(text):
            continue
        if USES_JOB.search(text):
            return True
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if not RUNS_ON.match(line):
                continue
            value = _runs_on_value(lines, i)
            if EXPRESSION.search(value) or ("self-hosted" not in value.lower() and HOSTED_LABEL.search(value)):
                return True
    return False


_GIT_SEEN: dict = {}     # one hook call reads each (folder, question) once, however many pushes the line holds


def _git(folder: str, *argv) -> str:
    key = (folder, argv)
    if key in _GIT_SEEN:
        return _GIT_SEEN[key]
    try:
        import subprocess
        r = subprocess.run(["git", "-C", folder, *argv], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=5, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = r.stdout if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        out = ""
    _GIT_SEEN[key] = out
    return out


def head_skips_ci(folder: str) -> bool:
    """Whether the checkout's own head commit (a worktree's, not its main checkout's) asks GitHub to start no
    workflow ([skip ci] and its spellings)."""
    return bool(SKIP_CI.search(_git(folder, "log", "-1", "--format=%B")))


def repo_name_of(folder: str) -> str:
    """The GitHub repository name of the checkout (its origin remote's last part), else its project folder's
    name: the usage report and the shares name repositories, and a clone's folder may be named otherwise."""
    return repo_of(folder).rsplit("/", 1)[-1]


def repo_of(folder: str) -> str:
    """`owner/name` of the checkout's origin remote (`name` alone when it has no owner part), else its project
    folder's name, with no owner."""
    url = _git(folder, "remote", "get-url", "origin").strip()
    return (slug_of(url) if url else "") or os.path.basename(project_root(folder).rstrip("\\/"))


# The head the guard reads is the one pushed only when nothing before the push in the same line can make or move
# commits. Each command before it must be one of these (a script, a tool or a git command not listed may commit),
# or a commit whose own message carries the skip marker (its new head is the one pushed).


# Programs that never move the head (readers and filters after a pipe included), and git commands that do not.
_KEEP_PROGS = {"cd", "pushd", "popd", "echo", "ls", "pwd", "true", ":", "head", "tail", "grep", "wc", "cat", "sort"}
_KEEP_GIT = {"status", "log", "diff", "show", "fetch", "push", "remote", "rev-parse", "add"}


def _commands(text: str, ps: bool = False) -> list:
    """The commands of a shell line as lists of words (quotes kept, split quote-aware), comments left out."""
    cmds, cur, comment = [], [], False
    for _a, _b, w in _words(text, ps):
        if _SEP.fullmatch(w):
            comment = comment and w != "\n"
            if cur:
                cmds.append(cur)
            cur = []
            continue
        if comment or w.startswith("#"):
            comment = True
            continue
        cur.append(w)
    if cur:
        cmds.append(cur)
    return cmds


def _unquote(w: str) -> str:
    return w[1:-1] if len(w) >= 2 and w[0] == w[-1] and w[0] in "\"'" else w


def _head_before(before) -> str:
    """What the commands in `before` (the line ahead of a push, or its commands as word lists) do to the head it
    sends: 'kept' (nothing can change it), 'skip' (the last thing that changes it is a commit, run in the folder
    pushed, whose own -m message carries the skip marker), or 'changed'. Anything this cannot read counts as
    'changed'."""
    cmds = _commands(before) if isinstance(before, str) else list(before or [])
    if any("`" in w or "$(" in w for c in cmds for w in c):
        return "changed"        # a substitution runs a command of its own, inside any word
    state, moved = "kept", False
    for words in cmds:
        while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
            words = words[1:]
        if not words:
            continue
        prog = _unquote(words[0]).replace("\\", "/").rsplit("/", 1)[-1].lower()
        if prog in ("cd", "pushd", "popd"):
            moved = True
            continue
        if prog in _KEEP_PROGS:
            continue
        if prog not in ("git", "git.exe"):
            return "changed"
        i, elsewhere = 1, False
        while i < len(words) and words[i].startswith("-"):
            if words[i] in ("-C", "-c"):
                elsewhere |= words[i] == "-C"
                i += 1
            i += 1
        sub = words[i].lower() if i < len(words) else ""
        rest = words[i + 1:]
        if sub in _KEEP_GIT or (sub == "branch" and all(r in ("--show-current", "--list", "-a") for r in rest)):
            continue
        if sub != "commit" or moved or elsewhere:
            return "changed"
        messages, j = [], 0
        while j < len(rest):
            r = rest[j]
            if r in ("-m", "--message") and j + 1 < len(rest):
                messages.append(_unquote(rest[j + 1]))
                j += 2
                continue
            if r.startswith("--message="):
                messages.append(_unquote(r.split("=", 1)[1]))
            elif r.startswith("-m") and len(r) > 2:
                messages.append(_unquote(r[2:]))
            elif r in ("-F", "--file", "-C", "-c", "--reuse-message", "--reedit-message", "--no-edit") or \
                    r.startswith(("--file=", "--reuse-message=", "--reedit-message=", "--fixup", "--squash")):
                return "changed"
            j += 1
        if not any(SKIP_CI.search(m) for m in messages):
            return "changed"
        state = "skip"
    return state


def share_check(rule: str, folder: str, repo_name: str, check=None, before="", local=None,
                may_skip: bool = True) -> dict:
    """The hosted-CI share state for a command that starts hosted runs from `folder` in `repo_name` (`owner/name`
    or `name`; '' for the checkout's own): {state, row, text} (gk_cibudget.check), state 'off' when it starts
    none (no hosted job in the checkout's workflows, or a push of a [skip ci] head). The checkout's workflows and
    head speak for the command only when `local` (a git push: its commits carry them) or, `local` None, when
    `repo_name` is the checkout's own repository. They are read at the checkout's own top level (a worktree's,
    not its main checkout's), so a push from a subfolder is judged like one from the top; when the top level
    cannot be found, the share decides. `may_skip`: whether the head's [skip ci] can hold (the push sends the
    head itself); `before`: the commands ahead of it, where a commit made in the same line means the head read
    now is not the one pushed."""
    off = {"state": "off", "row": None, "text": ""}
    own = repo_of(folder)
    if local is None:
        local = not repo_name or _same_repo(own, repo_name)
    if local:
        top = _git(folder, "rev-parse", "--show-toplevel").strip()
        if top:
            has = hosted_jobs(top, rule)
            if has is False or (has is None and rule == "push"):
                return off
            if rule == "push" and may_skip:
                head = _head_before(before)
                if head == "skip" or (head == "kept" and head_skips_ci(top)):
                    return off
    try:
        import gk_cibudget as CB
    except Exception:  # noqa: BLE001 - no budget module: nothing to check
        return off
    return (check or CB.check)(repo_name or own)


def share_refusal(project: str, got: dict, root: str = "") -> str:
    gate = gate_script(root)
    local = ("its gate script, %s," % gate) if gate else "its own gate script or test runner"
    text = ("BLOCKED: %s has used its reserved share of hosted CI minutes for this month (%s), so this command, "
            "which would start hosted CI runs, is refused: more runs would spend minutes reserved for other projects. "
            "Run the checks locally instead, with %s and say in the pull request what passed. A push whose head "
            "commit message carries [skip ci] starts no workflow and is let through. The share is the owner's "
            "setting (%s), which no agent may change: if this project needs more, tell your primary session; a "
            "primary files the ask for the owner with session-dispatch's `dispatch.py needs-owner`. `%s ci usage` shows every project's use against its share. "
            % (project, got.get("text") or "share used up", local, SHARE_SETTING, _gk()))
    if B:
        text += B.footer(BLOCK)
    return text


def share_note(project: str, got: dict) -> str:
    return ("Hosted CI share: %s, near its reserved share (%s). Prefer local checks; once the share is used up, "
            "the CI-runner guard refuses new hosted runs (pushes and pull requests with hosted jobs, workflow runs) "
            "in this project until next month." % (project, got.get("text") or ""))



# ---- the refusal ---------------------------------------------------------------------------------------------
def refusal(rule: str, project: str, root: str = "") -> str:
    if rule == "allow-list":
        text = ("BLOCKED: the list of projects that may use CI runners (%s), and the hosted-CI shares, total and "
                "billing account beside it, are the user's to change, not an "
                "agent's. If a project needs a runner, ask with `%s ci request --project <dir> --reason "
                "\"<why>\"`, which files the request for the owner; only the owner approves it, on the board "
                "(Switches: CI runners, on the phone). " % (SETTING, _gk()))
    elif rule == "too-long":
        text = ("BLOCKED: this command is over %d KB, too long for the CI-runner guard to read in time. Write the "
                "long text to a file (the Write tool) and run a short command that uses the file. "
                % (MAX_COMMAND // 1024))
    else:
        what = {"workflow": "this CI file keeps a job that needs a CI runner",
                "shell-write": "this command writes a CI workflow file",
                "runner": "this command registers or starts a CI runner",
                "trigger": "this command starts or re-runs a CI workflow",
                "runner-var": "this command sets which CI runner jobs use"}.get(rule, "this call uses a CI runner")
        gate = gate_script(root)
        local = ("its gate script, %s," % gate) if gate else "its own gate script or test runner (gitleaks for secrets)"
        text = ("BLOCKED: no. %s, and %s may not use CI runners. Run the checks locally instead, with %s and say "
                "in the pull request what passed. If a runner is truly needed (it can't be verified on this "
                "machine), run `%s ci request --project \"%s\" --reason \"<why it can't be verified "
                "locally>\"` yourself (it files the request); it stays blocked unless the owner approves it on the board (Switches: CI runners, "
                "on the phone). "
                % (what[0].upper() + what[1:], project or "this project", local, _gk(), root or "<dir>"))
    if B:
        text += B.footer(BLOCK)
    return text


def _share_gate(payload: dict, cmd: str, sid, ps: bool = False) -> int:
    """The hosted-CI share check of a shell command: 2 (refused, the reason on stderr) when it would start hosted
    runs in a project past its share; a note for the session when the project is near it; else 0. On in every
    project with a share (or in the pool), whatever the allow list says. A line the word reader fails on is judged
    on its raw text (a plain push or gh run word counts, from the session's folder); a failure past that lets the
    command through."""
    try:
        cwd = _win(str(payload.get("cwd") or os.getcwd()))
        note = ""
        try:
            spends = spend_commands(cmd, cwd, ps)
        except Exception:  # noqa: BLE001 - the reader failed: read the raw text instead of waving the line through
            rule = _raw_spend(cmd)
            spends = [{"rule": rule, "where": cwd, "repo": "", "local": True, "may_skip": False,
                       "prior": []}] if rule else []
        for sp in spends:       # every push or run in the line, not only the first
            where, repo_name = sp["where"], sp["repo"]
            got = share_check(sp["rule"], where, repo_name, before=sp["prior"], local=sp["local"],
                              may_skip=sp["may_skip"])
            project = (repo_name or repo_name_of(where)).rsplit("/", 1)[-1]
            if got.get("state") == "over":
                print(share_refusal(project, got, "" if repo_name else project_root(where)), file=sys.stderr)
                if B:
                    try:
                        B.record(BLOCK, "hosted-share", sid, "shell", payload=payload)
                    except Exception:  # noqa: BLE001 - the log is a record; the refusal stands without it
                        pass
                return 2
            if got.get("state") == "near" and not note:
                note = share_note(project, got)
        if note:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}}))
    except Exception:  # noqa: BLE001 - a broken check lets the call through; the account's spending limit stands
        return 0
    return 0


# A shell command past this is not read: the word reader and the patterns take time in step with its length,
# and past the hook's time limit the call would run unchecked. While a check is on it is refused instead.
MAX_COMMAND = 32 * 1024


def _checks_on(cmd: str) -> bool:
    """Whether any check of this guard applies to a shell command: the allow list, a hosted-CI share or budget,
    the command naming a protected setting, or the command naming the personal profile (touches_allow_list
    refuses a long one that does while the profile holds any protected setting, the warn or account setting
    alone included: #949 review 2, must-fix 1). Fails closed when the settings cannot be read."""
    if allow_list() or any(k in cmd for k in PROTECTED):
        return True
    try:
        import gk_grants as GR
        prof = os.path.basename(GR._personal_profile() or "").lower()
    except Exception:  # noqa: BLE001
        return True
    if prof and prof in cmd.lower():
        return True
    try:
        import gk_cibudget as CB
        cfg = CB.settings()
        return bool(cfg["shares"]) or cfg["total"] is not None
    except Exception:  # noqa: BLE001
        return True


def _refuse(rule: str, sid, kind: str, payload: dict, project: str = "", root: str = "") -> int:
    """Refuse a call once the decision is made: the log entry and the refusal text are each tried on their own,
    so a failure in either still refuses (exit 2) rather than reach main()'s catch-all, which lets the call
    through (time-out fix review 5)."""
    if B:
        try:
            B.record(BLOCK, rule, sid, kind, payload=payload)
        except Exception:  # noqa: BLE001 - the log is a record; the refusal stands without it
            pass
    try:
        text = refusal(rule, project, root)
    except Exception:  # noqa: BLE001
        text = "BLOCKED by the CI-runner guard (%s)." % rule
    try:
        print(text, file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass
    return 2


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return 0
    if not isinstance(payload, dict):
        return 0
    tool = str(payload.get("tool_name") or "")
    ti = payload.get("tool_input") or {}
    if not isinstance(ti, dict):
        return 0
    sid = payload.get("session_id")
    kind = "shell" if tool in ("Bash", "PowerShell") else "edit"
    try:
        if kind == "shell" and len(str(ti.get("command") or "")) > MAX_COMMAND:
            if not _checks_on(str(ti.get("command") or "")):
                return 0
            # the log's summary is a few hundred characters: scrubbing megabytes for it would take seconds,
            # so it gets the head of the command, cut at a blank so that no word is split
            head = str(ti.get("command") or "")[:4096]
            head = head[:max(head.rfind(" "), head.rfind("\n"), 0)]
            return _refuse("too-long", sid, kind, dict(payload, tool_input={"command": head}))
        if touches_allow_list(tool, ti, _win(str(payload.get("cwd") or ""))):
            return _refuse("allow-list", sid, kind, payload)
        if tool in ("Bash", "PowerShell"):
            code = _share_gate(payload, str(ti.get("command") or ""), sid, ps=tool == "PowerShell")
            if code:
                return code
        entries = allow_list()
        if not entries:
            return 0
        cwd = _win(str(payload.get("cwd") or os.getcwd()))
        rule, text, repo_name, where = "", "", "", cwd
        if tool in ("Write", "Edit", "MultiEdit"):
            path = str(ti.get("file_path") or "")
            ci = ci_kind(path, cwd)
            if not ci:
                return 0
            # One file for the before text and the edit: the path joined to the session folder (time-out fix review).
            full = os.path.join(cwd, _win(path))
            text = edited_text(tool, dict(ti, file_path=full))
            if not has_job(ci, text):
                return 0
            rule, where = "workflow", os.path.dirname(full)
        elif tool in ("Bash", "PowerShell"):
            text = str(ti.get("command") or "")
            rule = shell_rule(text)
            if not rule:
                return 0
            # The project is found from what runs here: a `cd` inside an ssh remote command is a folder on the
            # other machine (`ssh host 'cd ~/actions-runner-x && ./config.sh ...'`), never a project of this one,
            # so such a command is judged by the session's own folder (#860).
            m = CD.search(local_part(text))
            if m:
                where = os.path.join(cwd, _win(m.group(1).strip("\"'")))
            # `--repo` inside a quoted comment or title is words, not the repository the command acts on.
            r = REPO_FLAG.search(without_text_values(text))
            repo_name = r.group(2) if r else ""
        else:
            return 0
        root = project_root(where)
        if allowed(entries + approved_folders(), root, repo_name):
            return 0
        project = repo_name or os.path.basename(root.rstrip("\\/")) or root
        return _refuse(rule, sid, kind, payload, project, "" if repo_name else root)
    except Exception:  # noqa: BLE001 - a broken check lets the call through
        return 0


if __name__ == "__main__":
    sys.exit(main())
