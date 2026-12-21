"""Routine-check timers (#781): a recurring cron or self-wake-up that wakes the model to look for news.

A primary that schedules "check the page every 30 minutes" spends a full model turn, and a phone
notification, on each round that finds nothing. The scripted poll (`dispatch.py poll`) does that
watching without a model, and page answers arrive through the answer queue. A handoff can carry such
a timer from primary to primary when the retiring session's own notes say "re-create the cron".

This module is plain rules, no model:

- `is_routine(prompt)`: whether a timer's prompt is a routine check (polling, "anything new?").
- `timers_in(lines)`: the recurring routine timers a transcript still holds (a CronCreate not later
  deleted, or three or more routine wake-ups in a row).
- `scrub(text)`: a handoff text without the lines that tell the successor to re-create such a timer
  (the primary's brief carries the rule instead: dispatch.py PRIMARY_RULES).

One-off, timed check-ins stay allowed: they are neither recurring nor routine.
"""
from __future__ import annotations

import json
import re

WAKE_REPEATS = 3          # routine ScheduleWakeup calls in a row that count as a loop

_ROUTINE = re.compile(
    r"primary check|anything new|any(?:thing)? (?:new|changed)|nothing new|waiting list"
    r"|routine check|check (?:in )?(?:on )?(?:the )?(?:owner )?(?:page|answers?|queue|poll|board|inbox|status)"
    r"|poll (?:the )?(?:owner )?(?:page|answers?|queue|board|inbox)"
    r"|new (?:answers?|asks?|replies)|status check|keep checking|check for (?:news|updates?|answers?)",
    re.I)
# A handoff line that tells the successor to set a timer up again.
_TIMER_WORD = re.compile(r"\b(?:cron|crontab|CronCreate|ScheduleWakeup|wake-?\s?ups?|recurring (?:check|timer|job|task)"
                         r"|every \d+[- ]?(?:min(?:ute)?s?|h(?:ours?)?)\b)", re.I)
_CREATE_WORD = re.compile(r"\b(?:re-?create|recreate|re-?schedule|re-?arm|re-?register|re-?install|re-?establish"
                          r"|set up|setup|schedule|create)\b", re.I)
_NEGATION = re.compile(r"\b(?:do not|don'?t|never|no longer|instead of|without)\W+(?:\w+\W+){0,2}$", re.I)


# What CronList answers when the session holds no scheduled job.
_NO_JOBS = re.compile(r"\bno\s+(?:scheduled\s+|cron\s+|recurring\s+|active\s+)*(?:jobs?|crons?|tasks?|timers?)\b"
                      r"|\bnothing\s+(?:is\s+)?scheduled\b|\b0\s+(?:scheduled\s+)?jobs?\b|^\s*\[\s*\]\s*$", re.I)


def is_routine(prompt: str) -> bool:
    """True if a timer's prompt reads as a routine check."""
    return bool(prompt and _ROUTINE.search(str(prompt)))


def scrub(text: str) -> tuple[str, list]:
    """(text without the lines that tell a successor to re-create a routine timer, the lines removed). A line
    needs all three: a timer word, a create-again verb and a routine-check wording, so a sentence that merely
    mentions cron stays."""
    kept, dropped = [], []
    for line in (text or "").splitlines():
        verb = _CREATE_WORD.search(line)
        # a negation right before the verb is a rule against the timer ("do not re-create the cron"): it stays
        if verb and _TIMER_WORD.search(line) and _ROUTINE.search(line) \
                and not _NEGATION.search(line[:verb.start()]):
            dropped.append(line.strip())
        else:
            kept.append(line)
    out = "\n".join(kept)
    if text and text.endswith("\n"):
        out += "\n"
    return out, dropped


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
    return ""


