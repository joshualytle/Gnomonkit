#!/usr/bin/env python3
"""PreToolUse hook: a command that opens a window is refused unless it goes through the heavy-job queue, while the
user plays a game and, on Windows, whenever the agents' hidden desktop is in use.

WHY. A window that opens or takes focus in the middle of a game (an app test drive, an emulator, a desktop app
run, a headed browser) pulls the player out of it. Through the queue (`gnomonkit queue run`) such a job waits in
line until play ends, or runs hidden by the project's recipe, and background work with no window keeps going.

WHAT IT REFUSES. A Bash or PowerShell command with a segment that opens a window (the launch table in
gnomonkit_cmds/_gamemode.py, the words in `game.window_commands`, or a `match` in the project's
.claude/gnomonkit-hidden-runs.json) and is not started through `queue run`:
  - while game mode is on (manual, the games list, a full-screen foreground app, a launcher; plus the linger);
  - on Windows at any time while the agents' hidden desktop is in use (`queue.hidden_desktop` not off): the
    queue starts the command there, so a window an agent opens never lands on the user's screen.
A command marked hidden (`--headless`, `-WindowStyle Hidden`, the launch table's no-window flags) passes.

FAILURE DIRECTION. Fails open, every way: a broken hook, an unreadable setting, a probe that cannot tell or a
stale state all let the command through. A wrong refusal stops a session's work; a missed one costs one window.
The window words are checked first, so a command that shows no window never waits on the desktop probes.

THE SWITCH. Block `game_mode` (keep, warn or off) on the board's guard switches, or GNOMONKIT_GAME_GUARD=off.
Exit 2 refuses the call.
"""
from __future__ import annotations

import json
import os
import sys

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001
    B = None

BLOCK = "game_mode"
HIDDEN = "hidden desktop"


def _core():
    """The core package's game-mode module, or None."""
    core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if core not in sys.path:
        sys.path.append(core)
    from gnomonkit_cmds import _gamemode
    return _gamemode


def _win(p: str) -> str:
    """A Git Bash, Cygwin or WSL drive path in its Windows form on Windows, through the shared helper (#705)."""
    try:
        import gk_grants as G
        return G.from_msys(p)
    except Exception:  # noqa: BLE001
        return p


def _prog() -> str:
    try:
        import gk_grants as G
        return G.gnomonkit_prog()
    except Exception:  # noqa: BLE001
        return "gnomonkit"


def message(words: str, source: str, prog: str | None = None) -> str:
    """The refusal: why, the route that runs it, what to do meanwhile; the standard footer."""
    prog = prog or _prog()
    if source == HIDDEN:
        text = ("BLOCKED: `%s` opens a window or takes focus, and windows that agents open belong on the agents' "
                "hidden desktop, never on the user's screen. Run it through the heavy-job queue instead: `%s queue "
                "run --window -- <the same command>`, started in the background (a queued wait can outlast a shell "
                "call's time limit). The queue starts it on the hidden desktop in its turn; `%s queue desktop "
                "status` lists what runs there and `%s queue desktop capture` takes pictures of its windows. Put a "
                "hidden flag such as `--headless` on the command where the tool has one."
                % (words, prog, prog, prog))
        return text + (" " + B.footer(BLOCK) if B else "")
    text = ("BLOCKED: game mode is on (%s), and `%s` opens a window or takes focus, which would pull the player "
            "out of the game. Run it through the heavy-job queue instead: `%s queue run --window -- <the same "
            "command>`, started in the background: the wait can outlast a shell call's time limit, and a waiting "
            "job whose shell call is ended is lost. On Windows it runs in its turn on the agents' hidden desktop, "
            "where the player never sees it; elsewhere it waits in line and starts by itself when play ends (or runs "
            "hidden now, when the project's .claude/gnomonkit-hidden-runs.json has a recipe for it and game.window_jobs is hidden). "
            "Work that shows no window is not held: carry on with it meanwhile, and put a hidden flag such as "
            "`--headless` on the command where the tool has one."
            % (source or "on", words, prog))
    return text + (" " + B.footer(BLOCK) if B else "")


def _hidden_wanted() -> bool:
    """Whether agent windows go to the hidden desktop here (Windows, queue.hidden_desktop not off)."""
    core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if core not in sys.path:
        sys.path.append(core)
    from gnomonkit_cmds import _hiddendesk
    return _hiddendesk.wanted()


def check(cmd: str, cwd: str | None = None, G=None, probe=None, now=None, hidden=None):
    """(words, source) when `cmd` is refused now, else None; source is game mode's, or HIDDEN when no game is
    played but agent windows belong on the hidden desktop (`hidden` overrides that reading). Never raises."""
    try:
        G = G or _core()
        cfg = G.settings()
        recs = G.recipes(_win(cwd or os.getcwd()))
        words = G.unqueued_window(cmd, cfg, recs)
        if not words:
            return None
        g = G.evaluate(cfg, probe=probe, now=now)
        if g.get("on"):
            return words, str(g.get("source") or "")
        if hidden is None:
            hidden = _hidden_wanted()
        return (words, HIDDEN) if hidden else None
    except Exception:  # noqa: BLE001 - fails open (see FAILURE DIRECTION)
        return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if payload.get("tool_name") not in ("Bash", "PowerShell"):
            return 0
        lvl = B.level(BLOCK) if B else "keep"
        if lvl == "off":
            return 0
        cmd = str((payload.get("tool_input") or {}).get("command") or "")
        hit = check(cmd, payload.get("cwd"))
        if not hit:
            return 0
        text = message(*hit)
        if lvl == "warn":
            print(B.warn_json(text.replace("BLOCKED", "WARNING (not blocked)", 1)))
            return 0
        if B:
            B.record(BLOCK, "window", payload.get("session_id"), "shell", payload=payload)
        print(text, file=sys.stderr)
        return 2
    except Exception:  # noqa: BLE001 - a broken check must not take the shell down
        return 0


if __name__ == "__main__":
    sys.exit(main())
