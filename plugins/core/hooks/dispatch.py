#!/usr/bin/env python3
"""One process per hook event: run core's hooks for that event in turn, in this process.

Each hook used to be its own process (a shell, then a Python start, then the hook's imports), so one
Bash call paid for five of them. This runs the same hooks' `main()` one after another with the
event's payload as their stdin and merges what they say:

  - a block (exit 2) from any hook is a block, and it is written out at once (exit 2, its stderr
    passed on) without running the hooks after it: the event's timeout covers the whole process, so
    a slow hook later in the list must never be able to take an earlier block with it. The blocking
    hooks come first in each list for the same reason;
  - a hook that raises, or exits on its own, never stops the others or the tool call;
  - JSON output merges into one object: `hookSpecificOutput.additionalContext` and `systemMessage`
    are joined, any other key keeps the first value; plain-text stdout is passed on after it.

Which hooks run for which tool is the table below (it is the old per-matcher split of hooks.json).
The hooks stay standalone scripts; nothing here changes what one of them decides.

The event comes from the payload's `hook_event_name` (hooks.json commands take no arguments), or from
the first argument when given: dispatch.py <SessionStart|SubagentStart|UserPromptSubmit|PreToolUse|PostToolUse|PostToolUseFailure|Stop>.
"""
from __future__ import annotations

import importlib
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

SHELLS = "Bash|PowerShell"
EDITS = "Write|Edit|MultiEdit|NotebookEdit"
# A session's own call that stops a background task (TaskStop; the older names too): see queue_stop_watch.
STOPS = "TaskStop|KillShell|KillBash"

# (hook module, tool-name pattern or None for "any"), in the order they ran as separate commands.
HOOKS = {
    "SessionStart": [
        ("session_profile", None),
        ("whats_new", None),
        ("session_skill_map", None),
        ("lessons_inject", None),
        ("history_refresh", None),
        ("release_gap", None),
        ("token_note", None),
        ("journal_note", None),
        ("subagent_rules", None),
    ],
    "SubagentStart": [
        ("subagent_rules", None),
    ],
    "UserPromptSubmit": [
        ("usage_allocation", None),
        ("correction_watch", None),
        ("approval_watch", None),
        ("plugin_freshness", None),
        ("context_watch", None),
        ("page_nudge", None),
        ("learned_nudge", None),
        ("browser_nudge", None),
        ("lessons_inject", None),
    ],
    "PreToolUse": [
        ("heredoc_guard", "Bash"),
        ("destructive_interlock", SHELLS),
        ("grants_guard", EDITS + "|" + SHELLS + "|SendMessage|Read|Grep|Glob"),
        ("op_token_guard", SHELLS),
        ("checker_guard", EDITS + "|" + SHELLS),
        ("sync_guard", SHELLS + "|" + EDITS),
        ("ci_guard", SHELLS + "|" + EDITS),
        ("game_guard", SHELLS),
        ("skill_router", "Write|Edit|" + SHELLS),
        ("lessons_inject", EDITS),
        ("delegation_check", "Agent|Task"),
        ("gh_record", SHELLS),
        ("queue_stop_watch", STOPS),
    ],
    "PostToolUse": [
        ("queue_stop_watch", STOPS),
    ],
    "PostToolUseFailure": [
        ("queue_stop_watch", STOPS),
    ],
    "Stop": [
        ("approval_watch", None),
    ],
}


# Hooks whose added text is advisory: their notes pass notice_budget (one showing per session, at most
# notices.tool_notes_max a session). A guard is never listed: refusals and guard notes are never capped.
CAPPED = {
    "PreToolUse": ("skill_router", "lessons_inject"),
}


def _budget(name: str, event: str, out: str, raw: str) -> str:
    """`out` with its advisory additionalContext passed through notice_budget; unchanged on any doubt."""
    if name not in CAPPED.get(event, ()) or not out.strip():
        return out
    try:
        obj = json.loads(out)
        hso = obj.get("hookSpecificOutput") if isinstance(obj, dict) else None
        ctx = hso.get("additionalContext") if isinstance(hso, dict) else None
        if not ctx:
            return out
        payload = json.loads(raw)
        sid = str(payload.get("session_id") or "") if isinstance(payload, dict) else ""
        import notice_budget
        kept = notice_budget.admit(sid, str(ctx))
    except Exception:  # noqa: BLE001 - fail open: the note shows
        return out
    if kept is None:
        del hso["additionalContext"]
        if set(hso) <= {"hookEventName"} and set(obj) == {"hookSpecificOutput"}:
            return ""
    else:
        hso["additionalContext"] = kept
    return json.dumps(obj)


