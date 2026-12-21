"""Turn-end nudge: a background primary's last reply ends its turn, and nothing prompts it again.

A primary dispatch started in the background that ends its turn while subs it started still run goes idle
(agent state `done`) until a sub messages it, the tick runs or the owner types. That is usually right: it
waits for its subs, and holding the turn would only buy a model turn that says so. So this runs at Stop and
holds the turn only when the tick found work the primary can start (keepgoing.startable_for, written by the
keep-working pass) and it set up no wake-up of its own; never for the same work twice in a row. Otherwise it
leaves a reminder that costs no turn (read at the next tool call), at most once per
`dispatch.turn_end_remind_minutes`.

The smallest mechanism that works: a local read of the dispatch records and the tick's startable record (no
network), the session list for the count of running subs, one hold per turn (the Stop hook's own marker), and
nothing for a tab primary, a sub, or a session dispatch did not start.
`dispatch.turn_end_nudge = false` (or GNOMONKIT_DISPATCH_TURN_END_NUDGE=off) turns it off. Fails open.
"""
from __future__ import annotations

import os
import re
import sys

LABEL = "INTERJECTOR (turn end, automatic): "
# A turn that already set up its own wake-up has nothing to be nudged about.
_WAKE_TOOL = re.compile(r"^(?:ScheduleWakeup|CronCreate|RemoteTrigger)$")
# The Stop hook's own timeout is 15 s, so the session-list call gets a short one of its own: a slow or hung
# `claude agents` must cost the turn end a moment, not the whole hook (and with it the nudge).
LIST_TIMEOUT_S = 3


def _roles():
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    if root not in sys.path:
        sys.path.insert(0, root)
    from interjector import roles as R
    return R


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


def _fetch_entries():
    """The session list (`claude agents --json --all`), or None when it can't be read (then the records alone
    decide, as before)."""
    try:
        from interjector import board as B
        entries, error = B.fetch_agents(timeout=LIST_TIMEOUT_S)
        return None if error else entries
    except Exception:  # noqa: BLE001 - the nudge is advisory: an unreadable list leaves the old behaviour
        return None


def _dead_states() -> set:
    from interjector import board as B
    return B.DEAD_STATES


def _ran_here(rec: dict) -> bool:
    """True when the record says the sub ran on the local host: it names no host (dispatch writes a record in
    the store of the machine that runs the session), or names `local` or the local host name."""
    host = str(rec.get("host") or "").strip().lower()
    if host in ("", "local"):
        return True
    import platform
    return host == platform.node().strip().lower()


def running_subs(store: dict, key: str, rec: dict, sid: str, entries=None) -> list:
    """Names of the subs this primary started that have not reported done, merged or stopped. With the session
    list (`entries`, None when it could not be read), a sub is left out only on firm evidence it is gone: the
    list shows it in a dead state, or does not show it at all and its record says it ran on the local host (the
    list is local only). An entry with no status or an unknown one, and a sub recorded on another host, keep
    being named: a record outlives a session that ended without `done`, but a sub that really runs must not
    be hidden. One sub is counted once: a resume can leave it two records under one name."""
    ids = {x for x in (key, sid, str(rec.get("sessionId") or "")) if x}
    names = set()
    for k, r in store.items():
        if not isinstance(r, dict) or r.get("role") != "sub" or not r.get("bg"):
            continue
        if r.get("done") or r.get("merged") or r.get("stopped") or r.get("retired"):
            continue
        if entries is not None:
            e = _roles().entry_for(entries, k, r)
            if e is None:
                if _ran_here(r):
                    continue
            elif str(e.get("state") or "").lower() in _dead_states():
                continue
        if str(r.get("parent_id") or "") in ids or (rec.get("name") and r.get("parent") == rec.get("name")
                                                      and str(r.get("project") or "") == str(rec.get("project") or "")):
            names.add(str(r.get("name") or r.get("task") or k))
    return sorted(names)


