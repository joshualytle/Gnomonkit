"""History search and question detection for predict-then-confirm.

search(query): runs the user's configured history command (GNOMONKIT_HISTORY_SEARCH, a JSON list
argv; the query is appended). Returns None when nothing is configured, "" when it found nothing or
failed or timed out, otherwise its output trimmed. search_status(query) is the same search with a
failure kept apart: (output, None) when the run worked, ("", reason) when the source timed out, could
not start or exited non-zero (exit 1 with nothing on stderr is grep's "no match", not a failure). Any history store works: MemPalace, claude-mem,
a grep over notes. With GNOMONKIT_HISTORY_SEARCH unset, Gnomonkit core's own local history is used
when it has written its discovery file ($GNOMONKIT_HOME/history/search.json, {"argv": [...]}).
GNOMONKIT_HISTORY_SEARCH=off turns history search off, the discovery file included. Core's search
opens its index read-only (it never waits on an index run) and stops its own query after 2 s
(--budget in that argv); it is killed after CORE_TIMEOUT_S, a configured command after TIMEOUT_S.

term_asked(question): the name or term a question asks the meaning of ("What does X stand for?"),
or None. That term alone is the better query: the turn's task around it buries it.

asks_user(message): the question a reply ends by asking the user, or None. Questions inside code
blocks and quoted lines don't count; neither does a rhetorical question answered in the same reply, a
list of things the user still has to do, or a go-ahead line ('Reply "go" and I'll start it').

without_agent_traffic(found): the search output minus results that are agents talking to each other
(sub-agent hand-backs, cross-session messages, hook feedback echoes), which never hold the user's answer.
"""
from __future__ import annotations

import json
import os
import re
import subprocess

# A hook's children must never open a console window on Windows (a detached parent has none to share).
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

TIMEOUT_S = 10            # a configured command (GNOMONKIT_HISTORY_SEARCH) is killed after this long
CORE_TIMEOUT_S = 5        # core's own search: its argv stops the query at 2 s; this covers start-up too
MAX_CHARS = 2000
_FENCE = re.compile(r"```.*?(```|$)", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"\bhttps?://\S+")
_SENTENCE = re.compile(r"[^.!?\n]*\?")
# A question to the user addresses them. "Why did it fail?" answered in the same reply does not.
_ADDRESSED = re.compile(r"(?i)\b(you|your|should i|shall i|can i|may i|do i|want me|would you|could you|"
                        r"which|prefer|okay to|ok to)\b")
# A last paragraph that waits on the user without a question mark, or offers to redo a choice Claude
# made on its own ("If you'd rather ..., I can rename it"): a silent assumption history may settle.
_HANDOFF = re.compile(r"(?i)\b(tell me|once you|waiting (on|for) you to (pick|choose|decide|name)|"
                      r"i (also )?need (you|your|to know)|unless you|if you'?d rather|if you prefer|"
                      r"if you want (a |it |something )?(different|other))\b")
# Closers that end plenty of finished answers ("Let me know if anything else comes up", "I'll confirm
# once CI passes"), and status lines listing what the user still has to do ("Waiting on you: 1. Merge
# the PR."; "The items waiting on you still stand."): a hand-off only when the reply also asks the user
# something. A to-do list is not a question history could answer.
_HANDOFF_WEAK = re.compile(r"(?i)\b(let me know|once i have|confirm|waiting (on|for) you)\b")
# A go-ahead sentence ('Reply "go" and I'll start it.'): the answer it waits for is a yes, not a fact
# in history. Only a quoted word or a bare go-word counts: "Reply with the region" asks for a fact.
_GO_AHEAD = re.compile(r"(?i)[^.!?\n]*\b(reply|say|type|respond|answer)( with)? "
                       r"(\"[^\"\n]{1,20}\"|'[^'\n]{1,20}'|“[^”\n]{1,20}”|`[^`\n]{1,20}`|"
                       r"(go|yes|ok|okay|proceed|continue)\b)[^.!?\n]*[.!]?")
MAX_QUERY = 600
# Words too common to show a past snippet is about the same thing as the question.
_COMMON = frozenset(
    "about after also been before being both could does done each even from have here into just like make "
    "more most much need next only other over same should some such than that their them then there these "
    "they this those very want were what when where which while will with would your question confirm".split())


