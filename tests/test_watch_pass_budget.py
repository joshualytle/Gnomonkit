"""#984: a watcher pass always finishes inside its timer slot, and a stopped watcher is never silent.

The cause this guards: the reconcile pass's due time was kept only in the state saved when the whole pass ended, so
a pass killed at the timer's limit while reconciling never recorded it, and every next pass ran the full reconcile
again and was killed again; the lock outlived the kill, so the slot after each kill skipped too.

Synthetic data only: invented projects and findings; every check, clock, message and timer is a stub, and no test
starts a poll, a session or a scheduled task.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import orchwatch as OW  # noqa: E402
from interjector import poll as TK  # noqa: E402
from interjector import reconcile as RC  # noqa: E402
from interjector import routine as RT  # noqa: E402
from test_scripted_orchestration import NOW, home  # noqa: E402,F401  (home is a fixture)
from test_watch_wake_classes import Clock, Sender  # noqa: E402

HOUR = 3600.0


class Disk:
    """A state store that keeps only what was saved, as a file would: a killed pass loses what it did not save."""

    def __init__(self):
        self.text = "{}"
        self.saves = 0

    def load(self):
        return json.loads(self.text)

    def save(self, s):
        self.saves += 1
        self.text = json.dumps(s)


class Killed(BaseException):
    """The timer's kill, as seen from inside the pass: nothing after it runs, and no except clause catches it."""


class Mono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def tick(clock, calls, mono=None, reconcile=None, **extra):
    def check(name, rows=None, cost=0.0):
        def fn():
            calls.append(name)
            if mono is not None:
                mono.t += cost
            return rows if rows is not None else []
        fn.__name__ = f"_poll_{name}"
        return fn
    kw = {"closeout": check("closeout"), "health": lambda: {}, "trust": check("trust"), "enforce": check("enforce"),
          "keep": check("keep"), "login": check("login"), "digest": check("digest")}
    kw.update(extra)
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], clock=clock, wake=RT.DEFAULT_WAKE,
                reconcile=reconcile, reconcile_every_s=3 * HOUR, log=lambda r: None, resend_s=24 * HOUR, **kw)
    if mono is not None:
        t.mono = mono
    t._check = check
    return t


# ---- 1. the cause: a pass killed inside the reconcile does not make every later pass run it again ---------------
def test_a_pass_killed_while_reconciling_does_not_rerun_the_reconcile_next_pass(home):
    clock, disk, calls = Clock(), Disk(), []

    def slow_reconcile():
        calls.append("reconcile")
        raise Killed()                    # the task's time limit ends the process here

    with pytest.raises(Killed):
        OW.run_once(tick(clock, calls, reconcile=slow_reconcile), Sender(), disk.load, disk.save, now=clock.t,
                    budget_s=OW.PASS_BUDGET_S)
    assert calls.count("reconcile") == 1
    clock.t += 5 * 60                     # the next slot
    calls.clear()
    res = OW.run_once(tick(clock, calls, reconcile=slow_reconcile), Sender(), disk.load, disk.save, now=clock.t,
                      budget_s=OW.PASS_BUDGET_S)
    assert "reconcile" not in calls       # recorded before it ran: not due for three hours
    assert res["skipped"] == "" and isinstance(disk.load().get("beat"), (int, float))


def test_the_reconcile_runs_after_every_cheaper_check(home):
    clock, disk, calls = Clock(), Disk(), []

    def reconcile():
        calls.append("reconcile")
        return []

    OW.run_once(tick(clock, calls, reconcile=reconcile), Sender(), disk.load, disk.save, now=clock.t)
    assert calls[-1] == "reconcile" and {"closeout", "keep", "enforce", "digest"} <= set(calls)


# ---- 2. the budget: checks stop starting, the pass ends cleanly and says what it left -----------------------------
def test_past_the_budget_no_check_starts_and_the_pass_completes_naming_what_it_left(home):
    clock, disk, calls, mono = Clock(), Disk(), [], Mono()
    t = tick(clock, calls, mono=mono, reconcile=lambda: calls.append("reconcile") or [])
    t.enforce = t._check("enforce", cost=OW.PASS_BUDGET_S + 1)      # one check eats the whole budget
    res = OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, budget_s=OW.PASS_BUDGET_S)
    assert "closeout" not in calls and "reconcile" not in calls
    assert {"closeout", "keep", "reconcile"} <= set(res["skipped_checks"])
    st = disk.load()
    assert st["last"]["result"] == "budget" and isinstance(st.get("beat"), (int, float))
    assert "reconcile_at" not in st       # never run: still due at the next pass
    assert "left for the next pass (time budget)" in OW.summary_line(res)


