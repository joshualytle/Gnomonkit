"""After a sign-in lapse: find the sessions it stopped, have each woken once, and report what is verified.

When the Claude Code login reaches its time limit (hooks/gk_loginwatch.py), every session's next turn fails and
the session sits idle. Its transcript says so: the last assistant entry outside subagent side chains is an API
error entry (`isApiErrorMessage`) whose error is `authentication_failed`, or whose text asks to run /login
("Login reached its time limit · Please run /login"). Signing in again does not start those sessions again;
a message does (the session's next turn reads the new login). No restart is needed, and none is made.

A script cannot send that message: Claude Code's cross-session message is a session's own tool (SendMessage),
and a queued interjector note is only read at a session's next tool call, which an idle session never makes.
So the scripted poll finds the sessions and wakes the orchestrator once with their names; the orchestrator runs
`dispatch.py login-recover`, which lists each session with the one message to send, sends them, and records
each delivery with `login-recover --sent`. The next polls verify:

- delivered: a message was recorded as sent to it;
- verified awake: its transcript has a new assistant entry (not an error) after the message;
- no answer yet: nothing new since the message, past GRACE_S: a broken finding every day until it answers or
  is gone (a session that ended or left the session list);
- still signed out: a new sign-in error after the message (the login is not valid for it yet).

Counts are what the transcripts show, never what a send returned. Every session in the session list is
considered, subs included. Two kinds are left out and named in the output as skipped: sessions of a project in
the paused_projects setting (paused and hands-off projects get no wake-up, as in every other poll pass) and those
the poll's own skip list (`poll --skip`) names. Every delivery, verification and give-up is a JSON line in
gk_loginwatch's LOG_FILE. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_loginwatch as LW  # noqa: E402

AUTH_ERROR = "authentication_failed"
TAIL_BYTES = 512_000
GRACE_S = 15 * 60                # after a message, how long before no answer counts as no answer
KEEP_S = 7 * 86400.0             # a recovery record older than this is dropped
FINDING = LW.KEY


# ---- the transcript --------------------------------------------------------------------------------------------
def tail_records(path) -> list:
    """The records in the transcript's last TAIL_BYTES, oldest first; [] when it can't be read."""
    if not path:
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            start = max(0, size - TAIL_BYTES)
            fh.seek(start)
            lines = fh.read().split(b"\n")
    except (OSError, TypeError):
        return []
    if start:
        lines = lines[1:]
    out = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def epoch(v) -> float | None:
    if not isinstance(v, str):
        return None
    import calendar
    import re
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(?:Z|[+]00:?00)?$", v.strip())
    if not m:
        return None
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)


def _texts(rec: dict) -> str:
    msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
    c = msg.get("content")
    if isinstance(c, str):
        return c
    return " ".join(b.get("text") or "" for b in c or () if isinstance(b, dict) and b.get("type") == "text")


def is_login_error(rec: dict) -> bool:
    """An assistant entry Claude Code wrote because the login failed (not a model reply)."""
    if rec.get("type") != "assistant":
        return False
    if AUTH_ERROR in (rec.get("error"), rec.get("apiError")):
        return True
    if not rec.get("isApiErrorMessage") and not rec.get("apiError"):
        return False
    t = _texts(rec).lower()
    return "/login" in t and ("time limit" in t or "log in" in t or "login" in t)


def _main_assistant(records: list):
    for r in reversed(records):
        if r.get("type") == "assistant" and not r.get("isSidechain"):
            yield r


def signed_out(records: list) -> dict | None:
    """{"at"} when the session's last assistant entry (outside side chains) is a sign-in error, else None."""
    for r in _main_assistant(records):
        if is_login_error(r):
            return {"at": epoch(r.get("timestamp"))}
        return None
    return None


def answered_after(records: list, after: float) -> float | None:
    """When the session first replied for real (an assistant entry that is no API error) after `after`."""
    first = None
    for r in _main_assistant(records):
        t = epoch(r.get("timestamp"))
        if t is None or t <= after:
            break
        if not (r.get("isApiErrorMessage") or r.get("apiError") or r.get("error")):
            first = t
    return first


# ---- one pass --------------------------------------------------------------------------------------------------
def _sid(e: dict) -> str:
    return str(e.get("sessionId") or e.get("id") or "")


def _skipped(e: dict, skip) -> str | None:
    hay = " ".join(str(e.get(k) or "") for k in ("name", "id", "sessionId", "cwd")).lower()
    for s in skip or ():
        s = str(s).strip().lower()
        if s and s in hay:
            return s
    return None


