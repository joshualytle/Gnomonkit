"""The owner's answers, queued per session: `dispatch.py answers ...` (docs/WHAT-NEEDS-YOU.md, "Answers").

The owner's app answers needs-you items one at a time, or holds them and sends a batch. Each answer becomes one
record in the recipient session's queue file, `<GNOMONKIT_HOME>/dispatch/answers/<session id>.json`. The session
is told about the file in one short note, not sent the answers as chat text. It works the queue one record at a
time: `answers next` takes the record, the session acts on it, and `answers ack ID --acted "<one line>"` marks it.

Trust. An answer is the user's own input only when its proof checks: an HMAC over its fixed fields, keyed with
the board's token. Only `answers add --from-board` makes one, and it runs as the board server's child with the
token in GNOMONKIT_BOARD_ACTION, which gk_grants.board_proven() checks against the token file (the #536 caller
check). The proof is checked every time the queue is read, with the key read from the token file only, never from
the environment, a setting or a field in the record. So a session, a peer message, a record a session writes or
edits, and a variable a session sets cannot make an answer count. A record whose proof is missing or does not
check is an unproven note: shown, labelled, never the user's input. A proven answer answers the question it names
and nothing wider. It is no grant, changes no permission and approves no permission prompt.

States, per record, forward only: queued (the board's add) -> delivered (the pointer reached the session, or it
took the record) -> acted (the recipient session, with a one-line result) -> confirmed (the owner, on the board).
A broken file, an unknown state or a missing token refuses and says why, never guesses.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402

STATES = ("queued", "delivered", "acted", "confirmed")
OPEN = ("queued", "delivered")            # still the session's to act on; the item stays on the owner's list
DONE = ("acted", "confirmed")             # the item leaves the owner's list
URGENCIES = ("low", "normal", "high", "urgent")
UNROUTED = "unrouted"
BATCHES = "batches"                       # batches.json beside the queues: the batch rule's record, not a queue
USED = "used"                             # used.json beside the queues: signed marks of answers already acted on
NOTE_PREFIX = "n"                         # an unproven note's id always starts with this, so it never takes a board id
PROOF_VERSION = "v2"
MAX_ANSWER = 4000
MAX_RESULT = 300
MAX_BATCH = 200
RESUME_HOPS = 5
LOCK_STALE_S = 30.0
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{3,79}")
_ITEM = re.compile(r"[^\s-][^\r\n]{0,199}")
# The route the owner always has when a queue cannot be used: the board resends; a session tells the orchestrator.
ROUTE = ("Resend the answers from the board (its Answers section), or tell the orchestrator with session-dispatch's "
         "`say`; nothing was taken as the user's input.")


class QueueError(ValueError):
    """The queue cannot be used as it is: refused, with why and the route."""


# ---- where --------------------------------------------------------------------------------------
def answers_dir() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "answers"


def _safe(sid: str) -> str:
    s = str(sid or "")
    if s != UNROUTED and not _SESSION.fullmatch(s):
        raise QueueError(f"'{s[:80]}' is not a session id. " + ROUTE)
    return s


def queue_path(sid: str) -> Path:
    return answers_dir() / f"{_safe(sid)}.json"


# ---- the proof -----------------------------------------------------------------------------------
def _canon(rec: dict) -> bytes:
    fields = [PROOF_VERSION, rec.get("id"), rec.get("to") or "", rec.get("item"), rec.get("answer"),
              rec.get("at"), rec.get("urgency"), rec.get("after") or ""]
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"), sort_keys=False).encode("utf-8")


def make_proof(rec: dict, key: str) -> str:
    return hmac.new(key.encode("utf-8"), _canon(rec), hashlib.sha256).hexdigest()


def lineage(sid: str, store: dict | None = None) -> set:
    """`sid` and the session ids it was resumed from (roles.json's resumed_from, which agents may not write), so a
    proof made for a session still checks after a resume ran it under a new id."""
    out = {sid}
    try:
        if store is None:
            from interjector import roles as R
            store = R.load()
    except Exception:  # noqa: BLE001 - no records: the session's own id only
        return out
    cur = sid
    for _ in range(RESUME_HOPS):
        nxt = None
        for key, rec in (store or {}).items():
            if isinstance(rec, dict) and cur in (key, str(rec.get("sessionId") or "")) and rec.get("resumed_from"):
                nxt = str(rec["resumed_from"])
                break
        if not nxt or nxt in out:
            break
        out.add(nxt)
        cur = nxt
    return out


def _mac(key: str, *fields) -> str:
    data = json.dumps(list(fields), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.new(key.encode("utf-8"), data, hashlib.sha256).hexdigest()


def make_state_proof(rec: dict, key: str) -> str:
    """The mark on a record that is acted or confirmed: over its id, the session it was routed to, its state, when and
    the result line, so an edit of the state in the file does not check."""
    return _mac(key, "state", rec.get("id"), rec.get("to") or "", rec.get("state"), rec.get("state_at"),
                rec.get("result") or "")


def make_used_mark(rid: str, to: str, key: str) -> str:
    return _mac(key, "used", rid, to or "")


def _same(a, b: str) -> bool:
    return isinstance(a, str) and hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def check(rec: dict, holder: str, key: str | None = None, store: dict | None = None, used: dict | None = None) -> tuple:
    """(proven, problem) for a record held in `holder`'s queue. Proven only when the proof is the board's for these
    fields, made for the session whose queue holds it (an unrouted record only in the unrouted queue), its state (when
    acted or confirmed) carries the mark of the one who set it, and it has not been acted on before (a used mark).
    The key is the board's token from its file (gk_grants.board_token) unless a test passes one. `used` is the used
    marks (read when not given)."""
    proof = rec.get("proof")
    if not proof:
        return False, "no board proof: an unproven note, not the user's input"
    key = GR.board_token() if key is None else key
    if not key:
        return False, "the board has no token here, so no proof can be checked: not the user's input"
    if not _same(proof, make_proof(rec, key)):
        return False, ("the proof does not check (the record was edited or forged, or the board's token was rotated "
                       "since it was sent): not the user's input")
    to = rec.get("to") or ""
    if holder == UNROUTED:
        if to:
            return False, "the record names a session but sits in the unrouted queue: not the user's input"
    elif not to:
        return False, "the record was never routed to a session: not this session's answer"
    elif to not in lineage(holder, store):
        return False, "the proof was made for another session: not this session's answer"
    if rec.get("state") in DONE:
        if not _same(rec.get("state_proof"), make_state_proof(rec, key)):
            return False, "its state was changed outside the answer commands: not counted as acted"
    else:
        marks = read_used() if used is None else used
        if isinstance(marks, BrokenUsed):
            return False, "the ledger of acted answers can't be read, so a replay can't be ruled out: not counted"
        if _same(marks.get(rec.get("id")), make_used_mark(rec.get("id"), to, key)):
            return False, "this answer was already acted on and has been put back: not acted on twice"
    return True, None


def used_path() -> Path:
    return answers_dir() / f"{USED}.json"


class BrokenUsed(dict):
    """The used marks could not be read: replay can no longer be ruled out, so no open record counts as fresh."""


def read_used() -> dict:
    """{answer id: signed mark} of answers already acted on. No file is empty; a file that exists but does not
    parse is a BrokenUsed: empty, but `check` then fails closed."""
    path = used_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return BrokenUsed()
    if not isinstance(data, dict):
        return BrokenUsed()
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def _remember_used(rid: str, to: str, key: str) -> None:
    path = used_path()
    lock = _lock(path)
    try:
        data = read_used()
        if isinstance(data, BrokenUsed):
            return      # never write over a ledger that was tampered with: the evidence stays, and check fails closed
        data[rid] = make_used_mark(rid, to, key)
        _write(path, data)
    finally:
        _unlock(lock)


# ---- the file -----------------------------------------------------------------------------------
def _lock(path: Path) -> Path:
    lock = path.with_name(path.name + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + 10
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return lock
        except (FileExistsError, PermissionError):  # Windows: PermissionError while the old lock is being deleted
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                raise QueueError(f"the answer queue {path.name} is locked by another writer. Try again in a moment; "
                                 + ROUTE) from None
            time.sleep(0.05)


def _unlock(lock: Path) -> None:
    try:
        lock.unlink()
    except OSError:
        pass


def _validate(data, path: Path) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        raise QueueError(f"the answer queue {path.name} is not a queue (no records list). " + ROUTE)
    seen = set()
    for r in data["records"]:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str):
            raise QueueError(f"the answer queue {path.name} holds a record with no id. " + ROUTE)
        if r["id"] in seen:
            raise QueueError(f"the answer queue {path.name} holds answer {r['id'][:40]} twice. " + ROUTE)
        seen.add(r["id"])
        if r.get("state") not in STATES:
            raise QueueError(f"record {r['id'][:40]} in {path.name} has an unknown state "
                             f"({str(r.get('state'))[:20]!r}). " + ROUTE)
    return data


def read(sid: str) -> dict:
    """The queue of `sid`: {"session", "records"}; empty when there is no file. QueueError when it can't be used."""
    path = queue_path(sid)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"session": sid, "records": []}
    except OSError as e:
        raise QueueError(f"the answer queue {path.name} can't be read ({e.__class__.__name__}). " + ROUTE) from None
    try:
        data = json.loads(text)
    except ValueError:
        raise QueueError(f"the answer queue {path.name} is not valid JSON. " + ROUTE) from None
    return _validate(data, path)


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.05 * (attempt + 1))


