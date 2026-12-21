#!/usr/bin/env python3
"""PreToolUse and PostToolUse hook (shells): record a session's own `gh` calls, and note its writes.

Gnomonkit's own commands call GitHub through the shared pace (gk_ghpace.py), which records every call. A session
also runs `gh` straight from its shell (`gh pr view`, `gh pr checks --watch`, `gh api ...`); those calls spend
the same login's budgets but never pass the pace. This hook adds one line per `gh` command in a shell command to
the same record (`gh-calls.jsonl`), marked `out: "shell"` (the hook runs before the call, so it cannot know how
the call ends) and `watch: true` for a `--watch` loop, so `gnomonkit github usage` counts sessions beside the
scripted passes.

A `gh` command that may write (anything not known to only read: `issue close`, `pr merge`, `gh api -X POST`,
an unknown subcommand) also marks the cached reads stale and notes a write to its repository, as a write through
the pace does, so a list, the owner queue or the board read next asks GitHub instead of serving a copy from
before the write. That is done before the call (PreToolUse) and again after it (PostToolUse): a copy built while
the write was on its way is newer than the first note but older than the write, and the second note catches it.
Only the PreToolUse call adds to the record.

gh is found after `;`, `&&`, `|` and new lines, behind wrappers and NAME=value assignments (an inline GH_REPO
names the repository written to), inside `$(...)`, backticks and `(...)`, and inside another shell's command
string (`bash -c "gh ..."`, `pwsh -Command "gh ..."`). When the line holds a gh word the scan could not take
apart, a quote left open (a quoted query cut by the split), or a GraphQL mutation anywhere, it counts as a write
to every repository: over-clearing costs one read again. Not covered: gh run from a script file (`./close.sh`)
or another program, which the hook cannot see, and a write that a background command finishes after its
PostToolUse fired (only the first note covers it).

It never refuses anything and never prints: a failure inside it is ignored. It reads only the command line;
the record keeps the gh command words (`pr view`, `api GET repos/o/r/pulls`), never a title, a body or a token.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Where one command ends and the next begins in a shell line: ; && || | and new lines (a rough split: a quoted
# separator splits a quoted string, which only costs a gh word inside quotes being missed).
_SPLIT = re.compile(r"\|\||&&|[;|\n]")
_GH = re.compile(r"(?:^|[\\/\s\"'])gh(?:\.exe)?$", re.I)
# A gh word anywhere in a line, also inside quotes, `$(`, backticks or parentheses: what the scan must account for.
_GH_ANYWHERE = re.compile(r"(?:^|[\s\"'`(;|&=/\\])gh(?:\.exe)?(?=$|[\s\"'`);|&])", re.I)
# What opens a command inside a word (`$(gh`, `` `gh ``, `(gh`) or closes it (`...)`, `` ...` ``).
_OPEN = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=)?(?:\$\(|[(`])+")
_CLOSE = re.compile(r"[)`]+$")
_MUTATION = re.compile(r"\bmutation\b", re.I)


def _scan(line: str, depth: int = 0) -> tuple:
    """([(words, inline env)], unsure): the gh commands found in a shell line, each with the NAME=value
    assignments written before it, and whether some part of the line could not be read with certainty (a quote
    left open, which is what a quoted string cut by the split looks like)."""
    out, unsure = [], False
    for part in _SPLIT.split(str(line or "")):
        part = part.strip()
        if not part or "gh" not in part:
            continue
        try:
            # backslashes (a Windows path to gh.exe) would be eaten as escapes: read them as slashes
            words = shlex.split(part.replace("\\", "/"), posix=True)
        except ValueError:
            words, unsure = part.split(), True
        words = [_CLOSE.sub("", _OPEN.sub("", w)) if (w[:1] in "$(`" or "=$(" in w or "=`" in w) else w
                 for w in words]
        hit = False
        # skip leading assignments and wrappers (`GH_DEBUG=api gh ...`, `time gh ...`, `& gh ...`)
        for i, w in enumerate(words[:4]):
            if _GH.search(w) or w.lower() in ("gh", "gh.exe"):
                env = dict(a.split("=", 1) for a in words[:i] if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", a))
                out.append((["gh", *[_CLOSE.sub("", a) if j == len(words) - i - 2 else a
                                     for j, a in enumerate(words[i + 1:])]], env))
                hit = True
                break
        if not hit and depth < 3:
            # gh in another shell's command string (`bash -c "gh ..."`, `pwsh -Command "gh ..."`)
            for w in words:
                if " " in w and "gh" in w:
                    got, u = _scan(w, depth + 1)
                    out += got
                    unsure = unsure or u
    return out, unsure


def gh_commands(line: str) -> list:
    """The gh command lines in a shell line, each as its words with `gh` first."""
    return [w for w, _env in _scan(line)[0]]


# gh commands that act only on this machine or only read, though the pace's read list does not name them; every
# other command that is not a read counts as a write (when unsure, the cached copies go).
_LOCAL_OR_READ = {("pr", "checkout"), ("repo", "clone"), ("run", "watch"), ("run", "download"), ("browse",),
                  ("status",), ("gist", "view"), ("gist", "list"), ("cache", "list"), ("ruleset", "list"),
                  ("ruleset", "view"), ("variable", "list"), ("secret", "list")}


def is_write(words: list) -> bool:
    """Whether a gh command (`gh` first) may change something on GitHub. A command that only reads, spends no
    budget (`auth`, `config`, `help`...) or acts only on this machine is not; everything else is."""
    import gk_ghpace as P
    if any("x-http-method-override" in str(a).lower() for a in words):
        return True                             # a GET that asks the server for another method
    if P.family(words) == "free" or P.is_read(words):
        return False
    pos = [a for a in words[1:] if not a.startswith("-")]
    return not any(tuple(pos[:len(k)]) == k for k in _LOCAL_OR_READ)


def unseen_write(line: str, found: list, unsure: bool) -> bool:
    """Whether the line may hold a gh write the scan did not see as one: a line it could not read with
    certainty, a GraphQL mutation anywhere in a line with gh in it (a multi-line query is cut by the split), or
    more gh words than gh commands found (gh in a form the scan does not take apart). When unsure, a write."""
    if not _GH_ANYWHERE.search(line):
        return False
    return unsure or bool(_MUTATION.search(line)) or len(_GH_ANYWHERE.findall(line)) > len(found)


def note_writes(found: list, unknown: bool = False) -> None:
    """Mark the cached reads stale and note a write to each repository a writing command names (with its own
    inline GH_REPO, if it sets one). `unknown`: a write the line may hold but no command names, so every
    repository's cached reads go, the stable ones included."""
    import gk_ghpace as P
    if unknown:
        P.cache_clear(stable=True)
        P.note_write(["gh"], env={})            # no repository named: "*", every repository
    for item in found:
        words, env = item if isinstance(item, tuple) else (item, {})
        if is_write(words):
            P.cache_clear(stable=P.touches_settings(words))
            P.note_write(words, dict(os.environ, **env) if env else None)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if payload.get("tool_name") not in ("Bash", "PowerShell"):
            return 0
        cmd = str((payload.get("tool_input") or {}).get("command") or "")
        if "gh" not in cmd:
            return 0
        found, unsure = _scan(cmd)
        unknown = unseen_write(cmd, found, unsure)
        if not found and not unknown:
            return 0
        import gk_ghpace as P
        if str(payload.get("hook_event_name") or "PreToolUse") != "PostToolUse":
            for words, _env in found:
                P.record(words, "shell", watch="--watch" in words)
        note_writes(found, unknown)
    except Exception:  # noqa: BLE001 - a record that cannot be written never stops the shell
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