def matcher(event: str) -> str:
    """The hooks.json matcher for the event: every tool any of its hooks cares about (empty: all)."""
    pats = [p for _, p in HOOKS[event]]
    if None in pats:
        return ""
    seen = []
    for p in pats:
        for name in p.split("|"):
            if name not in seen:
                seen.append(name)
    return "|".join(seen)


def applies(pattern, tool: str) -> bool:
    return pattern is None or re.fullmatch(pattern, tool) is not None


# Guards that must fail closed. If one cannot load (a syntax error after an update), raises, or exits with a
# code that is neither "allow" (0) nor "block" (2), its own rules are gone or in doubt, so a coarse text check
# of the call's TOOL INPUT stands in: it blocks only a call that names something the guard protects and lets
# every other call through. The working folder and other payload fields are never matched.
#
# Per guard, the decision (anything that protects a secret, a grant or an irreversible action falls back):
#   grants_guard              falls back on the names in guard_names.py, the list the guard itself reads; when
#                             that file cannot be read either, on the short literal list below, so one missing
#                             file can never block every call
#   sync_guard                falls back on the sync folder, a literal below (no import, same reason)
#   destructive_interlock     falls back on the irreversible commands below
#   checker_guard             falls back on "a checker subagent edits anything outside the reviews folder"
# A payload that is not readable JSON is matched as raw text by every stand-in.
#
# What this cannot cover: dispatch.py itself. If it cannot be opened, does not compile, or the whole event runs
# past its hooks.json timeout, Claude Code treats the hook as non-blocking and every guard is open for that call.
NO_FALLBACK = {
    "heredoc_guard": "it only stops a script mangled in transit, which shows as a plain syntax error; a "
                     "text check coarse enough to run without the guard would refuse ordinary heredocs",
    "ci_guard": "it limits runner cost, and its allow list lives in settings that cannot be read without the "
                "guard, so a text check would refuse calls in projects the owner allowed; grants_guard still "
                "keeps agents off the allow list file",
    "op_token_guard": "it only saves the owner an approval prompt and is off unless its setting is read, "
                      "which needs the guard; nothing is exposed or destroyed without it",
    "game_guard": "it only keeps a window from opening during a game; a missed refusal costs one window",
}
# The irreversible commands a broken destructive_interlock would have refused (a coarse copy of its list).
_DESTRUCTIVE_FALLBACK = re.compile(
    r"\bzpool\s+(?:create|destroy|labelclear)\b|\b(?:wipefs|mkfs(?:\.\w+)?|vgremove|lvremove|pvremove)\b"
    r"|\bdd\s+[^|]*\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b|fd/)"
    r"|kubectl\s+delete\s+(?:pvc|pv|persistentvolume\w*|statefulset|namespaces?|ns)\b"
    r"|\b(?:DROP\s+(?:DATABASE|TABLE|SCHEMA)|TRUNCATE\s+TABLE)\b"
    r"|\brm\b(?=[^\n]*\s(?:-(?!-)\w*[rR]|--recursive\b))(?=[^\n]*\s(?:-(?!-)\w*f|--force\b))"
    r"|\b(?:Remove-Item|ri)\b(?=[^\n]*\s-rec)|\b(?:rd|rmdir|del|erase)\b(?=[^\n]*\s/s\b)"
    r"|\bgit\s+push\b[^\n]*?(?:--force(?!-with-lease|-if-includes)|\s-(?!-)\w*f|\s\+[\w./:-]|--delete\b)"
    r"|\bgit\s+reset\b[^\n]*\s--hard\b|\bgit\s+clean\b(?=[^\n]*\s(?:-(?!-)\w*f|--force\b))"
    r"|\bgit\s+(?:-C\s+\S+\s+)?branch\b[^\n]*\s(?-i:-(?!-)\w*D|--delete\b)"
    r"|\bdocker\s+(?:volume\s+(?:rm|prune)|system\s+prune)\b|\b(?:terraform|tofu|terragrunt)\b[^\n]*\sdestroy\b"
    r"|\b(?:aws\s+s3\s+rm\b[^\n]*--recursive|rclone\s+(?:purge|delete)\b)", re.I)