def _change(sid: str, fn):
    """Read, change and write one queue under its lock; fn(data) returns the result. A broken queue refuses."""
    path = queue_path(sid)
    lock = _lock(path)
    try:
        data = read(sid)
        data["session"] = sid
        out = fn(data)
        _write(path, data)
        return out
    finally:
        _unlock(lock)


def sessions() -> list:
    """The session ids that have a queue file (unrouted excluded)."""
    try:
        return sorted(p.stem for p in answers_dir().glob("*.json")
                      if p.stem not in (UNROUTED, BATCHES, USED) and _SESSION.fullmatch(p.stem))
    except OSError:
        return []


# ---- adding (the board) --------------------------------------------------------------------------
def _new_id() -> str:
    return "a" + uuid.uuid4().hex[:12]


def normalise(raw: dict, n: int) -> dict:
    """One answer from the board's batch, checked: {id?, session?, item, answer, urgency?, after?}."""
    if not isinstance(raw, dict):
        raise QueueError(f"answer {n} is not an object")
    item, answer = raw.get("item"), raw.get("answer")
    if not isinstance(item, str) or not _ITEM.fullmatch(item):
        raise QueueError(f"answer {n}: item is required (one line, the needs-you item or question it answers)")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > MAX_ANSWER:
        raise QueueError(f"answer {n}: answer is required (up to {MAX_ANSWER} characters)")
    rid = raw.get("id") or _new_id()
    if not isinstance(rid, str) or not _ID.fullmatch(rid):
        raise QueueError(f"answer {n}: id is not valid")
    urgency = raw.get("urgency") or "normal"
    if urgency not in URGENCIES:
        raise QueueError(f"answer {n}: urgency must be one of {', '.join(URGENCIES)}")
    after = raw.get("after") or ""
    if after and (not isinstance(after, str) or not _ID.fullmatch(after)):
        raise QueueError(f"answer {n}: after is not an answer id")
    session = raw.get("session") or ""
    if session and (not isinstance(session, str) or not _SESSION.fullmatch(session)):
        raise QueueError(f"answer {n}: session is not a session id")
    return {"id": rid, "session": session, "item": item, "answer": answer, "urgency": urgency, "after": after}


