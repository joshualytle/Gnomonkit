"""session-dispatch revive: resuming the background sessions a restart ended.

Synthetic data only: made-up projects under a temp root, a fake `claude` (from test_session_dispatch) that
records its calls, and session-list entries shaped like the ones a restart leaves behind (a last state and
no process).
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import revive as RV  # noqa: E402
from test_session_dispatch import env, recorded, spawned  # noqa: E402,F401  (env is a fixture)

H = 3600.0


# ---- the selection, without processes ------------------------------------------------------------
def entry(i, state="blocked", started=None, alive=False, kind="background"):
    e = {"id": "rv%02d" % i, "sessionId": "1111-%d" % i, "name": "proj%d:job" % i, "kind": kind,
         "cwd": "/somewhere/p%d" % i, "state": state, "startedAt": int((started or 0) * 1000)}
    if alive:
        e.update(pid=500 + i, status="idle")
    return e


def rec(e, **fields):
    return dict({"role": "sub", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"]}, **fields)


def pick(store, entries, anchor, previous=None, now=None, boot=None, jobs=None):
    from interjector import roles as R
    jobs = jobs or {}
    rows = RV.select(store, entries, anchor, previous, now or anchor + 120, boot, entry_for=R.entry_for,
                     job=lambda e: jobs.get(e.get("id"), {}))
    return {r["id"]: r for r in rows}


def test_select_resumes_only_live_sessions_the_restart_ended():
    anchor = 1_790_000_000.0
    es = [entry(1, "blocked", anchor - H), entry(2, "working", anchor - H), entry(3, "done", anchor - H),
          entry(4, "stopped", anchor - H), entry(5, "blocked", anchor - H, alive=True),
          entry(6, "blocked", anchor + 60), entry(7, "blocked", anchor - 5 * 86400),
          entry(8, "blocked", anchor - H), entry(9, "blocked", anchor - H), entry(10, "blocked", anchor - H),
          entry(11, "blocked", anchor - H), entry(12, "blocked", anchor - H)]
    store = {e["id"]: rec(e) for e in es}
    store["rv08"]["done"] = True
    store["rv09"].update(stopped="2026-01-01T00:00:00Z", stopped_by="stop")
    store["rv10"].update(retired=True)
    store["rv11"].update(client="tab", bg=False)
    store["rv12"]["merged"] = True
    rows = pick(store, es, anchor)
    assert {k for k, r in rows.items() if r["action"] == "resume"} == {"rv01", "rv02", "rv03"}
    assert rows["rv01"]["was"] == "waiting on the user" and rows["rv02"]["was"] == "working"
    reasons = {k: r["reason"] for k, r in rows.items() if r["action"] == "skip"}
    assert rows["rv03"]["was"] == "idle" and "stopped on purpose" in reasons["rv04"]
    assert reasons["rv05"] == "already running" and reasons["rv06"] == "it started after the restart"
    assert "3 days" in reasons["rv07"] and reasons["rv08"] == "it reported done"
    assert "stopped on purpose (stop)" == reasons["rv09"] and "retired" in reasons["rv10"]
    assert "tab" in reasons["rv11"] and "merged" in reasons["rv12"]


def test_select_primaries_first_and_a_session_with_two_records_says_no_once():
    anchor = 1_790_000_000.0
    a, b = entry(1, "blocked", anchor - 2 * H), entry(2, "working", anchor - H)
    store = {"rv01": rec(a), "rv02": rec(b, role="primary"), a["sessionId"]: rec(a, done=True)}
    rows = RV.select(store, [a, b], anchor, None, anchor + 60, None,
                     entry_for=__import__("interjector.roles", fromlist=["x"]).entry_for, job=lambda e: {})
    assert [r["id"] for r in rows] == ["rv02", "rv01"]
    assert rows[1]["action"] == "skip" and rows[1]["reason"] == "it reported done"


def test_select_bounds_by_the_previous_restart_and_by_later_changes():
    anchor, previous = 1_790_000_000.0, 1_790_000_000.0 - 10 * H
    es = [entry(1, "blocked", previous - H), entry(2, "working", anchor - H), entry(3, "blocked", anchor - H)]
    store = {e["id"]: rec(e) for e in es}
    store["rv03"]["revived_after"] = RV.iso(anchor)
    rows = pick(store, es, anchor, previous, jobs={"rv02": {"updatedAt": RV.iso(anchor + 30)}})
    assert rows["rv01"]["reason"] == "it was started before the previous restart"
    assert rows["rv02"]["reason"] == "it ended after the restart, not at it"
    assert rows["rv03"]["reason"] == "already resumed after this restart"


def test_a_session_running_at_the_previous_run_counts_however_long_ago_it_started():
    from interjector import roles as R
    anchor, previous = 1_790_000_000.0, 1_790_000_000.0 - 10 * H
    old, gone = entry(1, "done", previous - 5 * 86400), entry(2, "done", previous - H)
    store = {e["id"]: rec(e) for e in (old, gone)}
    rows = RV.select(store, [old, gone], anchor, previous, anchor + 60, None, entry_for=R.entry_for,
                     job=lambda e: {}, survivors=[old["sessionId"]])
    by = {r["id"]: r for r in rows}
    assert by["rv01"]["action"] == "resume" and by["rv02"]["action"] == "skip"
    assert RV.alive_ids(store, [dict(old, pid=1, status="idle"), gone]) == [old["sessionId"]]
    st = {"anchor": RV.iso(previous), "alive": ["a"], "previous_alive": ["b"]}
    assert RV.survivors(st, anchor) == ["a"] and RV.survivors(st, previous) == ["b"]


def test_a_failed_session_is_resumed_only_when_the_daemon_reaped_it_after_the_restart():
    boot = 1_790_000_000.0
    anchor = boot + 300
    es = [entry(1, "failed", boot - H), entry(2, "failed", boot - H), entry(3, "failed", boot - H)]
    store = {e["id"]: rec(e) for e in es}
    jobs = {"rv01": {"lastTerminalAt": RV.iso(boot + 90)}, "rv02": {"lastTerminalAt": RV.iso(boot - 2 * H)}}
    rows = pick(store, es, anchor, boot=boot, jobs=jobs)
    assert rows["rv01"]["action"] == "resume" and rows["rv01"]["was"] == "working"
    assert rows["rv02"]["reason"] == "it failed before the restart"
    assert "job record" in rows["rv03"]["reason"]


def test_anchors_logon_run_restart_and_second_run():
    boot, now = 1_790_000_000.0, 1_790_000_100.0
    assert RV.anchors({}, now, True, boot) == (now, None)                       # first logon run
    st = {"anchor": RV.iso(now), "previous_anchor": RV.iso(boot - 86400)}
    assert RV.anchors(st, now + 50, True, boot) == (now, boot - 86400)          # the same logon run again
    assert RV.anchors(st, now + 3 * H, True, boot) == (now + 3 * H, now)        # signed out and in: no restart
    later_boot = now + 86400
    assert RV.anchors(st, later_boot + 60, True, later_boot) == (later_boot + 60, now)   # the next restart
    assert RV.anchors(st, later_boot + 60, True, boot) == (later_boot + 60, now)  # Fast Startup kept the boot time
    assert RV.anchors({}, now, False, boot) == (boot, None)                     # by hand: the boot time
    assert RV.anchors(st, now + 50, False, boot) == (now, boot - 86400)         # by hand after the logon run
    assert RV.anchors(st, now + 50, False, now + 30) == (now, boot - 86400)     # the boot time read jitters
    assert RV.anchors({}, now, False, None) == (None, None)                     # unknown: nothing is resumed


def test_the_brief_asks_a_waiting_session_to_restate_its_question():
    assert "Say again" in RV.brief("waiting on the user", 1_790_000_000.0)
    assert "Say again" not in RV.brief("working", 1_790_000_000.0)
    assert "Resumed after a restart" in RV.brief("working", 1_790_000_000.0)


def test_the_launcher_compiles_and_the_task_runs_hidden():
    compile(RV.launcher_text("C:/somewhere/dispatch.py"), "revive_at_logon.py", "exec")
    ps = RV.install_script("C:/Py thon/pythonw.exe", Path("C:/gk/dispatch/revive_at_logon.py"))
    assert "-AtLogOn" in ps and "RunLevel Limited" in ps and "IgnoreNew" in ps and "PT60S" in ps
    assert "'\"C:/Py thon/pythonw.exe\"'" in ps
    assert RV.win_arg('a "b" c\\') == '"a \\"b\\" c\\\\"'


# ---- the command, against the fake claude ---------------------------------------------------------
def dead(env, i, state="blocked", folder="alpha-shop", age_h=1.0):
    return {"cwd": str(env["projects"] / folder), "kind": "background", "id": "rv%02d" % i,
            "sessionId": "2222-%d" % i, "name": "%s:job%d" % (folder, i), "state": state,
            "startedAt": int((time.time() - age_h * H) * 1000)}


def boot_env(**extra):
    """A restart ten minutes ago, read when the test runs: dead() dates its sessions from the clock at that
    point, so a boot time fixed at import drifts past them in a long suite run and they look started after it."""
    return dict({"GNOMONKIT_DISPATCH_BOOT_TIME": str(time.time() - 600)}, **extra)


def resumes(env):
    return [c for c in spawned(env) if "--resume" in c["args"]]


PARENT = {"cwd": os.getcwd(), "kind": "interactive", "sessionId": "9999-0", "name": "here:main", "state": "idle"}


def agents(env, entries):
    """The session list, with the session that started them: it runs in this checkout, which the fixture's
    grant lets start sessions anywhere, as the asker a resume is checked against."""
    env["agents"](list(entries) + [PARENT])


def record(env, *entries, **fields):
    recorded(env, *entries, **dict({"parent_id": PARENT["sessionId"]}, **fields))


def test_revive_resumes_from_each_folder_with_remote_control_and_only_once(env):
    cfg = Path(env["env"]["CLAUDE_CONFIG_DIR"])
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(json.dumps({"remoteControlAtStartup": True}), encoding="utf-8")
    sub, prim, fin, gone = dead(env, 1), dead(env, 2, "working", "beta-site"), dead(env, 3, "done"), dead(env, 4)
    agents(env, [sub, prim, fin, gone])
    record(env, sub)
    record(env, fin, done=True)
    record(env, prim, role="primary")
    record(env, gone, stopped="2026-01-01T00:00:00Z", stopped_by="stop")
    marker = env["home"] / "alerted.txt"
    alert = json.dumps([sys.executable, "-c", "import sys; open(%r, 'w').write(sys.stdin.read())" % str(marker)])
    rc, out, err = env["run"]("revive", env_extra=boot_env(GNOMONKIT_DISPATCH_ALERT_COMMAND=alert))
    assert rc == 0, err
    calls = resumes(env)
    assert [c["args"][c["args"].index("--resume") + 1] for c in calls] == ["2222-2", "2222-1"]   # primary first
    assert Path(calls[0]["cwd"]).resolve() == (env["projects"] / "beta-site").resolve()
    for c in calls:
        assert "--remote-control" in c["args"] and c["no_onboarding"] == "1"
        [prompt] = [a for a in c["args"] if " is in " in a]
        brief = Path(prompt.split(" is in ", 1)[1].split(". Read", 1)[0])
        assert "Resumed after a restart" in brief.read_text(encoding="utf-8")
    assert "resumed" in out and "beta-site:job2" in out
    assert not marker.exists()                                     # nothing failed: no alert
    store = json.loads((env["home"] / "dispatch" / "roles.json").read_text(encoding="utf-8"))
    assert "rv01" not in store and store["rs2222-1"]["revived_after"] and store["rs2222-1"]["resumed_from"] == "2222-1"
    assert "revived" not in store["rv03"]
    audit = (env["home"] / "dispatch" / "audit.jsonl").read_text(encoding="utf-8")
    assert '"event": "revive"' in audit
    rc, out, err = env["run"]("revive", env_extra=boot_env())     # a second run in the same boot
    assert rc == 0, err
    assert len(resumes(env)) == 2
    rc, out, err = env["run"]("list", env_extra=boot_env())
    assert "after the restart" in out


def test_a_second_logon_run_resumes_nothing_while_the_sessions_run(env):
    s = dead(env, 1)
    agents(env, [s])
    record(env, s)
    rc, _, err = env["run"]("revive", "--at-logon", env_extra=boot_env())
    assert rc == 0, err
    assert len(resumes(env)) == 1
    agents(env, [dict(s, pid=4321, status="busy")])                # the resumed session runs
    state = json.loads((env["home"] / "dispatch" / "revive.json").read_text(encoding="utf-8"))
    rc, _, err = env["run"]("revive", "--at-logon", env_extra=boot_env())
    assert rc == 0, err
    rc, _, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert len(resumes(env)) == 1
    agents(env, [s])                                                # it died again without a new logon
    rc, _, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert len(resumes(env)) == 1
    assert state["at_logon"] is True and state["anchor"]


def test_a_sign_out_ends_a_resumed_session_and_the_next_logon_resumes_it_again(env):
    s = dead(env, 1, age_h=5)
    agents(env, [s])
    record(env, s, resumed=RV.iso(time.time() - 2 * H))            # resumed at the last logon, after a restart
    state = {"anchor": RV.iso(time.time() - 2 * H - 60), "previous_anchor": RV.iso(time.time() - 30 * H)}
    (env["home"] / "dispatch" / "revive.json").write_text(json.dumps(state), encoding="utf-8")
    rc, _, err = env["run"]("revive", "--at-logon", env_extra=boot_env())
    assert rc == 0, err
    assert len(resumes(env)) == 1


def test_a_refused_resume_runs_the_alert_and_the_cap_still_holds(env):
    running = dict(dead(env, 1, "working"), pid=4321, status="busy")
    waiting = dead(env, 2)
    agents(env, [running, waiting])
    record(env, running, waiting)
    marker = env["home"] / "alerted.txt"
    alert = json.dumps([sys.executable, "-c", "import sys; open(%r, 'w').write(sys.stdin.read())" % str(marker)])
    rc, out, err = env["run"]("revive", "--max", "1", env_extra=boot_env(GNOMONKIT_DISPATCH_ALERT_COMMAND=alert))
    assert resumes(env) == []
    assert "refused" in out and "cap is 1" in out
    assert "NOT resumed" in marker.read_text(encoding="utf-8")


def test_dead_sessions_take_no_slot_under_the_cap(env):
    left = [dead(env, 1), dead(env, 2, "working")]
    env["agents"](left)
    record(env, *left)
    rc, _, err = env["run"]("spawn", "beta", "--task", "one more", "--max", "1")
    assert rc == 0, err


def test_revive_off_dry_run_and_a_held_lock_start_nothing(env):
    s = dead(env, 1)
    agents(env, [s])
    record(env, s)
    rc, out, _ = env["run"]("revive", env_extra=boot_env(GNOMONKIT_DISPATCH_REVIVE="false"))
    assert rc == 0 and "off" in out
    rc, out, _ = env["run"]("revive", "--dry-run", env_extra=boot_env())
    assert rc == 0 and "would resume" in out
    assert not (env["home"] / "dispatch" / "revive.json").exists()
    (env["home"] / "dispatch" / "revive.lock").write_text("1", encoding="utf-8")
    rc, out, _ = env["run"]("revive", env_extra=boot_env(GNOMONKIT_DISPATCH_REVIVE_LOCK_WAIT="0"))
    assert rc == 0 and "another run" in out and "checked nothing" in out
    assert resumes(env) == []


def test_only_limits_the_run_to_the_named_sessions(env):
    a, b = dead(env, 1), dead(env, 2)
    agents(env, [a, b])
    record(env, a, b)
    rc, _, err = env["run"]("revive", "--only", "rv02", env_extra=boot_env())
    assert rc == 0, err
    assert [c["args"][c["args"].index("--resume") + 1] for c in resumes(env)] == ["2222-2"]


@pytest.mark.skipif(os.name != "nt", reason="the logon task is a Windows Scheduled Task")
def test_install_dry_run_shows_the_task_and_registers_nothing(env):
    rc, out, err = env["run"]("revive", "--install", "--dry-run")
    assert rc == 0, err
    assert "Register-ScheduledTask" in out and RV.TASK_NAME in out
    assert not (env["home"] / "dispatch" / "revive_at_logon.py").exists()


# ---- the watch loop ---------------------------------------------------------------------------------
def test_the_watch_loop_revives_once_when_it_starts(monkeypatch):
    from interjector import watch as W
    seen = []

    class Fake:
        def revive_sessions(self, **kw):
            seen.append(kw)
            return {}

        def stop_finished(self):
            return []

    monkeypatch.setattr(W, "_dispatch", lambda: Fake())
    monkeypatch.setattr(W, "_active_sessions", lambda: [])
    monkeypatch.setattr(W, "prune", lambda *a: 0)

    class Stop(Exception):
        pass

    def sleep(_):
        raise Stop

    monkeypatch.setattr(W.time, "sleep", sleep)
    W.run(once=True)
    assert seen == []
    with pytest.raises(Stop):
        W.run()
    assert seen == [{"hidden": True, "lock_wait": 0}]      # it retries on its loop instead of waiting for the lock

    class Broken:
        def revive_sessions(self, **kw):
            raise RuntimeError("boom")

    monkeypatch.setattr(W, "_dispatch", lambda: Broken())
    assert W.revive_after_restart() == {"retry": True}


# ---- naming an ended session with --only ----------------------------------------------------------
def test_only_resumes_an_ended_session_already_resumed_this_restart_or_stopped():
    """A session the user names is resumed whatever the restart bookkeeping says: it ended since."""
    anchor = 1_000_000.0
    a = entry(1, "stopped", started=anchor - 2 * H)
    b = entry(2, "failed", started=anchor - 2 * H)
    store = {"rv01": rec(a, role="primary", stopped="2026-01-01T00:00:00Z", stopped_by="stop"),
             "rv02": rec(b, role="primary")}
    store["rv02"]["revived_after"] = RV.iso(anchor)            # resumed this restart, ended again since
    from interjector import roles as R
    rows = RV.select(store, [a, b], anchor, None, anchor + 120, None, only=["rv01", "rv02"],
                     entry_for=R.entry_for, job=lambda e: {})
    assert {r["id"]: (r["action"], r.get("was")) for r in rows} == {"rv01": ("resume", "ended"),
                                                                       "rv02": ("resume", "ended")}
    rows = RV.select(store, [a, b], anchor, None, anchor + 120, None, entry_for=R.entry_for, job=lambda e: {})
    assert {r["id"]: r["action"] for r in rows} == {"rv01": "skip", "rv02": "skip"}      # unnamed: as before


def test_only_still_refuses_what_is_finished_and_says_why():
    anchor = 1_000_000.0
    a = entry(1, "stopped", started=anchor - 2 * H)
    from interjector import roles as R
    rows = RV.select({"rv01": rec(a, role="primary", done=True)}, [a], anchor, None, anchor + 120, None,
                     only=["rv01"], entry_for=R.entry_for, job=lambda e: {})
    assert rows[0]["action"] == "skip" and "reported done" in rows[0]["reason"]


def test_the_ended_brief_does_not_claim_a_restart():
    text = RV.brief("ended", 1_000_000.0)
    assert "restart" not in text.lower() and "on request" in text


def test_revive_only_an_ended_primary_resumes_it_and_names_the_newest_primary(env):
    old, new = dead(env, 1, "stopped"), dead(env, 2, "stopped")
    old["startedAt"] -= 10 * 3600 * 1000
    agents(env, [old, new])
    record(env, old, role="primary", revived_after="2000-01-01T00:00:00Z")
    record(env, new, role="primary")
    rc, out, err = env["run"]("revive", "--only", "rv01", env_extra=boot_env())
    assert rc == 0, err
    assert [c["args"][c["args"].index("--resume") + 1] for c in resumes(env)] == ["2222-1"]
    assert "claude --bg" not in out


def test_revive_only_that_cannot_resume_says_why_and_the_dispatch_command(env):
    a = dead(env, 1, "stopped")
    agents(env, [a])
    record(env, a, role="primary", done="2026-01-01T00:00:00Z")
    rc, out, err = env["run"]("revive", "--only", "rv01", env_extra=boot_env())
    assert rc == 0, err
    assert "nothing to resume" not in out and "reported done" in out and "dispatch.py spawn" in out
    assert "claude --bg" not in out
    rc, out, err = env["run"]("revive", "--only", "nosuch", env_extra=boot_env())
    assert "no dispatch session matches nosuch" in out and "list --all" in out and "claude --bg" not in out