def _paused(e: dict, paused) -> str | None:
    """The paused_projects entry that covers this session's project folder, else None."""
    if not paused:
        return None
    from interjector import limitresume as LR
    return LR.is_paused(e.get("cwd"), list(paused))


def recovery(entries, transcript_for, state: dict, now: float | None = None, skip=(), live_of=None,
             paused=()) -> dict:
    """Classify every session in the list. `transcript_for(entry)` is its transcript path; `live_of(entry)` True
    while it has a live process (the board's state, not "ended"); `paused` the paused_projects entries, whose
    signed-out sessions are skipped, never targets. Updates state["recovery"] (verifications and
    give-ups, logged) and returns {"signed_out", "targets", "sent", "verified", "unverified", "still_signed_out",
    "gone", "skipped", "counts"}: rows of {"session", "id", "name", "at"}."""
    now = time.time() if now is None else now
    rec = state.setdefault("recovery", {})
    sent = rec.setdefault("sent", {})
    verified = rec.setdefault("verified", {})
    gone = rec.setdefault("gone", {})
    for book in (sent, verified, gone):
        for k in [k for k, v in book.items() if not isinstance(v, dict) or now - float(v.get("at") or 0) > KEEP_S]:
            del book[k]
    out = {k: [] for k in ("signed_out", "targets", "sent", "verified", "unverified", "still_signed_out", "gone",
                           "skipped")}
    seen = set()
    for e in entries or ():
        if not isinstance(e, dict) or not _sid(e):
            continue
        if live_of is not None and not live_of(e):
            continue
        sid = _sid(e)
        seen.add(sid)
        row = {"session": sid, "id": str(e.get("id") or sid), "name": e.get("name") or sid[:8]}
        if str(e.get("status") or "").lower() == "busy" and sid not in sent:
            continue                    # working now: not signed out, and nothing to verify (no transcript read)
        records = tail_records(transcript_for(e))
        so = signed_out(records)
        if so:
            out["signed_out"].append({**row, "at": so["at"]})
        s = sent.get(sid)
        if s:
            ans = answered_after(records, float(s.get("at") or 0))
            if ans is not None:
                verified[sid] = {"name": row["name"], "at": ans, "sent": s.get("at")}
                del sent[sid]
                LW.log({"event": "verified awake", "session": sid, "name": row["name"]}, now)
                out["verified"].append({**row, "at": ans})
            elif so and so["at"] is not None and so["at"] > float(s.get("at") or 0):
                out["still_signed_out"].append({**row, "at": so["at"]})
            elif now - float(s.get("at") or 0) >= GRACE_S:
                out["unverified"].append({**row, "at": s.get("at")})
            else:
                out["sent"].append({**row, "at": s.get("at")})
            continue
        if so:
            hit = _skipped(e, skip)
            held = _paused(e, paused)
            if held:
                out["skipped"].append({**row, "at": so["at"], "why": "its project is paused (%s)" % held})
            elif hit:
                out["skipped"].append({**row, "at": so["at"], "why": "the poll's skip list names it (%s)" % hit})
            else:
                out["targets"].append({**row, "at": so["at"]})
    for sid in [k for k in sent if k not in seen]:
        v = sent.pop(sid)
        gone[sid] = {"name": v.get("name"), "at": now, "sent": v.get("at")}
        LW.log({"event": "gone before it answered", "session": sid, "name": v.get("name")}, now)
        out["gone"].append({"session": sid, "id": sid, "name": v.get("name"), "at": now})
    out["verified"] += [{"session": k, "id": k, "name": v.get("name"), "at": v.get("at")} for k, v in verified.items()
                        if k not in {r["session"] for r in out["verified"]}]
    out["counts"] = counts(rec, out)
    out["delivered_ids"] = sorted(set(sent) | set(verified) | set(gone))
    return out


def counts(rec: dict, out: dict) -> dict:
    delivered = len(rec.get("sent") or {}) + len(rec.get("verified") or {}) + len(rec.get("gone") or {})
    return {"delivered": delivered, "verified_awake": len(rec.get("verified") or {}),
            "no_answer_yet": len(out.get("unverified") or []) + len(out.get("sent") or []),
            "still_signed_out": len(out.get("still_signed_out") or []) + len(out.get("targets") or []),
            "gone": len(rec.get("gone") or {}), "skipped": len(out.get("skipped") or [])}


