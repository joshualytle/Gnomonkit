"""Decision entries: a session that ends its turn on a decision for the user, and actions held until a condition clears.

A session that ends its reply on a marked decision (a "Decision for you" heading, a question, numbered options)
leaves one **decision entry** here, so a relay or app can tell the user's phone once, with the question and its
options, and carry the answer back. A session can also **hold** an action until a condition clears ("play has
ended"); the scripted poll watches the condition and raises one entry when it does, instead of the session
waiting for the user to notice. Nothing here is app-specific: an overlay or app reads the file and answers
through the existing answer queue (`dispatch.py answers add`, docs/WHAT-NEEDS-YOU.md).

The file is $GNOMONKIT_HOME/dispatch/decisions.json, format version 1 (docs/DECISIONS.md):

    {"version": 1, "entries": {ID: ENTRY}, "holds": {ID: HOLD}}

    ENTRY  {id, kind ("decision" | "held" | "direct"), session, session_name, project, question, options: [{n, text,
            recommended}], recommended (an option number or null), phone_answerable (true), answer_item
            ("decision:<id>"), state ("open" | "answered" | "cleared" | "superseded"), at, closed_at,
            answer_id, hold (the hold's id, kind "held" only), reason ("delete" | "credential" |
            "instructions" | "other", kind "direct" only)}
    HOLD   {id, session, session_name, description, until, state ("holding" | "raised" | "dropped"), at,
            raised_at, entry}

An entry's id is stable: the session id and a hash of the question, so a repeated turn with the same open question
makes no second entry; asking the same question again after it was closed reopens the entry. It is cleared when
the session's next turn starts (the user answered in the chat, or moved on) unless an answer already reached it,
and superseded when the session asks a different question first. An answer is a record in the asking session's
answer queue whose item is the entry's `answer_item`: it is the user's own words for that question only, with the
proof the queue already checks.

A **direct** entry is a session saying "I need this from the user's own word": it refused an answer another session
relayed (a delete, a credential action, a change to its own instructions) and records the ask so a client can show
the user which session to answer. It is filed with `dispatch.py decisions direct`, closed with `decisions answered`
or by an answer in the queue, and is not cleared by the session's next turn: it stays open until one of those.

Conditions for a hold (`until`): `play-ended` (game mode is off, read from core's recorded state, which must be
fresh and error-free), `file:<path>` (the path exists), `time:<epoch seconds or ISO UTC>`. A condition that cannot
be read is not met. Every change is made under a lock file; a file that cannot be parsed is kept aside as
decisions.json.broken-<time> and never written over. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

VERSION = 1
HEADING = re.compile(r"^[ \t]*(?:#+[ \t]*|\*\*)?decisions?[ \t]+for[ \t]+you\b[^\n]*$", re.I | re.M)
_MD_HEADING = re.compile(r"^[ \t]*#+[ \t]+\S")
_BOLD_ONLY = re.compile(r"^[ \t]*\*\*[^*\n]+\*\*:?[ \t]*$")
_FENCE = re.compile(r"```.*?(```|$)", re.S)
_OPTION = re.compile(r"^[ \t]*(\d{1,2})[.)][ \t]+(.+?)[ \t]*$")
_RECOMMENDED = re.compile(r"\s*[\(\[]?\s*\*{0,2}recommended\*{0,2}\s*[\)\]]?\s*$|\s*[—–-]\s*recommended\s*$", re.I)
MAX_TEXT = 600
MAX_OPTIONS = 9
LOCK_STALE_S = 30.0
STATE_MAX_AGE_S = 600.0          # game mode's record older than this means its writer is not running


def path() -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(base) / "dispatch" / "decisions.json"


def _now() -> float:
    return time.time()


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _empty() -> dict:
    return {"version": VERSION, "entries": {}, "holds": {}}


def _read() -> tuple:
    """(data, ok). A missing file is an empty store; a file that cannot be parsed is kept aside and read as
    empty; one that cannot be read at all is not ok, and nothing may write over it."""
    p = path()
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty(), True
    except OSError:
        return _empty(), False
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError:
        try:
            os.replace(p, p.with_name(f"{p.name}.broken-{int(_now())}"))
        except OSError:
            return _empty(), False
        return _empty(), True
    for k in ("entries", "holds"):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    data["version"] = VERSION
    return data, True


def load() -> dict:
    """The store as it is now, for reading."""
    return _read()[0]


def _lock() -> Path:
    lock = path().with_name("decisions.json.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + 5
    while True:
        try:
            os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            return lock
        except (FileExistsError, PermissionError):  # Windows: PermissionError while the old lock is being deleted
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                raise OSError("decisions.json is locked by another writer")
            time.sleep(0.03)


def _mutate(fn):
    """Read, change with fn(data), write, all under the lock. Returns fn's result. Raises OSError when the file
    cannot be read, locked or written (nothing is lost: the old file stays)."""
    lock = _lock()
    try:
        data, ok = _read()
        if not ok:
            raise OSError("decisions.json cannot be read")
        result = fn(data)
        if result is _UNCHANGED:
            return None
        p = path()
        tmp = p.with_name(f"decisions.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return result
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


_UNCHANGED = object()


def _clean(text: str, limit: int = MAX_TEXT) -> str:
    text = re.sub(r"[*_`#]+", "", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


# ---- reading a reply ----------------------------------------------------------------------------
def parse(reply: str) -> dict | None:
    """{question, options: [{n, text, recommended}], recommended} when the reply ends on a marked decision (the
    "Decision for you" heading, a question, then at least two numbered options), else None. Text after the
    options (a blank line, then prose) is not part of the last option."""
    prose = _FENCE.sub("", reply or "")
    last = None
    for last in HEADING.finditer(prose):
        pass
    if last is None:
        return None
    question, options, closed = [], [], False
    for line in prose[last.end():].splitlines():
        if _MD_HEADING.match(line) or (options and _BOLD_ONLY.match(line) and not line.rstrip().endswith("?")):
            break                                    # the next section
        m = _OPTION.match(line)
        if closed:
            continue
        if m:
            text, rec = m.group(2), False
            if _RECOMMENDED.search(text) or re.search(r"\(recommended\)|\brecommended\b\s*[:)]", text, re.I):
                rec = True
                text = _RECOMMENDED.sub("", text)
            options.append({"n": int(m.group(1)), "text": _clean(text), "recommended": rec})
        elif not line.strip():
            closed = bool(options)                   # a blank line after the options ends the decision
        elif not options:
            question.append(line.strip())
        elif line[:1] in (" ", "\t"):
            options[-1]["text"] = _clean(options[-1]["text"] + " " + line.strip())      # a wrapped option
        else:
            closed = True
    q = _clean(" ".join(question))
    if not q or len(options) < 2 or len(options) > MAX_OPTIONS:
        return None
    recs = [o["n"] for o in options if o["recommended"]]
    return {"question": q, "options": options, "recommended": recs[0] if len(recs) == 1 else None}


def entry_id(sid: str, question: str) -> str:
    norm = re.sub(r"\W+", " ", str(question or "").lower()).strip()
    return f"{str(sid)[:8]}-{hashlib.sha1(norm.encode('utf-8')).hexdigest()[:10]}"


def _who(sid: str) -> tuple:
    """(session name, project folder name) from dispatch's roles, when known."""
    try:
        from interjector import roles as R
        for k, r in R.load().items():
            if isinstance(r, dict) and sid in (k, str(r.get("sessionId") or "")):
                return r.get("name"), os.path.basename(str(r.get("project") or "").rstrip("/\\")) or None
    except Exception:  # noqa: BLE001 - a name is a courtesy
        pass
    return None, None


