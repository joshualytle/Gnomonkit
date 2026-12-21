#!/usr/bin/env python3
"""UserPromptSubmit: what the owner types into a retired primary goes to its successor, word for word.

A handoff retires a primary. A background one is stopped, but one the owner has open (a tab, the phone) keeps
running and still takes input, and the owner may type into it out of habit. Before this, the retired session
read the message and had to forward it by hand, at the full price of a context that had already passed its
budget. Now this hook does it, before the model sees anything:

- The session is a retired primary when its roles.json record (dispatch's) has role primary and `retired`.
  Every other session returns at once, after one read of that file: no session list, no output.
- Its successor is the project's newest running primary, the same one `python -m interjector say` redirects a
  retired primary's notes to (a primary retired twice forwards to the newest, not the middle one).
- The prompt goes to the successor's inbox verbatim as a note from the user (it was typed by the owner),
  with one line saying which retired session it was typed into, through the same message-grant check as
  `say` (interjector/relay.py). The prompt is then blocked: the retired session spends no turn on it, and
  the block's reason, which the owner sees, says where the words went and when they are read.
- An idle successor reads an inbox note only at its next step, so for one that is idle (or waiting) the prompt
  is not blocked: the retired session is told to forward it with SendMessage, verbatim, and to answer in one
  line; the owner is told so. Nothing is queued then, so it is never delivered twice.
- No running successor, a refused grant, a session list that could not be read, or any error once the session
  is known to be retired: the prompt goes through untouched, with one line to the session and the owner saying
  it is retired and the words were not forwarded (and why). A failed session list never reads as "no
  successor", so it never suggests starting a second primary.
- Only what the owner typed is forwarded. Text the CLI puts in the prompt slot (a message from another session,
  a task notice, a slash command or its output) passes through untouched, as in any other session.

Never rewrites the owner's words: the note carries the prompt exactly as typed. Fails open: the prompt is never
blocked on an error, and a session that is not a retired primary gets no output. It is the retired_forward block (gk_blocks): GNOMONKIT_RETIRED_FORWARD=off or the profile's
[blocks] retired_forward = "off" turns it off, and the block's reason ends with how to.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

LIST_TIMEOUT_S = 8.0       # the hook's own deadline is 15 s; the session list is the slow part
# Prompt-slot text the owner did not type: another session's message, a task notice, the CLI's own text, a
# slash command (a skill or built-in command typed into the tab is run there, not forwarded as words).
NOT_TYPED = ("<cross-session-message", "<task-notification", "<system-reminder>", "<local-command-", "<command-",
             "/")


def retired_record(session_id: str):
    """(key, record) of this session when dispatch recorded it as a primary a handoff retired, else (None, None)."""
    from interjector import roles as R
    store = R.load()
    for key, rec in store.items():
        if isinstance(rec, dict) and session_id and (key == session_id or rec.get("sessionId") == session_id):
            if rec.get("role") == R.PRIMARY and rec.get("retired") and rec.get("project"):
                return key, rec
            return None, None
    return None, None


def successor(session_id: str, rec: dict, entries) -> dict | None:
    """The session-list entry of the project's newest running primary other than this one, or None."""
    from interjector import roles as R
    live = [e for e in R.open_primaries(entries, R.load(), rec["project"], exclude=[session_id])
            if isinstance(e, dict) and e.get("sessionId") and str(e.get("sessionId")) != session_id]
    live.sort(key=lambda e: e.get("startedAt") or 0, reverse=True)
    return live[0] if live else None


def note_text(prompt: str, old_name: str) -> str:
    return (f"The owner typed this into {old_name}, a primary retired by a handoff, so it was forwarded to you "
            "word for word:\n\n" + prompt)


def _block(reason: str, sid: str = "") -> dict:
    import gk_blocks as B
    B.record("retired_forward", "forward", sid or None, "prompt")
    return {"decision": "block", "reason": reason + " " + B.footer("retired_forward")}


def _context(agent: str, user: str) -> dict:
    return {"systemMessage": user,
            "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": agent}}


