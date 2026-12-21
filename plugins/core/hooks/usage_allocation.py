#!/usr/bin/env python3
"""UserPromptSubmit: hold each project to its share of the weekly usage budget.

The user gives projects a share of a weekly budget in ~/.gnomonkit/usage-allocation.toml (`gnomonkit
usage`, in a terminal). For a prompt in a project with a share, this counts the project's use this UTC
ISO week from the transcripts (gk_usage, cached so only new lines are read), or for a budget in percent of
the plan's 7-day limit (unit "plan") reads the plan's own meter where a mod saved a reading and
counts in that 7-day window, falling back to the transcript estimate where there is none, and:

  * from 80% of the share: tells the user and the agent, once per session per week;
  * at 100%: blocks the prompt (exit 2, the reason on stderr, which Claude Code shows the user), unless
    the user lifted the block for this week with `gnomonkit usage lift`.

A prompt in a folder with no share, no allocation file or a file with a problem: nothing, and no
transcript is read. A counting error never blocks: any failure exits 0 with no output. A scan stopped by
its time limit can only under-count, so it can delay a block but never cause one.
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _gk(*args: str) -> str:
    """The full command, as the grants guard writes it: the launcher may not be on PATH."""
    script = os.path.join(os.path.dirname(HERE), "gnomonkit.py")
    return 'python "%s" ' % script + " ".join('"%s"' % a if " " in a else a for a in args)


def _source(state: dict) -> str:
    return {"meter": ", from the plan's meter", "estimate": ", estimated from the transcripts"}.get(
        state.get("source"), "")


def warn_text(alloc, st: dict, state: dict) -> str:
    import gk_usage as U
    return ("GNOMONKIT usage: %s has used %d%% of its weekly share (%s of %s, %g%% of the %s, week %s%s). "
            "New prompts here stop at 100%% until the week ends (%s) or the owner lifts it: on the board's Usage "
            "limits form, on the phone (the orchestrator session makes the same change on the owner's order)."
            % (st["label"], int(st["fraction"] * 100), U.fmt(st["used"], alloc.unit),
               U.fmt(st["cap"], alloc.unit), st["share"], U.budget_text(alloc), state["week"],
               _source(state), U.ends_text(state)))


def block_text(alloc, st: dict, state: dict) -> str:
    import gk_usage as U
    return ("GNOMONKIT usage: %s has used its weekly share: %s of %s (%g%% of the %s, week %s%s). New "
            "prompts in this project are stopped until the week ends (%s). To go on anyway, lift it for this "
            "week or change the share on the board's Usage limits form, on the phone; the orchestrator session "
            "makes the same change on the owner's quoted order (`%s --order \"<the owner's words>\"` for this "
            "week, `%s ... --order ...` for the share), and any other session reports the order to it with "
            "session-dispatch's `say`."
            % (st["label"], U.fmt(st["used"], alloc.unit), U.fmt(st["cap"], alloc.unit), st["share"],
               U.budget_text(alloc), state["week"], _source(state), U.ends_text(state),
               _gk("usage", "lift", st["folder"]), _gk("usage", "allow", st["folder"], "<percent>"))
            + _footer())


def _footer() -> str:
    try:
        import gk_blocks as B
        return " " + B.footer("usage_allocation")
    except Exception:  # noqa: BLE001
        return ""


def decide(payload: dict, now: float | None = None):
    """("block", text), ("warn", text) or None."""
    import gk_usage as U
    now = time.time() if now is None else now
    alloc = U.load()
    if not alloc.ok or alloc.budget <= 0:
        return None
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) and payload.get("cwd") else os.getcwd()
    project = alloc.project_for(cwd)
    if project is None:
        return None
    state = U.refresh(now, alloc=alloc)
    if alloc.unit == "plan" and not state.get("complete"):
        # A plan figure is shared out by each project's part of the dollars counted; a part-read count
        # could give this project too large a part, so it waits for the scan to finish.
        return None
    week = state["week"]
    st = U.status(alloc, project, U.totals(state, alloc).get(project["folder"], 0.0), week)
    if st["state"] == "blocked":
        # The orchestrator's own project is never stopped by its share, or the owner's order to lift or change
        # a share could not reach the session that carries it out (the plan stop line is a separate check).
        try:
            orch = U.orchestrator_project()[0]
        except Exception:  # noqa: BLE001 - no orchestrator readable: the block stands
            orch = ""
        if orch and U._same_project(cwd, orch):
            return None
        return "block", block_text(alloc, st, state)
    if st["state"] == "warn":
        sid = str(payload.get("session_id") or "")
        if sid and sid in state["warned"]:
            return None
        if sid:
            state["warned"].append(sid)
            U.save_state(state)
        return "warn", warn_text(alloc, st, state)
    return None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if not isinstance(payload, dict):
            return 0
        verdict = decide(payload)
    except Exception:  # noqa: BLE001 - a counting error must never block a prompt
        return 0
    if verdict is None:
        return 0
    kind, text = verdict
    if kind == "block":
        try:
            import gk_blocks as B
            B.record("usage_allocation", "share-used", payload.get("session_id"), "prompt")
        except Exception:  # noqa: BLE001
            pass
        print(text, file=sys.stderr)
        return 2
    print(json.dumps({"systemMessage": text,
                      "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
