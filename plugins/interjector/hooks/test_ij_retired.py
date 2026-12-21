#!/usr/bin/env python3
"""ij_retired: the owner's words typed into a retired primary reach its successor verbatim. Synthetic data only:
a made-up GNOMONKIT_HOME, roles.json and session list; the message grant is stubbed (relay.send), so nothing
outside the temp folder is read or written."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

FAILS = []


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


BASE = tempfile.mkdtemp(prefix="gk-ij-retired-")
HOME = os.path.join(BASE, "gk")
PROJECT = os.path.join(BASE, "demo-project")
os.makedirs(os.path.join(HOME, "dispatch"))
os.makedirs(PROJECT)
os.environ["GNOMONKIT_HOME"] = HOME

OLD, NEW, OTHER = "0ld0ld00-0000-4000-8000-000000000001", "0e100e10-0000-4000-8000-000000000002", \
    "07e707e7-0000-4000-8000-000000000003"


def roles(extra=None):
    store = {OLD: {"role": "primary", "project": PROJECT, "name": "demo-project:main-v1", "sessionId": OLD,
                   "retired": "2026-01-01T00:00:00Z", "retired_by": "handoff"},
             NEW: {"role": "primary", "project": PROJECT, "name": "demo-project:main-v2", "sessionId": NEW,
                   "via": "handoff", "parent_id": OLD},
             OTHER: {"role": "sub", "project": PROJECT, "name": "sub:main-v2/x", "sessionId": OTHER}}
    store.update(extra or {})
    with open(os.path.join(HOME, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
        json.dump(store, fh)


def entries(new_status="busy"):
    rows = [{"id": OLD[:8], "sessionId": OLD, "name": "demo-project:main-v1", "kind": "interactive",
             "status": "idle", "cwd": PROJECT, "startedAt": 1}]
    if new_status:
        rows.append({"id": NEW[:8], "sessionId": NEW, "name": "demo-project:main-v2", "kind": "background",
                     "status": new_status, "cwd": PROJECT, "startedAt": 2})
    return rows


import ij_retired as H  # noqa: E402
from interjector import relay  # noqa: E402

SENT = []
REFUSE = {"why": None}


def fake_send(sid, text, sender="user", kind="comment", entries=None, match=None, sender_name=None):
    if REFUSE["why"]:
        return REFUSE["why"]
    SENT.append({"sid": sid, "text": text, "sender": sender, "kind": kind, "sender_name": sender_name})
    return None


REAL_SEND = relay.send
relay.send = fake_send
PROMPT = "Please also merge the second pull request; keep the 'quotes' and ümlauts as typed.\nLine two."

roles()
out = H.decide({"session_id": NEW, "prompt": "hi"}, entries())
check("a live primary that is not retired: nothing", out is None)
out = H.decide({"session_id": OTHER, "prompt": "hi"}, entries())
check("a sub: nothing", out is None)
out = H.decide({"session_id": "not-recorded", "prompt": "hi"}, entries())
check("a session dispatch never recorded: nothing", out is None)

SENT.clear()
out = H.decide({"session_id": OLD, "prompt": PROMPT}, entries("busy"))
check("retired, successor busy: the prompt is blocked", bool(out) and out.get("decision") == "block")
check("the owner is told where it went", "forwarded word for word to demo-project:main-v2" in (out or {}).get("reason", ""))
check("one note, to the successor", len(SENT) == 1 and SENT[0]["sid"] == NEW and SENT[0]["kind"] == "comment")
check("the note carries the prompt verbatim", bool(SENT) and SENT[0]["text"].endswith("\n\n" + PROMPT))
check("the note says which retired session it was typed into",
      bool(SENT) and "typed this into demo-project:main-v1" in SENT[0]["text"])
check("the note is the owner's (source user), not a peer's", bool(SENT) and SENT[0]["sender"] == "user")

SENT.clear()
out = H.decide({"session_id": OLD, "prompt": PROMPT}, entries("idle"))
check("retired, successor idle: not blocked, nothing queued (no double delivery)",
      bool(out) and "decision" not in out and not SENT)
ctx = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")
check("the retired session is told to SendMessage it verbatim and not act on it",
      "SendMessage to demo-project:main-v2" in ctx and "word for word" in ctx and "Do not act" in ctx)
check("the owner is told it goes to the successor", "demo-project:main-v2" in (out or {}).get("systemMessage", ""))

SENT.clear()
REFUSE["why"] = "refused: no message grant into demo-project"
out = H.decide({"session_id": OLD, "prompt": PROMPT}, entries("busy"))
REFUSE["why"] = None
check("a refused grant: not blocked, nothing sent, the refusal named",
      bool(out) and "decision" not in out and not SENT and "no message grant" in out.get("systemMessage", ""))
check("a refused grant is never worked round", "Do not work round" in
      ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", ""))

out = H.decide({"session_id": OLD, "prompt": PROMPT}, entries(None))
check("no running successor: not blocked, the owner told it was not forwarded",
      bool(out) and "decision" not in out and "not forwarded" in out.get("systemMessage", ""))

roles({"0ld2": {"role": "primary", "project": PROJECT, "name": "demo-project:main-v0", "sessionId": "0ld2",
                "retired": "2025-12-01T00:00:00Z"}})
SENT.clear()
out = H.decide({"session_id": "0ld2", "prompt": "x"}, entries("busy"))
check("retired twice over: forwards to the newest running primary", bool(SENT) and SENT[0]["sid"] == NEW)

out = H.decide({"session_id": OLD, "prompt": "   "}, entries("busy"))
check("an empty prompt: nothing", out is None)

# The session list could not be read: that is not "no successor", and nobody is told to start a primary.
roles()
from interjector import board as BD  # noqa: E402
_real_fetch = BD.fetch_agents
BD.fetch_agents = lambda timeout=None: ([], "claude agents did not answer within 8 s")
SENT.clear()
out = H.decide({"session_id": OLD, "prompt": PROMPT})
BD.fetch_agents = _real_fetch
sm = (out or {}).get("systemMessage", "")
ctx = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")
check("a failed session list: not blocked, nothing sent, the error named",
      bool(out) and "decision" not in out and not SENT and "did not answer within 8 s" in sm)
check("a failed session list never claims there is no successor, nor asks for a new primary",
      "no running primary" not in sm + ctx and "spawn" not in ctx and "Do not start a new primary" in ctx)

# Anything raising once the session is known to be retired: the prompt passes, and both are told.


def boom(*a, **k):
    raise OSError("disk full")


relay.send = boom
out = H.decide({"session_id": OLD, "prompt": PROMPT}, entries("busy"))
relay.send = fake_send
check("an error after the retired check: not blocked, the owner told it was not forwarded (and why)",
      bool(out) and "decision" not in out and "not forwarded" in out.get("systemMessage", "")
      and "OSError" in out.get("systemMessage", ""))

# Text the owner did not type is never forwarded as theirs.
SENT.clear()
for text in ("<cross-session-message from=\"x\">hello</cross-session-message>",
             "<task-notification><task-id>t1</task-id></task-notification>",
             "<system-reminder>x</system-reminder>", "<local-command-stdout>ok</local-command-stdout>",
             "<command-name>/clear</command-name>", "/compact", "  /some-skill do it"):
    out = H.decide({"session_id": OLD, "prompt": text}, entries("busy"))
    check("not typed by the owner, passes untouched: " + text[:30], out is None)
check("none of it reached the successor", not SENT)

# The real note path: only the grant is stubbed; ij_store writes the note into the temp home.
import ij_store as ST  # noqa: E402
relay.send = REAL_SEND
_real_refusal = relay.refusal
relay.refusal = lambda sid, entries=None, once=True: None
out = H.decide({"session_id": OLD, "prompt": PROMPT}, entries("busy"))
relay.refusal = _real_refusal
relay.send = fake_send
notes = ST.pending(NEW, ("comment",))
check("the real path: one inbox note for the successor, and the prompt blocked",
      len(notes) == 1 and (out or {}).get("decision") == "block")
check("the real note is the owner's words, from the user, named after the retired session",
      bool(notes) and notes[0]["text"].endswith("\n\n" + PROMPT) and notes[0]["source"] == "user"
      and notes[0].get("sender_name") == "demo-project:main-v1")


def run_hook(payload, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GNOMONKIT_")}
    e.update({"GNOMONKIT_HOME": HOME}, **env)
    r = subprocess.run([sys.executable, os.path.join(HERE, "ij_retired.py")], input=json.dumps(payload),
                       capture_output=True, text=True, env=e, timeout=60)
    return r.returncode, r.stdout.strip()


code, so = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": NEW, "prompt": "hi"})
check("as a hook: a live primary's prompt passes with no output", code == 0 and so == "")
code, so = run_hook({"hook_event_name": "UserPromptSubmit", "session_id": OLD, "prompt": "hi"},
                    GNOMONKIT_RETIRED_FORWARD="off")
check("as a hook: GNOMONKIT_RETIRED_FORWARD=off turns it off", code == 0 and so == "")
code, so = run_hook("not a dict")
check("as a hook: garbage input fails open", code == 0 and so == "")

hooks = json.load(open(os.path.join(HERE, "hooks.json"), encoding="utf-8"))
ups = [h["command"] for g in hooks["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
check("registered on UserPromptSubmit", any("ij_retired.py" in c for c in ups))

print("FAILED: %d" % len(FAILS) if FAILS else "all passed")
if __name__ == "__main__":
    sys.exit(1 if FAILS else 0)
