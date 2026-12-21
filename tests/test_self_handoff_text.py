"""A session at its context budget hands itself off; it never asks the owner to /compact or start a session.

The texts an agent reads at that moment (the session-dispatch and session-close skills, the
token-efficiency skill and its rules reference) must say: hand off yourself with
`handoff ... --retire <your own id>`, never ask the user to compact or to start or open a session, and
that running subs are no reason to wait (the handoff moves them to the new session).
The hook's own text is covered in plugins/core/hooks/test_context_watch.py.
"""
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEXTS = {
    "session-dispatch": "plugins/interjector/skills/session-dispatch/SKILL.md",
    "session-close": "plugins/core/skills/session-close/SKILL.md",
    "token-efficiency": "plugins/core/skills/token-efficiency/SKILL.md",
    "efficiency-rules": "plugins/core/skills/token-efficiency/references/CLAUDE_CODE_EFFICIENCY_RULES.md",
}

# Phrasings that hand the owner the job: asking them to compact, or to start or open a session.
OWNER_ASKS = re.compile(
    r"ask(?:s|ing)? the user to /compact"
    r"|tell the user (?:they|that they) can (?:still )?(?:run )?/compact"
    r"|(?:you|they) can (?:still )?(?:run )?/compact"
    r"|ask(?:s|ing)? the user to (?:start|open) (?:a )?(?:fresh|new)? ?session"
    r"|or (?:to )?start a fresh session (?:with|from) (?:it|the handoff)",
    re.I)


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _flat(text):
    """One line, no backticks or markdown emphasis, with the sentences that forbid an ask removed."""
    flat = re.sub(r"\s+", " ", text.replace("`", "").replace("*", ""))
    return re.sub(r"\bnever\b[^.]*\.", "", flat, flags=re.I)


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_no_text_asks_the_owner_to_compact_or_start_a_session(name):
    hits = OWNER_ASKS.findall(_flat(_read(TEXTS[name])))
    assert not hits, f"{TEXTS[name]} asks the owner to do dispatch's job: {hits}"


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_each_text_says_hand_off_yourself_with_retire_and_never_ask(name):
    flat = re.sub(r"\s+", " ", _read(TEXTS[name]).replace("`", ""))
    assert "--retire <your own id>" in flat
    assert re.search(r"never ask (?:the user to /compact|the user to compact)", flat, re.I)


@pytest.mark.parametrize("name", sorted(TEXTS))
def test_each_text_says_running_subs_are_no_reason_to_wait(name):
    flat = re.sub(r"\s+", " ", _read(TEXTS[name]))
    assert re.search(r"subs are no reason to wait", flat, re.I)
    assert "subs report to its name" not in flat


@pytest.mark.parametrize("bad", [
    "The handoff is written. Run /compact or start a fresh session from the handoff.",
    "Context is full: I'll ask the user to /compact.",
    "Tell the user they can run /compact (1 manual compaction left).",
    "Please ask the user to start a new session with it.",
])
def test_the_guard_catches_the_owner_ask_phrasings(bad):
    assert OWNER_ASKS.search(_flat(bad))


def test_the_guard_lets_the_prohibition_through():
    assert not OWNER_ASKS.search(_flat("Never ask the user to /compact, or to start or open a session."))