def test_a_reconcile_cut_at_the_budget_is_due_again_next_pass(home):
    clock, disk, calls = Clock(), Disk(), []
    holder = {}

    def reconcile():
        calls.append("reconcile")
        holder["tick"].reconcile_cut = True          # repositories were left for the next run
        return []

    t = tick(clock, calls, reconcile=reconcile)
    holder["tick"] = t
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, budget_s=OW.PASS_BUDGET_S)
    assert "reconcile_at" not in disk.load()
    clock.t += 5 * 60
    t2 = tick(clock, calls, reconcile=reconcile)
    holder["tick"] = t2
    OW.run_once(t2, Sender(), disk.load, disk.save, now=clock.t, budget_s=OW.PASS_BUDGET_S)
    assert calls.count("reconcile") == 2


def test_the_reconcile_stops_at_its_deadline_keeps_old_findings_and_checks_the_rest_first(home, monkeypatch):
    names = ["alpha-repo", "beta-repo", "gamma-repo", "delta-repo"]
    paths = [f"/synthetic/{n}" for n in names]
    mono, checked = Mono(), []
    monkeypatch.setattr(RC, "projects", lambda *a, **k: list(paths))

    def repo(path, live, fetch):
        checked.append(path.rsplit("/", 1)[-1])
        mono.t += 10
        return RC.Result()

    monkeypatch.setattr(RC, "_safe_repo", repo)
    RC.result_path().parent.mkdir(parents=True, exist_ok=True)
    old = {"project": "delta-repo", "kind": "worktree", "item": "wt-1", "evidence": "e", "suggest": "s"}
    RC.result_path().write_text(json.dumps({"findings": [old]}), encoding="utf-8")
    out = RC.run({}, None, "/synthetic", workers=1, deadline=mono.t + 15, mono=mono)
    assert checked == ["alpha-repo", "beta-repo"] and out["skipped"] == ["delta-repo", "gamma-repo"]
    assert any(f["item"] == "wt-1" for f in out["findings"])        # not checked is not cleared
    checked.clear()
    RC.run({}, None, "/synthetic", workers=1, deadline=mono.t + 15, mono=mono)
    assert checked[:2] == ["gamma-repo", "delta-repo"]               # what was left goes first


def test_the_per_project_work_list_stops_at_the_deadline_too(home, monkeypatch):
    names = ["alpha-repo", "beta-repo", "gamma-repo"]
    paths = [f"/synthetic/{n}" for n in names]
    mono, listed = Mono(), []
    monkeypatch.setattr(RC, "projects", lambda *a, **k: list(paths))
    monkeypatch.setattr(RC, "_safe_repo", lambda *a: RC.Result())       # the repositories are quick here

    def work_list(p):
        listed.append(p.rsplit("/", 1)[-1])
        mono.t += 100                                                    # one work list is slow
        return []

    out = RC.run({}, None, "/synthetic", workers=1, work_list=work_list, deadline=mono.t + 50, mono=mono)
    assert listed == ["alpha-repo"] and out["skipped"] == ["beta-repo", "gamma-repo"]
    assert {p["project"] for p in out["partial"]} == {"beta-repo", "gamma-repo"}


def _closeout_stubs(D, monkeypatch):
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: ([], None))
    monkeypatch.setattr(D.C, "mode", lambda: "safe")
    monkeypatch.setattr(D, "require_orchestrator_or_owner", lambda *a, **k: None)
    monkeypatch.setattr(D, "revive_hold", lambda now: "a synthetic hold")      # the sweep is skipped
    monkeypatch.setattr(D, "run_archive", lambda *a, **k: [])
    monkeypatch.setattr(D, "remove_twins", lambda **k: [])


def test_the_close_out_records_its_settle_time_before_its_reconcile_and_passes_the_budget(home, monkeypatch):
    from test_watch_review_fixes import dispatch_module
    D = dispatch_module()
    _closeout_stubs(D, monkeypatch)
    seen = {}

    def reconcile(deadline=None, **k):
        seen["deadline"] = deadline
        seen["saved"] = D.last_tick_closeout().get("settle_epoch")
        raise Killed()

    monkeypatch.setattr(D, "_reconcile", reconcile)
    with pytest.raises(Killed):
        D.tick_closeout(apply=True, now=NOW, deadline=1234.5)
    assert seen == {"deadline": 1234.5, "saved": NOW}
    # the next pass does not run it again before SETTLE_EVERY_S
    monkeypatch.setattr(D, "_reconcile", lambda **k: pytest.fail("reconcile ran again"))
    D.tick_closeout(apply=True, now=NOW + 300)


