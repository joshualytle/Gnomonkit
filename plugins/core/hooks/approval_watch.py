#!/usr/bin/env python3
"""UserPromptSubmit + Stop: an approval or a deferral given in chat becomes a work item in that turn.

The failure this exists for: the user answers "yes, do that", "later", or "1." to a numbered decision,
the agent carries on, and the decision lives only in chat, a memory file, a handoff or a compaction
summary. None of those are tracking; a later session never sees it, and "everything is done" gets
said while the approved work never started.

  - UserPromptSubmit: when the prompt reads like an approval, a deferral or an answer to a numbered
    decision, add one line telling the agent to file or update the work item in this turn and name
    it in the reply. A reminder only; it never blocks.
  - Stop: when the turn's prompt was a deferral (by definition it outlasts the turn) and the turn
    neither ran a work-item command nor names an item in its last message, ask once for the item
    before the turn ends. `stop_hook_active` lets the second stop through, so it never loops.

Matching is on clauses: the prompt is split at sentence marks, commas and lines, a leading "1." or
"2)" and fillers ("ok", "great", "then") are dropped, and each clause is tested from its start. Text
the user pasted (code, quotes, indented lines) and agent traffic are ignored. Fixtures in
test_approval_watch.py hold prompts that must fire and prompts that must stay quiet.

Settings (docs/PROFILES.md): `work.approval_watch` on | remind | off (default on; remind skips the
Stop check), overridden by GNOMONKIT_APPROVAL_WATCH; `work.approval_phrases` and
`work.deferral_phrases` add phrases of the user's own. Never echoes the prompt, never calls the
network. Any failure exits 0 silently.
"""
from __future__ import annotations

import json
import os
import re
import sys

try:
    import gk_blocks as B
except Exception:  # noqa: BLE001 - no switches: the check stays on
    B = None

MODES = ("on", "remind", "off")
TAIL_BYTES = 512 * 1024
MAX_LINE = 2 * 1024 * 1024

_FENCE = re.compile(r"```.*?(```|$)", re.S)
_QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_PASTED_LINE = re.compile(r"^(?:[ \t]*>|\t|[ ]{2,}).*$", re.M)
# Messages agents and hooks send, not anything the user typed.
_AGENT_TRAFFIC = re.compile(r"^\s*<|another claude session sent a message|\[subagent hand-?back\]|"
                            r"Your task brief is in |A new brief for this session is in ", re.I)

_SPLIT = re.compile(r"[.!?;,\n]+(?:\s+|$)|\s+(?:and then|and|but|then)\s+(?=\S)|\s+-\s+")
_NUMBER = re.compile(r"^\s*(?:\(?\d{1,2}[.):]|\(?[a-h][.)]|[-*•])\s*", re.I)
_FILLER = re.compile(r"^(?:ok(?:ay)?|alright|all right|right|great|good|cool|nice|perfect|thanks|thank you|"
                     r"so|then|and|also|hmm|well|fine|both)\b[\s,:-]*", re.I)

# An approval, tested from the start of a clause.
_APPROVE = re.compile(
    r"^(?:yes|yep|yeah|yup|ya|sure|absolutely|definitely|certainly|of course|please do|please|"
    r"do it|do that|do this|do both|do all|go for it|go ahead|go|approved?|i approve|ship it|sounds good|"
    r"looks good|lgtm|agreed|agree|that works|works for me|let'?s do (?:it|that|this|both)|let'?s go|proceed|"
    r"make it so|green ?light|switch|fine by me|i'?m in|confirmed|confirm)\b", re.I)
# The weak words above ("yes", "sure", "please", "go") only count in a short clause: "yes the file is in
# docs" answers a question, it approves nothing.
_WEAK = re.compile(r"^(?:yes|yep|yeah|yup|ya|sure|please|go|agree|confirm|switch)\b", re.I)
WEAK_MAX_WORDS = 6

# A deferral, tested from the start of a clause.
_DEFER = re.compile(
    r"^(?:later|maybe later|not now|not right now|not yet|not today|not this (?:time|session|week)|"
    r"park|defer(?! to\b)|backlog|shelve|hold off|"
    r"put (?:it|that|this) on hold|on hold|another time|some ?day|tomorrow|next (?:week|time|sprint|session|month)|"
    r"after (?:the|this|that|we|you|it|i|[a-z0-9_-]+ (?:is|are|lands|ships|merges|has))\b|"
    r"let'?s (?:leave|park|revisit|come back to|do) (?:it|that|this)(?: one)? (?:later|for later|another time|"
    r"next (?:week|time|session))|(?:let'?s |we'?ll |we can )?(?:come back to|revisit) (?:it|that|this))\b", re.I)