def timers_in(lines) -> list:
    """The recurring routine timers a transcript (an iterable of JSON lines) still holds, each
    {"id", "prompt", "kind"}. `id` is what CronDelete takes ("" when the transcript does not show it)."""
    crons: dict = {}          # tool_use id -> {id, prompt, kind, said}
    wakes: list = []
    lists: set = set()        # ids of CronList calls, whose answers say which timers still exist
    for raw in lines:
        if isinstance(raw, bytes):
            if b"Cron" not in raw and b"ScheduleWakeup" not in raw and b'"tool_result"' not in raw \
                    and b'"user"' not in raw:
                continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get("isSidechain"):
            continue
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for c in content:
            if not isinstance(c, dict):
                continue
            kind = c.get("type")
            if kind == "tool_use":
                name, inp = c.get("name"), c.get("input") if isinstance(c.get("input"), dict) else {}
                if name == "CronCreate":
                    prompt = str(inp.get("prompt") or "")
                    recurring = inp.get("recurring")
                    if recurring is not False and is_routine(prompt):
                        crons[str(c.get("id"))] = {"id": "", "prompt": prompt[:200], "kind": "cron"}
                elif name == "CronDelete":
                    gone = str(inp.get("id") or inp.get("cron_id") or "")
                    # By its id, or when the id was never read, by the id appearing in the create's own answer.
                    for k in [k for k, v in crons.items()
                              if gone and (gone in (k, v["id"]) or gone in v.get("said", ""))]:
                        del crons[k]
                elif name == "CronList":
                    lists.add(str(c.get("id")))
                elif name == "ScheduleWakeup":
                    prompt = str(inp.get("prompt") or "")
                    if inp.get("stop"):
                        wakes = []
                    elif is_routine(prompt):
                        wakes.append(prompt[:200])
                    else:
                        wakes = []           # a wake-up for something else ends the run
            elif kind == "tool_result":
                said = _text_of(c.get("content"))
                got = crons.get(str(c.get("tool_use_id")))
                if got is not None and c.get("is_error"):
                    del crons[str(c.get("tool_use_id"))]           # the create failed: no timer exists
                elif got is not None:
                    got["said"] = said
                    if not got["id"]:
                        m = re.search(r"\bid\b[\"':=\s]*([A-Za-z0-9_-]{3,})", said, re.I)
                        got["id"] = m.group(1) if m else ""
                elif str(c.get("tool_use_id")) in lists and not c.get("is_error"):
                    # The session's own job list, read after these were made: what it does not list is gone.
                    empty = _NO_JOBS.search(said) is not None
                    for k in [k for k, v in crons.items()
                              if empty or (v["id"] and v["id"] not in said)]:
                        del crons[k]
    seen, out = set(), []
    for v in crons.values():                   # each remaining cron once: by its id, else by its prompt
        key = v["id"] or v["prompt"]
        if key not in seen:
            seen.add(key)
            out.append({k: v[k] for k in ("id", "prompt", "kind")})
    if len(wakes) >= WAKE_REPEATS:
        out.append({"id": "", "prompt": wakes[-1], "kind": "wakeup"})
    return out


def timers_of_file(path) -> list:
    """`timers_in` over a transcript file; [] when it cannot be read or never names a timer tool."""
    try:
        with open(path, "rb") as fh:
            tail = b""
            while True:                       # a cheap pass first: most transcripts never use a timer tool
                chunk = fh.read(1 << 20)
                if not chunk:
                    return []
                data = tail + chunk
                if b"CronCreate" in data or b"ScheduleWakeup" in data:
                    break
                tail = data[-16:]
            fh.seek(0)
            return timers_in(fh)
    except (OSError, TypeError):
        return []


def finding_text(who: str, project: str, timer: dict) -> str:
    """The health finding for one routine timer: what it is and the command that removes it."""
    what = ("recurring cron" if timer["kind"] == "cron" else "run of self-wake-ups")
    fix = (f"remove it with CronDelete (id {timer['id']})" if timer["kind"] == "cron" and timer["id"]
           else "list it with CronList and remove it with CronDelete" if timer["kind"] == "cron"
           else "stop scheduling them (ScheduleWakeup with stop true)")
    return (f"{project}: {who} holds a {what} for a routine check (\"{timer['prompt'][:80]}\"), a model turn "
            f"each round for nothing new; the scripted poll does this watching, so {fix}")