def overdue_lines(project: str, now: float | None = None) -> list:
    """Ids of the project's work-log lines past their check (core's `gnomonkit orch`, docs/ORCH-LOG.md), read
    from its file directly: a hook does not start core for this. [] when there is no log or it can't be read."""
    import datetime as _dt
    import json
    import time
    name = os.path.basename(str(project or "").replace("\\", "/").rstrip("/"))
    if not name:
        return []
    home = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    home = os.path.abspath(os.path.expanduser(home)) if home else os.path.join(os.path.expanduser("~"), ".gnomonkit")
    checks: dict = {}
    try:
        with open(os.path.join(home, "orchlog", name + ".jsonl"), encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not r["id"]:
                    continue
                if r.get("event") == "add" and r["id"] not in checks:
                    checks[r["id"]] = r.get("check")
                elif r.get("event") == "note" and r["id"] in checks and r.get("check"):
                    checks[r["id"]] = r["check"]
                elif r.get("event") == "close":
                    checks.pop(r["id"], None)
    except OSError:
        return []
    now = time.time() if now is None else now
    out = []
    for i, c in checks.items():
        try:
            t = _dt.datetime.fromisoformat(str(c).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            continue
        if (t if t.tzinfo else t.astimezone()).timestamp() <= now:
            out.append(i)
    return out


def _keepgoing():
    _roles()                                   # puts the plugin root on the path
    from interjector import keepgoing as KG
    return KG


def _remind_s(R) -> float:
    try:
        return float(R.setting("turn_end_remind_minutes")) * 60
    except (TypeError, ValueError):
        return 3600.0


def _subs_part(subs: list, verified: bool) -> str:
    seen = ", ".join(subs[:5]) + (f" and {len(subs) - 5} more" if len(subs) > 5 else "")
    how = "" if verified else ", by their records (the session list could not be read)"
    return f"{len(subs)} sub-session(s) it started still run{how} ({seen})"


def _remind(sid: str, st: dict, subs: list, verified: bool, late: list, now: float, every_s: float,
            tracked: bool = True) -> None:
    """Leave the non-blocking reminder, at most once per `every_s`: it is read at the session's next tool call
    and costs no turn of its own. `tracked` False (no fresh startable record) says so: the nudge is then blind."""
    last = st.get("reminded")
    if isinstance(last, (int, float)) and 0 <= now - last < every_s:
        return
    import ij_store as S
    log = (f" Your work log has {len(late)} line(s) past their check ({', '.join(late[:6])}); the tick settles "
           "the ones that only need their check moved." if late else "")
    S.write_note(sid, "comment", "this session is a background primary and " + _subs_part(subs, verified)
                 + ". When you end a turn with nothing you can start, just end it: their messages and the tick "
                 "wake you, and no line saying you wait is needed. The turn end is held only when the tick knows "
                 "work you can start." + ("" if tracked else
                 " Work you could start is not tracked now (dispatch.keep_working is off, or the tick has not "
                 "recorded it in two hours), so no turn end is held: look at `work next` yourself before you end "
                 "a turn.") + log, "dispatch")
    st["reminded"] = now


def watcher_alerts(project) -> list:
    """The health check's findings that the dispatch watcher (or every check) has stopped, when `project` is the
    orchestrator's: read from health.json, a local file. [] otherwise."""
    _roles()
    import gk_grants as GR
    orch = str(GR.orchestrator_project()[0] or "")
    name = lambda p: os.path.basename(str(p or "").replace("\\", "/").rstrip("/")).lower()  # noqa: E731
    if not orch or name(orch) != name(project):
        return []
    from interjector import health as HL
    return [str(f.get("text") or f.get("id")) for f in HL.watcher_findings(HL.load_state())]


def watcher_note(sid: str, rec: dict, now: float) -> bool:
    """Leave the orchestrator's primary a note (no turn of its own) that the watcher has stopped, at most once per
    `dispatch.turn_end_remind_minutes`: the path that does not depend on the watcher or on a message grant."""
    alerts = watcher_alerts(rec.get("project") or rec.get("folder"))
    if not alerts:
        return False
    import ij_store as S
    st = S.load_state(sid)
    st = st if isinstance(st, dict) else {}
    last = st.get("watch_alert_at")
    if isinstance(last, (int, float)) and 0 <= now - last < _remind_s(_roles()):
        return False
    S.write_note(sid, "comment", "the health check found the dispatch watcher is not running, so findings that need "
                 "you may not reach you: " + " | ".join(alerts[:3]) + ". Check the watcher (`dispatch.py watch "
                 "--install`, then `dispatch.py watch` once); do not start a poll in this session.", "dispatch")
    st["watch_alert_at"] = now
    try:
        S.save_state(sid, st)
    except OSError:
        pass
    return True


def check(sid: str, prompt_id: str, tools=(), now: float | None = None) -> str | None:
    """The hold text for this turn end, or None.

    Holds only for the case that needs it: a background primary whose subs still run, that set up no wake-up of
    its own this turn, and for which the tick found work it can start (keepgoing.startable_for). Never the same
    work twice in a row. Otherwise, at most once per `turn_end_remind_minutes`, a reminder that costs no turn."""
    import time
    R = _roles()
    if not sid or not R.setting("turn_end_nudge") or _level("turn_end_nudge") == "off":
        return None
    if any(_WAKE_TOOL.match(t) for t in tools):
        return None
    store = R.load()
    key = next((k for k, r in store.items() if isinstance(r, dict)
                and sid in (k, str(r.get("sessionId") or ""))), None)
    rec = store.get(key) if key else None
    if not rec or rec.get("role") != R.PRIMARY or rec.get("retired") or not rec.get("bg") \
            or rec.get("client") in ("tab", "vscode"):
        return None                       # a tab primary is reopened by its client; a sub reports done
    try:
        watcher_note(sid, rec, time.time() if now is None else now)
    except Exception:  # noqa: BLE001 - fails open: the board's health section still shows it
        pass
    if not running_subs(store, key, rec, sid):
        return None                       # no record says a sub runs: no need to ask the session list
    entries = _fetch_entries()            # the list is read once per hook run
    subs = running_subs(store, key, rec, sid, entries)
    if not subs:
        return None
    now = time.time() if now is None else now
    import ij_store as S
    st = S.load_state(sid)
    st = st if isinstance(st, dict) else {}
    te = st.get("turn_end") if isinstance(st.get("turn_end"), dict) else {}
    try:
        late = overdue_lines(rec.get("project") or "", now)
    except Exception:  # noqa: BLE001 - a broken log must never cost the nudge its sub-running part
        late = []
    try:
        KG = _keepgoing()
        work = KG.startable_for((rec.get("sessionId"), sid, key, KG.startable_key(rec.get("project"), rec.get("name"))),
                                now)
    except Exception:  # noqa: BLE001 - unknown work is no work: never a hold on a guess
        work = None
    reason = None
    if work:
        reason = (LABEL + "this session is a background primary and " + _subs_part(subs, entries is not None)
                  + f", and the tick found {len(work)} work item(s) you can start ({', '.join(work[:5])}). Ending "
                  "the turn now leaves them waiting until a sub's message or the owner wakes you. Start the next "
                  "one (`work next`, through a sub as usual), or schedule a one-off wake-up for a named event "
                  "(ScheduleWakeup; never a recurring one, the scripted poll does that; for a pull request's "
                  "checks or a queue job, `gnomonkit wait-ci <n>` or `wait-job <id>` run in the background "
                  "wakes you once), or hand off with "
                  "`dispatch.py handoff`. If none can start now, say why on the item and end the turn."
                  + _footer("turn_end_nudge"))
        if te.get("held_refs") == sorted(work):
            reason = None                 # this work was held for once: not again until it changes
    if work:
        te["held_refs"] = sorted(work)
    else:
        te.pop("held_refs", None)         # the record is gone or empty: new work is news again
    te.pop("last_hold", None)
    if not reason:
        _remind(sid, te, subs, entries is not None, late, now, _remind_s(R), tracked=work is not None)
    st["turn_end"] = te
    try:
        S.save_state(sid, st)
    except OSError:
        pass
    return reason
