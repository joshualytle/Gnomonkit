#!/usr/bin/env python3
"""PreToolUse hook: the checker subagent writes its findings file and nothing else.

WHY. The checker (core's agents/checker.md) reviews a change and must not edit it. It now writes its findings
to a file, so the asking session takes back one verdict line instead of the whole report, and that needs the
Write tool. Its instructions say the findings file is the only thing it writes; this makes it so.

WHAT IT REFUSES. A file edit (Write, Edit, MultiEdit, NotebookEdit) made by a subagent of the checker type
(the hook payload's `agent_type`, `checker` or `<plugin>:checker`) anywhere except a Write of a file under the
reviews folder, `$GNOMONKIT_HOME/reviews` (default `~/.gnomonkit/reviews`). The main session and every other
agent are never touched. A Claude Code that does not name the agent type in the payload is not checked; the
checker's own instructions still hold.

A shell call (Bash, PowerShell) of a checker is refused when it writes: a heredoc, an output redirect whose target
is not under the reviews folder, or a command that creates, changes or removes files or repository state (tee, cp,
mv, rm, mkdir, touch, sed -i, git commit, Set-Content and the like). Reading, searching and running a test are
untouched. A refusal is final: the checker's instructions say never to route round it with another tool.

Exit 2 refuses the call. It fails closed for a checker only: a payload that cannot be read is refused when its
agent type field names a checker, a check that breaks on a checker's call is refused, and a refusal stays a refusal when
recording or printing it fails. Every other call goes through. It has no switch: a reviewer that could switch
it off could edit the code it reviews.
"""
from __future__ import annotations

import json
import os
import re
import sys

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001
    B = None

BLOCK = "checker_write"
EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")

# What a shell call can do to files, matched where a command starts (after a separator), so a word inside an
# argument (`grep cp file`) is no command.
_START = r"(?:^|[;&|(\n`]|\$\()\s*(?:sudo\s+|command\s+|env\s+)?"
WRITING_COMMAND = re.compile(
    _START + r"(?:tee|cp|mv|rm|rmdir|mkdir|touch|ln|install|dd|truncate|chmod|chown|patch|"
    r"sed\s+(?:-\w+\s+)*-\w*i|git\s+(?:-\S+\s+)*(?:apply|checkout|restore|reset|commit|add|stash|clean|merge|"
    r"rebase|am|cherry-pick|pull|rm|mv|switch|revert)|"
    r"set-content|add-content|out-file|new-item|remove-item|copy-item|move-item|clear-content|rename-item|"
    r"del|erase|copy|move|ren|md)\b", re.I)
HEREDOC = re.compile(r"<<-?\s*[\"']?\w|<<<")
# An output redirect and its target; `2>&1`, `>&2` and a null device are no write.
REDIRECT = re.compile(r"(?<![<>])(?:\d|&)?>>?(?![&>])\s*(?P<target>\"[^\"]*\"|'[^']*'|[^\s;&|)<>]+)")
NULL_TARGETS = ("/dev/null", "nul", "$null", "/dev/stderr", "/dev/stdout")


def reviews_dir() -> str:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return os.path.join(base, "reviews")


def is_checker(payload: dict) -> bool:
    kind = str(payload.get("agent_type") or "").strip().lower()
    return bool(kind) and kind.rsplit(":", 1)[-1] == "checker"


def _inside(path: str, folder: str) -> bool:
    try:
        p = os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path))))
        d = os.path.normcase(os.path.realpath(os.path.abspath(folder)))
        return os.path.commonpath([p, d]) == d and p != d
    except (ValueError, OSError):
        return False


def shell_writes(command) -> bool:
    """Whether a shell command writes anything but a file under the reviews folder."""
    command = str(command or "")
    if HEREDOC.search(command) or WRITING_COMMAND.search(command):
        return True
    for m in REDIRECT.finditer(command):
        target = m.group("target").strip("\"'")
        if target.lower() in NULL_TARGETS:
            continue
        if not _inside(target, reviews_dir()):
            return True
    return False