# A deferral anywhere in the text: the phrasing alone says it is for another time.
_DEFER_ANY = re.compile(
    r"\b(?:do|handle|leave|save|keep|tackle|revisit|pick up|look at|get to) (?:it|that|this|those|these|them)"
    r"(?: one| ones| part)? (?:later|for later|next (?:week|time|sprint|session)|tomorrow|another time)\b|"
    r"\bpark (?:it|that|this|those|them)\b|"
    r"\b(?:put|add) (?:it|that|this|those|them) (?:on|to|in) (?:the |my |our )?(?:backlog|list|to-?do list|todo)\b|"
    r"\b(?:at some point|down the (?:line|road))\b|"
    r"\bremind me (?:to|about)\b", re.I)
# A short prompt that only picks options: "1", "2.", "option 3", "1 and 3", "1, 2".
_PICK = re.compile(r"^\s*(?:option\s+)?\d{1,2}[.):]?(?:\s*(?:,|and|&|\+)\s*(?:option\s+)?\d{1,2}[.):]?)*\s*$", re.I)
_PICK_HEAD = re.compile(r"^\s*(?:option\s+)?\d{1,2}(?:[.):]|\s*$)", re.I)
PICK_MAX_WORDS = 12


def _clean(prompt: str) -> str:
    text = _FENCE.sub(" ", prompt or "")
    return _QUOTED.sub(" ", _INLINE_CODE.sub(" ", _PASTED_LINE.sub(" ", text)))


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def _clauses(text: str) -> list:
    out = []
    for line in text.splitlines():
        line = _NUMBER.sub("", line)
        for part in _SPLIT.split(line):
            part = part.strip()
            for _ in range(3):
                stripped = _FILLER.sub("", part).strip()
                if stripped == part:
                    break
                part = stripped
            if part:
                out.append(part)
    return out


def _phrase_rx(phrases) -> re.Pattern | None:
    words = [re.escape(str(p).strip().lower()) for p in phrases or [] if str(p).strip()]
    return re.compile(r"^(?:%s)\b" % "|".join(words), re.I) if words else None


def classify(prompt: str, extra_approve=(), extra_defer=()) -> str | None:
    """'deferral', 'approval', 'decision' (a numbered pick) or None. A deferral wins: it is the one that
    is certain to outlast the turn."""
    raw = prompt or ""
    if not raw.strip() or _AGENT_TRAFFIC.search(raw[:400]):
        return None
    text = _clean(raw)
    if not text.strip():
        return None
    more_ok, more_later = _phrase_rx(extra_approve), _phrase_rx(extra_defer)
    clauses = _clauses(text)
    if _DEFER_ANY.search(text) or any(_DEFER.match(c) or (more_later and more_later.match(c)) for c in clauses):
        return "deferral"
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) == 1 and _words(text) <= PICK_MAX_WORDS and (_PICK.match(text) or _PICK_HEAD.match(text)):
        return "decision"
    for c in clauses:
        if (more_ok and more_ok.match(c)) or (_APPROVE.match(c) and not (_WEAK.match(c) and _words(c) > WEAK_MAX_WORDS)):
            return "approval"
    return None


# ---- settings ------------------------------------------------------------------------------------
def _profile(key: str):
    try:
        core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if core not in sys.path:
            sys.path.append(core)
        from gnomonkit_cmds import _common
        return _common.checked_profile_value(key)
    except Exception:  # noqa: BLE001 - the profile is optional
        return None


def mode() -> str:
    env = (os.environ.get("GNOMONKIT_APPROVAL_WATCH") or "").strip().lower()
    if env in ("0", "false", "no"):
        env = "off"
    if env in MODES:
        return env
    v = _profile("work.approval_watch")
    return v if v in MODES else "on"


def _phrases(key: str) -> list:
    v = _profile(key)
    return [str(x) for x in v] if isinstance(v, list) else []


# ---- the notes -----------------------------------------------------------------------------------
_TAIL = ("in this turn (`gnomonkit work new|next|note`, or the tracker the project declares) and name the item "
         "in your reply. Memory files, handoffs and compaction summaries are not tracking.")
NOTES = {
    "approval": ("GNOMONKIT: the user just approved something. Unless it is finished before this turn ends, "
                 "file or update its work item " + _TAIL),
    "decision": ("GNOMONKIT: the user just answered a numbered decision. Unless what they picked is finished "
                 "before this turn ends, file or update its work item " + _TAIL),
    "deferral": ("GNOMONKIT: the user just deferred something, so it outlasts this turn: file or update its "
                 "work item " + _TAIL),
}