def decide(data: dict, entries=None) -> dict | None:
    """The hook's output for one prompt, or None. `entries` (the session list) is fetched only when needed."""
    sid = str(data.get("session_id") or "")
    prompt = data.get("prompt")
    if not sid or not isinstance(prompt, str) or not prompt.strip():
        return None
    if prompt.lstrip().startswith(NOT_TYPED):
        return None
    _key, rec = retired_record(sid)
    if rec is None:
        return None
    old = str(rec.get("name") or sid[:8])
    try:
        return _forward(sid, rec, old, prompt, entries)
    except Exception as e:  # noqa: BLE001 - the prompt goes through, but nobody is left thinking it was forwarded
        why = f"the forward failed ({e.__class__.__name__})"
        return _context(f"GNOMONKIT: this session ({old}) is a retired primary, but {why}, so the owner's message "
                        "was not forwarded. Answer it in one line: say this session is retired and the message was "
                        "not forwarded, and name the error.",
                        f"GNOMONKIT: {old} is retired; {why}, so your message was not forwarded.")


def _forward(sid: str, rec: dict, old: str, prompt: str, entries) -> dict:
    if entries is None:
        from interjector import board as B
        entries, err = B.fetch_agents(timeout=LIST_TIMEOUT_S)
        entries = entries or []
        if not entries and err:
            why = f"the session list could not be read ({str(err)[:200]}), so its successor could not be checked"
            return _context(f"GNOMONKIT: this session ({old}) is a retired primary and {why}; the owner's message "
                            "was not forwarded. Answer it in one line: say this session is retired, the message "
                            "was not forwarded because the successor could not be checked, and that it should go "
                            "to the project's current primary. Do not start a new primary.",
                            f"GNOMONKIT: {old} is retired and {why}; your message was not forwarded.")
    new = successor(sid, rec, entries)
    if new is None:
        why = "its project has no running primary to take them"
        return _context(f"GNOMONKIT: this session ({old}) is a retired primary and {why}, so the owner's message "
                        "was not forwarded. Answer it in one line: say this session is retired, and that a new "
                        "primary for the project has to be started (session-dispatch's `spawn`) to take the work.",
                        f"GNOMONKIT: {old} is retired and {why}; your message was not forwarded.")
    from interjector import board as B
    new_sid, new_name = str(new["sessionId"]), str(new.get("name") or new["sessionId"])[:120]
    state = B._state(new)
    if state in ("idle", "waiting"):
        # An inbox note waits for its next step, which an idle session may never take: SendMessage wakes it.
        return _context(f"GNOMONKIT: this session ({old}) is a retired primary; its successor is {new_name} "
                        f"(session id {new_sid}), which is {state}. Do not act on the owner's message. Forward it "
                        f"word for word with SendMessage to {new_name}, starting with one line: \"The owner typed "
                        f"this into {old}, a primary retired by a handoff:\". Then reply to the owner in one line "
                        f"that it went to {new_name}. Do nothing else.",
                        f"GNOMONKIT: {old} is retired. Claude has been asked to forward your message word for word "
                        f"to {new_name} with SendMessage; if it does not say it did, send it to {new_name} yourself.")
    from interjector import relay
    refused = relay.send(new_sid, note_text(prompt, old), "user", entries=entries,
                         sender_name=old)
    if refused:
        why = str(refused).replace("\n", " ")[:300]
        return _context(f"GNOMONKIT: this session ({old}) is a retired primary; its successor is {new_name}, but "
                        f"forwarding the owner's message there was refused: {why}. Do not work round the refusal. "
                        "Answer in one line: this session is retired, the work continues in "
                        f"{new_name}, and the message was not forwarded because of that refusal.",
                        f"GNOMONKIT: {old} is retired; forwarding your message to {new_name} was refused ({why}).")
    when = "at its next step" if state == "busy" else "when it next runs"
    return _block(f"{old} is retired, so your message was forwarded word for word to {new_name}, which reads it "
                  f"{when}. The work continues there: write to {new_name} from now on.", sid)


def main() -> int:
    try:
        import gk_blocks as B
        if B.level("retired_forward") == "off":
            return 0
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict) or data.get("hook_event_name") not in (None, "UserPromptSubmit"):
            return 0
        out = decide(data)
        if out:
            print(json.dumps(out))
    except Exception:  # noqa: BLE001 - a hook must never break the session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