def test_the_watchers_close_out_and_reconcile_read_the_pass_budget(home, monkeypatch):
    from test_watch_review_fixes import dispatch_module
    D = dispatch_module()
    got = {}
    monkeypatch.setattr(D, "tick_closeout", lambda **k: got.setdefault("closeout", k) and {"errors": []})
    monkeypatch.setattr(D, "tick_closeout_findings", lambda out: [])
    monkeypatch.setattr(D, "_reconcile", lambda **k: got.setdefault("reconcile", k) and {"skipped": ["x-repo"]})
    t = tick(Clock(), [])
    t.deadline = 5000.0
    monkeypatch.setattr(D, "_WATCH_TICK", t)
    D._poll_closeout()
    D._poll_reconcile()
    assert got["closeout"]["deadline"] == 5000.0 - D.CLOSEOUT_RESERVE_S
    assert got["reconcile"]["deadline"] == 5000.0 and t.reconcile_cut is True
    monkeypatch.setattr(D, "_WATCH_TICK", None)                                 # a session's poll: no budget
    got.clear()
    D._poll_closeout()
    assert got["closeout"]["deadline"] is None


# ---- 3. the lock goes stale before the timer kills a pass, and a killed pass is noticed --------------------------
def test_the_lock_goes_stale_after_the_watchdog_and_before_the_tasks_kill():
    assert OW.PASS_BUDGET_S < OW.HARD_LIMIT_S < OW.LOCK_STALE_S < OW.TASK_LIMIT_S


def test_a_lock_left_by_a_killed_pass_is_taken_over_and_logged(home):
    clock, disk, calls, logged = Clock(), Disk(), [], []
    lock = OW.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"at": clock.t - OW.TASK_LIMIT_S, "pid": 4242}), encoding="utf-8")
    res = OW.run_once(tick(clock, calls), Sender(), disk.load, disk.save, now=clock.t,
                      log=lambda text, level="routine": logged.append((level, text)))
    assert res["skipped"] == "" and "never finished" in res["noticed"] and "4242" in res["noticed"]
    assert logged and logged[0][0] == "needs-owner"
    assert disk.load()["killed_count"] == 1 and "never finished" in OW.summary_line(res)
    assert not lock.exists()


def test_a_fresh_lock_still_skips(home):
    clock, disk = Clock(), Disk()
    lock = OW.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"at": clock.t - 60, "pid": 4242}), encoding="utf-8")
    res = OW.run_once(tick(clock, []), Sender(), disk.load, disk.save, now=clock.t)
    assert res["skipped"] == "another watch pass is running"


def test_the_watchdog_records_where_the_pass_was_and_releases_the_lock_last(home):
    clock, disk, fired, logged = Clock(), Disk(), [], []
    t = tick(clock, [])

    def stuck():
        time.sleep(1.0)
        return []

    stuck.__name__ = "_poll_closeout"
    t.closeout = stuck
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, hard_s=0.2,
                on_overrun=lambda text: fired.append((text, OW.lock_path().exists())),
                log=lambda text, level="routine": logged.append(level))
    [(text, lock_held)] = fired
    assert "closeout" in text and "was ended" in text and lock_held is True and "needs-owner" in logged
    assert not OW.lock_path().exists()                 # released once on_overrun returned (the timer exits first)


def test_the_check_that_held_up_a_pass_sits_out_until_its_come_back_time_then_runs(home):
    clock, disk, calls = Clock(), Disk(), []
    disk.save({"deferred": {"closeout": {"until": clock.t + 900, "strikes": 1}}})
    send = Sender()
    t = tick(clock, calls, enforce=lambda: [("brand-new-check:z", "a finding no rule classes")])
    res = OW.run_once(t, send, disk.load, disk.save, now=clock.t)
    assert "closeout" not in calls and {"keep", "digest"} <= set(calls)
    assert res["deferred_checks"] == ["closeout"] and res["told"] == 1 and "sat out this pass" in OW.summary_line(res)
    assert "closeout" in disk.load()["deferred"]     # still ahead: kept
    clock.t += 1000
    calls.clear()
    OW.run_once(tick(clock, calls), Sender(), disk.load, disk.save, now=clock.t)
    assert "closeout" in calls and disk.load()["deferred"] == {}      # back, ran, off the list


def _hang(clock, name, calls):
    """A check that holds the pass past its watchdog: real time just past hard_s, the pass's clock past the limit."""
    def fn():
        calls.append(name)
        clock.t += OW.HARD_LIMIT_S
        time.sleep(0.5)
        return []
    fn.__name__ = f"_poll_{name}"
    return fn