def count_line(c: dict) -> str:
    return ("%d message%s delivered, %d verified awake, %d with no answer yet, %d still signed out%s%s"
            % (c["delivered"], "" if c["delivered"] == 1 else "s", c["verified_awake"], c["no_answer_yet"],
               c["still_signed_out"], ", %d gone" % c["gone"] if c.get("gone") else "",
               ", %d skipped" % c["skipped"] if c.get("skipped") else ""))


def mark_sent(state: dict, rows: list, now: float | None = None) -> list:
    """Record a delivered message per row ({"session", "name", "at"}: `at` the stop it answers). Returns the rows
    recorded; a session already recorded for this stop is not recorded twice."""
    now = time.time() if now is None else now
    rec = state.setdefault("recovery", {})
    sent = rec.setdefault("sent", {})
    done = []
    for r in rows:
        sid = r["session"]
        if sid in sent:
            continue
        sent[sid] = {"name": r.get("name"), "at": now, "stop": r.get("at")}
        rec.setdefault("verified", {}).pop(sid, None)
        LW.log({"event": "woken", "session": sid, "name": r.get("name")}, now)
        done.append(r)
    return done


def message(lapse: dict | None, login: dict | None) -> str:
    """The one message each stopped session gets."""
    since = LW.local_when((lapse or {}).get("start")) if lapse and lapse.get("start") else "earlier"
    until = (login or {}).get("expires_local") or "a later date"
    return ("The Claude sign-in lapsed (from %s) and stopped this session part way through; the owner has signed in "
            "again (valid until %s). Nothing else changed and your task is the same: carry on from your notes and "
            "your work item. First check your heavy-job queue jobs (`gnomonkit queue list`; put a stopped one back "
            "with `gnomonkit queue rerun <id>`), then tell your primary (or, if you are the primary, the "
            "orchestrator) in one line that you are back." % (since, until))


def _set_key(rows: list) -> str:
    return hashlib.sha1(",".join(sorted(r["session"] for r in rows)).encode()).hexdigest()[:12]


def poll_rows(out: dict | None, login: dict | None, cmd: str = "dispatch.py login-recover") -> list:
    """(key, line) rows: sessions to wake (once per set, only while the login is valid), each one with no answer or
    still signed out after its message (broken, every day), and the counts once a recovery has settled."""
    if not isinstance(out, dict):
        return []
    valid = isinstance(login, dict) and login.get("state") in (LW.OK, LW.WARN, LW.URGENT, LW.NA) \
        and not login.get("lapse")
    day = LW._day(float((login or {}).get("ran") or time.time()))
    rows = []
    t = out.get("targets") or []
    if t and valid:
        rows.append(("%srecover|%s" % (FINDING, _set_key(t)),
                     "sign-in: %d session%s still signed out after the lapse: %s. Run `%s`: it lists each one with "
                     "the one message to send (SendMessage), then record them with `%s --sent <name> ...`"
                     % (len(t), "" if len(t) == 1 else "s", ", ".join(str(r["name"]) for r in t), cmd, cmd)))
    for r in out.get("unverified") or []:
        rows.append(("%sunverified|%s|%s" % (FINDING, r["session"], day),
                     "sign-in: BROKEN: %s was woken at %s and has not answered since (verified awake: no)"
                     % (r["name"], LW.local_when(r.get("at")))))
    for r in out.get("still_signed_out") or []:
        rows.append(("%sstill|%s|%s" % (FINDING, r["session"], day),
                     "sign-in: BROKEN: %s was woken but is still signed out (a new sign-in error at %s)"
                     % (r["name"], LW.local_when(r.get("at")))))
    c = out.get("counts") or {}
    settled = c.get("delivered") and not (c.get("no_answer_yet") or c.get("still_signed_out"))
    if settled:
        rows.append(("%srecovered|%s" % (FINDING, _set_key([{"session": k} for k in out.get("delivered_ids") or []])),
                     "sign-in recovery: " + count_line(c)))
    return rows


def view(out: dict | None) -> dict:
    """What the board, the health check and `gnomonkit login status` show of a pass."""
    if not isinstance(out, dict):
        return {}
    names = {k: [str(r.get("name")) for r in out.get(k) or []]
             for k in ("targets", "unverified", "still_signed_out", "skipped", "verified", "gone")}
    return {"counts": out.get("counts") or {}, "signed_out": names["targets"], "unverified": names["unverified"],
            "still_signed_out": names["still_signed_out"], "skipped": names["skipped"],
            "verified": names["verified"], "gone": names["gone"],
            "line": count_line(out["counts"]) if out.get("counts") else ""}
