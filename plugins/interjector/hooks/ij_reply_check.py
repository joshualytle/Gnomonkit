"""Reply check: a turn's final reply that is a report should have been a page.

The skill routers see prompts and tool calls. A reply that is only text makes no tool call, so the
one moment a report-pages reminder would matter, the reply itself, passes unseen. This runs at Stop
on `last_assistant_message` and the turn's own recorded tool calls: a long reply, or one with a
decisions list, in a turn that published no page, is held once with a note pointing at
core:report-pages.

A session asked for unattended or overnight work is the exception: a reply there that ends on a list of
decisions is held instead with a note to carry on with the follow-ups the task already approved, and to
list only the steps that need the user's hands, each with its exact command. Whether a session is
unattended is read from its prompts at UserPromptSubmit (`note_prompt`), the session-dispatch brief a
first prompt names included, and kept as one marker in the session's folder, so its later turns see it.

Plain rules, no model. Calibrate before adding one: a rule run over past final replies should fire
on a few percent of them, and most of what it fires on should be what it names. A rule that fires
on passing mentions holds turns for nothing and gets ignored. GNOMONKIT_REPLY_CHECK=off turns it off.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import ij_store as S

LABEL = "INTERJECTOR (reply check, automatic): "

MIN_LINES = 30            # a reply this long is a report whatever its shape
MIN_DECISION_LINES = 12   # shorter, but with a decisions list of at least three items
FENCED_SHARE = 0.4        # mostly a fenced block (a paste-ready note, a transcript): leave it

_FENCE = re.compile(r"```.*?(```|$)", re.S)
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+", re.M)
_DECISIONS = re.compile(
    r"^\s*(?:#+\s*|\*\*)?(?:for you|your (?:calls|decisions|steps|turn)|decisions?(?: for you)?|owner steps"
    r"|what you need to do|action items)\b", re.I | re.M)
# A turn that called one of these published a page: nothing to say.
_PAGE_TOOL = re.compile(r"^(?:Artifact|mcp__.*Docs__(?:batch|create|update))$")

NOTE = ("This reply reads as a report{why}, and this turn published no page. Load core:report-pages: "
        "publish it from the skill's template.html with the Artifact tool and capabilities {{db: {{}}}}, "
        "answer first, one data-ask section per decision, then reply with the link and the one-line "
        "answer. If it is not a report (text the user asked to see in chat, a paste-ready note), end "
        "the turn as it is.")


# A heading that lists steps only the user can take: those belong in the owner queue, not in the reply.
_OWNER_STEPS = re.compile(r"^\s*(?:#+\s*|\*\*)?(?:owner steps|your steps|what you need to do|for you)\b", re.I | re.M)
QUEUE_NOTE = (" The steps only the user can take do not belong in the reply as a list: file each with "
              "`dispatch.py needs-owner --title \"...\" --command \"...\" --where phone|pc` (core:work-items has the details; "
              "never file a command or script as phone), so "
              "they show in one queue in `dispatch.py list` and `dispatch.py board`, and name the item in the reply.")


# Wording that asks for work done while the user is away. Each alternative needs the ask, not the topic: "the
# overnight build" or "unattended-upgrades" in a task is a subject, not an instruction to work alone.
_UNATTENDED = re.compile(
    r"\b(?:work|run|keep (?:going|working)|carry on|continue|go)\b[^.\n]{0,40}?\b(?:overnight|unattended)\b(?!-)"
    r"|\b(?:i'?m|i am|i'll be|owner(?: is)?)\s+(?:asleep|away|offline|going to bed|in bed)\b"
    r"|\bdon'?t wait (?:for|on) me\b|\bwithout (?:asking|checking (?:in )?with) me\b"
    r"|\bwhile i(?:'?m| am) (?:asleep|away|out|offline)\b", re.I)
# The first prompts session-dispatch gives a session it starts name the brief that holds the whole task.
_BRIEF = re.compile(r"(?:Your task brief is in|A new brief for this session is in) (.+?\.md)\. ")
BRIEF_MAX = 200_000
# A decisions heading, as above, plus the headings an unattended reply ends on when it waits on the user.
_WAITING = re.compile(
    _DECISIONS.pattern + r"|^\s*(?:#+\s*|\*\*)?(?:waiting on (?:you|the owner)|questions? for (?:you|the owner)"
    r"|owner questions|needs? (?:you|the owner))\b", re.I | re.M)
_HEADING = re.compile(r"^\s*(?:#+\s+\S|\*\*[^*\n]+\*\*:?\s*$)", re.M)

KEEP_WORKING_NOTE = (
    "This session was asked to work unattended, and this reply ends on a list of decisions for the user. "
    "Do not stop on them: carry on with the approved follow-ups (the task already approved what it asked "
    "for, so a next step it implies is not a question). List only steps that need the user's hands, each "
    "with the exact command, and file each with `dispatch.py needs-owner --title \"...\" --command \"...\"` "
    "where session-dispatch is installed. A decision the task truly left open, with no default to take, "
    "stays in the reply as one numbered question. If every item is one of those, end the turn as it is.")


def asks_unattended(text: str) -> bool:
    """True if the text asks for work done while the user is away."""
    return bool(text and _UNATTENDED.search(text))


def _brief_text(prompt: str) -> str:
    """The session-dispatch brief a prompt names, if it lies in $GNOMONKIT_HOME/dispatch, else ''."""
    m = _BRIEF.search(prompt or "")
    if not m:
        return ""
    try:
        folder = (S.home().parent / "dispatch").resolve()
        path = Path(m.group(1).strip()).resolve()
        if folder not in path.parents:
            return ""
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(BRIEF_MAX)
    except (OSError, ValueError):
        return ""


def _unattended_marker(sid: str) -> Path:
    return S.session_dir(sid) / "unattended"


def note_prompt(sid: str, prompt: str) -> None:
    """At UserPromptSubmit: mark the session unattended if this prompt, or the brief it names, asks for it."""
    if asks_unattended(prompt) or asks_unattended(_brief_text(prompt)):
        _unattended_marker(sid).write_text("1", encoding="utf-8")


def is_unattended(sid: str) -> bool:
    try:
        return _unattended_marker(sid).exists()
    except OSError:
        return False


def ends_on_decisions(reply: str) -> bool:
    """True if the reply's last section is a decisions list of at least two numbered items."""
    prose = _FENCE.sub("", reply or "")
    last = None
    for last in _WAITING.finditer(prose):
        pass
    if last is None:
        return False
    tail = prose[last.end():]
    tail = tail.split("\n", 1)[1] if "\n" in tail else ""
    return not _HEADING.search(tail) and len(_NUMBERED.findall(tail)) >= 2