def test_two_checks_that_both_hang_cannot_starve_every_pass(home):
    clock, disk, fired, calls = Clock(), Disk(), [], []

    def one_pass():
        t = tick(clock, calls, enforce=lambda: [("brand-new-check:z", "a finding no rule classes")])
        t.closeout = _hang(clock, "closeout", calls)                    # both always hang
        t.keep = _hang(clock, "keep", calls)
        send = Sender()
        res = OW.run_once(t, send, disk.load, disk.save, now=clock.t, hard_s=0.2, on_overrun=fired.append)
        return res, send

    one_pass()                                                           # pass 1: ended in closeout
    assert disk.load()["last"]["in"] == "closeout"
    clock.t += 600 - OW.HARD_LIMIT_S
    one_pass()                                                           # pass 2: closeout sits out, ended in keep
    assert disk.load()["last"]["in"] == "keep" and set(disk.load()["deferred"]) == {"closeout", "keep"}
    clock.t += 600 - OW.HARD_LIMIT_S
    calls.clear()
    res, send = one_pass()                                               # pass 3: both sit out, the pass completes
    assert set(res["deferred_checks"]) == {"closeout", "keep"} and "closeout" not in calls and "keep" not in calls
    assert res["told"] == 1 and len(send.texts) == 1 and disk.load()["last"]["result"] == "complete"
    assert len(fired) == 2


def test_a_check_that_hangs_again_sits_out_longer():
    assert OW.defer_for(1) == OW.DEFER_FIRST_S and OW.defer_for(2) == 2 * OW.DEFER_FIRST_S
    assert OW.defer_for(30) == OW.DEFER_MAX_S


def test_a_hang_in_the_judge_or_the_send_is_deferred_too(home):
    clock, disk, fired = Clock(), Disk(), []
    t = tick(clock, [], enforce=lambda: [("brand-new-check:z", "a finding no rule classes")])

    def slow_send(text):
        time.sleep(0.5)
        return "sent", "hub-repo:main"

    # A send that ignores its own limit (bounded made a plain call): cut twice, since the first strike is retried.
    mp = pytest.MonkeyPatch()
    mp.setattr(OW, "bounded", lambda fn, timeout_s, *a, **k: fn(*a))
    try:
        OW.run_once(t, slow_send, disk.load, disk.save, now=clock.t, hard_s=0.2, on_overrun=fired.append)
        assert fired and disk.load()["last"]["in"] == "send" and "send" not in OW.deferred_now(disk.load(), clock.t)
        t = tick(clock, [], enforce=lambda: [("brand-new-check:z", "a finding no rule classes")])
        OW.run_once(t, slow_send, disk.load, disk.save, now=clock.t, hard_s=0.2, on_overrun=fired.append)
    finally:
        mp.undo()
    assert len(fired) == 2 and "send" in OW.deferred_now(disk.load(), clock.t + 1)
    clock.t += 60
    send = Sender()
    res = OW.run_once(tick(clock, [], enforce=lambda: [("brand-new-check:z", "a finding no rule classes")]), send,
                      disk.load, disk.save, now=clock.t)
    assert res["status"] == "deferred" and send.texts == [] and res["pending"] == 1 and "send" in res["deferred_checks"]
    disk.save(dict(disk.load(), deferred={"judge": {"until": clock.t + 60, "strikes": 1}}))
    asked = []
    res = OW.run_once(tick(clock, [], enforce=lambda: [("brand-new-check:z", "a finding no rule classes")]), Sender(),
                      disk.load, disk.save, now=clock.t, judge=lambda line, timeout=0: asked.append(line) or ("routine", ""))
    assert asked == [] and "judge" in res["deferred_checks"]


def test_the_watchdog_releases_the_lock_only_after_on_overrun(home):
    clock, disk, seen = Clock(), Disk(), []
    t = tick(clock, [])
    t.closeout = _hang(clock, "closeout", [])
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, hard_s=0.2,
                on_overrun=lambda text: seen.append(OW.lock_path().exists()))
    assert seen == [True]


def test_the_watchdog_writes_nothing_when_the_pass_ended_first(home):
    import threading
    disk, fired = Disk(), []
    disk.save({"beat": NOW})
    gate = {"lock": threading.Lock(), "done": True, "fired": False}
    OW._overrun(tick(Clock(), []), disk.load, disk.save, None, OW.lock_path(), NOW, 1.0,
                lambda text: fired.append(text), None, gate)
    assert fired == [] and disk.load() == {"beat": NOW}


def test_a_pass_that_ends_after_its_watchdog_fired_does_not_overwrite_its_record(home):
    clock, disk, fired = Clock(), Disk(), []
    t = tick(clock, [])

    def stuck():
        time.sleep(0.6)
        return []

    stuck.__name__ = "_poll_closeout"
    t.closeout = stuck
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, hard_s=0.2, on_overrun=fired.append)
    assert fired and disk.load()["last"]["result"] == "ended by the watchdog"
    assert "beat" not in disk.load()


def test_an_unreadable_lock_being_written_is_held_and_an_old_one_is_taken_over(home):
    lock = OW.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("", encoding="utf-8")                                   # created, not yet written
    assert OW.take_lock(lock, time.time()) == (False, None)
    old = time.time() - 2 * OW.LOCK_GRACE_S
    import os
    os.utime(lock, (old, old))
    assert OW.take_lock(lock, time.time())[0] is True