def _discovered() -> list | None:
    """The argv in core's search.json, when the file is there and the script it names still is."""
    if (os.environ.get("GNOMONKIT_HISTORY") or "").strip().lower() in ("off", "0", "false", "no"):
        return None
    home = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    try:
        with open(os.path.join(home, "history", "search.json"), encoding="utf-8") as fh:
            argv = json.load(fh).get("argv")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return None
    if any(a.endswith(".py") and not os.path.isfile(a) for a in argv):
        return None                        # core moved or was removed since it wrote the file
    return argv


def search_argv() -> list | None:
    """The history command to run, or None when there is none (or it is turned off)."""
    raw = os.environ.get("GNOMONKIT_HISTORY_SEARCH", "")
    if raw.strip().lower() == "off":
        return None
    if not raw:
        return _discovered()
    try:
        argv = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return None
    return argv


def search(query: str) -> str | None:
    return search_status(query)[0]


def _first_line(text: str, limit: int = 120) -> str:
    for ln in (text or "").splitlines():
        if ln.strip():
            return ln.strip()[:limit]
    return ""


def search_status(query: str) -> tuple[str | None, str | None]:
    """(output, failure reason). Output is None when no source is configured, as in search()."""
    argv = search_argv()
    if argv is None:
        return None, None
    timeout = TIMEOUT_S if os.environ.get("GNOMONKIT_HISTORY_SEARCH") else CORE_TIMEOUT_S
    if argv[0].lower().endswith((".bat", ".cmd")):
        # cmd.exe re-parses a batch file's arguments, so a model-written question could run commands
        # (the BatBadBut class). Point GNOMONKIT_HISTORY_SEARCH at the interpreter and script instead.
        return None, None
    query = query.lstrip("-").strip()      # never let the question be parsed as an option
    try:
        r = subprocess.run(argv + [query], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return "", f"timed out after {timeout} s"
    except OSError as e:
        return "", f"could not start ({e.strerror or type(e).__name__})"
    err = _first_line(r.stderr)
    if r.returncode and not (r.returncode == 1 and not err):
        return "", f"exit {r.returncode}" + (f": {err}" if err else "")
    return (r.stdout or "").strip()[:MAX_CHARS], None


# "What does X mean / stand for?" always asks about a name. "What is X?" and "Who is X?" do only when X
# looks like one: a single word holding a capital, digit, dot, dash or underscore, or a quoted phrase.
# Anything wider ("What is the best order?") is a real question and keeps the task around it.
_TERM_WORD = r"[A-Za-z0-9][\w.+#-]*"
_TERM_MEANS = re.compile(rf"(?i)\bwhat (?:does|do) ((?:{_TERM_WORD} ){{0,2}}{_TERM_WORD}) "
                         r"(?:mean|stand for|refer to)\b")
_TERM_IS = re.compile(r"\b(?:[Ww]hat|[Ww]ho)(?: is|'s| are) (?:an? |the )?"
                      rf"(\"[^\"\n]{{1,40}}\"|'[^'\n]{{1,40}}'|{_TERM_WORD})\s*\?")
_NAME_LIKE = re.compile(r"[A-Z0-9._+#-]")
_NOT_TERMS = frozenset("it this that these those they them he she you we i one "
                       "my your our his her its their".split())
_ARTICLES = ("the", "a", "an")


def _means_term(phrase: str) -> str | None:
    """X in "what does X mean": not a pronoun ("what does that mean"), and after an article only a
    name-like word ("the TTL setting", not "the error": that one needs the task to make sense)."""
    words = phrase.rstrip(".").split()
    if words[0].lower() in _NOT_TERMS:
        return None
    if words[0].lower() in _ARTICLES:
        words = words[1:]
        if not words or not _NAME_LIKE.search(" ".join(words)):
            return None
    return " ".join(words)


def term_asked(question: str) -> str | None:
    """The name or term the question asks the meaning of, or None."""
    text = (question or "").replace("\u2019", "'")
    m = _TERM_MEANS.search(text)
    if m:
        return _means_term(m.group(1))
    m = _TERM_IS.search(text)
    if not m:
        return None
    term = m.group(1)
    if term[0] in "\"'":
        return term[1:-1].strip() or None
    term = term.rstrip(".")
    if term.lower() in _NOT_TERMS or not _NAME_LIKE.search(term):
        return None
    return term


def _questions(text: str) -> list[str]:
    return [q.strip(" *_-:\t") for q in _SENTENCE.findall(text) if q.strip(" *_-:\t") not in ("", "?")]


def asks_user(message: str) -> str | None:
    """The reply's questions to the user, joined, when the reply hands the turn back to them.

    A reply hands off when its last paragraph asks an addressed question or says it is waiting
    ("tell me", "unless you"). Real replies often list their questions earlier and end with that
    instruction, so once a hand-off is seen every question in the reply is searched, not just the last.
    A common closer ("let me know", "once I have") counts only when the reply asks the user something."""
    text = _URL.sub(" ", _INLINE_CODE.sub(" ", _GO_AHEAD.sub(" ", _FENCE.sub("", message or ""))))
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    paragraphs = [p.strip() for p in "\n".join(lines).split("\n\n") if p.strip()]
    if not paragraphs:
        return None
    last = paragraphs[-1]
    asked = [q for p in paragraphs for q in _questions(p)]
    addressed_last = [q for q in _questions(last) if _ADDRESSED.search(q)]
    weak = _HANDOFF_WEAK.search(last) and any(_ADDRESSED.search(q) for q in asked)
    if not addressed_last and not _HANDOFF.search(last) and not weak:
        return None
    joined = " ".join(asked) if asked else re.sub(r"\s+", " ", last)
    return joined[:MAX_QUERY] or None


# Past text that agents sent each other, not anything the user said: a sub-agent's hand-back, a message
# from another session, a background task's notice, or a hook's own feedback (this hook's included)
# echoed back into the transcript. It can share every word with a question and still settle nothing.
_AGENT_TRAFFIC = re.compile(r"(?i:another claude session sent a message|\[subagent hand-?back\]|"
                            r"<cross-session-message|<task-notification|stop hook feedback)|INTERJECTOR \(")
# Sources number their results at the start of a line ("[1] ..."), as core's search and MemPalace do;
# each result runs to the next number. Lines before the first number are a header.
_RESULT_START = re.compile(r"(?m)^\[\d+\][ \t]")


def without_agent_traffic(found: str) -> str:
    """The search output with every result that is agent-to-agent traffic dropped; "" when none is left.
    Numbered output is judged result by result (the header stays when any result does); output with no
    numbers, such as a grep, line by line."""
    if not found:
        return found or ""
    starts = [m.start() for m in _RESULT_START.finditer(found)]
    if not starts:
        kept = [ln for ln in found.splitlines() if not _AGENT_TRAFFIC.search(ln)]
        return "\n".join(kept).strip() if any(ln.strip() for ln in kept) else ""
    head = found[:starts[0]]
    results = [found[a:b] for a, b in zip(starts, starts[1:] + [len(found)])]
    kept = [r for r in results if not _AGENT_TRAFFIC.search(r)]
    return (head + "".join(kept)).strip() if kept else ""


def _words(text: str) -> set:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9_-]{3,}", (text or "").lower()) if w not in _COMMON}


