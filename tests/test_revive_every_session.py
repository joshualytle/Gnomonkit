"""revive brings back every session a restart killed, and accounts for the rest (#853, the third round).

The case: a revive run can read the session list before Claude Code's daemon has started again after the
boot, when the records still show the sessions that were busy at the restart as they were (or not yet
settled), so only the idle ones would be resumed; a second run that finds the lock held must not end having
checked nothing; and a session left ended must not go unmentioned.

  a. a session busy at the restart is resumed: a list read before the daemon started (a process it shows is
     not real; a "failed" with no end time written yet) does not hide it;
  b. an overlapping run never makes a run do nothing: the logon run waits for the lock and re-checks under the
     same anchor; a run that read the list before the daemon started looks again after its first resume;
  c. every session that ran at the restart and is not resumed gets a line with its name and why, in the run's
     output, revive.json and the audit log;
  d. subs follow the same rules: a busy sub is resumed, a finished one is named with its reason.

Synthetic data only: made-up projects and ids, times relative to a made-up boot.
"""
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import revive as RV  # noqa: E402
from interjector import roles as R  # noqa: E402

H = 3600.0
BOOT = 1_790_000_000.0
PREVIOUS = BOOT - 30 * H               # the restart before this one


def load_dispatch():
    spec = importlib.util.spec_from_file_location(
        "ij_dispatch_853v3", ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def entry(i, state="working", role_name="proj%d:main", started=None, alive=False):
    e = {"id": "ev%02d" % i, "sessionId": "5555-%d" % i, "name": role_name % i, "kind": "background",
         "cwd": str(ROOT), "state": state, "startedAt": int((started or BOOT - 3 * H) * 1000)}
    if alive:
        e.update(pid=900 + i, status="busy")
    return e


def rec(e, **fields):
    return dict({"role": "primary", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"]}, **fields)


def pick(store, entries, jobs=None, anchor=BOOT, trust_live=True, check_pr=None, sighted=()):
    jobs = jobs or {}
    rows = RV.select(store, entries, anchor, PREVIOUS, BOOT + 120, BOOT, entry_for=R.entry_for,
                     job=lambda e: jobs.get(e.get("id"), {"createdAt": RV.iso(BOOT - 3 * H)}),
                     trust_live=trust_live, check_pr=check_pr, sighted=sighted)
    return {r["id"]: r for r in rows}


# ---- a. a session busy at the restart is resumed ------------------------------------------------------------
def test_a_failed_session_whose_end_the_daemon_has_not_written_yet_is_resumed():
    e = entry(1, "failed")
    jobs = {"ev01": {"createdAt": RV.iso(BOOT - 3 * H), "updatedAt": RV.iso(BOOT - 30)}}   # no lastTerminalAt
    rows = pick({"ev01": rec(e)}, [e], jobs)
    assert rows["ev01"]["action"] == "resume" and rows["ev01"]["was"] == "working"
    # one that ended before the restart, with its end written, stays ended
    jobs["ev01"]["lastTerminalAt"] = RV.iso(BOOT - 5 * H)
    assert pick({"ev01": rec(e)}, [e], jobs)["ev01"]["reason"] == "it failed before the restart"
    # one with no end time that last changed long before the restart stays ended, and is not named as running
    jobs["ev01"] = {"createdAt": RV.iso(BOOT - 20 * H), "updatedAt": RV.iso(BOOT - 18 * H)}
    row = pick({"ev01": rec(e)}, [e], jobs)["ev01"]
    assert row["action"] == "skip" and "ran" not in row


def test_a_process_the_list_shows_before_the_daemon_started_is_not_real():
    e = entry(1, "working", alive=True)
    store = {"ev01": rec(e)}
    assert pick(store, [e])["ev01"]["reason"] == "already running"           # the daemon is up: believed
    rows = pick(store, [e], trust_live=False)
    assert rows["ev01"]["action"] == "resume" and rows["ev01"]["was"] == "working"


def test_the_daemon_has_started_since_the_boot_only_when_its_status_file_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(RV, "config_dir", lambda: tmp_path)
    assert RV.daemon_started(BOOT) is None                                    # no status file: unknown
    (tmp_path / "daemon.status.json").write_text(json.dumps({"writtenAt": int((BOOT - 2 * H) * 1000)}))
    assert RV.daemon_started(BOOT) is False
    (tmp_path / "daemon.status.json").write_text(json.dumps({"writtenAt": int((BOOT + 90) * 1000)}))
    assert RV.daemon_started(BOOT) is True
    assert RV.daemon_started(None) is None


# ---- b. an overlapping run never makes a run do nothing --------------------------------------------------------
def test_a_logon_run_after_the_watchers_run_keeps_its_anchor():
    state = {"anchor": RV.iso(BOOT), "previous_anchor": RV.iso(PREVIOUS), "at_logon": False}
    assert RV.anchors(state, BOOT + 150, True, BOOT) == (BOOT, PREVIOUS)
    # a sign-out and sign-in later, after a logon run of this boot: a new anchor, as before
    state = {"anchor": RV.iso(BOOT + 200), "previous_anchor": RV.iso(PREVIOUS), "at_logon": True}
    assert RV.anchors(state, BOOT + 5 * H, True, BOOT) == (BOOT + 5 * H, BOOT + 200)
    # ... even when the watcher's run came between and kept that logon anchor (its flag says not at logon)
    state = dict(state, at_logon=False)
    assert RV.anchors(state, BOOT + 5 * H, True, BOOT) == (BOOT + 5 * H, BOOT + 200)
    # a logon run a minute after the boot took its own time: the watcher's flag after it does not make it the boot's
    state = {"anchor": RV.iso(BOOT + 60), "previous_anchor": RV.iso(PREVIOUS), "at_logon": False, "anchor_from": "logon"}
    assert RV.anchors(state, BOOT + 5 * H, True, BOOT) == (BOOT + 5 * H, BOOT + 60)


def test_a_lock_taken_before_the_boot_has_no_holder(tmp_path, monkeypatch):
    import os
    D = load_dispatch()
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    held = D._revive_lock()
    os.utime(held, (time.time() - 600, time.time() - 600))
    monkeypatch.setattr(D.RV, "boot_time", lambda: time.time() - 300)       # it was taken before this boot
    assert D._revive_lock() is not None


def test_a_run_that_finds_the_lock_held_waits_for_it(tmp_path, monkeypatch):
    D = load_dispatch()
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    lock = D._revive_lock()
    assert lock is not None and D._revive_lock() is None                      # held: no wait, no lock
    waits = []

    def other_run_ends(s):
        waits.append(s)
        if len(waits) == 3:
            lock.unlink()
    monkeypatch.setattr(D, "_sleep", other_run_ends)
    got = D._revive_lock(600)
    assert got is not None and len(waits) == 3


def _wire(D, monkeypatch, tmp_path, lists, daemon, store):
    """revive_sessions against synthetic lists: each fetch returns the next list; nothing starts."""
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    real = R.setting
    monkeypatch.setattr(D.R, "setting", lambda k: True if k == "revive" else real(k))
    fetches = iter(lists)
    last = {"v": lists[-1]}

    def fetch():
        try:
            last["v"] = next(fetches)
        except StopIteration:
            pass
        if isinstance(last["v"], str):                      # a read that fails: its error text
            return [], last["v"]
        return last["v"], None
    monkeypatch.setattr(D.B, "fetch_agents", fetch)
    monkeypatch.setattr(D.R, "load", lambda: store)
    monkeypatch.setattr(D.R, "sync_kinds", lambda entries: store)
    monkeypatch.setattr(D.RV, "boot_time", lambda: BOOT)
    daemon_seq = iter(daemon)
    monkeypatch.setattr(D.RV, "daemon_started", lambda boot: next(daemon_seq, daemon[-1]))
    # Claude Code's job records (select reads them through job_record): settled by the daemon after the boot
    cfg = tmp_path / "cfg"
    monkeypatch.setattr(D.RV, "config_dir", lambda: cfg)
    for e in [x for lst in lists if not isinstance(lst, str) for x in lst]:
        d = cfg / "jobs" / e["id"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps({"createdAt": RV.iso(BOOT - 3 * H), "updatedAt": RV.iso(BOOT - 60),
                                                  "lastTerminalAt": RV.iso(BOOT + 100)}), encoding="utf-8")
    monkeypatch.setattr(D.RV, "last_sighting", lambda boot: {})
    monkeypatch.setattr(D, "_restart_evidence", lambda boot, anchor, previous: ({}, lambda e, r: None, {}))
    monkeypatch.setattr(D, "_decide", lambda event, rows, *a, **k: {
        "rows": [dict(r, decision="resume", rule="restart-resumes") for r in rows]})
    monkeypatch.setattr(D, "_finish", lambda ctx, entries, dry_run, resumed=(): {})
    monkeypatch.setattr(D, "_ensure_primaries", lambda *a, **k: {})
    monkeypatch.setattr(D, "_twins_after_resume", lambda: [])
    monkeypatch.setattr(D, "check_level", lambda *a, **k: None)
    monkeypatch.setattr(D.GR, "authorize", lambda *a, **k: type("Ok", (), {"allowed": True})())
    monkeypatch.setattr(D.GR, "audit_append", lambda rec: audit.append(rec) or True)
    monkeypatch.setattr(D, "send_alert", lambda text: alerts.append(text) or "alert sent")
    monkeypatch.setattr(D, "_record", lambda *a, **k: None)
    monkeypatch.setattr(D, "_follow_new_id", lambda *a, **k: None)
    monkeypatch.setattr(D.R, "transcript_size", lambda *a, **k: 0)
    monkeypatch.setattr(D, "start", lambda project, name, brief, kind, args, resume=None, **k:
                        started.append(resume) or {"brief": "b"})
    monkeypatch.setattr(D, "_sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(D.RV, "save_state", lambda st: saved.append(st) or True)
    monkeypatch.setattr(D.RV, "load_state", lambda: {"anchor": RV.iso(PREVIOUS)})
    return fetch


audit, alerts, started, sleeps, saved = [], [], [], [], []


def _reset():
    for x in (audit, alerts, started, sleeps, saved):
        x.clear()


def test_a_run_that_read_the_list_before_the_daemon_started_looks_again(tmp_path, monkeypatch):
    """The first list has the idle primary only (the busy one's record not settled yet); its resume starts the
    daemon, which settles the busy one: the second look resumes it."""
    _reset()
    D = load_dispatch()
    idle, busy = entry(1, "done"), entry(2, "working")
    store = {"ev01": rec(idle), "ev02": rec(busy)}
    first = [idle]                                            # the busy one is not in the list read too early
    # ev01 shows no process and its record no revived_after (the stubs keep none): only the run's own memory of
    # what pass 1 resumed keeps pass 2 from resuming it twice
    second = [dict(idle, state="done"), dict(busy, state="failed")]
    _wire(D, monkeypatch, tmp_path, [first, second], [False, True], store)
    out = D.revive_sessions(hidden=True, now=BOOT + 100)
    assert started == ["5555-1", "5555-2"], out
    assert out["passes"] == 2 and sleeps == [RV.RECHECK_WAIT_S]
    assert {r["id"]: r["action"] for r in out["rows"]} == {"ev01": "resumed", "ev02": "resumed"}


def test_a_run_that_read_a_list_from_the_running_daemon_does_not_wait(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    idle = entry(1, "done")
    _wire(D, monkeypatch, tmp_path, [[idle]], [True], {"ev01": rec(idle)})
    out = D.revive_sessions(hidden=True, now=BOOT + 100)
    assert started == ["5555-1"] and out["passes"] == 1 and sleeps == []


def test_a_run_that_cannot_get_the_lock_says_who_holds_it_and_alerts(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    _wire(D, monkeypatch, tmp_path, [[]], [True], {})
    held = D._revive_lock()
    assert held is not None
    monkeypatch.setenv("GNOMONKIT_DISPATCH_REVIVE_LOCK_WAIT", "0.3")
    monkeypatch.setattr(D, "_sleep", lambda s: sleeps.append(s) or time.sleep(0.05))
    out = D.revive_sessions(at_logon=True, hidden=True, now=BOOT + 100)
    assert out.get("lock_busy") and "checked nothing" in out["summary"] and "process" in out["summary"]
    assert alerts and "checked nothing" in alerts[0]
    assert len(sleeps) >= 2                                   # it waited before it gave up
    held.unlink()


# ---- c. every session that ran and is not resumed is named, with why ----------------------------------------
def test_each_session_that_ran_and_is_left_gets_a_line_with_its_name_and_why():
    done_sub = entry(3, "done", role_name="sub:main/task-%d")
    stopped = entry(4, "stopped")
    old = entry(5, "done", started=PREVIOUS - 5 * H)                          # quiet since before the last restart
    store = {"ev03": rec(done_sub, role="sub", done="2026-01-01T00:00:00Z"), "ev04": rec(stopped),
             "ev05": rec(old)}
    rows = pick(store, [done_sub, stopped, old])
    assert rows["ev03"]["reason"] == "it reported done" and "idle between turns" in rows["ev03"]["ran"]
    assert "ran" not in rows["ev04"] and "ran" not in rows["ev05"]          # not running at the restart
    line = RV.summary(list(rows.values()))
    assert "left ended 1 that ran at the restart: sub:main/task-3 (ev03): it reported done" in line
    assert RV.not_resumed_line(rows["ev03"]).startswith("not resumed: sub:main/task-3 (ev03): it reported done")
    assert [r["id"] for r in RV.not_resumed(list(rows.values()))] == ["ev03"]


def test_the_run_keeps_the_not_resumed_list_and_audits_each(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    left = entry(3, "done", role_name="sub:main/task-%d")
    _wire(D, monkeypatch, tmp_path, [[left]], [True], {"ev03": rec(left, role="sub", done="2026-01-01T00:00:00Z")})
    out = D.revive_sessions(hidden=True, now=BOOT + 100)
    assert started == []
    assert saved and saved[-1]["not_resumed"][0]["name"] == "sub:main/task-3"
    assert saved[-1]["not_resumed"][0]["reason"] == "it reported done"
    assert any(a.get("result") == "not resumed" and a.get("name") == "sub:main/task-3" for a in audit)
    assert "left ended 1" in out["summary"]


def test_the_command_prints_the_not_resumed_line_without_all(tmp_path, monkeypatch, capsys):
    _reset()
    D = load_dispatch()
    left = entry(3, "done", role_name="sub:main/task-%d")
    _wire(D, monkeypatch, tmp_path, [[left]], [True], {"ev03": rec(left, role="sub", done="2026-01-01T00:00:00Z")})
    monkeypatch.setattr(D, "plan_revive_rows", lambda *a, **k: [])
    monkeypatch.setattr(D, "host_of", lambda args: None)
    args = D.parser().parse_args(["revive"])
    D.cmd_revive(args)
    assert "not resumed: sub:main/task-3 (ev03): it reported done" in capsys.readouterr().out


# ---- a primary resumed after this restart that ended since is resumed again ----------------------------------
def test_a_primary_resumed_after_the_restart_that_ended_since_is_resumed_again():
    """Claude Code retires a background session left idle for hours: a primary resumed at logon and retired so
    is a project with no primary, not "already resumed after this restart"."""
    p, s = entry(1, "done"), entry(2, "done", role_name="sub:main/idle-%d")
    store = {"ev01": rec(p, revived_after=RV.iso(BOOT), revived=RV.iso(BOOT + 60), resumed_from="old-1"),
             "ev02": rec(s, role="sub", revived_after=RV.iso(BOOT), revived=RV.iso(BOOT + 60))}
    rows = RV.select(store, [p, s], BOOT, PREVIOUS, BOOT + 9 * H, BOOT, entry_for=R.entry_for,
                     job=lambda e: {"createdAt": RV.iso(BOOT + 60), "updatedAt": RV.iso(BOOT + 8 * H)})
    got = {r["id"]: r for r in rows}
    assert got["ev01"]["action"] == "resume" and got["ev01"]["was"] == "retired while idle" and got["ev01"]["resumed_again"]
    assert got["ev02"]["reason"] == "already resumed after this restart"         # a sub is not a project's primary
    # just resumed (its fork not listed yet), running, or stopped on purpose: left alone
    rows = RV.select(store, [p], BOOT, PREVIOUS, BOOT + 600, BOOT, entry_for=R.entry_for, job=lambda e: {})
    assert rows[0]["reason"] == "already resumed after this restart"
    rows = RV.select(store, [dict(p, pid=5, status="idle")], BOOT, PREVIOUS, BOOT + 9 * H, BOOT,
                     entry_for=R.entry_for, job=lambda e: {})
    assert rows[0]["reason"] == "already running"
    rows = RV.select(store, [dict(p, state="stopped")], BOOT, PREVIOUS, BOOT + 9 * H, BOOT,
                     entry_for=R.entry_for, job=lambda e: {})
    assert rows[0]["reason"] == "already resumed after this restart"
    # another primary of the project runs (a successor): no second one
    succ = dict(entry(9, "done"), name="proj1:main-v2", pid=7, status="idle")
    store2 = dict(store, ev09=rec(succ, project=p["cwd"]))
    rows = {r["id"]: r for r in RV.select(store2, [p, succ], BOOT, PREVIOUS, BOOT + 9 * H, BOOT,
                                          entry_for=R.entry_for, job=lambda e: {})}
    assert rows["ev01"]["reason"] == "already resumed after this restart"
    # resumed under its own id (no resumed_from): still a project with no primary, so resumed again
    store3 = {"ev01": rec(p, revived_after=RV.iso(BOOT), revived=RV.iso(BOOT + 60))}
    rows = RV.select(store3, [p], BOOT, PREVIOUS, BOOT + 9 * H, BOOT, entry_for=R.entry_for, job=lambda e: {})
    assert rows[0]["action"] == "resume" and rows[0]["was"] == "retired while idle"
    # ... but not while a fork the record did not follow runs under its name
    fork = dict(entry(8, "done"), name=p["name"], pid=8, status="idle")
    rows = {r["id"]: r for r in RV.select(store3, [p, fork], BOOT, PREVIOUS, BOOT + 9 * H, BOOT,
                                          entry_for=R.entry_for, job=lambda e: {})}
    assert rows["ev01"]["reason"] == "already resumed after this restart"


def test_a_logon_run_that_kept_the_boot_anchor_lets_a_later_sign_in_take_a_new_one():
    """The watcher's run takes the boot, the logon run keeps it and marks it a logon's: a sign-out and sign-in
    hours later is a new anchor."""
    D_state = {"anchor": RV.iso(BOOT), "previous_anchor": RV.iso(PREVIOUS), "at_logon": False, "anchor_from": "boot"}
    assert RV.anchors(D_state, BOOT + 150, True, BOOT) == (BOOT, PREVIOUS)
    after_logon = dict(D_state, at_logon=True, anchor_from="logon")       # what the logon run saves
    assert RV.anchors(after_logon, BOOT + 9 * H, True, BOOT) == (BOOT + 9 * H, BOOT)


def test_the_logon_run_saves_its_kept_anchor_as_a_logons(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    _wire(D, monkeypatch, tmp_path, [[]], [True], {})
    monkeypatch.setattr(D.RV, "load_state", lambda: {"anchor": RV.iso(BOOT), "previous_anchor": RV.iso(PREVIOUS),
                                                     "at_logon": False, "anchor_from": "boot"})
    out = D.revive_sessions(at_logon=True, hidden=True, now=BOOT + 150)
    assert out["anchor"] == RV.iso(BOOT)                                     # kept the boot anchor
    assert saved[-1]["anchor_from"] == "logon"                               # but a later sign-in takes a new one


# ---- d. subs that were working are resumed too ---------------------------------------------------------------
def test_a_busy_sub_is_resumed_and_a_merged_one_is_named():
    busy = entry(6, "failed", role_name="sub:main/busy-%d")
    merged = entry(7, "working", role_name="sub:main/merged-%d")
    store = {"ev06": rec(busy, role="sub"), "ev07": rec(merged, role="sub", pr="https://example.invalid/pull/7")}
    jobs = {"ev06": {"createdAt": RV.iso(BOOT - 3 * H), "updatedAt": RV.iso(BOOT - 50)}, "ev07": {"createdAt": RV.iso(BOOT - 3 * H),
                                                                 "updatedAt": RV.iso(BOOT - 40)}}
    rows = pick(store, [busy, merged], jobs, trust_live=False,
                check_pr=lambda pr, folder: ("MERGED", None))
    assert rows["ev06"]["action"] == "resume" and rows["ev06"]["was"] == "working"
    assert rows["ev07"]["action"] == "skip" and rows["ev07"]["reason"].startswith("its pull request")
    assert "mid-turn" in rows["ev07"]["ran"]


# ---- recheck of PR 888: a list read before the daemon that lacks the busy sessions ---------------------------
def test_a_list_with_no_busy_sessions_before_the_daemon_is_looked_at_again_even_with_nothing_resumed(
        tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    busy = entry(2, "working")
    store = {"ev02": rec(busy)}
    _wire(D, monkeypatch, tmp_path, [[], [dict(busy, state="failed")]], [False, True], store)
    out = D.revive_sessions(hidden=True, now=BOOT + 100)
    assert started == ["5555-2"] and out["passes"] == 2 and out["daemon_up"] is True


def test_a_sighted_session_missing_from_the_list_is_named():
    p = entry(1, "working")
    store = {"ev01": rec(p)}
    rows = pick(store, [], sighted={"5555-1"})
    assert rows["ev01"]["reason"] == "not in the session list" and "heartbeat" in rows["ev01"]["ran"]
    assert [r["id"] for r in RV.not_resumed(list(rows.values()))] == ["ev01"]


def test_no_successor_for_a_primary_missing_from_the_list(monkeypatch):
    D = load_dispatch()
    row = {"key": "ev01", "id": "ev01", "sessionId": "5555-1", "name": "proj1:main", "role": "primary",
           "project": str(ROOT), "folder": str(ROOT), "action": "skip", "reason": "not in the session list",
           "killed": "its process ran", "started": BOOT - 3 * H}
    monkeypatch.setattr(D.LR, "paused_list", lambda v: [])
    started_succ = []
    monkeypatch.setattr(D, "_restart_successor", lambda *a, **k: started_succ.append(a) or {"name": "x"})
    monkeypatch.setattr(D, "_decide", lambda event, rows, *a, **k: {
        "rows": [dict(r, decision="resume", rule="restart-resumes") for r in rows]})
    stale = {"id": "zz01", "sessionId": "9-9", "kind": "background", "cwd": str(ROOT), "pid": 4, "status": "busy",
             "name": "proj1:main-old"}
    got = D._ensure_primaries([dict(row)], [stale], {"ev01": {}, "zz01": {"role": "primary", "project": str(ROOT)}},
                              BOOT, {"ids": {"5555-1"}}, {}, False, True, BOOT + 60, trusted=False)
    assert started_succ == []
    status = got["projects"][Path(str(ROOT)).name]
    assert status.startswith("NO primary") and "not in the session list" in status


def test_the_watcher_retries_revive_when_another_run_held_the_lock(monkeypatch):
    from interjector import watch as W
    calls = []
    results = iter([{"lock_busy": True}, {"lock_busy": True}, {"summary": "resumed"}])
    monkeypatch.setattr(W, "revive_after_restart", lambda **k: calls.append(1) or next(results))
    for name in ("prune", "heartbeat", "auto_stop_finished", "resume_after_limit", "refresh_leftovers"):
        monkeypatch.setattr(W, name, lambda *a, **k: None)
    monkeypatch.setattr(W, "_active_sessions", lambda: [])
    monkeypatch.setattr(W, "AUTO_STOP_EVERY_S", 0)
    ticks = {"n": 0}

    def sleep(s):
        ticks["n"] += 1
        if ticks["n"] > 6:
            raise KeyboardInterrupt
    monkeypatch.setattr(W.time, "sleep", sleep)
    try:
        W.run()
    except KeyboardInterrupt:
        pass
    assert len(calls) == 3                       # at start, then on the loop until a run of its own checked


def test_the_watchers_revive_does_not_wait_for_the_lock(monkeypatch):
    from interjector import watch as W
    seen = {}

    class Fake:
        def revive_sessions(self, **k):
            seen.update(k)
            return {}
    monkeypatch.setattr(W, "_dispatch", lambda: Fake())
    W.revive_after_restart()
    assert seen.get("lock_wait") == 0


def test_a_stale_lock_is_taken_over_once_and_a_run_removes_only_its_own_lock(tmp_path, monkeypatch):
    import os
    D = load_dispatch()
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    lock = D._revive_lock()
    old = time.time() - 600
    os.utime(lock, (old, old))
    monkeypatch.setattr(D.RV, "boot_time", lambda: time.time() - 300)
    # another run is taking the stale lock over right now: this one does not remove it
    guard = lock.with_name("revive.lock.takeover")
    guard.write_text("x")
    assert D._revive_lock_once() is None and lock.exists()
    guard.unlink()
    mine = D._revive_lock_once()
    assert mine is not None
    mine.write_text("someone-else")                      # taken over after this run held it too long
    D._release_lock(mine)
    assert mine.exists()


# ---- recheck of the v4 branch: a first read of the list that fails --------------------------------------------
def test_a_first_read_that_fails_is_tried_again_and_the_session_resumed(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    busy = entry(2, "working")
    _wire(D, monkeypatch, tmp_path, ["claude agents did not answer within 20 s", [dict(busy, state="failed")]],
          [True], {"ev02": rec(busy)})
    out = D.revive_sessions(hidden=True, now=BOOT + 100)
    assert started == ["5555-2"] and not out.get("error")
    assert sleeps[:1] == [RV.RECHECK_WAIT_S]


def test_a_read_that_keeps_failing_says_so_and_asks_for_a_retry(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    _wire(D, monkeypatch, tmp_path, ["claude agents exited 1"], [True], {})
    out = D.revive_sessions(hidden=True, now=BOOT + 100)
    assert out["retry"] is True and "after %d tries" % RV.FIRST_READ_TRIES in out["summary"]
    assert len(sleeps) == RV.FIRST_READ_TRIES - 1 and not alerts          # the watcher alerts once, itself


def _watch(monkeypatch, tmp_path, results, retries=2, beats=6, ddir=None):
    """Run the watcher's loop for `beats` beats against revive results in turn; (calls, alerts)."""
    from interjector import watch as W
    calls, alerted = [], []
    seq = iter(results)
    monkeypatch.setattr(W, "revive_after_restart", lambda **k: calls.append(k) or next(seq, results[-1]))

    class Fake:
        RV = RV

        def send_alert(self, text):
            alerted.append(text)
            return "alert sent"

        def dispatch_dir(self):
            return ddir or tmp_path
    monkeypatch.setattr(W, "_dispatch", lambda: Fake())
    monkeypatch.setattr(RV, "boot_time", lambda: BOOT)
    monkeypatch.setattr(W, "REVIVE_RETRIES", retries)
    for name in ("prune", "heartbeat", "auto_stop_finished", "resume_after_limit", "refresh_leftovers"):
        monkeypatch.setattr(W, name, lambda *a, **k: None)
    monkeypatch.setattr(W, "_active_sessions", lambda: [])
    monkeypatch.setattr(W, "AUTO_STOP_EVERY_S", 0)
    ticks = {"n": 0}

    def sleep(s):
        ticks["n"] += 1
        if ticks["n"] > beats:
            raise KeyboardInterrupt
    monkeypatch.setattr(W.time, "sleep", sleep)
    try:
        W.run()
    except KeyboardInterrupt:
        pass
    return calls, alerted


def test_the_watcher_retries_a_failed_read_quietly_and_alerts_once_per_boot(tmp_path, monkeypatch):
    failing = [{"error": "x", "retry": True}]
    calls, alerted = _watch(monkeypatch, tmp_path, failing, retries=12, beats=20)
    assert len(calls) == 13 and len(alerted) == 1                 # 12 quiet retries, one alert when they ran out
    assert calls[0] == {} and all(c == {"read_tries": 1} for c in calls[1:])
    # the watcher started again in the same boot: no second alert
    calls, alerted = _watch(monkeypatch, tmp_path, failing, retries=2, beats=6)
    assert len(calls) == 3 and alerted == []


def test_a_watcher_retry_that_gets_to_check_sends_no_alert(tmp_path, monkeypatch):
    calls, alerted = _watch(monkeypatch, tmp_path, [{"retry": True}, {"summary": "resumed x"}], retries=5)
    assert len(calls) == 2 and alerted == []


def test_only_the_logon_run_alerts_on_a_failed_read(tmp_path, monkeypatch):
    _reset()
    D = load_dispatch()
    _wire(D, monkeypatch, tmp_path, ["claude agents exited 1"], [True], {})
    D.revive_sessions(hidden=True, now=BOOT + 100)
    assert alerts == []
    D.revive_sessions(hidden=True, now=BOOT + 100, at_logon=True)
    assert len(alerts) == 1


def test_a_revive_that_raises_is_retried_by_the_watcher(monkeypatch):
    from interjector import watch as W

    class Boom:
        def revive_sessions(self, **k):
            raise RuntimeError("x")
    monkeypatch.setattr(W, "_dispatch", lambda: Boom())
    assert W.revive_after_restart() == {"retry": True}


def test_a_dispatch_folder_that_cannot_be_written_still_gives_one_alert(tmp_path, monkeypatch):
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("x")                     # dispatch_dir() is a file: nothing under it can be written
    calls, alerted = _watch(monkeypatch, tmp_path, [{"retry": True}], retries=3, beats=8, ddir=blocked)
    assert len(alerted) == 1


def test_an_error_without_retry_keeps_the_watcher_trying_and_is_logged(tmp_path, monkeypatch):
    calls, alerted = _watch(monkeypatch, tmp_path, [{"error": "cannot read sessions: boom"}], retries=2, beats=6)
    assert len(calls) == 3 and len(alerted) == 1
    log = (tmp_path / "revive.log").read_text(encoding="utf-8")
    assert "did not check: cannot read sessions: boom" in log
    calls, alerted = _watch(monkeypatch, tmp_path / "other", [{}], retries=1, beats=4,
                            ddir=tmp_path)               # an empty result also keeps it trying
    assert len(calls) == 2