def test_release_leaves_a_lock_another_pass_took_over(home):
    lock = OW.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"at": NOW, "pid": -7}), encoding="utf-8")
    OW.release(lock)
    assert lock.exists()


def test_a_stale_lock_another_pass_replaced_meanwhile_is_given_back(home, monkeypatch):
    lock = OW.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    fresh = {"at": NOW, "pid": -7}
    lock.write_text(json.dumps(fresh), encoding="utf-8")
    stale = {"at": NOW - 2 * OW.LOCK_STALE_S, "pid": -6}
    reads = iter([stale])                                # this pass read the old lock; the file now holds a fresh one
    real = OW._read_lock
    monkeypatch.setattr(OW, "_read_lock", lambda p: next(reads, None) or real(p))
    assert OW.take_lock(lock, NOW) == (False, None)
    assert json.loads(lock.read_text(encoding="utf-8")) == fresh


def test_a_first_reconcile_cut_by_the_budget_does_not_set_the_baseline(home):
    clock, disk = Clock(), Disk()
    holder = {}

    def reconcile():
        holder["tick"].reconcile_cut = True
        return []

    t = tick(clock, [], reconcile=reconcile)
    holder["tick"] = t
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t)
    assert not disk.load().get("reconcile_baseline")


def test_a_settle_cut_by_the_budget_is_due_again(home, monkeypatch):
    from test_watch_review_fixes import dispatch_module
    D = dispatch_module()
    _closeout_stubs(D, monkeypatch)
    monkeypatch.setattr(D, "_reconcile", lambda **k: {"findings": [], "skipped": ["x-repo"]})
    out = D.tick_closeout(apply=True, now=NOW, deadline=1.0)
    assert out["settle_epoch"] is None or out["settle_epoch"] != NOW
    monkeypatch.setattr(D, "_reconcile", lambda **k: {"findings": []})
    assert D.tick_closeout(apply=True, now=NOW + 300)["settle_epoch"] == NOW + 300


# ---- 4. the owner queue is read on its own interval, not on every watcher pass ------------------------------------
def test_a_fresh_tick_does_not_read_the_owner_queue_again_before_it_is_due(home):
    clock, disk, reads = Clock(), Disk(), []

    def owner():
        reads.append(1)
        return []

    for _ in range(3):
        t = tick(clock, [])
        t.owner = owner
        OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t)
        clock.t += 5 * 60
    assert len(reads) == 1


# ---- 5. the heartbeat and `watch --status` ------------------------------------------------------------------------
def test_status_says_stopped_when_installed_and_no_pass_completed(home):
    s = OW.status(True, now=NOW, state={})
    assert s["stalled"] and "STOPPED" in OW.status_text(s, now=NOW)
    assert not OW.status(False, now=NOW, state={})["stalled"]


def test_status_shows_the_last_completed_pass_and_what_it_messaged(home):
    clock, disk = Clock(), Disk()
    t = tick(clock, [], enforce=lambda: [("brand-new-check:z", "a finding no rule classes")])
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t)
    st = disk.load()
    s = OW.status(True, now=st["beat"] + 60, state=st)
    text = OW.status_text(s, now=st["beat"] + 60)
    assert not s["stalled"] and "last completed pass:" in text and "never" not in text.split("\n")[1]
    assert "last message:" in text and "sent" in text and "1 finding" in text


def test_watch_status_command_runs_without_an_orchestrator(home, capsys):
    from test_watch_review_fixes import dispatch_module
    D = dispatch_module()
    rc = D.main(["watch", "--status"])
    out = capsys.readouterr().out
    assert rc == 0 and "watcher timer: not installed" in out and "last completed pass: never" in out


# ---- 6. review 3: no step of a pass can hang it unnamed (file_owner, the digest, the saves) -----------------------
FINDING = ("brand-new-check:z", "a finding no rule classes")


def _refusing_pass(clock, disk, file_owner, logged=None, finding=FINDING, **kw):
    t = tick(clock, [], enforce=lambda: [finding])
    log = (lambda text, level="routine": logged.append((level, text))) if logged is not None else None
    return OW.run_once(t, Sender(("refused", "the grant refuses it")), disk.load, disk.save, now=clock.t,
                       file_owner=file_owner, log=log, **kw)