# ---- raising and closing ------------------------------------------------------------------------
def _close(entry: dict, state: str, now: float) -> None:
    entry["state"] = state
    entry["closed_at"] = _iso(now)


def raise_from_reply(sid: str, reply: str, now: float | None = None) -> str | None:
    """Make the session's one open entry from its reply's marked decision. Returns the entry id when an entry was
    made or reopened; None for no decision, or for the same question already open (no duplicate). Raises OSError
    when the file cannot be written."""
    parsed = parse(reply)
    if not sid or parsed is None:
        return None
    now = _now() if now is None else now
    eid = entry_id(sid, parsed["question"])
    name, project = _who(sid)

    def make(data):
        if data["entries"].get(eid, {}).get("state") == "open":
            return _UNCHANGED
        for e in data["entries"].values():       # a different question first: the old one is no longer asked
            if e.get("session") == sid and e.get("state") == "open" and e.get("kind") == "decision":
                _close(e, "superseded", now)
        data["entries"][eid] = {
            "id": eid, "kind": "decision", "session": sid, "session_name": name, "project": project,
            "question": parsed["question"], "options": parsed["options"], "recommended": parsed["recommended"],
            "phone_answerable": True, "answer_item": "decision:" + eid, "state": "open", "at": _iso(now),
            "closed_at": None, "answer_id": None}
        return eid
    return _mutate(make)


DIRECT_REASONS = ("delete", "credential", "instructions", "other")