def relevant(question: str, found: str, task: str = "") -> bool:
    """Whether a search result is about the question, not only the turn's task. The search query is
    the task and the question together, so a result can match on the task's words alone: a past snippet
    about the same project that settles nothing. Backends rank differently and some print no score, so
    this reads the text: the result must hold at least one of the question's own distinctive words.
    (Not more: an answer rarely repeats its question.) A vague question ("What should it be called?")
    names too little of its own, so the task's words join it and the result must share two of them (or
    the one there is); a question and task with no distinctive word at all match nothing."""
    q = _words(question)
    if len(q) >= 2:
        return bool(q & _words(found))
    terms = q | _words(task)
    if not terms:
        return False
    return len(terms & _words(found)) >= min(2, len(terms))


# A passage offered as the likely answer must be whole: at least this many words, no line of it cut off at
# either end by the source ("..." or an ellipsis), its last line ending a sentence, and not cut by the output
# limit. A cut-off fragment settles nothing and only costs a held turn.
MIN_PASSAGE_WORDS = 8
_CUT = ("...", "\u2026")
_NUMBER = re.compile(r"^\[\d+\][ \t]*")


def _results(found: str) -> list:
    """The search output split into results: numbered ones, else paragraphs."""
    starts = [m.start() for m in _RESULT_START.finditer(found or "")]
    if starts:
        return [found[a:b].strip() for a, b in zip(starts, starts[1:] + [len(found)])]
    return [p.strip() for p in re.split(r"\n\s*\n", found or "") if p.strip()]