def batch_rule(recs: list, settings: dict) -> dict:
    """Whether a batch goes through one ingestion session instead of direct delivery, and why.
    recs: normalised answers with "to" ("" when no clear recipient). settings: the answers_ingest_* values."""
    start = settings.get("answers_ingest_start", "over")
    touched = {r["to"] for r in recs if r.get("to")}
    unclear = [r["id"] for r in recs if not r.get("to")]
    to_of = {r["id"]: r.get("to") for r in recs}
    crossing = [r["id"] for r in recs if r.get("after") and to_of.get(r["after"], "?") != r.get("to")]
    why = []
    if len(recs) >= int(settings.get("answers_ingest_count", 8)):
        why.append(f"{len(recs)} answers (the rule starts at {int(settings.get('answers_ingest_count', 8))})")
    if len(touched) >= int(settings.get("answers_ingest_sessions", 4)):
        why.append(f"{len(touched)} sessions (the rule starts at {int(settings.get('answers_ingest_sessions', 4))})")
    if unclear and settings.get("answers_ingest_unclear", True):
        why.append(f"{len(unclear)} with no clear recipient")
    if crossing and settings.get("answers_ingest_dependent", True):
        why.append(f"{len(crossing)} that depend on an answer for another session")
    ingest = start == "always" or (start == "over" and bool(why))
    return {"ingest": ingest, "why": why, "sessions": sorted(touched), "unclear": unclear, "start": start}