def ask_direct(sid: str, question: str, reason: str = "other", options=None, now: float | None = None) -> str:
    """Record that the session needs the user's own word on `question`. Returns the entry id; the same ask from
    the same session (same words, any case or spacing) is the same entry, reopened if it was closed. Raises
    ValueError for an empty question or session, an unknown reason, or too many options, and OSError when the file
    cannot be written."""
    q = _clean(question)
    reason = str(reason or "other").strip().lower()
    if not sid or not q:
        raise ValueError("a direct ask needs a session and a question")
    if reason not in DIRECT_REASONS:
        raise ValueError("the reason is one of: " + ", ".join(DIRECT_REASONS))
    texts = [_clean(o, 200) for o in (options or []) if _clean(o, 200)]
    if len(texts) > MAX_OPTIONS:
        raise ValueError(f"at most {MAX_OPTIONS} options")
    now = _now() if now is None else now
    eid = "direct-" + entry_id(sid, q)
    name, project = _who(sid)

    def make(data):
        old = data["entries"].get(eid)
        if old and old.get("state") == "open":
            return eid
        data["entries"][eid] = {
            "id": eid, "kind": "direct", "session": sid, "session_name": name, "project": project,
            "question": q, "reason": reason,
            "options": [{"n": i, "text": t, "recommended": False} for i, t in enumerate(texts, 1)],
            "recommended": None, "phone_answerable": True, "answer_item": "decision:" + eid, "state": "open",
            "at": _iso(now), "closed_at": None, "answer_id": None}
        return eid
    return _mutate(make)


def answer_direct(eid: str, session: str | None = None, now: float | None = None) -> bool:
    """Close an open direct entry as answered. With `session`, only that session's own entry. Returns whether one
    was closed."""
    now = _now() if now is None else now

    def apply(data):
        e = data["entries"].get(eid)
        if not e or e.get("kind") != "direct" or e.get("state") != "open":
            return _UNCHANGED
        if session and e.get("session") != session:
            return _UNCHANGED
        _close(e, "answered", now)
        return True
    return bool(_mutate(apply))


def direct_lines(rows: list | None = None) -> list:
    """Plain lines for `list` and the board's text: each open direct ask, naming the session that waits for the
    user's own word."""
    rows = open_entries() if rows is None else rows
    out = []
    for e in rows:
        if e.get("kind") == "direct" and e.get("state") == "open":
            who = e.get("session_name") or str(e.get("session"))[:8]
            out.append(f"needs your own word ({e.get('reason') or 'other'}): {who} - {e.get('question')}"
                       f"  [answer item {e.get('answer_item')}]")
    return out


def _answered(data: dict) -> dict:
    """{entry id: answer record id} for open entries whose asking session's queue holds a record for their item."""
    found = {}
    try:
        from interjector import answers as A
    except Exception:  # noqa: BLE001
        return found
    for eid, e in data["entries"].items():
        if e.get("state") != "open":
            continue
        try:
            recs = A.read(e["session"])["records"]
        except Exception:  # noqa: BLE001 - an unreadable queue answers nothing
            continue
        hit = next((r for r in recs if r.get("item") == e.get("answer_item")), None)
        if hit:
            found[eid] = hit.get("id")
    return found


def sync_answers(now: float | None = None) -> dict:
    """Mark open entries answered when the asking session's queue holds a record for their item. Returns the store."""
    now = _now() if now is None else now
    if not _answered(load()):
        return load()

    def apply(data):
        hits = _answered(data)
        for eid, rid in hits.items():
            _close(data["entries"][eid], "answered", now)
            data["entries"][eid]["answer_id"] = rid
        return True if hits else _UNCHANGED
    try:
        _mutate(apply)
    except OSError:
        pass                                      # a board render must not fail on a busy file
    return load()


def clear_session(sid: str, now: float | None = None) -> int:
    """At the session's next turn: its open entries are answered (an answer reached its queue) or cleared."""
    if not any(e.get("session") == sid and e.get("state") == "open" and e.get("kind") != "direct"
               for e in load()["entries"].values()):
        return 0
    now = _now() if now is None else now

    def apply(data):
        hits = _answered(data)
        n = 0
        for eid, e in data["entries"].items():
            if e.get("session") == sid and e.get("state") == "open" and e.get("kind") != "direct":
                if eid in hits:
                    _close(e, "answered", now)
                    e["answer_id"] = hits[eid]
                else:
                    _close(e, "cleared", now)
                    n += 1
        return n if n or hits else _UNCHANGED
    return _mutate(apply) or 0


def open_entries(now: float | None = None) -> list:
    """The entries still waiting for an answer, newest first (answers synced first)."""
    data = sync_answers(now)
    rows = [e for e in data["entries"].values() if e.get("state") == "open"]
    return sorted(rows, key=lambda e: e.get("at") or "", reverse=True)


