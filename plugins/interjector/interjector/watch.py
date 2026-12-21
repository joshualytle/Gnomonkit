"""Interjector watcher: reads sessions' event logs and writes watcher notes from deterministic rules.

v1 rule, repeated failure: the same command failing FAIL_LIMIT times in a session gets one comment
asking Claude to change approach or explain, once per distinct command. Model-based judging comes
later, each rule measured in Bench before it ships. Every comment respects the watcher budget
(ij_store.comment_budget_ok).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import ij_store as S  # noqa: E402

FAIL_LIMIT = 3


def _state(sid: str) -> dict:
    try:
        return json.loads((S.session_dir(sid) / "watch_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"offset": 0, "fails": {}, "flagged": []}


def _save(sid: str, st: dict) -> None:
    S._atomic_write(S.session_dir(sid) / "watch_state.json", st)


def check_session(sid: str) -> int:
    """Process new events for one session. Returns the number of notes written."""
    st = _state(sid)
    path = S.session_dir(sid) / "events.jsonl"
    if not path.is_file():
        return 0
    with open(path, "rb") as fh:
        fh.seek(st["offset"])
        chunk = fh.read()
    complete = chunk[: chunk.rfind(b"\n") + 1]          # leave a half-written last line for next time
    st["offset"] += len(complete)
    written = 0
    for line in complete.decode("utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("ok") is False and ev.get("tool") in ("Bash", "PowerShell"):
            target = ev.get("target") or ""
            st["fails"][target] = st["fails"].get(target, 0) + 1
            if st["fails"][target] >= FAIL_LIMIT and target not in st["flagged"] and S.comment_budget_ok(sid):
                shown = S.sanitize(" ".join(target.split()))[:120]     # one line, no forged labels
                S.write_note(sid, "comment",
                             f"`{shown}` has failed {st['fails'][target]} times this session. "
                             "Change approach or explain why retrying is right before running it again.",
                             "watcher")
                st["flagged"].append(target)
                written += 1
    _save(sid, st)
    return written


RETAIN_DAYS = 14
ACTIVE_S = 86400


def prune(days: int = RETAIN_DAYS) -> int:
    """Delete the Interjector's own session folders idle for longer than `days` (events, notes, guesses).
    Only folders under $GNOMONKIT_HOME/interjector that hold an events.jsonl are ever touched."""
    import shutil
    root, removed = S.home(), 0
    if not root.is_dir():
        return 0
    cutoff = time.time() - days * 86400
    for d in root.iterdir():
        ev = d / "events.jsonl"
        if d.is_dir() and ev.is_file() and ev.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    return removed


def _active_sessions() -> list[str]:
    root = S.home()
    if not root.is_dir():
        return []
    now = time.time()
    return [d.name for d in root.iterdir()
            if (d / "events.jsonl").is_file() and now - (d / "events.jsonl").stat().st_mtime < ACTIVE_S]


AUTO_STOP_EVERY_S = 300
_DISPATCH = None


def _dispatch():
    global _DISPATCH
    if _DISPATCH is None:
        import importlib.util
        path = Path(__file__).resolve().parents[1] / "skills" / "session-dispatch" / "dispatch.py"
        spec = importlib.util.spec_from_file_location("ij_session_dispatch", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _DISPATCH = mod
    return _DISPATCH


def revive_after_restart(**retry) -> dict:
    """session-dispatch's revive, once when the long-running watcher starts (usually at logon): resume the
    background sessions dispatch started that a restart ended. Off with [dispatch] revive = false; never
    raises into the loop. It does not wait for another run's lock (that would hold up the loop): when another
    run holds it, or the list could not be read, the loop tries again every few minutes (REVIVE_RETRIES, each
    with one read: `retry` is read_tries=1) until a run of its own checks. A revive that raises is retried too."""
    try:
        return _dispatch().revive_sessions(hidden=True, lock_wait=0, **retry)
    except Exception:  # noqa: BLE001 - the watcher's other work goes on; it tries again on its loop
        return {"retry": True}


REVIVE_RETRIES = 12              # tries on the loop's AUTO_STOP_EVERY_S beat (an hour at five minutes)


def heartbeat() -> bool:
    """session-dispatch's heartbeat: which dispatched sessions run now, for the revive after a restart. Never
    raises into the loop."""
    try:
        return bool(_dispatch().heartbeat())
    except Exception:  # noqa: BLE001 - the watcher's other work goes on
        return False


def auto_stop_finished() -> list:
    """session-dispatch's stop-finished: stop the subs it started that have finished (roles.finished).
    A no-op without records or with auto_stop off; never raises into the loop."""
    try:
        return _dispatch().stop_finished()
    except Exception:  # noqa: BLE001 - the watcher's other work goes on
        return []


def resume_after_limit() -> dict:
    """session-dispatch's limit-resume: resume one background session the plan's usage limit stopped, once its
    window reset. Off with [dispatch] limit_resume = false; reads nothing more than the roles file when no
    dispatched session is live; never raises into the loop."""
    try:
        return _dispatch().limit_resume_sessions(hidden=True)
    except Exception:  # noqa: BLE001 - the watcher's other work goes on
        return {}


LEFTOVERS_EVERY_S = 6 * 3600


def refresh_leftovers() -> dict:
    """session-dispatch's dry sweep (no fetch, nothing changed), so the SessionStart nudge counts what is
    left over now. Never raises into the loop."""
    try:
        return _dispatch().refresh_leftovers()
    except Exception:  # noqa: BLE001 - the watcher's other work goes on
        return {}


_revive_gave_up = {"pending": False}


def _revive_again(out) -> bool:
    """Whether the watcher's revive did not get to check (another run held the lock, the session list could not
    be read, any other error, or no result at all) and so should be tried again on the loop. An error or an
    empty result gets a line in revive.log, so the retrying never stops without a trace."""
    out = out or {}
    again = bool(out.get("lock_busy") or out.get("retry") or out.get("error") or not out)
    if again and not (out.get("lock_busy") or out.get("retry")):
        _revive_log("watcher's revive did not check: " + str(out.get("error") or "no result") + "; it tries again")
    _revive_gave_up["pending"] = again
    return again


def _revive_log(text: str) -> None:
    """One line in dispatch/revive.log (where the logon run writes too). Never raises."""
    try:
        with open(_dispatch().dispatch_dir() / "revive.log", "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + text + "\n")
    except Exception:  # noqa: BLE001 - the watcher's other work goes on
        pass


def _revive_exhausted() -> None:
    """Every retry of the watcher's revive found the lock held or the list unreadable: alert once per boot,
    remembered in dispatch/revive-retry-alert.json, so a watcher started again after it does not alert again."""
    _revive_gave_up["pending"] = False
    try:
        D = _dispatch()
        boot = D.RV.boot_time()
        mark = D.dispatch_dir() / "revive-retry-alert.json"
        try:
            last = D.RV.epoch(json.loads(mark.read_text(encoding="utf-8")).get("boot"))
        except (OSError, ValueError, AttributeError):
            last = None
        if boot is not None and last is not None and abs(last - boot) < D.RV.SAME_S:
            return
    except Exception:  # noqa: BLE001 - unknown whether it was sent: send it (at worst once more)
        D = None
    try:
        D = D or _dispatch()
        text = ("Gnomonkit dispatch, after the restart: the watcher's revive could not check for an hour "
                f"({REVIVE_RETRIES} tries: the lock was held or the session list could not be read). "
                "Run `dispatch.py revive --dry-run --all` to see what is left.")
        _revive_log(text)
        got = D.send_alert(text)
    except Exception:  # noqa: BLE001 - the watcher's other work goes on
        return
    if got != "alert sent":
        return                      # not sent: not marked, so a restarted watcher tries the alert again
    try:
        (D.dispatch_dir() / "revive-retry-alert.json").write_text(
            json.dumps({"boot": D.RV.iso(D.RV.boot_time()), "at": D.RV.iso(time.time())}), encoding="utf-8")
    except Exception:  # noqa: BLE001 - the alert went out; at worst a restarted watcher sends it again
        pass


def run(session: str | None = None, once: bool = False, interval: float = 5.0) -> int:
    last_prune = last_auto = last_left = 0.0
    last_revive = time.time()
    revive_tries = 0
    if not session and not once:
        revive_tries = REVIVE_RETRIES if _revive_again(revive_after_restart()) else 0
    while True:
        if time.time() - last_prune > 3600:
            prune()
            last_prune = time.time()
        # The global stop of finished subs belongs to the long-running watcher, not a one-session or one-shot run.
        if not session and not once and time.time() - last_auto >= AUTO_STOP_EVERY_S:
            if revive_tries and time.time() - last_revive >= AUTO_STOP_EVERY_S:
                # Another run held revive's lock, or the session list could not be read, when this watcher started:
                # look again until a run of its own checked; say so once if it never did.
                revive_tries = revive_tries - 1 if _revive_again(revive_after_restart(read_tries=1)) else 0
                last_revive = time.time()
                if revive_tries == 0 and _revive_gave_up["pending"]:
                    _revive_exhausted()
            heartbeat()
            auto_stop_finished()
            resume_after_limit()
            last_auto = time.time()
        if not session and not once and time.time() - last_left >= LEFTOVERS_EVERY_S:
            refresh_leftovers()
            last_left = time.time()
        for sid in [session] if session else _active_sessions():
            check_session(sid)
        if once:
            return 0
        time.sleep(interval)
