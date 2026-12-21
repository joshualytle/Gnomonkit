"""Stop enforcement: when a usage stop is in force, every running session is told once, checked, and stopped if
it keeps working.

The usage watch (usagewatch.py) tells each project's primary when the plan's usage reaches the owner's ceiling,
and stopping stays the primary's own act. Nothing there checks that every session actually stopped: a sub whose
primary has retired, a session in a paused project, or one looping on queued heavy jobs could keep working past
the line. This pass closes that gap, with no model call:

- The stop has one source. A stop is in force for a session when the owner's usage ceiling that applies to its
  project (`gnomonkit usage ceiling`, read by usagewatch.read_ceilings) is reached by the plan's 7-day reading,
  or when a stop was ordered (`dispatch.py stop-enforce --order WHY`, the owner or the orchestrator, lifted with
  `--lift`). An ordered stop covers every project. The stop's id is its ceiling and window reset, or its order.
- Every running session in every project gets ONE finish-up message per stop: finish the current step, start
  no further task, write state, end the turn. Subs of retired primaries and sessions in paused or skipped
  projects are included: the pass reads every session in the session list, not just the ones with a live
  parent. The orchestrator (the session running the poll, and the orchestrator project's live primary) is
  told last and is never hard-stopped by this pass.
- A wrongful hard stop is worse than a late one. A session seen idle, waiting or ended after the message
  complied, and is not checked again this stop; so did one whose transcript shows an end of turn after the
  message. Only the owner's own words after the message approve a session (`approved`, never stopped): a prompt
  in its transcript (typed, a slash command, an image, or sent from the app) or a delivered interjector note
  from the owner. Prompts dispatch sends (brief pointers) and notes from sessions, timers or dispatch never do. From `stop_enforce_recheck_minutes` on, a
  session still busy is checked every interval; it KEPT WORKING only when it was busy with new tool activity
  (a tool call in its transcript, or a new heavy-job request) at two re-checks in a row. Only then is it
  stopped with `claude stop` (nothing deleted). A busy session whose transcript can't be read is logged as
  unverifiable, never stopped. When no orchestrator can be identified, nobody is hard-stopped (logged).
- The heavy-job queue refuses new jobs from a stopped session and cancels its queued ones (core reads
  queue/stopped-sessions.json, which this pass writes); a job already running finishes or is cancelled by core's
  `queue.stopped_running` setting.
- Exemptions: `stop-enforce --exempt SESSION --hours H --why TEXT`, run by the orchestrator (or the owner) for
  work the owner approved after the stop. Per session, logged, and expiring; never a step for the owner.
- Every message, re-check, hard stop and exemption is a line in dispatch/stop-enforce.log (JSON lines), and the
  state, dispatch/stop-enforce.json, is the block the board's status data shows as `stop_enforcement` (view()).

It runs from the scripted poll (poll.py) and from the usage watch's timer pass. `dispatch.stop_enforce`
(default on) turns it off. Standard library only.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

SOURCE = "usage"            # the note's sender label: the usage watch, automatic
TOLD, COMPLIED, STOPPED, EXEMPT, IGNORED = "told", "complied", "stopped", "exempt", "kept working"
APPROVED = "approved"       # a user prompt reached it after the stop: the owner's approval for that session
STRIKES = 2                 # busy re-checks in a row with new tool activity before a hard stop
UNVERIFIABLE = "unverifiable (no transcript)"
NO_ORCH = "no hard stop: no orchestrator identified"
NO_ORCH_LOOK = "nobody told: no orchestrator identified, and a session that is not one may only look"
RESUMED = "complied, then kept working"
LOOK_ONLY = "look only: another session holds the orchestrator role"
ERROR = "pass failed"
LOCK_STALE_S = 600
TAIL_BYTES = 512_000
BACK_BYTES = 64_000_000     # how far back a search for the owner's approval or an end of turn reads


# ---- files -------------------------------------------------------------------------------------
def _home() -> Path:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".gnomonkit"


def state_path() -> Path:
    return _home() / "dispatch" / "stop-enforce.json"


def log_path() -> Path:
    return _home() / "dispatch" / "stop-enforce.log"


def order_path() -> Path:
    return _home() / "dispatch" / "stop-order.json"


def queue_file() -> Path:
    """What core's heavy-job queue reads: the sessions it refuses and whose queued jobs it cancels."""
    return _home() / "queue" / "stopped-sessions.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def load_state() -> dict:
    return _read(state_path())