def add(answers: list, recipient_of, proven: bool, by: str, now: float | None = None, key: str | None = None,
        batch: str | None = None) -> list:
    """Queue answers. `recipient_of(session_or_empty)` gives the session id each goes to ("" for none: unrouted).
    With `proven` (the caller holds the board's proof) each record gets the board's proof; without, it is an
    unproven note from `by`. Returns the records written."""
    if not isinstance(answers, list) or not answers:
        raise QueueError("the batch holds no answers")
    if len(answers) > MAX_BATCH:
        raise QueueError(f"a batch holds at most {MAX_BATCH} answers")
    key = (GR.board_token() if key is None else key) if proven else ""
    if proven and not key:
        raise QueueError("the board has no token here, so no proof can be made. " + ROUTE)
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    recs, seen = [], set()
    existing = _all_ids()
    for n, raw in enumerate(answers, 1):
        a = normalise(raw, n)
        if not proven:      # a note never takes an id or a dependency a board answer could use
            a["id"], a["after"] = NOTE_PREFIX + uuid.uuid4().hex[:12], ""
        if a["id"] in seen:
            raise QueueError(f"answer {n}: id {a['id']} appears twice in the batch")
        if a["id"] in existing:
            raise QueueError(f"answer {n}: id {a['id']} is already in a queue")
        seen.add(a["id"])
        to = recipient_of(a.pop("session"))
        rec = {"id": a["id"], "to": to, "item": a["item"], "answer": a["answer"], "at": at, "urgency": a["urgency"],
               "after": a["after"], "from": "board" if proven else by, "batch": batch or "",
               "state": "queued", "state_at": at, "result": "", "by": "board" if proven else by}
        rec["proof"] = make_proof(rec, key) if proven else None
        recs.append(rec)
    for r in recs:
        if r["after"] and r["after"] not in seen and r["after"] not in existing:
            raise QueueError(f"answer {r['id']}: after names {r['after']}, which is in no queue and not in this batch")
    by_queue: dict = {}
    for rec in recs:
        by_queue.setdefault(rec["to"] or UNROUTED, []).append(rec)
    for sid in by_queue:        # every queue is read first, so a broken one refuses before anything is written
        read(sid)
    done = []
    for sid, rows in by_queue.items():
        def put(data, rows=rows):
            have = {r["id"] for r in data["records"]}
            for r in rows:
                if r["id"] in have:
                    raise QueueError(f"answer {r['id']} is already in the queue of {sid}")
            data["records"].extend(rows)
        try:
            _change(sid, put)
        except (QueueError, OSError) as e:
            if done:
                raise QueueError(f"{len(done)} of {len(by_queue)} queues were written before this failed ({e}); "
                                 f"those answers ({', '.join(x['id'] for s in done for x in by_queue[s])}) are "
                                 "queued, the rest are not") from None
            raise
        done.append(sid)
    return recs


# ---- the session's side --------------------------------------------------------------------------
def _all_ids() -> set:
    """Every record id in every queue (a queue that can't be read holds none this can see)."""
    out = set()
    for sid in sessions() + [UNROUTED]:
        try:
            out |= {r["id"] for r in read(sid)["records"]}
        except QueueError:
            continue
    return out


def _states_of(ids: set) -> dict:
    """{id: state} for these record ids across every queue (for `after`). Only a proven record counts, so a note
    can't make a dependency look acted on."""
    out = {}
    if not ids:
        return out
    key, used = GR.board_token(), read_used()
    for sid in sessions() + [UNROUTED]:
        try:
            for r in read(sid)["records"]:
                if r["id"] in ids and check(r, sid, key, None, used)[0]:
                    out[r["id"]] = r["state"]
        except QueueError:
            continue
    return out


def view(rec: dict, holder: str, key: str | None = None, store: dict | None = None) -> dict:
    proven, problem = check(rec, holder, key, store)
    return dict(rec, proven=proven, problem=problem)