_QUOTE = re.compile(r"^[>\s]+")
# A colon is not here: "the answer is:" announces what follows, it does not end the thought.
_SENTENCE_END = (".", "!", "?", ")", "]", '"', "'", "`")
_SENTENCE_STOP = re.compile(r"[.!?][\"')\]`]*(?=\s)")
_URL_LINE = re.compile(r"^\S+://\S+$")
_OUTPUT_CUT = "[output cut]"          # core's search ends output it trimmed with this line


def _whole_sentences(line: str) -> str:
    """A snippet line with its snippet markers judged: core's search shows a window of a longer message,
    marked "... " at the start when the window opens mid-text and " ..." at the end when it closes early.
    The partial sentence on a marked side is set aside and the rest judged; "" when nothing whole is left."""
    s = line
    if s.startswith(_CUT):
        s = s.lstrip(".\u2026").strip()
        m = _SENTENCE_STOP.search(s + " ")
        s = s[m.end():].strip() if m else ""
    if s.endswith(_CUT):
        s = s.rstrip(".\u2026").rstrip()
        ends = list(_SENTENCE_STOP.finditer(s + " "))
        s = s[:ends[-1].end()].strip() if ends else ""
    return s


def whole_text(passage: str) -> str | None:
    """The whole passage a result holds, or None when it holds none. A numbered source line ("[1] project ·
    date · role") is a header when content lines follow it, and is not counted; nor is a line holding only a
    URL. A snippet's leading or trailing "..." marks a window, not a cut sentence: the whole sentences inside
    the window are the passage (see _whole_sentences). It must be at least MIN_PASSAGE_WORDS long and its
    last line must end a sentence."""
    lines = [ln.strip() for ln in (passage or "").strip().splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return None
    if _NUMBER.match(lines[0]):
        rest = [ln for ln in lines[1:] if ln]
        lines = rest if rest else [_NUMBER.sub("", lines[0]).strip()]
    if any(ln == _OUTPUT_CUT for ln in lines):
        return None
    lines = [_QUOTE.sub("", ln).strip() for ln in lines if not _URL_LINE.match(ln)]
    lines = [w for w in (_whole_sentences(ln) for ln in lines if ln) if w]
    if not lines or len(" ".join(lines).split()) < MIN_PASSAGE_WORDS:
        return None
    if any(ln.startswith(_CUT) or ln.endswith(_CUT) for ln in lines):
        return None
    return "\n".join(lines) if lines[-1].endswith(_SENTENCE_END) else None


def complete(passage: str) -> bool:
    """Whether a result holds a whole passage (whole_text())."""
    return whole_text(passage) is not None


def passages(question: str, found: str, task: str = "", cut_tail: str | None = None) -> str:
    """The results worth offering for `question`: whole passages (whole_text()) that share its key terms
    (relevant()), in the source's order; "" when none clears that bar, and then nothing is offered.
    `cut_tail` is the last result of the raw output when the output limit cut it (see cut_result()): that
    result is dropped wherever it ended up. Without it, the last result is dropped when `found` itself
    reached MAX_CHARS."""
    rs = _results(found)
    if cut_tail is not None:
        rs = [r for r in rs if r != cut_tail.strip()]
    elif rs and len(found or "") >= MAX_CHARS - 1:
        rs = rs[:-1]
    # Relevance is judged on the whole passage only: a window's cut-off edge sharing the question's words
    # does not make the whole sentences beside it an answer.
    keep = [r for r in rs if (t := whole_text(r)) is not None and relevant(question, t, task)]
    return "\n".join(keep).strip()


def cut_result(raw: str) -> str | None:
    """The raw search output's last result when the output limit (MAX_CHARS) cut it, else None. Taken
    before results are filtered, so a cut result is still known after others around it are dropped."""
    if len(raw or "") < MAX_CHARS - 1:
        return None
    rs = _results(raw)
    return rs[-1] if rs else None
