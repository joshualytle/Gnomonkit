#!/usr/bin/env python3
"""Calibration fixtures for approval_watch: approvals, deferrals and numbered picks fire; requests,
questions, reassurance and agent traffic stay quiet. Then the hook end to end, and the Stop check on
synthetic transcripts.

Every prompt here is synthetic, written to exercise one phrasing each, with no content taken from anyone's
sessions. Keep a private regression set of your own real phrasings in your overlay. A quiet case is worth
more than a fire case: a reminder on every prompt is noise."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import approval_watch as aw  # noqa: E402

FAILS = []


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


APPROVAL = [
    "yes do that",
    "Yes, do that",
    "go for it",
    "Go ahead.",
    "approved",
    "ok go ahead",
    "Great, go ahead and open the PR",
    "sounds good, ship it",
    "yep",
    "sure",
    "Switch",
    "let's do it",
    "lgtm",
    "Perfect. Do both.",
    "Thanks! Please do.",
]
DECISION = [
    "1",
    "2.",
    "1. Switch",
    "3) keep the current one",
    "option 2",
    "1 and 3",
    "1, 2",
]
DEFERRAL = [
    "later",
    "not now",
    "Not yet, finish the parser first",
    "park it",
    "Let's park that for now",
    "after the release",
    "After we merge the schema change",
    "next week",
    "do that later",
    "leave it for later and fix the test",
    "put it on the backlog",
    "We should add retries at some point",
    "remind me to rotate the key",
    "1. yes\n2. later",
    "hold off on the migration",
    "Let's come back to it",
]
QUIET = [
    "",
    "fix the failing test in the parser",
    "why is the build slow?",
    "Can you add a retry to the upload step?",
    "yes the config file is in the docs folder next to the readme",
    "what does option 2 change in the schema?",
    "The later stages of the pipeline read from the cache",
    "Look at the after-hooks in the CI config",
    "Is it approved by the reviewer yet?",
    "1. Fix the import order in the loader\n2. Add a test for the empty case\n3. Bump the version",
    "Rewrite the go module path in the build file",
    "<task-notification>agent finished, later steps queued</task-notification>",
    "Another Claude session sent a message: go ahead and merge",
    "Your task brief is in /tmp/brief.md. Read it first and work from it",
    "```\nlater: retry\n```",
    "    yes do that  (pasted from the log)",
    'the commit message says "park it for later"',
    "Not sure the switch statement handles the default case",
    "the parking sensor test is flaky",
    "defer to the reviewer on naming",
]

for p in APPROVAL:
    got = aw.classify(p)
    check("approval: %r -> %s" % (p, got), got == "approval")
for p in DECISION:
    got = aw.classify(p)
    check("decision: %r -> %s" % (p, got), got == "decision")
for p in DEFERRAL:
    got = aw.classify(p)
    check("deferral: %r -> %s" % (p, got), got == "deferral")
for p in QUIET:
    got = aw.classify(p)
    check("quiet: %r -> %s" % (p, got), got is None)

# The user's own phrases.
check("own approval phrase fires", aw.classify("Make it happen", extra_approve=["make it happen"]) == "approval")
check("own deferral phrase fires", aw.classify("Icebox this one", extra_defer=["icebox"]) == "deferral")
check("own phrase only from a clause start", aw.classify("we never icebox", extra_defer=["icebox"]) is None)
check("empty own phrases change nothing", aw.classify("fix it", extra_approve=["", "  "]) is None)

# Each note names the command and says memory and handoffs are not tracking.
for kind in ("approval", "decision", "deferral"):
    n = aw.note(kind)
    check("note %s names gnomonkit work" % kind, "gnomonkit work new|next|note" in n)
    check("note %s says memory is not tracking" % kind, "not tracking" in n)


# ---- the hook end to end ---------------------------------------------------------------------
def run(payload, **env):
    e = dict(os.environ)
    e.pop("GNOMONKIT_APPROVAL_WATCH", None)
    e["GNOMONKIT_HOME"] = TMP
    e["HOME"] = e["USERPROFILE"] = TMP
    e.update(env)
    r = subprocess.run([sys.executable, os.path.join(HERE, "approval_watch.py")], capture_output=True, text=True,
                       input=payload if isinstance(payload, str) else json.dumps(payload), env=e)
    return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None)


TMP = tempfile.mkdtemp(prefix="gk-approval-")
ups = {"hook_event_name": "UserPromptSubmit", "prompt": "1. Switch"}
rc, out = run(ups)
ctx = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")
check("prompt: one line of context", rc == 0 and ctx.startswith("GNOMONKIT:") and "\n" not in ctx)
check("prompt: event name", ((out or {}).get("hookSpecificOutput") or {}).get("hookEventName") == "UserPromptSubmit")
check("prompt: never blocks", "decision" not in (out or {}))
check("prompt: the user's words are not echoed", "Switch" not in ctx)
rc, out = run({"hook_event_name": "UserPromptSubmit", "prompt": "fix the parser"})
check("prompt: quiet prompt prints nothing", rc == 0 and out is None)
rc, out = run(ups, GNOMONKIT_APPROVAL_WATCH="off")
check("GNOMONKIT_APPROVAL_WATCH=off turns it off", rc == 0 and out is None)
rc, out = run("not json")
check("garbage input: exit 0, nothing", rc == 0 and out is None)


# ---- Stop: a deferral with no item -----------------------------------------------------------
def transcript(*entries):
    fd, path = tempfile.mkstemp(suffix=".jsonl", dir=TMP)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")
    return path


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}


def assistant(*blocks):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def text(t):
    return {"type": "text", "text": t}


def bash(cmd):
    return {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": cmd}}


def stop(path, **extra):
    return dict({"hook_event_name": "Stop", "transcript_path": path, "stop_hook_active": False}, **extra)


untracked = transcript(user("add retries to the uploader"), assistant(text("Done.")),
                       user("park the cache idea, finish the tests"), assistant(bash("pytest -q")), tool_result(),
                       assistant(text("Tests pass.")))
rc, out = run(stop(untracked))
check("stop: a deferral with no item asks once", rc == 0 and (out or {}).get("decision") == "block"
      and "gnomonkit work new" in (out or {}).get("reason", ""))
rc, out = run(stop(untracked, stop_hook_active=True))
check("stop: the second stop goes through", rc == 0 and out is None)
rc, out = run(stop(untracked), GNOMONKIT_APPROVAL_WATCH="remind")
check("stop: remind mode never checks", rc == 0 and out is None)

filed = transcript(user("later"), assistant(bash('gnomonkit work new "Cache idea" --goal "g" --done-when "d"')),
                   tool_result(), assistant(text("Filed.")))
rc, out = run(stop(filed))
check("stop: a work command in the turn is enough", rc == 0 and out is None)
named = transcript(user("not now"), assistant(text("Parked as example-org/notes#14.")))
rc, out = run(stop(named))
check("stop: naming an item is enough", rc == 0 and out is None)
named_last = transcript(user("not now"), assistant(text("Parked.")))
rc, out = run(stop(named_last, last_assistant_message="Parked as #14."))
check("stop: the payload's last message counts", rc == 0 and out is None)
old_deferral = transcript(user("later"), assistant(text("Filed as #3.")), user("run the tests"),
                          assistant(bash("pytest")), tool_result(), assistant(text("Green.")))
rc, out = run(stop(old_deferral))
check("stop: only this turn's prompt counts", rc == 0 and out is None)
approval = transcript(user("go ahead"), assistant(text("Done.")))
rc, out = run(stop(approval))
check("stop: an approval is a reminder only", rc == 0 and out is None)
rc, out = run(stop(os.path.join(TMP, "missing.jsonl")))
check("stop: a missing transcript lets the turn end", rc == 0 and out is None)

print(f"\n  {len(FAILS)} failed" if FAILS else "\n  all ok")
sys.exit(1 if FAILS else 0)
