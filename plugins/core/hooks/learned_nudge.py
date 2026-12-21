#!/usr/bin/env python3
"""UserPromptSubmit: two learned triggers that a prompt phrase can see.

1. A SECOND IDENTICAL FAILURE. When the prompt says a run failed the same way again ("failed again", "same
   error", "still failing", "second time"), the note says to read the recorded decision trace (the
   reasoning, the order of plans, what was dropped and what ran) and state the cause with evidence BEFORE
   proposing or shipping a fix. A tally of failures is a symptom, not a diagnosis. Skill: core:verify-before-asserting.

2. A PRODUCT CLAIM. When the prompt asks how a Claude product authenticates or bills (Agent SDK or CLI,
   subscription or API key, rate limits) while evaluating a tool, the note says to fetch the current docs
   page first and to state the technical behaviour and the policy separately: what works is not the same
   as what is permitted. Skill: core:verify-before-asserting.

Both stay quiet for code in backticks, fenced blocks and quoted text, for a repeat that is being prevented
("so it doesn't fail again"), and for a product name with no auth or billing topic (or the other way
round). Fixtures in test_learned_nudge.py hold synthetic prompts that must fire and ones that must not.

Never blocks, never echoes the prompt back, never calls the network. GNOMONKIT_LEARNED_NUDGE=off turns it
off. Any failure exits 0 silently.
"""
from __future__ import annotations

import json
import os
import re
import sys

_FENCE = re.compile(r"```.*?(```|$)", re.S)
_INLINE = re.compile(r"`[^`\n]*`")
_QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”")

# ---- 1. the same failure again ------------------------------------------------------------------------
_FAIL = r"(fail(s|ed|ing|ure)?|broke(n)?|crash(es|ed|ing)?|error(s|ed|ing)?|timed? out|hung|stalled|wrong)"
_REPEAT = re.compile(
    r"\b" + _FAIL + r" (the same way )?(again|twice|a second time|once more)\b|"
    r"\b(again|twice) " + _FAIL + r"\b|"
    r"\bsame (error|failure|problem|bug|issue|crash|exception)( again)?\b|"
    r"\bstill (" + _FAIL + r"|not working|doesn'?t work|broken)\b|"
    r"\bfor the (second|third|fourth) time\b|\bsecond time (it|this|that|the)\b|"
    r"\bkeeps? (failing|breaking|crashing|erroring|timing out|hanging)\b|"
    r"\b(fails|failed|broke) (the )?(same|identically)\b", re.I)
# a repeat the speaker wants to PREVENT is a request, not a report
_PREVENT = re.compile(
    r"\b(so that|make sure|ensure|to (make sure|ensure)|prevent|avoid|stop|won'?t|doesn'?t|don'?t|never|"
    r"in case|if) (\w+ ){0,4}$", re.I)
# a question about the idea in general, or a how-to
_GENERAL = re.compile(r"^\s*(how (do|can|should) (i|we)|what is|why do|explain|write|add|create|make)\b", re.I)

# ---- 2. how a Claude product authenticates or bills ------------------------------------------------------
_PRODUCT = re.compile(
    r"\b(agent sdk|claude code|claude api|anthropic api|claude (pro|max|team|enterprise)|"
    r"claude (subscription|plan)|claude cli|anthropic sdk|claude sdk)\b", re.I)
_TOPIC = re.compile(
    r"\b(subscription|api[- ]keys?|bill(ed|ing)?|rate[- ]?limits?|usage limits?|pricing|oauth|"
    r"authenticat\w*|credits?|quota|per[- ]token|metered|terms of service)\b", re.I)
_ASK = re.compile(
    r"\?|\b(does|do|can|could|will|would|is|are|should|whether|which|how (does|do|is|are|would))\b", re.I)
_TASK = re.compile(
    r"\b(implement|refactor|write (a|the)|add (a|the)|fix (the|a)|unit tests?|stack ?trace|traceback|"
    r"pull request|commit)\b|\.(py|js|ts|tsx|go|rs|java|sh|ya?ml|toml)\b", re.I)


def _clean(prompt: str) -> str:
    return _QUOTED.sub(" ", _INLINE.sub(" ", _FENCE.sub(" ", prompt or "")))


def repeated_failure(prompt: str) -> bool:
    text = _clean(prompt)
    for m in _REPEAT.finditer(text):
        before = text[max(0, m.start() - 40):m.start()]
        if _PREVENT.search(before):
            continue
        if _GENERAL.search(text[:m.start()]) and re.search(r"\b(how|write|add|create|make)\b", before, re.I):
            continue
        return True
    return False


def product_claim(prompt: str) -> bool:
    text = _clean(prompt)
    if not (_PRODUCT.search(text) and _TOPIC.search(text) and _ASK.search(text)):
        return False
    return not _TASK.search(text)


FAILURE_NOTE = ("GNOMONKIT: this reads like the same failure a second time. Before proposing or shipping a "
                "fix, read the recorded decision trace of the failing run (its reasoning, the order of plans, "
                "what was dropped and what ran) and state the cause with the evidence you read. A count of "
                "failures is a symptom, not a diagnosis. Follow the core:verify-before-asserting section "
                "'A second identical failure is diagnosed from its trace'. If no trace was recorded, say so "
                "and add the recording first.")
PRODUCT_NOTE = ("GNOMONKIT: this asks how a Claude product authenticates or bills. Before answering, fetch the "
                "current documentation page for it (do not answer from memory: plans, limits and terms change). "
                "Then give two separate statements: the technical behaviour (what the product does when run "
                "this way) and the policy (what the terms permit). That something works is not evidence that it "
                "is permitted. Say plainly what you could not confirm. Follow core:verify-before-asserting, "
                "'Vendor products: what works is not what is permitted'.")


def _off() -> bool:
    return os.environ.get("GNOMONKIT_LEARNED_NUDGE", "").strip().lower() in ("0", "off", "false", "no")


def notes(prompt: str) -> list:
    out = []
    if repeated_failure(prompt):
        out.append(FAILURE_NOTE)
    if product_claim(prompt):
        out.append(PRODUCT_NOTE)
    return out


def main() -> int:
    try:
        if _off():
            return 0
        data = json.loads(sys.stdin.read() or "{}")
        prompt = str(data.get("prompt") or "") if isinstance(data, dict) else ""
        found = notes(prompt)
        if not found:
            return 0
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": "\n".join(found)}}))
    except Exception:  # noqa: BLE001 -- a hook must never break the session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