# The grants stand-in's last resort, used only when guard_names.py cannot be imported: the files that hold a
# secret, a grant or the owner's limits, and the `gnomonkit` areas that change what a session may do. A literal,
# so a missing or broken guard_names.py costs some coverage and never blocks an ordinary call.
_GRANTS_LITERAL = re.compile(
    r"grants\.toml|\.claude\.json|token-access\.toml|ci-runners\.toml|usage-allocation\.(?:toml|cache)"
    r"|plan-meter\.json|agent-jobs-cap\.toml|usage-orders\.json|week-picks\.json|board_token"
    r"|\.gnomonkit[\\/]+(?:trust|sync)\b"
    r"|gnomonkit(?:\.py|\.cmd|\.exe|\.ps1)?[\"']?\s+[\"']?(?:grants|trust|setup|usage|ci|tokens|blocks|switches)\b",
    re.I)
# The sync gate's folder (the same text as guard_names.SYNC; a test keeps them equal).
_SYNC_FALLBACK = re.compile(r"\.gnomonkit[\\/]+sync\b|\bgnomonkit[\\/]+sync\b", re.I)
# An unreadable payload whose agent type field names a checker (checker_guard.NAMES_CHECKER; a test keeps them equal).
_NAMES_CHECKER = re.compile(r"agent_type[\"']?\s*[:=]\s*[\"']?[^\"'\n,}]*checker", re.I)
_SHELL_TOOLS = ("Bash", "PowerShell")
_EDIT_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
LOAD_ERROR = "its list of protected names could not be read either, so a short built-in list was used"


def _grants_names():
    """(pattern, True when guard_names.py could not be imported and the literal list stands in)."""
    try:
        import guard_names
        return guard_names.grants_fallback(), False
    except BaseException:  # noqa: BLE001 - a missing or broken list file must not block every call
        return _GRANTS_LITERAL, True


def _reviews_dir() -> str:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return os.path.join(base, "reviews")


_CHECKER_SHELL_WRITE = re.compile(
    r"<<|(?<![<>])\d?>>?(?![&>])\s*(?!/dev/null|nul\b)\S|"
    r"(?:^|[;&|(\n`])\s*(?:tee|cp|mv|rm|rmdir|mkdir|touch|ln|install|dd|truncate|patch|sed\s+-\w*i|"
    r"git\s+(?:apply|checkout|restore|reset|commit|add|stash|clean|merge|rebase)|set-content|add-content|out-file|"
    r"new-item|remove-item|copy-item|move-item)\b", re.I)


def _in_reviews(path: str) -> bool:
    """`path` lies under the reviews folder (the checker guard's own test, copied so it runs without the guard)."""
    try:
        p = os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(path))))
        d = os.path.normcase(os.path.realpath(os.path.abspath(_reviews_dir())))
        return os.path.commonpath([p, d]) == d and p != d
    except (ValueError, OSError):
        return False