def log(event: dict, now: float | None = None) -> None:
    """One JSON line per message, re-check, hard stop and exemption. Bookkeeping never fails the pass."""
    row = dict(event, at=iso(time.time() if now is None else now))
    try:
        log_path().parent.mkdir(parents=True, exist_ok=True)
        with open(log_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def iso(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def epoch(v) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


class Lock:
    """One pass at a time (the poll and the timer can both run one): a file made with O_EXCL, taken over when
    older than LOCK_STALE_S."""

    def __init__(self):
        self.path = _home() / "dispatch" / "stop-enforce.lock"
        self.held = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                os.close(os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self.held = True
                break
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE_S:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                break
            except OSError:
                break
        return self

    def __exit__(self, *exc):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass


# ---- the stop ----------------------------------------------------------------------------------
def read_order() -> dict | None:
    """The ordered stop, {"id", "why", "by", "at"}, or None."""
    d = _read(order_path())
    return d if d.get("id") else None


def order(why: str, by: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    d = {"id": f"order:{int(now)}", "why": (why or "a stop was ordered").strip()[:300], "by": by, "at": iso(now)}
    _write(order_path(), d)
    log({"event": "stop ordered", "stop": d["id"], "why": d["why"], "by": by}, now)
    return d


def lift(by: str, now: float | None = None) -> bool:
    d = read_order()
    try:
        order_path().unlink()
    except OSError:
        return False
    log({"event": "stop lifted", "stop": (d or {}).get("id"), "by": by}, now)
    return True


def stop_for(project: str, meter: dict | None, ceilings: dict, ordered: dict | None) -> dict | None:
    """The stop in force for a session in `project`: the ordered stop, else its usage ceiling when the reading
    is at or over it; None when neither. A reading the meter marks untrusted stops nothing."""
    if ordered:
        return {"id": ordered["id"], "source": "order", "why": ordered.get("why") or "a stop was ordered"}
    if not meter or not project or meter.get("untrusted"):
        return None
    from interjector import usagewatch as UW
    c = UW.ceiling_for(str(project), ceilings)
    if c is None or meter["pct"] < c:
        return None
    # The reset is rounded to the hour, so a reading whose reset time drifts by seconds keeps the same stop.
    return {"id": f"ceiling:{c:g}:{round(float(meter['resets']) / 3600)}", "source": "ceiling",
            "why": f"the plan's 7-day usage is at {meter['pct']:g}%, at or over the ceiling of {c:g}%"}


def message(stop: dict, minutes: float) -> str:
    return ("Stop enforcement: a usage stop is in force (" + stop["why"] + "). Finish the current step and start "
            "no further task: no new sub, spawn, heavy job or wake-up. Write your state (a work note or a "
            "handoff), then end the turn. This message comes once. From " + f"{minutes:g}" + " minutes on this "
            "session is checked every " + f"{minutes:g}" + " minutes; one still busy calling tools or queuing "
            "jobs at two checks in a row is stopped (nothing is deleted). Ending the turn is complying. Only the "
            "owner lifts the stop; a prompt from the user, or an exemption from the orchestrator, approves "
            "further work.")


# ---- what a session did since ------------------------------------------------------------------
def last_tool_use(path) -> float | None:
    """The time of the newest tool call in a transcript (its last TAIL_BYTES), or None."""
    if not path:
        return None
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    newest = None
    for ln in tail.splitlines():
        if '"tool_use"' not in ln:
            continue
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        content = ((row.get("message") or {}).get("content") if isinstance(row, dict) else None) or []
        if row.get("type") != "assistant" or not any(isinstance(c, dict) and c.get("type") == "tool_use"
                                                     for c in content if isinstance(content, list)):
            continue
        t = epoch(row.get("timestamp"))
        if t is not None and (newest is None or t > newest):
            newest = t
    return newest


def _lines_since(path, after: float) -> list:
    """The transcript's lines from about `after` on: its last TAIL_BYTES, read further back (to BACK_BYTES at
    most) while the oldest row read is still later than `after`, so a burst of tool output between passes
    cannot hide an earlier row. [] when it can't be read."""
    if not path:
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            want = TAIL_BYTES
            while True:
                fh.seek(max(0, size - want))
                lines = fh.read().decode("utf-8", errors="replace").splitlines()
                if want >= size or want >= BACK_BYTES:
                    return lines
                oldest = None
                for ln in lines[1:]:                 # the first line may be cut part way
                    try:
                        oldest = epoch(json.loads(ln).get("timestamp"))
                    except (ValueError, AttributeError):
                        continue
                    if oldest is not None:
                        break
                if oldest is not None and oldest <= after:
                    return lines
                want = min(want * 4, BACK_BYTES)
    except OSError:
        return []


def _dispatch_sent(text: str) -> bool:
    """A prompt dispatch itself sends (a brief pointer: a start, a resume, a revive or a limit resume), or a
    note label naming a sender that is not the owner: never the owner's approval."""
    from interjector import roles as R
    t = text.lstrip()
    return t.startswith(R.BRIEF_POINTERS) or (t.startswith("INTERJECTOR (from ") and "not the user" in t[:80])


# Only origin kinds the harness itself writes. A kind not listed (a channel, the app, a peer, a
# new one) may be the owner, and a late stop costs less than a wrongful one, so it counts as approval.
_HARNESS_ORIGINS = ("task-notification",)


def _harness_row(row: dict) -> bool:
    """A user-typed row the harness wrote itself: the summary a context compaction leaves, a row only shown in the
    transcript, or a prompt a session scheduled for itself (a wake-up, a timer). Never the owner's approval."""
    if row.get("isCompactSummary") or row.get("isVisibleInTranscriptOnly"):
        return True
    origin = row.get("origin")
    kind = str(origin.get("kind") if isinstance(origin, dict) else origin or "").lower()
    return kind in _HARNESS_ORIGINS


_OWNER_TAGS = ("<command-name>", "<command-message>", "<command-args>")   # a slash command the owner typed


def user_prompt_after(path, after: float) -> float | None:
    """The time of the first real user prompt in a transcript later than `after`, or None. A user row carrying
    text (or an image, or a slash command), not a tool result, not a meta row the harness wrote and not a prompt
    dispatch sent: something the owner typed or sent from the app. It is the owner's approval for that
    session's work after the stop."""
    first = None
    for ln in _lines_since(path, after):
        if '"user"' not in ln:
            continue
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "user" or row.get("isMeta") or _harness_row(row):
            continue
        content = (row.get("message") or {}).get("content")
        image = False
        if isinstance(content, list):
            if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
                continue
            image = any(isinstance(c, dict) and c.get("type") == "image" for c in content)
            text = " ".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
        else:
            text = str(content or "")
        t0 = text.lstrip()
        if not image and (not t0 or (t0.startswith("<") and not t0.startswith(_OWNER_TAGS))):
            continue                             # harness tags (notifications, reminders), empty rows
        if _dispatch_sent(t0):
            continue
        t = epoch(row.get("timestamp"))
        if t is not None and t > after and (first is None or t < first):
            first = t
    return first


def turn_ended_after(path, after: float) -> float | None:
    """The time of the first end of an assistant turn in a transcript later than `after`, or None: an assistant
    row that stopped with end_turn, or the harness's turn_duration row."""
    for ln in _lines_since(path, after):
        if "end_turn" not in ln and "turn_duration" not in ln:
            continue
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        ended = ((row.get("type") == "assistant" and (row.get("message") or {}).get("stop_reason") == "end_turn")
                 or (row.get("type") == "system" and row.get("subtype") == "turn_duration"))
        t = epoch(row.get("timestamp")) if ended else None
        if t is not None and t > after:
            return t
    return None


def owner_note_after(sid: str, after: float) -> float | None:
    """The time of the first note from the owner (sender "user": typed into the interjector, the board or the
    app) delivered to session `sid` and written later than `after`, or None. Such a note reaches a busy session
    as hook context, not as a user row, and is the owner's approval as much as a prompt is. A note from another
    session, a timer or dispatch carries a different sender and never counts."""
    from interjector import relay  # noqa: F401 - puts the hooks folder (ij_store) on the path
    import ij_store as S
    try:
        path = S.home() / S._sid(sid) / "delivered.jsonl"
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    except OSError:
        return None
    first = None
    for ln in lines:
        try:
            n = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(n, dict) or n.get("source") != "user" or n.get("delivered_as") == "expired":
            continue
        t = epoch(n.get("created"))
        if t is not None and t > after and (first is None or t < first):
            first = t
    return first


def owner_approval_after(path, sid: str, after: float) -> float | None:
    """The first approval from the owner later than `after`: a prompt in the transcript or a delivered note."""
    found = [t for t in (user_prompt_after(path, after), owner_note_after(sid, after)) if t is not None]
    return min(found) if found else None


def queued_after(jobs: list, sid: str, after: float) -> bool:
    """Whether the session asked the queue for a job later than `after`."""
    for j in jobs or ():
        if isinstance(j, dict) and str(j.get("session") or "") == sid:
            asked = epoch(j.get("asked"))
            if asked is not None and asked > after:
                return True
    return False


def kept_working(sid: str, since: float, tool_at: float | None, jobs: list) -> str | None:
    """Why a busy session counts as working in this re-check's window (new tool activity or a new queued job
    later than `since`), or None."""
    if tool_at is not None and tool_at > since:
        return "it kept calling tools after it was told"
    if queued_after(jobs, sid, since):
        return "it queued a heavy job after it was told"
    return None


# ---- exemptions --------------------------------------------------------------------------------
def exempt(state: dict, sid: str, hours: float, why: str, by: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    ex = {"until": iso(now + hours * 3600), "why": (why or "").strip()[:300], "by": by, "at": iso(now)}
    state.setdefault("exempt", {})[sid] = ex
    log({"event": "exempted", "session": sid, "until": ex["until"], "why": ex["why"], "by": by}, now)
    return ex


def unexempt(state: dict, sid: str, by: str, now: float | None = None) -> bool:
    if sid not in (state.get("exempt") or {}):
        return False
    del state["exempt"][sid]
    log({"event": "exemption removed", "session": sid, "by": by}, now)
    return True


def _prune_exempt(state: dict, now: float) -> None:
    for sid, ex in list((state.get("exempt") or {}).items()):
        until = epoch((ex or {}).get("until"))
        if until is None or until <= now:
            del state["exempt"][sid]
            log({"event": "exemption expired", "session": sid, "why": (ex or {}).get("why")}, now)


# ---- the pass ----------------------------------------------------------------------------------
def _sid(e: dict) -> str:
    return str(e.get("sessionId") or e.get("id") or "")


def _window(stop_id: str) -> int | None:
    """The reset hour a ceiling stop id names, or None for an ordered stop."""
    parts = str(stop_id or "").split(":")
    if len(parts) == 3 and parts[0] == "ceiling":
        try:
            return int(parts[2])
        except ValueError:
            return None
    return None


def _same_window(old: str, new: str) -> bool:
    """Whether a session's told, approved and complied state under stop `old` holds under `new`. An ordered
    stop overlapping a ceiling is the same stop to a session, and so is a ceiling whose reset hour drifted by
    one (a reset on the half hour rounds either way) or whose percentage was changed in the same window. A
    ceiling in a different usage window is a new stop: sessions are told again, and an approval given
    under the old window does not hold."""
    a, b = _window(old), _window(new)
    if a is None or b is None:
        return True
    return abs(a - b) <= 1


def run(entries, store, now: float | None = None, dry_run: bool = False, meter=None, ceilings=None,
        ordered=None, send=None, stop=None, tool_at=None, jobs=None, orchestrators=(), minutes: float = 10.0,
        state: dict | None = None, mark_stopped=None, prompt_at=None, ended_at=None) -> dict:
    """One pass. `send(sid, text)` and `stop(entry)` return None on success, else why not; `tool_at(entry)` is
    the newest tool call's time; `prompt_at(entry, after)` the owner's first approval after `after` (a prompt or
    an owner's note); `ended_at(entry, after)` the first end of its turn after `after`; `jobs` the
    queue's running and waiting jobs; `orchestrators` the session ids never hard-stopped (told last), worked
    out afresh by the caller every pass. Returns the state, saved unless `dry_run`; its "events" are this
    pass's.

    A wrongful hard stop is worse than a late one, so a session is stopped only when all of these hold: it was
    told; no user prompt reached it since (that is the owner's approval); it was never seen idle, waiting or
    ended since (a session that ended its turn complied, for the rest of the stop); it was busy with new tool
    activity at STRIKES re-checks in a row, `minutes` apart; it is not an orchestrator; and an orchestrator was
    identified at all (with none, nobody is hard-stopped)."""
    from interjector import board as B
    from interjector import roles as R
    now = time.time() if now is None else now
    state = load_state() if state is None else state
    state.setdefault("sessions", {})
    state.setdefault("exempt", {})
    _prune_exempt(state, now)
    events = []
    prev_active = {str(x) for x in state.get("active") or ()}
    orch = {str(x) for x in orchestrators if x}
    live = [e for e in entries or () if isinstance(e, dict) and _sid(e) and B._state(e) != "ended"]
    live.sort(key=lambda e: _sid(e) in orch or str(e.get("id") or "") in orch)   # the orchestrator last
    seen, active = set(), set()
    for e in live:
        sid = _sid(e)
        seen.add(sid)
        _key, rec = R.record_for(store or {}, e)
        project = str((rec or {}).get("project") or e.get("cwd") or "")
        st = stop_for(project, meter, ceilings or {"all": None, "projects": []}, ordered)
        if st is None:
            continue
        active.add(st["id"])
        is_orch = sid in orch or str(e.get("id") or "") in orch
        row = state["sessions"].get(sid)
        if row is not None and row.get("stop") != st["id"] and row.get("stop") in prev_active:
            # An ordered stop that starts or is lifted while a ceiling stop holds (or the reverse) is the same
            # stop to a session: what it was told, how it answered and its approval carry over.
            if _same_window(row.get("stop"), st["id"]):
                row["stop"] = st["id"]
        if row is None or row.get("stop") != st["id"]:
            row = {"stop": st["id"], "name": e.get("name") or "", "project": project, "state": None}
        row["orchestrator"] = is_orch            # recomputed every pass: holding the role once is not for good
        if sid in state["exempt"]:
            if row.get("state") != EXEMPT:
                events.append({"event": "exempt, not told", "session": sid, "name": row["name"], "stop": st["id"]})
            row["state"] = EXEMPT
            state["sessions"][sid] = row
            continue
        if row.get("state") in (None, EXEMPT):
            if dry_run:
                events.append({"event": "would tell", "session": sid, "name": row["name"], "stop": st["id"]})
                continue
            why = send(sid, message(st, minutes)) if send else "no way to send"
            if why:
                events.append({"event": "message refused", "session": sid, "name": row["name"], "why": why})
                continue
            row.update(state=TOLD, told_at=iso(now))
            events.append({"event": "told", "session": sid, "name": row["name"], "stop": st["id"],
                           "orchestrator": is_orch})
        elif row.get("state") in (STOPPED, COMPLIED):
            _recheck_done(row, e, sid, now, minutes, dry_run, events, tool_at, prompt_at, jobs, is_orch)
        elif row.get("state") in (TOLD, IGNORED):
            _check(row, e, sid, is_orch, bool(orch), now, minutes, dry_run, events, stop, tool_at, prompt_at,
                   jobs, mark_stopped, ended_at)
        state["sessions"][sid] = row
    for sid, row in list(state["sessions"].items()):
        if sid not in seen and row.get("state") == TOLD:
            # The session ended after it was told, and was not stopped: it complied.
            row.update(state=COMPLIED, complied_at=iso(now))
            events.append({"event": "complied (ended)", "session": sid, "name": row.get("name")})
        if row.get("stop") not in active:
            del state["sessions"][sid]           # its stop lifted or moved on: the log keeps the history
    state.update(ran=iso(now), active=sorted(active), stop=(ordered or {}).get("id") or (sorted(active) or [None])[0])
    state["events"] = events
    if not dry_run:
        for ev in events:
            log(ev, now)
        save(state)
        write_queue_file(state, now)
    return state


def _check(row, e, sid, is_orch, have_orch, now, minutes, dry_run, events, stop, tool_at, prompt_at, jobs,
           mark_stopped, ended_at=None) -> None:
    """One told session at one pass: approved, complied, a strike, or (at STRIKES) the hard stop."""
    from interjector import board as B
    told_at = epoch(row.get("told_at")) or now
    name = row["name"]
    p = prompt_at(e, told_at) if prompt_at else None
    if p is not None:
        row.update(state=APPROVED, approved_at=iso(p))
        events.append({"event": "approved by a user prompt (never hard-stopped)", "session": sid, "name": name})
        return
    end = ended_at(e, told_at) if ended_at else None
    if end is not None:
        # It ended a turn after the message, even if no pass saw it idle (a wake-up started it again): complied.
        row.update(state=COMPLIED, strikes=0, complied_at=iso(end))
        events.append({"event": "complied (ended its turn)", "session": sid, "name": name})
        return
    if B._state(e) != "busy":
        # Idle, waiting or between turns after the message: it complied, and is not checked again this stop.
        row.update(state=COMPLIED, complied_at=iso(now))
        events.append({"event": "complied", "session": sid, "name": name})
        return
    if not is_orch and row.get("state") == IGNORED:
        row.update(state=TOLD, strikes=0)        # no longer the orchestrator: checked like everyone else
    due = epoch(row.get("next_check")) or (told_at + minutes * 60)
    if now < due:
        return
    t = tool_at(e) if tool_at else None
    since = epoch(row.get("checked_at")) or (told_at + minutes * 30)
    row.update(checked_at=iso(now), next_check=iso(now + minutes * 60))
    why = kept_working(sid, since, t, jobs)
    if t is None and not why:
        row["strikes"] = 0
        if not row.get("unverifiable"):
            row["unverifiable"] = True
            events.append({"event": UNVERIFIABLE, "session": sid, "name": name,
                           "why": "busy, but its transcript could not be read; it is never stopped on a guess"})
        return
    row["strikes"] = int(row.get("strikes") or 0) + 1 if why else 0
    if not why or row["strikes"] < STRIKES:
        if why:
            events.append({"event": "still working (checked again)", "session": sid, "name": name, "why": why})
        return
    if is_orch:
        if row.get("state") != IGNORED:
            events.append({"event": "orchestrator kept working (never hard-stopped)", "session": sid,
                           "name": name, "why": why})
        row["state"] = IGNORED
        return
    if not have_orch:
        if not row.get("no_orch"):
            row["no_orch"] = True
            events.append({"event": NO_ORCH, "session": sid, "name": name, "why": why})
        return
    if dry_run:
        events.append({"event": "would stop", "session": sid, "name": name, "why": why})
        return
    fail = stop(e) if stop else "no way to stop"
    if fail:
        events.append({"event": "hard stop failed", "session": sid, "name": name, "why": f"{why}; {fail}"})
        return
    row.update(state=STOPPED, stopped_at=iso(now), why=why)
    events.append({"event": "stopped", "session": sid, "name": name, "why": why})
    if mark_stopped:
        mark_stopped(e)


def _recheck_done(row, e, sid, now, minutes, dry_run, events, tool_at, prompt_at, jobs, is_orch=False) -> None:
    """A session already stopped or complied, at a later pass. A stopped one the owner has since written to is
    approved (the queue stops refusing it). One that complied and is busy again with new tool activity or a new
    queued job is surfaced once, never hard-stopped: ending a turn is complying, but a session that re-wakes
    itself and keeps working past the line is something the orchestrator should see."""
    from interjector import board as B
    told_at = epoch(row.get("told_at")) or now
    p = prompt_at(e, told_at) if prompt_at else None
    if p is not None:
        row.update(state=APPROVED, approved_at=iso(p), strikes=0)
        row.pop("resumed", None)
        events.append({"event": "approved by a user prompt (never hard-stopped)", "session": sid,
                       "name": row["name"]})
        return
    if is_orch or row.get("state") != COMPLIED or row.get("resumed") or B._state(e) != "busy":
        return
    if not epoch(row.get("complied_at")):
        # A row saved before complied_at existed: its tool calls since it was told may be the compliance itself.
        row["complied_at"] = iso(now)
        return
    since = epoch(row.get("complied_at"))
    due = epoch(row.get("next_check")) or (since + minutes * 60)
    if now < due:
        return
    row["next_check"] = iso(now + minutes * 60)
    why = kept_working(sid, since, tool_at(e) if tool_at else None, jobs)
    if why:
        row["resumed"] = iso(now)
        events.append({"event": RESUMED, "session": sid, "name": row["name"],
                       "why": why.replace("after it was told", "after it complied")})


def log_error(where: str, exc: BaseException) -> dict:
    """A failed pass, logged and returned as an event, so it is surfaced rather than read as 'off'."""
    ev = {"event": ERROR, "where": where, "why": f"{exc.__class__.__name__}: {str(exc)[:200]}"}
    log(ev)
    return ev


def clear_queue_file() -> bool:
    """With enforcement off, nobody stays refused by the queue on an old pass's word."""
    if not queue_file().exists():
        return False
    return _write(queue_file(), {"sessions": {}, "written": iso(time.time())})


def save(state: dict) -> bool:
    return _write(state_path(), {k: v for k, v in state.items() if k != "events"})


def stopped_ids(state: dict) -> dict:
    return {sid: {"at": r.get("stopped_at"), "why": r.get("why"), "stop": r.get("stop")}
            for sid, r in (state.get("sessions") or {}).items()
            if r.get("state") == STOPPED and sid not in (state.get("exempt") or {})}


def write_queue_file(state: dict, now: float | None = None) -> bool:
    return _write(queue_file(), {"sessions": stopped_ids(state), "written": iso(time.time() if now is None else now)})


def no_orchestrator_look(looked: dict, now: float | None = None) -> dict:
    """A pass forced to a dry run (it ran in a session that is not the orchestrator) while a stop is in force and
    no orchestrator was identified: nobody is told. Logged once per stop and added to the pass's events, so the
    poll surfaces it. The saved stopped sessions are kept for the queue while that stop is still in force, so
    their jobs stay refused when only such passes run. Call it with the lock held."""
    return _look(looked, NO_ORCH_LOOK, "stop-enforce-no-orchestrator.json",
                 "no session holds the orchestrator role; the timer or the owner's own pass tells the sessions", now)


def other_orchestrator_look(looked: dict, holders=(), now: float | None = None) -> dict:
    """A pass forced to a dry run while another session holds the orchestrator role: nothing was told, checked or
    stopped by it, and the holder's own poll or the timer does that. Logged once per stop and surfaced by the
    poll, like no_orchestrator_look. Call it with the lock held."""
    return _look(looked, LOOK_ONLY, "stop-enforce-look-only.json",
                 "this pass ran in a session that is not the orchestrator, so it only looked; the orchestrator's "
                 "own poll or the timer acts", now)


def _look(looked: dict, event: str, mark_name: str, why: str, now: float | None) -> dict:
    now = time.time() if now is None else now
    stops = [s for s in looked.get("active") or () if s]
    if not stops:
        return looked
    ev = {"event": event, "session": stops[0], "name": "this stop", "why": why}
    looked.setdefault("events", []).append(ev)
    mark = state_path().with_name(mark_name)
    if _read(mark).get("stop") != stops[0] and _write(mark, {"stop": stops[0], "at": iso(now)}):
        log(ev, now)
    saved = load_state()
    if set(saved.get("active") or ()) & set(stops):
        write_queue_file(saved, now)
    return looked


# ---- what the board and the poll read ----------------------------------------------------------
def view(now: float | None = None) -> dict:
    """The board's `stop_enforcement` block: {"active": bool, "stops": [ids], "ran": iso, "counts": {state: n},
    "sessions": [{"session", "name", "project", "state", "stop", "told_at", "checked_at", "stopped_at", "why",
    "orchestrator"}], "exempt": [{"session", "until", "why", "by"}], "order": {...} | null, "log": path}."""
    st = load_state()
    rows = []
    counts = {TOLD: 0, COMPLIED: 0, STOPPED: 0, EXEMPT: 0, IGNORED: 0, APPROVED: 0}
    for sid, r in sorted((st.get("sessions") or {}).items()):
        rows.append({"session": sid, "name": r.get("name") or "", "project": r.get("project") or "",
                     "state": r.get("state"), "stop": r.get("stop"), "told_at": r.get("told_at"),
                     "checked_at": r.get("checked_at"), "stopped_at": r.get("stopped_at"), "why": r.get("why"),
                     "orchestrator": bool(r.get("orchestrator"))})
        if r.get("state") in counts:
            counts[r["state"]] += 1
    ex = [dict(session=sid, **{k: (v or {}).get(k) for k in ("until", "why", "by")})
          for sid, v in sorted((st.get("exempt") or {}).items())]
    return {"active": bool(st.get("active")), "stops": list(st.get("active") or []), "ran": st.get("ran"),
            "counts": counts, "sessions": rows, "exempt": ex, "order": read_order(), "log": str(log_path())}


def board_line() -> str | None:
    v = view()
    if not v["active"]:
        return None
    c = v["counts"]
    return (f"Stop enforced: {c[TOLD]} told, {c[COMPLIED]} complied, {c[STOPPED]} stopped"
            + (f", {c[EXEMPT]} exempt" if c[EXEMPT] else "")
            + (f", {c[APPROVED]} approved by a user prompt" if c[APPROVED] else "")
            + (f", {c[IGNORED]} kept working (orchestrator)"
                                                                    if c[IGNORED] else ""))


def poll_findings(state: dict | None) -> list:
    """(key, line) for the poll: each hard stop, each failure and the orchestrator's own message, once per
    stop. Keyed by the state, so they persist while the stop is in force."""
    out = []
    if not state:
        return out
    for sid, r in (state.get("sessions") or {}).items():
        name = r.get("name") or sid
        if r.get("state") == STOPPED:
            out.append((f"stop-enforce:{r.get('stop')}:{sid}:stopped",
                        f"stop enforcement: stopped {name} ({r.get('why') or 'it kept working'})"))
        elif r.get("state") == TOLD and r.get("orchestrator"):
            out.append((f"stop-enforce:{r.get('stop')}:{sid}:told",
                        "stop enforcement: a usage stop is in force and every session was told; finish the current "
                        "step, write state and end the turn"))
    for ev in state.get("events") or ():
        if ev.get("event") in ("hard stop failed", "message refused", UNVERIFIABLE, NO_ORCH, NO_ORCH_LOOK, LOOK_ONLY,
                          RESUMED, ERROR):
            out.append((f"stop-enforce:{ev['event']}:{ev.get('session')}",
                        f"stop enforcement: {ev['event']} for {ev.get('name') or ev.get('session')}: {ev.get('why')}"))
    return out
