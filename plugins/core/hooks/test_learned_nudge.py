#!/usr/bin/env python3
"""Fixtures for learned_nudge: a repeated failure and a product auth/billing question fire; prevention,
how-to requests, code tasks and unrelated chat stay quiet. Every prompt is synthetic."""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import learned_nudge as ln  # noqa: E402

FAILS = []


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


FAILURE_FIRE = [
    "The nightly export failed again, same error as yesterday",
    "It's still failing after your change",
    "That's the second time the deploy job crashed",
    "The build keeps failing on the lint step",
    "Same error again. Can you fix it?",
    "The sync timed out again",
    "It failed twice in a row now",
    "For the third time, the import returns the wrong rows",
    "I reran it, so it failed again",
]
FAILURE_QUIET = [
    "Make sure the export doesn't fail again",
    "Add a retry so it won't fail again when the network drops",
    "Write a test that fails when the input is empty",
    "How do I stop the job from failing again?",
    "The export failed",
    "Run it once more and tell me what you see",
    "Please try again with the smaller file",
    "Handle the error case in `failed again` detection",
    "thanks, that worked",
    "Handle it the same way as the importer does",
    "Give me the same result as before, just faster",
    "Explain how a retry loop with backoff works",
]
PRODUCT_FIRE = [
    "Does the Agent SDK use my subscription or an API key?",
    "Can I run Claude Code on a Claude Max plan from a CI job, or is billing per token?",
    "Is the rate limit for the Claude API shared with my subscription?",
    "Before we adopt this wrapper: how does it authenticate to Claude Code, and is that allowed?",
    "Which counts against usage limits, the Agent SDK or the CLI?",
]
PRODUCT_QUIET = [
    "Add rate limiting to our own API so each key gets 100 requests a minute",
    "How does our billing page compute the subscription total?",
    "Does the Agent SDK support streaming?",
    "Implement login with an API key in auth.py",
    "What is the capital of France?",
    "Fix the traceback in the Claude Code hook script and add a unit test for the subscription check",
    "thanks",
    "Is Claude Code allowed to edit this folder?",
    "Can Claude Code sign in again on the remote box, or is the session gone?",
]

for p in FAILURE_FIRE:
    check("failure fires: " + p[:55], ln.repeated_failure(p))
for p in FAILURE_QUIET:
    check("failure quiet: " + p[:55], not ln.repeated_failure(p))
for p in PRODUCT_FIRE:
    check("product fires: " + p[:55], ln.product_claim(p))
for p in PRODUCT_QUIET:
    check("product quiet: " + p[:55], not ln.product_claim(p))
check("failure note asks for the trace before a fix",
      all(w in ln.FAILURE_NOTE.lower() for w in ("decision trace", "before proposing", "symptom")))
check("product note separates behaviour from policy and says fetch",
      all(w in ln.PRODUCT_NOTE for w in ("fetch", "technical behaviour", "policy", "permitted")))


def run(prompt, **env):
    e = {k: v for k, v in os.environ.items() if k != "GNOMONKIT_LEARNED_NUDGE"}
    e.update(env)
    r = subprocess.run([sys.executable, os.path.join(HERE, "learned_nudge.py")], capture_output=True, text=True,
                       input=json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt}), env=e)
    return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None)


rc, out = run(FAILURE_FIRE[0])
ctx = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")
check("hook emits the failure note as additionalContext", rc == 0 and "decision trace" in ctx)
rc, out = run(PRODUCT_FIRE[0])
ctx = ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")
check("hook emits the product note as additionalContext", rc == 0 and "policy" in ctx)
rc, out = run(FAILURE_QUIET[0])
check("hook is silent on a quiet prompt", rc == 0 and out is None)
rc, out = run(FAILURE_FIRE[0], GNOMONKIT_LEARNED_NUDGE="off")
check("GNOMONKIT_LEARNED_NUDGE=off silences it", rc == 0 and out is None)
r = subprocess.run([sys.executable, os.path.join(HERE, "learned_nudge.py")], capture_output=True, text=True,
                   input="not json")
check("bad input exits 0 silently", r.returncode == 0 and not r.stdout.strip())

print("FAILED: %d" % len(FAILS) if FAILS else "all ok")
sys.exit(1 if FAILS else 0)