def test_a_file_owner_call_that_never_returns_costs_the_call_not_the_pass_over_two_passes(home, monkeypatch):
    import threading
    monkeypatch.setattr(OW, "FILE_OWNER_TIMEOUT_S", 0.2)
    clock, disk, logged, calls = Clock(), Disk(), [], []
    stuck = threading.Event()

    def file_owner(title, body):
        calls.append(title)
        stuck.wait(30)                    # the owner-queue subprocess that never answers
        return None

    try:
        for n in (1, 2):
            res = _refusing_pass(clock, disk, file_owner, logged, finding=(f"brand-new-check:z{n}", f"finding {n}"),
                                 hard_s=5.0, on_overrun=lambda text: None)
            st = disk.load()
            assert res["refused"] and st["last"]["result"] == "complete" and st["beat"] == clock.t
            assert len(calls) == 1 and res["pending"] == 0      # pass 2: it ran out of time once, so it sits out
            assert any("did not answer" in text for _lv, text in logged)
            clock.t += 5 * 60
    finally:
        stuck.set()
    assert "file_owner" in res["deferred_checks"] and disk.load()["deferred"]["file_owner"]["strikes"] == 1


def test_file_owner_blocking_past_the_watchdog_over_two_passes_then_the_next_pass_completes(home, monkeypatch):
    # A call that ignores its own limit (bounded made a plain call): the watchdog ends the pass in file_owner, the
    # next pass leaves file_owner out and completes, and the refusal is still in the digest.
    monkeypatch.setattr(OW, "bounded", lambda fn, timeout_s, *a, **k: fn(*a))
    clock, disk, fired, logged, calls = Clock(), Disk(), [], [], []

    def file_owner(title, body):
        calls.append(title)
        clock.t += OW.HARD_LIMIT_S
        time.sleep(0.6)
        return None

    _refusing_pass(clock, disk, file_owner, logged, hard_s=0.2, on_overrun=fired.append)
    st = disk.load()
    assert fired and st["last"]["in"] == "file_owner" and "file_owner" in st["deferred"]
    clock.t += 600 - OW.HARD_LIMIT_S
    res = _refusing_pass(clock, disk, file_owner, logged, hard_s=0.2, on_overrun=fired.append)
    st = disk.load()
    assert len(calls) == 1 and len(fired) == 1 and st["last"]["result"] == "complete" and res["pending"] == 0
    assert "file_owner" in res["deferred_checks"] and any("refused" in text for _lv, text in logged)


def test_a_digest_write_that_never_returns_costs_the_write_not_the_pass(home, monkeypatch):
    import threading
    monkeypatch.setattr(OW, "LOG_TIMEOUT_S", 0.2)
    clock, disk, stuck, writes = Clock(), Disk(), threading.Event(), []

    def log(text, level="routine"):
        writes.append(text)
        stuck.wait(30)

    try:
        res = OW.run_once(tick(clock, [], enforce=lambda: [FINDING]), Sender(("refused", "no")), disk.load,
                          disk.save, now=clock.t, log=log, hard_s=5.0, on_overrun=lambda text: None)
    finally:
        stuck.set()
    assert disk.load()["last"]["result"] == "complete" and res["refused"]
    assert len(writes) == 1               # once one write hung, the pass writes no more digest rows


def test_a_send_that_never_returns_is_an_error_tried_again_next_pass(home, monkeypatch):
    import threading
    monkeypatch.setattr(OW, "SEND_TIMEOUT_S", 0.2)
    clock, disk, stuck = Clock(), Disk(), threading.Event()

    def send(text):
        stuck.wait(30)
        return "sent", "hub-repo:main"

    try:
        res = OW.run_once(tick(clock, [], enforce=lambda: [FINDING]), send, disk.load, disk.save, now=clock.t,
                          hard_s=5.0, on_overrun=lambda text: None)
    finally:
        stuck.set()
    assert res["status"] == "error" and res["pending"] == 1 and disk.load()["last"]["result"] == "complete"


def _held_pass(clock, disk, write, n, **kw):
    """A pass whose only finding is held for the digest (a close-out report), written by the tick's own writer."""
    t = tick(clock, [], closeout=lambda: [(f"closeout:x{n}", f"a synthetic close-out line {n}")])
    t.log = write
    return OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, **kw)


def test_the_ticks_own_digest_writer_blocking_over_two_passes_lets_each_pass_complete(home, monkeypatch):
    import threading
    monkeypatch.setattr(OW, "LOG_TIMEOUT_S", 0.2)
    clock, disk, stuck, writes = Clock(), Disk(), threading.Event(), []

    def write(row):
        writes.append(row)
        stuck.wait(30)                    # a digest append held by another program

    try:
        for n in (1, 2):
            res = _held_pass(clock, disk, write, n, hard_s=5.0, on_overrun=lambda text: None)
            st = disk.load()
            assert st["last"]["result"] == "complete" and st["beat"] == clock.t
            clock.t += 5 * 60
    finally:
        stuck.set()
    assert len(writes) == 1                                    # pass 1 hit it once; pass 2 left the step out
    assert "held_log" in res["deferred_checks"] and disk.load()["deferred"]["held_log"]["strikes"] == 1