def note(kind: str) -> str:
    return NOTES[kind]


# ---- Stop: a deferral with no item -------------------------------------------------------------
_WORK_CMD = re.compile(r"\bwork\s+(?:new|note|next|claim|close|state|link)\b|--work\b|--no-work\b|"
                       r"\bgh\s+issue\s+(?:create|comment|edit|reopen)\b", re.I)
_ITEM_TOOL = re.compile(r"issue", re.I)
_ITEM_REF = re.compile(r"(?:\b[\w.-]+/[\w.-]+)?#\d+\b|/issues/\d+\b|\b[A-Z][A-Z0-9]{1,9}-\d+\b")


def _read_tail(path: str) -> list:
    size = os.path.getsize(path)
    start = max(0, size - TAIL_BYTES)
    with open(path, "rb") as fh:
        fh.seek(start)
        chunk = fh.read(size - start)
    lines = chunk.split(b"\n")
    if start > 0:
        lines = lines[1:]
    out = []
    for line in lines:
        line = line.strip()
        if not line or len(line) > MAX_LINE:
            continue
        try:
            entry = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain"):
            out.append(entry)
    return out


def _blocks(entry: dict) -> list:
    msg = entry.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _user_prompt(entry: dict) -> str | None:
    """The text of a prompt the user typed; None for tool results and injected messages."""
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isCompactSummary"):
        return None
    blocks = _blocks(entry)
    if not blocks or any(b.get("type") == "tool_result" for b in blocks):
        return None
    text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str))
    return text.strip() or None


def last_turn(entries: list) -> tuple:
    """(the turn's prompt, [tool_use blocks], [assistant texts]) for the last prompt the user typed."""
    for i in range(len(entries) - 1, -1, -1):
        prompt = _user_prompt(entries[i])
        if prompt is None:
            continue
        tools, texts = [], []
        for e in entries[i + 1:]:
            if e.get("type") != "assistant":
                continue
            for b in _blocks(e):
                if b.get("type") == "tool_use":
                    tools.append(b)
                elif b.get("type") == "text" and isinstance(b.get("text"), str):
                    texts.append(b["text"])
        return prompt, tools, texts
    return None, [], []


def tracked(tools: list, texts: list, last_message: str = "") -> bool:
    """True when the turn ran a work-item command or its last message names an item."""
    for t in tools:
        name = str(t.get("name") or "")
        inp = t.get("input") if isinstance(t.get("input"), dict) else {}
        if _WORK_CMD.search(str(inp.get("command") or "")):
            return True
        if _ITEM_TOOL.search(name) and not name.lower().endswith(("get", "read", "list", "search")):
            return True
    final = last_message or (texts[-1] if texts else "")
    return bool(_ITEM_REF.search(final or ""))


STOP_REASON = ("GNOMONKIT: the user deferred something this turn, and no work item was filed or named. Before "
               "you finish, file it or update its item (`gnomonkit work new \"TITLE\" --goal \"...\" --done-when "
               "\"...\" --next \"...\"`, or `work next|note REF`, or the project's own tracker) and name the item "
               "in your reply. If nothing here outlasts the turn after all, say so in one line and stop.")


def stop_check(data: dict, extra_approve=(), extra_defer=()) -> str | None:
    """The reason to keep the turn going, or None to let it end."""
    if data.get("stop_hook_active"):
        return None
    path = str(data.get("transcript_path") or "")
    if not path or not os.path.isfile(path):
        return None
    prompt, tools, texts = last_turn(_read_tail(path))
    if not prompt or classify(prompt, extra_approve, extra_defer) != "deferral":
        return None
    if tracked(tools, texts, str(data.get("last_assistant_message") or "")):
        return None
    return STOP_REASON + (" " + B.footer("approval_watch") if B else "")


def main() -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict):
            return 0
        m = mode()
        if m == "off":
            return 0
        event = str(data.get("hook_event_name") or "")
        approve, defer = _phrases("work.approval_phrases"), _phrases("work.deferral_phrases")
        if event == "Stop":
            if m != "on":
                return 0
            reason = stop_check(data, approve, defer)
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}))
            return 0
        kind = classify(str(data.get("prompt") or ""), approve, defer)
        if kind:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                     "additionalContext": note(kind)}}))
    except Exception:  # noqa: BLE001 -- a hook must never break the session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