def refused(payload: dict) -> bool:
    """Whether this call is a checker's file edit, or a shell write, outside its findings folder."""
    tool = payload.get("tool_name")
    if tool in SHELL_TOOLS and is_checker(payload):
        ti = payload.get("tool_input")
        return shell_writes(ti.get("command") if isinstance(ti, dict) else ti)
    if tool not in EDIT_TOOLS or not is_checker(payload):
        return False
    path = str((payload.get("tool_input") or {}).get("file_path") or "")
    return not (tool == "Write" and path and _inside(path, reviews_dir()))


def suggested_path(payload: dict | None) -> str:
    """Where a refused findings file belongs: the same file name under the reviews folder, so a brief that named
    a file elsewhere (the dispatch folder, a job's tmp folder) is one retry from the right place."""
    payload = payload or {}
    ti = payload.get("tool_input") or {}
    name = os.path.basename(str(ti.get("file_path") or "").replace("\\", "/").rstrip("/"))
    if payload.get("tool_name") != "Write" or not name.lower().endswith((".md", ".txt")):
        name = "<YYYYMMDD-HHMM>-<short-slug>.md"
    return os.path.join(reviews_dir(), name)


def message(payload: dict | None = None) -> str:
    if (payload or {}).get("tool_name") in SHELL_TOOLS:
        return ("BLOCKED: the checker reviews a change and does not edit it, so a shell command of yours may not "
                "write, redirect into a file or change anything (a heredoc counts) except into %s. This refusal is "
                "final: do not route round it with another tool or another shell form. A test harness or scratch "
                "file goes under %s, written with the Write tool; findings go to the file named in your brief "
                "under that folder. If you cannot proceed, reply `VERDICT: NOT WRITTEN - <what was refused>`."
                % (reviews_dir(), os.path.join(reviews_dir(), "scratch")) + (" " + B.footer(BLOCK) if B else ""))
    text = ("BLOCKED: the checker reviews a change and does not edit it, so it writes one file only: its findings, "
            "under %s, also when the brief named another folder. Write them to %s and give that path in your "
            "verdict line. If that is refused too, reply `VERDICT: NOT WRITTEN - <path and why>` with the "
            "findings; never end without a verdict." % (reviews_dir(), suggested_path(payload)))
    return text + (" " + B.footer(BLOCK) if B else "")


# An unreadable payload whose agent type field names a checker (`"agent_type": "core:checker"`, cut short or not).
# The word alone is not enough: a folder or file named after the checker is no checker.
NAMES_CHECKER = re.compile(r"agent_type[\"']?\s*[:=]\s*[\"']?[^\"'\n,}]*checker", re.I)


def names_checker(raw: str) -> bool:
    return NAMES_CHECKER.search(raw) is not None


def _read_raw() -> str:
    """stdin as text; bytes the console's codec cannot decode become U+FFFD instead of an error."""
    try:
        buf = getattr(sys.stdin, "buffer", None)
        if buf is not None:
            return buf.read().decode(getattr(sys.stdin, "encoding", None) or "utf-8", "replace")
        return sys.stdin.read()
    except Exception:  # noqa: BLE001 - nothing to read: nothing names a checker
        return ""


def main() -> int:
    raw = _read_raw()
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("not an object")
    except Exception:  # noqa: BLE001 - unreadable: closed only when the text names a checker
        payload = None
    if payload is None:
        blocked = names_checker(raw)
    else:
        try:
            blocked = refused(payload)
        except Exception:  # noqa: BLE001 - a check that breaks on a checker's call keeps the block
            blocked = is_checker(payload)
    if not blocked:
        return 0
    # The decision is made: recording or wording it can fail, the block cannot.
    try:
        if B:
            B.record(BLOCK, "outside-reviews", (payload or {}).get("session_id"), "edit", payload=payload)
    except Exception:  # noqa: BLE001
        pass
    try:
        text = message(payload)
    except Exception:  # noqa: BLE001
        text = ("BLOCKED: the checker reviews a change and does not edit it, so it writes only its findings file, "
                "under the reviews folder.")
    try:
        print(text, file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass
    return 2


if __name__ == "__main__":
    sys.exit(main())