def take_next(sid: str, now: float | None = None, key: str | None = None) -> dict | None:
    """The record `sid` works now: the one it took and has not acked yet, else the oldest queued one whose `after`
    has been acted on, marked delivered. None when nothing waits. Each comes with proven and problem."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    pending = [r for r in read(sid)["records"] if r["state"] in OPEN]
    deps = _states_of({r["after"] for r in pending if r.get("after")})

    def pick(data):
        rows = [r for r in data["records"] if r["state"] in OPEN]
        for r in rows:
            if r["state"] == "delivered" and r.get("taken"):
                return r
        for r in rows:
            if r.get("after") and deps.get(r["after"]) not in DONE:
                continue
            if r["state"] == "queued":
                r.update(state="delivered", state_at=stamp, by=sid)
            r["taken"] = stamp
            return dict(r)
        return {"blocked": True, "waiting_on": sorted({r["after"] for r in rows if r.get("after")})}

    if not pending:
        return None
    rec = _change(sid, pick)
    return rec if rec.get("blocked") else view(rec, sid, key)


def waiting(sid: str) -> list:
    """The open records of `sid`, oldest first (no state change)."""
    return [r for r in read(sid)["records"] if r["state"] in OPEN]


def waiting_split(sid: str) -> tuple:
    """(proven, notes): the open records of `sid` whose proof checks, and the rest (notes, forged or replayed ones)."""
    key, used = GR.board_token() or "", read_used()
    proven, notes = [], []
    for r in waiting(sid):
        (proven if check(r, sid, key, None, used)[0] else notes).append(r)
    return proven, notes


def move_queue(old: str, new: str) -> None:
    """Rename `old`'s queue file to `new`'s (a resumed session's new id), under both locks so an add can't be lost."""
    src, dst = queue_path(old), queue_path(new)
    first, second = sorted((src, dst), key=str)
    l1 = _lock(first)
    try:
        l2 = _lock(second)
        try:
            os.replace(src, dst)
        finally:
            _unlock(l2)
    finally:
        _unlock(l1)


def ack(sid: str, rid: str, result: str, caller: str, now: float | None = None) -> dict:
    """The recipient session marks one record acted, with a one-line result. Only the session that holds the queue
    (its id, from the caller check) may, and only a record it took with `next`."""
    if not caller or caller not in lineage(sid):
        raise QueueError("only the session whose queue this is may mark its answers acted; the caller is "
                         + (f"session {caller}" if caller else "not a session this check can name") + ". " + ROUTE)
    line = " ".join(str(result or "").split())
    if not line:
        raise QueueError("say what was done, in one line: --acted \"<what you did>\"")
    line = line[:MAX_RESULT]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))

    key = GR.board_token() or ""

    remember = []

    def mark(data):
        remember.clear()
        for r in data["records"]:
            if r["id"] == rid:
                if r["state"] in DONE:
                    raise QueueError(f"answer {rid} is already {r['state']}")
                if r["state"] != "delivered" or not r.get("taken"):
                    raise QueueError(f"answer {rid} has not been taken yet: run `answers next` first, so the "
                                     "records are worked one at a time, in order")
                proven = check(r, sid, key)[0]
                r.update(state="acted", state_at=stamp, result=line, by=caller)
                r.pop("taken", None)
                if proven:      # the mark that says who set this state, and a used mark so it can't be acted on twice
                    r["state_proof"] = make_state_proof(r, key)
                    remember.append(r.get("to") or "")
                return dict(r)
        raise QueueError(f"no answer {rid} in this session's queue")
    out = _change(sid, mark)
    for to in remember:     # only once the queue is written: a failed write leaves an honest answer deliverable
        _remember_used(rid, to, key)
    return out


def mark_delivered(sid: str, ids=None, now: float | None = None, by: str = "dispatch") -> int:
    """queued -> delivered for these ids (all queued when None). Returns how many moved."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))

    def mark(data):
        n = 0
        for r in data["records"]:
            if r["state"] == "queued" and (ids is None or r["id"] in ids):
                r.update(state="delivered", state_at=stamp, by=by)
                n += 1
        return n
    return _change(sid, mark)


def confirm(rid: str, board: bool, now: float | None = None) -> dict:
    """The owner confirms an acted answer: the board's proof only."""
    if not board:
        raise QueueError("only the owner confirms an answer, from the board (its Confirm button); a session cannot")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    key, used = GR.board_token() or "", read_used()
    for sid in sessions():
        if any(r["id"] == rid and check(r, sid, key, None, used)[0] for r in read(sid)["records"]):
            def mark(data):
                for r in data["records"]:
                    if r["id"] == rid:
                        if r["state"] != "acted":
                            raise QueueError(f"answer {rid} is {r['state']}: only an acted answer is confirmed")
                        r.update(state="confirmed", state_at=stamp, by="board")
                        r["state_proof"] = make_state_proof(r, key)
                        return dict(r)
            return _change(sid, mark)
    raise QueueError(f"no proven answer {rid} in any session's queue")


def route(rid: str, to: str, by: str, now: float | None = None) -> dict:
    """Move an unrouted record into `to`'s queue, keeping its proof (it was made for no session in particular) and
    noting who routed it. Who may route is decided by the caller of this function."""
    _safe(to)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))
    key = GR.board_token() or ""
    moved = {}

    def take(data):
        for i, r in enumerate(data["records"]):
            if r["id"] == rid:
                ok, why = check(r, UNROUTED, key)
                if not ok:
                    raise QueueError(f"answer {rid} is not a proven answer ({why}), so it is not routed")
                if r["state"] != "queued":
                    raise QueueError(f"answer {rid} is {r['state']}: only a queued answer is routed")
                moved.update(data["records"].pop(i))
                return True
        raise QueueError(f"no unrouted answer {rid}")
    _change(UNROUTED, take)
    original = dict(moved)
    # The board's proof was made for no session; the route signs the one it goes to, so the record is valid in that
    # queue only (a copy in another queue does not check).
    moved.update(routed_by=by, routed_at=stamp, to=to)
    moved["proof"] = make_proof(moved, key)

    def put(data):
        if any(r["id"] == rid for r in data["records"]):
            raise QueueError(f"answer {rid} is already in the queue of {to}")
        data["records"].append(moved)
    try:
        _change(to, put)
    except (QueueError, OSError):
        _change(UNROUTED, lambda d: d["records"].append(original))     # put it back, then refuse
        raise
    return moved