# ---- held actions -------------------------------------------------------------------------------
def valid_until(until: str) -> bool:
    return isinstance(until, str) and (until == "play-ended" or (until.startswith(("file:", "time:"))
                                                                 and len(until) > 5))


def hold(sid: str, description: str, until: str, now: float | None = None) -> str:
    """Record an action held until a condition clears. Raises ValueError for a condition it does not know and
    OSError when it cannot be written. Filing the same hold again while it holds is the same hold."""
    if not valid_until(until):
        raise ValueError("until must be play-ended, file:<path> or time:<epoch seconds or ISO UTC>")
    if until.startswith("time:") and _time_of(until) is None:
        raise ValueError("time: needs epoch seconds or an ISO UTC time such as 2026-01-02T03:04:05Z")
    desc = _clean(description, 300)
    if not desc:
        raise ValueError("the held action needs a plain description")
    now = _now() if now is None else now
    base = "h-" + hashlib.sha1(f"{sid}|{desc}|{until}".encode("utf-8")).hexdigest()[:10]
    name, _ = _who(sid)

    def make(data):
        if data["holds"].get(base, {}).get("state") == "holding":
            return base
        hid = base if base not in data["holds"] else f"{base}-{int(now)}"
        data["holds"][hid] = {"id": hid, "session": sid, "session_name": name, "description": desc, "until": until,
                              "state": "holding", "at": _iso(now), "raised_at": None, "entry": None}
        return hid
    return _mutate(make)


def drop(hid: str, now: float | None = None, session: str | None = None) -> bool:
    """End a hold. With `session`, only that session's own hold. False when there is no open hold to end."""
    now = _now() if now is None else now

    def apply(data):
        h = data["holds"].get(hid)
        if not h or h.get("state") == "dropped" or (session and h.get("session") != session):
            return _UNCHANGED
        h["state"] = "dropped"
        h["raised_at"] = h.get("raised_at") or _iso(now)
        return True
    return bool(_mutate(apply))


def _time_of(until: str) -> float | None:
    raw = until[5:].strip()
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        import calendar
        return float(calendar.timegm(time.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S")))
    except (ValueError, OverflowError):
        return None


def playing(home: str | None = None, now: float | None = None) -> bool | None:
    """Whether game mode is on, from core's recorded state; None when it cannot be trusted: unreadable, a probe
    error recorded (core reads a failed probe as "off"), or a record older than STATE_MAX_AGE_S (its writer is
    not running)."""
    base = home or os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    try:
        rec = json.loads((Path(base) / "ram" / "game-state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("error"):
        return None
    try:
        age = (_now() if now is None else now) - float(rec.get("time"))
    except (TypeError, ValueError):
        return None
    if age > STATE_MAX_AGE_S:
        return None
    return bool(rec.get("on"))


def cleared(until: str, now: float | None = None, play=None) -> bool:
    """Whether the hold's condition has cleared. Unreadable is not cleared."""
    now = _now() if now is None else now
    if until == "play-ended":
        state = playing(now=now) if play is None else play
        return state is False
    if until.startswith("file:"):
        try:
            return os.path.exists(until[5:])
        except OSError:
            return False
    if until.startswith("time:"):
        t = _time_of(until)
        return t is not None and now >= t
    return False


def raise_held(now: float | None = None, play=None) -> list:
    """The poll's step: raise one entry for each hold whose condition has cleared. Returns the new entry ids."""
    now = _now() if now is None else now
    if not any(h.get("state") == "holding" for h in load()["holds"].values()):
        return []

    def apply(data):
        made = []
        for h in data["holds"].values():
            if h.get("state") != "holding" or not cleared(h.get("until", ""), now, play):
                continue
            what = {"play-ended": "Play looks finished"}.get(h["until"], "The wait is over")
            eid = "held-" + h["id"][2:]
            data["entries"][eid] = {
                "id": eid, "kind": "held", "session": h["session"], "session_name": h.get("session_name"),
                "project": None, "question": _clean(f"{what}: {h['description']}. Run it now?"),
                "options": [{"n": 1, "text": "Run it now", "recommended": True},
                            {"n": 2, "text": "Keep holding it", "recommended": False},
                            {"n": 3, "text": "Drop it", "recommended": False}],
                "recommended": 1, "phone_answerable": True, "answer_item": "decision:" + eid, "state": "open",
                "at": _iso(now), "closed_at": None, "answer_id": None, "hold": h["id"]}
            h["state"], h["raised_at"], h["entry"] = "raised", _iso(now), eid
            made.append(eid)
        return made or _UNCHANGED
    return _mutate(apply) or []
