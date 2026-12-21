#!/usr/bin/env python3
"""Standalone tests for ij_answers (run directly; exits non-zero on any failure). Synthetic data only."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

FAILS = []
HOME = tempfile.mkdtemp(prefix="ij-answers-")
os.environ["GNOMONKIT_HOME"] = HOME
SID = "sessdddd-4444"


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


def run_hook(event, sid):
    p = subprocess.run([sys.executable, os.path.join(HERE, "ij_answers.py")], capture_output=True, text=True,
                       input=json.dumps({"hook_event_name": event, "session_id": sid}),
                       env=dict(os.environ, GNOMONKIT_HOME=HOME), timeout=30)
    return p.returncode, p.stdout.strip()


from interjector import answers as A  # noqa: E402

rc, out = run_hook("SessionStart", SID)
check("no queue, no output", rc == 0 and out == "")

rec = {"id": "ans-d1", "to": SID, "item": "acme/x#1", "answer": "a-secret-looking-answer", "at": "2026-01-01T00:00:00Z",
       "urgency": "normal", "after": "", "from": "board", "batch": "", "state": "queued",
       "state_at": "2026-01-01T00:00:00Z", "result": "", "by": "board", "proof": None}
KEY = "hook-" + "k" * 6 + "-" + "z" * 14                       # a synthetic board token, built from fragments
os.makedirs(os.path.join(HOME, "interjector"), exist_ok=True)
with open(os.path.join(HOME, "interjector", "board_token"), "w", encoding="utf-8") as fh:
    fh.write(KEY)
rec["proof"] = A.make_proof(rec, KEY)
note = dict(rec, id="n-note1", proof=None, **{"from": "session x"})
A.queue_path(SID).parent.mkdir(parents=True, exist_ok=True)

A._write(A.queue_path(SID), {"v": 1, "records": [note]})
rc, out = run_hook("UserPromptSubmit", SID)
ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
check("a lone unproven note is never announced as from the owner",
      "from the owner" not in ctx and "unproven note" in ctx and "not the user's input" in ctx)

A._write(A.queue_path(SID), {"v": 1, "records": [rec, note]})
rc, out = run_hook("UserPromptSubmit", SID)
ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
check("a mixed queue counts only the proven one as from the owner",
      "1 answer from the owner" in ctx and "1 more unproven note" in ctx)

A._write(A.queue_path(SID), {"v": 1, "records": [rec]})
rc, out = run_hook("UserPromptSubmit", SID)
ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
check("an open answer is reminded of by count and file", "1 answer" in ctx and str(A.queue_path(SID)) in ctx)
check("the answer's text is never in the reminder", "a-secret-looking-answer" not in ctx)
check("a prompt does not move the record", A.read(SID)["records"][0]["state"] == "queued")

rc, out = run_hook("SessionStart", SID)
check("start marks the queue delivered", A.read(SID)["records"][0]["state"] == "delivered")

rc, out = run_hook("Stop", SID)
check("other events are ignored", rc == 0 and out == "")

A.queue_path(SID).write_text("{broken", encoding="utf-8")
rc, out = run_hook("UserPromptSubmit", SID)
check("a broken queue is said to be unusable, fail-closed", "can't be used" in out and rc == 0)

rc, out = subprocess.run([sys.executable, os.path.join(HERE, "ij_answers.py")], capture_output=True, text=True,
                         input="not json", timeout=30).returncode, ""
check("bad input fails open", rc == 0)

if FAILS:
    print("FAILED: " + ", ".join(FAILS))
    sys.exit(1)
print("all ok")
