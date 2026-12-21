#!/usr/bin/env python3
"""PreToolUse hook: an `op` call in a session without the 1Password service account token is refused with the fix.

WHY. The 1Password command line, started in a session whose environment lacks the service account token,
falls back to the desktop app, and every call then pops an approval prompt for the user, who is not there.
Sessions that start before the user stores the token, or that dispatch started without passing it, hit this
on every call. Refusing the call with the one-line fix stops the prompts.

THE SETTING. `op_var` in ~/.gnomonkit/token-access.toml: the name of the variable that holds the token
(`gnomonkit tokens op-var NAME`, in a terminal; the name is never a literal in this repository). Unset, this
check is off and nothing is refused.

WHAT IT REFUSES. A shell command that runs `op` (anywhere in a pipeline or nested command line) when the
variable is not in this session's environment and the command does not name the variable itself. Naming it,
as `gnomonkit tokens run --var NAME -- op ...` does, counts as loading it inline. `op --version`, `op --help`
and `op help` never reach the app, so they pass.

THE FIX it names: `gnomonkit tokens run --var NAME -- op <args>`, which injects the variable into that one
command's environment and never prints it; if the project is not allowed that variable it says what the user
runs (`gnomonkit tokens allow ...`). Exit 2 refuses the call; a failure inside this hook lets the call through.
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
try:
    import gk_tokens as T
except Exception:  # noqa: BLE001
    T = None

BLOCK = "op_token"
# `op` as a command word: at the start, or after a separator, a path to it, or a wrapper's quote.
OP_CALL = re.compile(r"(?:^|[;&|(\n`]|\$\(|(?:-c|-command|/c)\s+[\"'])\s*(?:[^\s;&|()\"']*[\\/])?op(?:\.exe)?(?=\s|$)",
                     re.I)
SAFE_ARGS = ("--version", "-v", "--help", "-h", "help", "version")


def _prog() -> str:
    try:
        import gk_grants as G
        return G.gnomonkit_prog()
    except Exception:  # noqa: BLE001
        return "gnomonkit"


def _op_args(cmd: str):
    """The word after each `op` call, or '' at the end."""
    for m in OP_CALL.finditer(cmd):
        rest = cmd[m.end():].lstrip("\"' \t")
        yield rest.split(None, 1)[0].strip("\"'") if rest.split() else ""


def refused(cmd: str, var: str, env=None) -> bool:
    """Whether `cmd` runs `op` in a session that lacks `var` and does not load it inline."""
    env = os.environ if env is None else env
    if env.get(var) or var.lower() in cmd.lower():
        return False
    words = list(_op_args(cmd))
    return bool(words) and any(w.lower() not in SAFE_ARGS for w in words)


def fix(var: str) -> str:
    prog = _prog()
    return ("Run it as `%s tokens run --var %s -- op <args>`: that puts %s into this one command's environment "
            "and never prints it. If it says this project may not read %s, the owner allows it on the board "
            "(Switches: token access, on the phone): file that step with session-dispatch's `dispatch.py "
            "needs-owner --title \"...\"` rather than pasting a command at the user, and don't read the variable "
            "any other way." % (prog, var, var, var))


def message(var: str) -> str:
    text = ("BLOCKED: this `op` call has no %s in this session's environment, so 1Password would fall back to the "
            "desktop app and prompt the user for approval, who is not there. %s" % (var, fix(var)))
    return text + (" " + B.footer(BLOCK) if B else "")


def session_note(var: str) -> str:
    """What the session-start hook tells every session when op_var is set."""
    return ("1Password: this machine keeps the service account token in %s. An `op` call in a session without it "
            "pops an approval prompt for the user, so such calls are refused. Load it inline: %s"
            % (var, fix(var)))


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if payload.get("tool_name") not in ("Bash", "PowerShell") or T is None:
            return 0
        cmd = str((payload.get("tool_input") or {}).get("command") or "")
        if not OP_CALL.search(cmd):
            return 0
        loaded = T.load()
        var = loaded.op_var if loaded.ok else None
        if not var or not refused(cmd, var):
            return 0
        if B:
            B.record(BLOCK, "no-token", payload.get("session_id"), "shell", payload=payload)
        print(message(var), file=sys.stderr)
        return 2
    except Exception:  # noqa: BLE001 - a broken check must not take the shell down
        return 0


if __name__ == "__main__":
    sys.exit(main())