# ---- for the board -------------------------------------------------------------------------------
def board_view(key: str | None = None) -> dict:
    """{"answers": [...], "errors": [...]} for the board JSON: every record's state, whether its proof checks, and
    never the answer's text (only its length)."""
    key = GR.board_token() if key is None else key
    try:
        from interjector import roles as R
        store = R.load()
    except Exception:  # noqa: BLE001
        store = {}
    out, errors = [], []
    used = read_used()
    for sid in sessions() + [UNROUTED]:
        if sid == UNROUTED and not queue_path(UNROUTED).exists():
            continue
        try:
            recs = read(sid)["records"]
        except QueueError as e:
            errors.append({"session": sid, "error": str(e)})
            continue
        for r in recs:
            proven, problem = check(r, sid, key, store, used)
            out.append({"id": r["id"], "session": None if sid == UNROUTED else sid, "item": r.get("item"),
                        "state": r["state"], "state_at": r.get("state_at"), "result": r.get("result") or "",
                        "urgency": r.get("urgency"), "at": r.get("at"), "after": r.get("after") or "",
                        "batch": r.get("batch") or "", "routed_by": r.get("routed_by") or "",
                        "proven": proven, "problem": problem, "chars": len(r.get("answer") or "")})
    out.sort(key=lambda a: (a.get("at") or "", a["id"]))
    return {"answers": out, "errors": errors}


def counts(rows: list) -> dict:
    return {s: sum(1 for a in rows if a["state"] == s) for s in STATES}


def newest_by_item(rows: list) -> dict:
    """{item: state of the newest proven answer to it}, for owner_queue[].answer; "unproven" when the item has only
    unproven notes, which never clear it."""
    out = {}
    for a in rows:              # rows are oldest first
        if a.get("proven"):
            out[a.get("item")] = a["state"]
        else:
            out.setdefault(a.get("item"), "unproven")
    return out


def pointer(sid: str, script: str, python: str = "python") -> str:
    """The one short note a session gets: where its queue is and how to work it (never the answers themselves)."""
    return (f"The owner's answers are queued for you in {queue_path(sid)}. Work them one at a time with the "
            f"answer-queue skill: `{python} \"{script}\" answers next`, act on that one record, then "
            f"`{python} \"{script}\" answers ack <id> --acted \"<one line>\"`, then the next. Do not paste the batch.")