def test_the_ticks_digest_writer_cut_by_the_watchdog_sits_out_and_the_next_pass_completes(home, monkeypatch):
    monkeypatch.setattr(OW, "bounded", lambda fn, timeout_s, *a, **k: fn(*a))
    clock, disk, fired, writes = Clock(), Disk(), [], []

    def write(row):
        writes.append(row)
        clock.t += OW.HARD_LIMIT_S
        time.sleep(0.6)

    _held_pass(clock, disk, write, 1, hard_s=0.2, on_overrun=fired.append)
    st = disk.load()
    assert fired and st["last"]["in"] == "held_log" and set(st["deferred"]) == {"held_log"}
    clock.t += 600 - OW.HARD_LIMIT_S
    res = _held_pass(clock, disk, write, 2, hard_s=0.2, on_overrun=fired.append)
    assert len(fired) == 1 and len(writes) == 1 and disk.load()["last"]["result"] == "complete"
    assert "held_log" in res["deferred_checks"]


def test_a_judge_or_send_that_runs_out_of_time_takes_a_strike(home, monkeypatch):
    import threading
    monkeypatch.setattr(OW, "SEND_TIMEOUT_S", 0.2)
    clock, disk, stuck = Clock(), Disk(), threading.Event()

    def send(text):
        stuck.wait(30)
        return "sent", "hub-repo:main"

    try:
        for n in (1, 2):
            OW.run_once(tick(clock, [], enforce=lambda n=n: [(f"brand-new-check:s{n}", f"finding {n}")]), send,
                        disk.load, disk.save, now=clock.t, hard_s=5.0, on_overrun=lambda text: None)
            clock.t += 60
    finally:
        stuck.set()
    st = disk.load()
    assert st["deferred"]["send"]["strikes"] == 2 and "send" in OW.deferred_now(st, clock.t)
    disk2, asked = Disk(), []

    def judge(line, timeout=0):
        asked.append(line)
        stuck2.wait(30)

    stuck2 = threading.Event()
    try:
        OW.run_once(tick(clock, [], enforce=lambda: [FINDING]), Sender(), disk2.load, disk2.save, now=clock.t,
                    judge=judge, judge_budget_s=1.5, hard_s=2.0, on_overrun=lambda text: None)
    finally:
        stuck2.set()
    assert asked and disk2.load()["deferred"]["judge"]["strikes"] == 1


def test_a_bounded_call_ends_before_the_watchdog(home):
    t0 = time.monotonic()
    with pytest.raises(OW.CallTimedOut):
        OW.bounded(lambda: time.sleep(5), 60.0, hard_at=time.monotonic() + 0.3)
    assert time.monotonic() - t0 < 1.0


def _trace_pass(run):
    """Run `run(holder)` and record (function:line, tick.current) for every line of orchwatch and poll that the pass
    thread executes inside _pass."""
    import linecache
    import threading
    seen, inside, holder = [], {"n": 0}, {}
    files = {Path(OW.__file__).resolve(), Path(TK.__file__).resolve()}
    me = threading.get_ident()
    skip = ("_phase", "_step", "__exit__", "__enter__", "__init__")

    def tracer(frame, event, arg):
        if threading.get_ident() != me:
            return None
        code = frame.f_code
        if code is OW._pass.__code__ and event == "call":
            inside["n"] += 1
        if Path(code.co_filename).resolve() not in files or code.co_name in skip:
            return None

        def local(f, ev, a):
            # A line event comes before its line runs: the line that names the phase is checked by the next one.
            if (ev == "line" and inside["n"] > 0 and "tick" in holder
                    and not linecache.getline(f.f_code.co_filename, f.f_lineno).strip().startswith("_phase(")):
                seen.append((f"{f.f_code.co_name}:{f.f_lineno}", getattr(holder["tick"], "current", "?")))
            if ev == "return" and f.f_code is OW._pass.__code__:
                inside["n"] -= 1
            return local
        return local

    sys.settrace(tracer)
    try:
        run(holder)
    finally:
        sys.settrace(None)
    return seen


def test_no_step_of_a_pass_runs_with_an_empty_name(home):
    # Every line a pass runs (its own and the tick's) is inside a named phase, so a hang anywhere is recorded where
    # it is and something is left out at the next pass: a new step added without a name fails here.
    clock = Clock()
    for send in (Sender(), Sender(("refused", "the grant refuses it")), Sender(("nobody", "no primary"))):
        disk = Disk()

        def run(holder, send=send, disk=disk):
            t = tick(clock, [], enforce=lambda: [FINDING, ("unsure-check:q", "maybe")])
            holder["tick"] = t
            OW.run_once(t, send, disk.load, disk.save, now=clock.t, budget_s=60.0, hard_s=30.0,
                        on_overrun=lambda text: None, judge=lambda line, timeout=0: ("orchestrator", "why"),
                        file_owner=lambda title, body: None, log=lambda text, level="routine": None)

        seen = _trace_pass(run)
        assert len(seen) > 50, "the trace saw too little of the pass"
        unnamed = sorted({where for where, cur in seen if not cur})
        assert unnamed == [], f"lines run with no phase name: {unnamed}"
        clock.t += 300


