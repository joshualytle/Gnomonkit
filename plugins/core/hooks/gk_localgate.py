#!/usr/bin/env python3
"""One gate in front of every local-model call Gnomonkit ships: while game mode is on, none reaches this machine's GPU.

A local model server loads a model into video memory as soon as it is asked. During play that is the one thing the
GPU must not do: a model loaded beside a game at full load competes for the same video memory and can make the
game stutter, and unloading it can wait behind a running request. Every shipped path that asks a local model
(the poll's wake digest and summary, the orchestrator's situation and decision judges, the release-review
summary, the release check's scorer in scripts/release_triage.py)
asks this module first (tests/test_game_mode_gpu.py fails on a model request or local-agent command that does not):

    ok, line = gk_localgate.allowed()   # ok False: do not call; `line` says why in plain words

What a held call does is the setting `game.local_models` (GNOMONKIT_GAME_LOCAL_MODELS):

  skip  (default)  the call is not made; the line says why, so the caller can show it;
  cpu              an Ollama-style request carries `num_gpu: 0` (no layers on the GPU), via `gpu_options()`. A caller
                   that cannot pass that (an external command) uses `skipped()`, which holds in both modes.

Game mode is read from the state file core's memory watch keeps (ram/game-state.json), the way every reader without
the probes does. A state that cannot be read, a probe error, or a record older than STATE_MAX_AGE_S (its writer is not
running) is no reading: the call goes ahead, as game mode itself fails toward "not playing".

`allowed()` and `skipped()` also hold a call while a burst of session starts settles (gk_startpace.burst: several
sessions dispatch started in the last minutes), in both modes: a model load takes several GB of memory at once.

Standard library only; the interjector carries a byte-identical copy (a test keeps them identical).
"""
from __future__ import annotations

import json
import os
import time

STATE_MAX_AGE_S = 15 * 60
MODES = ("skip", "cpu")


def _home(home=None) -> str:
    return home or os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")


def reading(home=None, now: float | None = None) -> dict | None:
    """The game-mode record when it can be trusted, else None. GNOMONKIT_LOCAL_GATE=off (the test suite sets it, so
    no test reads this machine's real state) reads nothing."""
    if (os.environ.get("GNOMONKIT_LOCAL_GATE") or "").strip().lower() in ("off", "0", "false", "no"):
        return None
    try:
        with open(os.path.join(_home(home), "ram", "game-state.json"), encoding="utf-8-sig") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("error"):
        return None
    try:
        age = (time.time() if now is None else now) - float(rec.get("time"))
    except (TypeError, ValueError):
        return None
    return rec if age <= STATE_MAX_AGE_S else None


def mode() -> str:
    """`game.local_models`: the environment, else the personal profile's [game] table, else skip."""
    raw = (os.environ.get("GNOMONKIT_GAME_LOCAL_MODELS") or "").strip().lower()
    if not raw:
        try:
            import gk_ghpace
            import tomllib
            with open(gk_ghpace.profile_path(), "rb") as fh:
                v = (tomllib.load(fh).get("game") or {}).get("local_models")
            raw = v.strip().lower() if isinstance(v, str) else ""
        except Exception:  # noqa: BLE001 - no profile, no tomllib, a broken file: the default stands
            raw = ""
    return raw if raw in MODES else "skip"


def hold(home=None, now: float | None = None, what: str = "a local model call") -> dict | None:
    """None when a local-model call may go ahead; while game mode is on, {"on", "source", "mode", "line"}."""
    rec = reading(home, now)
    if not rec or not rec.get("on"):
        return None
    m = mode()
    source = str(rec.get("source") or "play")
    action = "it runs on the CPU only" if m == "cpu" else "it is skipped until play ends"
    return {"on": True, "source": source, "mode": m,
            "line": f"game mode is on ({source}): {what} stays off this machine's GPU; {action} "
                    "(`game.local_models` changes this)"}


def start_burst(home=None, now: float | None = None, what: str = "a local model call") -> str | None:
    """The plain line while a burst of session starts settles (hooks/gk_startpace.py), else None. A model load takes
    several GB of memory at once whichever device it runs on, so this holds in both modes. Unreadable: no hold."""
    try:
        import gk_startpace
        line = gk_startpace.burst(home, now)
    except Exception:  # noqa: BLE001 - no pacing module or log: the call goes ahead, as before
        return None
    return f"{line}; {what} waits until they settle (`start_burst_count` changes this)" if line else None


def skipped(home=None, now: float | None = None, what: str = "a local model call") -> str | None:
    """The plain line when the call must not be made at all, in either mode, else None. For callers that cannot run
    on the CPU only: an external command, whose GPU use this module cannot limit."""
    h = hold(home, now, what)
    return h["line"] if h else start_burst(home, now, what)


def allowed(home=None, now: float | None = None, what: str = "a local model call") -> tuple:
    """(ok, line): ok False when the call must be skipped (game mode on and mode skip, or a burst of session starts
    settling), with the plain line; ok True otherwise (the caller adds gpu_options() to its request)."""
    h = hold(home, now, what)
    if h and h["mode"] == "skip":
        return False, h["line"]
    line = start_burst(home, now, what)
    if line:
        return False, line
    return True, ""


def gpu_options(options: dict | None = None, home=None, now: float | None = None) -> dict:
    """Ollama-style request options with no GPU layers while game mode is on and `game.local_models` is cpu;
    otherwise the options as given."""
    out = dict(options or {})
    h = hold(home, now)
    if h and h["mode"] == "cpu":
        out["num_gpu"] = 0
    return out