def tool_input_text(raw: str) -> str:
    """Every string in the payload's tool input, one per line; the raw text only when it is not a payload."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(payload, dict):
        return raw
    out: list = []

    def walk(v):
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(payload.get("tool_input"))
    return "\n".join(out)


def _blocks(name: str, raw: str):
    """True when the stand-in check for `name` blocks this call; None when the guard has no stand-in."""
    text = tool_input_text(raw)  # the raw text itself when the payload is not readable
    if name == "grants_guard":
        return _grants_names()[0].search(text) is not None
    if name == "sync_guard":
        return _SYNC_FALLBACK.search(text) is not None
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    readable = isinstance(payload, dict)
    payload = payload if readable else {}
    tool = str(payload.get("tool_name") or "")
    if name == "destructive_interlock":
        return ((tool in _SHELL_TOOLS or not readable) and "# interlock-ok:" not in text
                and _DESTRUCTIVE_FALLBACK.search(text) is not None)
    if name == "checker_guard":
        if not readable:
            return _NAMES_CHECKER.search(raw) is not None
        kind = str(payload.get("agent_type") or "").strip().lower().rsplit(":", 1)[-1]
        ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        target = str(ti.get("file_path") or ti.get("notebook_path") or "")
        in_reviews = tool == "Write" and bool(target) and _in_reviews(target)
        if kind == "checker" and tool in _SHELL_TOOLS:  # coarse: a heredoc, a redirect or a file-changing command
            return _CHECKER_SHELL_WRITE.search(text) is not None
        return kind == "checker" and tool in _EDIT_TOOLS and not in_reviews
    return None


def fail_closed(name: str, raw: str):
    """The (code, out, err) of a guard that failed to run: a block when the call names what it guards."""
    if not _blocks(name, raw):
        return None
    note = ""
    if name == "grants_guard" and _grants_names()[1]:
        note = " (%s)" % LOAD_ERROR
    elif name == "destructive_interlock":
        note = (" The stand-in is a coarse text match, so quoted or echoed text counts too; once the target is "
                "enumerated, re-issue with `# interlock-ok: <what you enumerated>` on the command.")
    return 2, "", (
        "Blocked: the %s guard failed to run (it could not load, crashed or exited with an unexpected code), "
        "so this call, which names something it protects, cannot be checked. Ordinary calls still run.%s "
        "Report it from this session: note it on the session's work item (gnomonkit work note) so the "
        "primary has a builder fix the broken guard; nothing here is an owner step.\n" % (name, note))


def run_one(name: str, raw: str):
    """Run one hook's main() on `raw`; return (exit code, stdout, stderr). Never raises."""
    saved = sys.stdin, sys.stdout, sys.stderr, sys.argv
    out, err = io.StringIO(), io.StringIO()
    sys.stdin, sys.stdout, sys.stderr = io.StringIO(raw), out, err
    sys.argv = [os.path.join(HERE, name + ".py")]
    code = 0
    doubtful = False
    try:
        mod = importlib.import_module(name)
        rc = mod.main()
        if rc is None or (isinstance(rc, int) and not isinstance(rc, bool)):
            code = rc or 0
        else:
            doubtful = True  # True, a string, ...: not a decision this table knows
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:  # noqa: BLE001 - one hook's failure must not stop the others
        code = 0
        doubtful = True
    finally:
        sys.stdin, sys.stdout, sys.stderr, sys.argv = saved
    if code not in (0, 2):
        doubtful = True  # an exit that is neither allow nor block is an error path, not a decision
    if doubtful:
        closed = fail_closed(name, raw)
        if closed:
            return closed
    return code, out.getvalue(), err.getvalue()


def merge(outputs: list) -> str:
    """Fold the hooks' stdout into one string: one JSON object when any hook sent JSON."""
    merged: dict = {}
    contexts, messages, plain = [], [], []
    for text in outputs:
        text = text.strip()
        if not text:
            continue
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            plain.append(text)
            continue
        for key, val in obj.items():
            if key == "hookSpecificOutput" and isinstance(val, dict):
                hso = merged.setdefault("hookSpecificOutput", {})
                for k, v in val.items():
                    if k == "additionalContext":
                        contexts.append(str(v))
                    else:
                        hso.setdefault(k, v)
            elif key == "systemMessage":
                messages.append(str(val))
            else:
                merged.setdefault(key, val)
    if contexts:
        merged.setdefault("hookSpecificOutput", {})["additionalContext"] = "\n\n".join(contexts)
    if messages:
        merged["systemMessage"] = "\n".join(messages)
    parts = ([json.dumps(merged)] if merged else []) + plain
    return "\n".join(parts)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:  # bytes the console's codec cannot decode become U+FFFD, so the guards still see the rest of the text
        buf = getattr(sys.stdin, "buffer", None)
        if buf is not None:
            raw = buf.read().decode(getattr(sys.stdin, "encoding", None) or "utf-8", "replace")
        else:
            raw = sys.stdin.read()
    except Exception:  # noqa: BLE001
        raw = ""
    tool, event = "", (argv[0] if argv else "")
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict):
            tool = str(payload.get("tool_name") or "")
            event = event or str(payload.get("hook_event_name") or "")
            if not event:
                event = "PreToolUse" if tool else "UserPromptSubmit" if "prompt" in payload else ""
    except ValueError:
        pass  # unreadable payload: each hook applies its own rule (some fail closed)
    if event not in HOOKS:
        print("dispatch.py: unknown hook event %r" % event, file=sys.stderr)
        return 1

    outputs, other = [], 0
    for name, pattern in HOOKS[event]:
        if tool and not applies(pattern, tool):
            continue
        code, out, err = run_one(name, raw)
        if code != 2:  # a block is passed on whole
            out = _budget(name, event, out, raw)
        outputs.append(out)
        if code == 2:
            text = merge(outputs)
            if text:
                sys.stdout.write(text + "\n")
            sys.stderr.write(err)
            sys.stderr.flush()
            return 2
        if err:
            sys.stderr.write(err)
        other = other or code
    text = merge(outputs)
    if text:
        sys.stdout.write(text + "\n")
    return other


if __name__ == "__main__":
    sys.exit(main())