def test_a_hang_in_an_unnamed_or_generic_step_leaves_the_optional_steps_out(home):
    for where in ("", "save", "finish", "a-step-nobody-named-yet"):
        disk = Disk()
        t = tick(Clock(), [])
        t.current = where
        OW._overrun(t, disk.load, disk.save, None, OW.lock_path(), NOW, 1.0, lambda text: None)
        st = disk.load()
        want = set(OW.OPTIONAL_STEPS) | ({where} if where == "a-step-nobody-named-yet" else set())
        assert set(st["deferred"]) == want
        assert st["last"]["in"] == (where or "an unnamed step")
        assert OW.deferred_now(st, NOW + 1) >= {"file_owner"}


def test_strikes_are_kept_until_the_deferred_check_is_seen_to_run(home):
    clock, disk, calls, mono = Clock(), Disk(), [], Mono()
    disk.save({"deferred": {"closeout": {"until": clock.t - 1, "strikes": 2, "at": clock.t - 3600}}})
    t = tick(clock, calls, mono=mono)
    t.enforce = t._check("enforce", cost=OW.PASS_BUDGET_S + 1)      # closeout never gets its turn
    OW.run_once(t, Sender(), disk.load, disk.save, now=clock.t, budget_s=OW.PASS_BUDGET_S)
    assert "closeout" not in calls and disk.load()["deferred"]["closeout"]["strikes"] == 2
    t2 = tick(clock, [])
    t2.current = "closeout"
    OW._overrun(t2, disk.load, disk.save, None, OW.lock_path(), clock.t, 1.0, lambda text: None)
    assert disk.load()["deferred"]["closeout"]["strikes"] == 3      # the hang after it counts on from 2
    clock.t += OW.DEFER_MAX_S + 1
    OW.run_once(tick(clock, calls), Sender(), disk.load, disk.save, now=clock.t)
    assert "closeout" in calls and "closeout" not in disk.load()["deferred"]


def test_send_and_judge_are_retried_once_before_they_sit_out(home):
    for step in ("send", "judge"):
        disk = Disk()
        t = tick(Clock(), [])
        t.current = step
        OW._overrun(t, disk.load, disk.save, None, OW.lock_path(), NOW, 1.0, lambda text: None)
        st = disk.load()
        assert st["deferred"][step]["strikes"] == 1 and step not in OW.deferred_now(st, NOW + 1)
        OW._overrun(t, disk.load, disk.save, None, OW.lock_path(), NOW, 1.0, lambda text: None)
        assert step in OW.deferred_now(disk.load(), NOW + 1)


def test_a_come_back_time_beyond_the_longest_deferral_is_a_clock_set_back(home):
    st = {"deferred": {"keep": {"until": NOW + 3 * OW.DEFER_MAX_S, "strikes": 1}}}
    assert OW.deferred_now(st, NOW) == set()


def test_old_pending_findings_and_a_check_struck_three_times_need_attention(home):
    from interjector import health as HL
    st = {"pending": [["k", "a finding", "decide", ""]], "pending_at": NOW - 2 * HOUR,
          "deferred": {"keep": {"until": NOW + 60, "strikes": 3, "at": NOW - HOUR}}}
    rows = OW.attention(st, NOW)
    assert {r[0] for r in rows} == {"pending", "struck|keep"}
    text = OW.status_text(OW.status(True, now=NOW, state=dict(st, beat=NOW)), now=NOW)
    assert text.count("ATTENTION") == 2
    out = HL.evaluate([], NOW, watch_lag=rows)
    ids = {f["id"] for f in out["findings"]}
    assert {"watch-lagging|pending", "watch-lagging|struck|keep"} <= ids
    assert OW.attention({"pending": [], "deferred": {}}, NOW) == []


def test_the_overrun_exit_still_happens_when_stderr_is_broken(home, monkeypatch):
    from test_watch_review_fixes import dispatch_module
    D = dispatch_module()

    class Broken:
        def write(self, s):
            raise OSError("closed")

        def flush(self):
            raise OSError("closed")

    exits = []
    monkeypatch.setattr(sys, "stderr", Broken())
    monkeypatch.setattr(D.os, "_exit", lambda code: exits.append(code))
    monkeypatch.setattr(D.time, "strftime", lambda *a: (_ for _ in ()).throw(ValueError("x")))  # the log line fails
    D._watch_overrun("watch: a synthetic overrun")
    assert exits == [3]