def _lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip())


def judge(reply: str) -> str | None:
    """Why the reply reads as a report, or None."""
    if not reply:
        return None
    fenced = sum(len(m.group(0)) for m in _FENCE.finditer(reply))
    if fenced > FENCED_SHARE * len(reply):
        return None
    prose = _FENCE.sub("", reply)
    n = _lines(prose)
    if n >= MIN_LINES:
        return f" ({n} lines)"
    m = _DECISIONS.search(prose)
    if m and n >= MIN_DECISION_LINES and len(_NUMBERED.findall(prose[m.end():])) >= 3:
        return " (a list of decisions for the user)"
    return None


def turn_tools(sid: str, prompt_id: str) -> list:
    """Tools this turn called, from the session's event log."""
    out = []
    try:
        with open(S.session_dir(sid) / "events.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("prompt_id") == prompt_id and ev.get("event") == "PreToolUse":
                    out.append(str(ev.get("tool") or ""))
    except OSError:
        pass
    return out


def _level(block_id: str) -> str:
    try:
        import gk_blocks as B
        return B.level(block_id)
    except Exception:  # noqa: BLE001 - no switches: the check stays on
        return "keep"


def _footer(block_id: str) -> str:
    try:
        import gk_blocks as B
        return " " + B.footer(block_id)
    except Exception:  # noqa: BLE001
        return ""


def check(sid: str, prompt_id: str, reply: str) -> str | None:
    """The hold text for this reply, or None."""
    if os.environ.get("GNOMONKIT_REPLY_CHECK", "").lower() in ("off", "0", "false", "no") or _level("reply_check") == "off":
        return None
    held = _check(sid, prompt_id, reply)
    return held + _footer("reply_check") if held else None


REPEAT_NOTE = ("This reply repeats the previous one: the same waiting list with nothing changed. Say it "
               "once; when nothing is new, end the turn with no message, so the user's phone is not "
               "notified for nothing. Do not schedule a recurring timer to say it again.")
REPEAT_MIN_LINES = 3


def _fingerprint(reply: str) -> str:
    """The reply's words without case, spacing, digits or markdown, so a re-sent list matches itself."""
    import hashlib
    words = re.sub(r"[^a-z0-9]+", " ", _FENCE.sub("", reply or "").lower()).split()
    return hashlib.sha1(" ".join(words).encode("utf-8")).hexdigest()


def repeats_last(sid: str, reply: str) -> bool:
    """True if this waiting-list reply has the same words as the previous reply of the session. Records
    this reply's fingerprint for the next turn either way."""
    prose = _FENCE.sub("", reply or "")
    path = S.session_dir(sid) / "last_reply"
    if _lines(prose) < REPEAT_MIN_LINES or not (_WAITING.search(prose) or re.search(r"\bwaiting\b", prose, re.I)):
        try:
            path.unlink()                    # any other reply ends the run: only back-to-back repeats count
        except OSError:
            pass
        return False
    fp = _fingerprint(reply)
    try:
        same = path.read_text(encoding="utf-8").strip() == fp
    except OSError:
        same = False
    try:
        path.write_text(fp, encoding="utf-8")
    except OSError:
        pass
    return same


def _check(sid: str, prompt_id: str, reply: str) -> str | None:
    if repeats_last(sid, reply):
        return LABEL + REPEAT_NOTE
    if is_unattended(sid) and ends_on_decisions(reply):
        return LABEL + KEEP_WORKING_NOTE
    why = judge(reply)
    if why is None:
        return None
    if any(_PAGE_TOOL.match(t) for t in turn_tools(sid, prompt_id)):
        return None
    return LABEL + NOTE.format(why=why) + (QUEUE_NOTE if _OWNER_STEPS.search(_FENCE.sub("", reply)) else "")
