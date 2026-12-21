"""revive after a restart that killed busy sessions (#853).

A session that was mid-turn when the computer went down was killed by the restart, whatever Claude Code's job
record says since (marked failed at the shut down, or rewritten when its daemon started again), and a sub
cleanup settled while the computer sat at the sign-in screen was killed too. Revive resumes them on evidence
(transcript or heartbeat inside the restart window), every project that had a primary has one running after
the pass, and the "orchestrator is not running" step names the newest listed primary.

Synthetic data only: made-up projects under a temp root, the fake `claude` from test_session_dispatch, and
session-list entries and System-log records shaped like the ones a restart leaves behind.
"""
import importlib.util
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
from interjector import roles as R  # noqa: E402
from interjector import startpass as SP  # noqa: E402
from test_session_dispatch import env, spawned  # noqa: E402,F401  (env is a fixture)
from test_session_revive import PARENT, agents, boot_env, dead, record, resumes  # noqa: E402

H = 3600.0
BOOT = 1_790_000_000.0
SHUT = BOOT - 240                      # the shut down began four minutes before the boot


def entry(i, state="failed", started=None, alive=False):
    e = {"id": "kb%02d" % i, "sessionId": "3333-%d" % i, "name": "proj%d:main" % i, "kind": "background",
         "cwd": "/somewhere/p%d" % i, "state": state, "startedAt": int(((started or BOOT - 2 * H)) * 1000)}
    if alive:
        e.update(pid=700 + i, status="busy")
    return e


def rec(e, **fields):
    return dict({"role": "primary", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"]}, **fields)


WINDOW = RV.restart_window(BOOT, BOOT + 60, {"at": SHUT}, {}, 5)


def pick(store, entries, jobs=None, mtimes=None, sighting=None):
    jobs, mtimes = jobs or {}, mtimes or {}
    rows = RV.select(store, entries, BOOT + 60, BOOT - 30 * H, BOOT + 120, BOOT, entry_for=R.entry_for,
                     job=lambda e: jobs.get(e.get("id"), {}),
                     killed_of=lambda e, r: RV.killed_by(WINDOW, e["sessionId"], mtimes.get(e["id"]),
                                                         sighting or {}))
    return {r["id"]: r for r in rows}


# ---- 1. a session busy at the restart is resumed ---------------------------------------------------------
def test_a_session_busy_at_the_restart_is_resumed_whatever_its_job_record_says():
    es = [entry(1), entry(2, "working"), entry(3), entry(4, "blocked")]
    store = {e["id"]: rec(e) for e in es}
    # 1: marked failed during the shut down (before the boot); 2: mid-turn, its record rewritten after the boot
    jobs = {"kb01": {"lastTerminalAt": RV.iso(SHUT + 20)}, "kb02": {"updatedAt": RV.iso(BOOT + 3 * H)},
            "kb03": {"lastTerminalAt": RV.iso(SHUT + 20)}, "kb04": {"updatedAt": RV.iso(BOOT + 3 * H)}}
    before = pick(store, es, jobs)
    assert before["kb01"]["reason"] == "it failed before the restart"        # what happened without evidence
    assert before["kb02"]["reason"] == "it ended after the restart, not at it"
    rows = pick(store, es, jobs, mtimes={"kb01": SHUT - 60, "kb02": SHUT - 10, "kb03": SHUT - 3 * H},
                sighting={"at": SHUT - 30, "ids": {"3333-4"}})
    assert rows["kb01"]["action"] == "resume" and rows["kb01"]["was"] == "working"
    assert "transcript" in rows["kb01"]["killed"]
    assert rows["kb02"]["action"] == "resume" and rows["kb02"]["was"] == "working"
    assert rows["kb03"]["action"] == "skip"                                  # quiet for hours: not killed by it
    assert rows["kb04"]["action"] == "resume" and rows["kb04"]["was"] == "waiting on the user"
    assert "process ran" in rows["kb04"]["killed"]


def test_the_window_runs_from_before_the_shut_down_to_the_boot():
    assert RV.killed_by(WINDOW, "s", SHUT - 4 * 60, {}) is not None
    assert RV.killed_by(WINDOW, "s", SHUT - 6 * 60, {}) is None              # before the window
    assert RV.killed_by(WINDOW, "s", BOOT + 120, {}) is None                 # written after this run's anchor
    assert RV.killed_by({}, "s", SHUT, {}) is None
    assert RV.killed_by(WINDOW, "s", None, {"at": SHUT, "ids": {"t"}}) is None
    # no shut down record: the last heartbeat, else the boot, is the point
    w = RV.restart_window(BOOT, None, {"at": None}, {"at": BOOT - H}, 5)
    assert (w["point"], w["source"]) == (BOOT - H, "last heartbeat")
    w = RV.restart_window(BOOT, None, {"at": None}, {}, 5)
    assert (w["point"], w["lower"], w["upper"]) == (BOOT, BOOT - 300, BOOT)
    assert RV.restart_window(None, None, {}, {}) == {}


def test_fast_startup_keeps_the_boot_time_so_the_window_runs_to_the_logon_run():
    """A Windows "Shut down" with Fast Startup keeps the boot time: the shut down comes after it."""
    old_boot, previous = BOOT - 3 * 86400, BOOT - 3 * 86400 + 120
    shut, logon = BOOT, BOOT + 10 * H
    events = [ev(shut + 20, 6006), ev(shut, 1074, r"C:\x\explorer.exe (H)", "Other", "power off"),
              ev(old_boot - 60, 1074, r"C:\x\MoUsoCoreWorker.exe (H)", "Service pack")]
    got = RV.classify_windows(events, old_boot, previous, logon)
    assert (got["at"], got["reason"]) == (shut, "user-shutdown")
    w = RV.restart_window(old_boot, logon, got, {}, 10, previous)
    assert (w["point"], w["upper"]) == (shut, logon)
    assert RV.killed_by(w, "s", shut - 60, {}) is not None


def test_a_sign_out_with_no_restart_since_the_last_one_gives_no_evidence():
    previous = BOOT + 60                                    # the logon run after this boot already ran
    assert RV.restart_window(BOOT, BOOT + 5 * 86400, {"at": SHUT}, {"at": SHUT - 30}, 10, previous) == {}
    assert RV.classify_windows([ev(SHUT, 1074, "a", "b")], BOOT, previous, BOOT + 5 * 86400)["at"] is None
    # the same restart, the first time round: evidence counts
    assert RV.restart_window(BOOT, BOOT + 60, {"at": SHUT}, {}, 10, BOOT - 9 * 86400)["point"] == SHUT


def test_a_heartbeat_sighting_counts_only_inside_the_window():
    w = RV.restart_window(BOOT, BOOT + 60, {"at": SHUT}, {}, 10)
    assert RV.sighting_in(w, {"at": SHUT - 60, "ids": {"a"}}) == {"at": SHUT - 60, "ids": {"a"}}
    assert RV.sighting_in(w, {"at": SHUT - 3 * H, "ids": {"a"}}) == {}
    assert RV.sighting_in({}, {"at": SHUT, "ids": {"a"}}) == {}


# ---- 2. what ended on purpose stays ended ------------------------------------------------------------------
def test_done_stopped_retired_and_merged_stay_ended_even_with_evidence():
    es = [entry(i) for i in range(1, 6)] + [entry(6, "stopped")]
    store = {e["id"]: rec(e) for e in es}
    store["kb01"]["done"] = "2026-01-01T00:00:00Z"
    store["kb02"].update(stopped="2026-01-01T00:00:00Z", stopped_by="stop")
    store["kb03"]["retired"] = "2026-01-01T00:00:00Z"
    store["kb04"]["merged"] = "2026-01-01T00:00:00Z"
    store["kb05"].update(stopped=RV.iso(SHUT - H), stopped_by="ended", stopped_as="ended-undone")   # before the boot
    rows = pick(store, es, mtimes={e["id"]: SHUT - 30 for e in es})
    assert all(r["action"] == "skip" for r in rows.values()), rows
    assert rows["kb06"]["reason"] == "stopped on purpose (claude stop)"
    assert all(RV.ended_on_purpose(r["reason"]) or r["id"] == "kb06" for r in rows.values())


def test_a_sub_cleanup_settled_after_the_boot_is_resumed_and_unsettled():
    e = entry(1)
    store = {"kb01": rec(e, role="sub", stopped=RV.iso(BOOT + 2 * H), stopped_by="ended", stopped_as="ended-undone",
                         ended_undone=RV.iso(BOOT + 2 * H))}
    rows = pick(store, [e], mtimes={"kb01": SHUT - 30})
    assert rows["kb01"]["action"] == "resume" and rows["kb01"].get("unsettle") is True
    assert pick(store, [e])["kb01"]["action"] == "skip"                     # no evidence: cleanup's word stands


# ---- 5. why the computer restarted -------------------------------------------------------------------------
def ev(t, eid, proc="", why="", kind="restart"):
    return (t, eid, {"param1": proc, "param3": why, "param5": kind} if eid == 1074 else {})


def test_the_system_log_says_why_and_a_chained_update_restart_starts_at_its_first_request():
    chain = [ev(BOOT - 30, 6006), ev(BOOT - 60, 1074, r"C:\x\Installer.exe (H)", "Operating System: Upgrade"),
             ev(BOOT - 150, 6006), ev(BOOT - 400, 1074, r"C:\x\MoUsoCoreWorker.exe (H)", "Service pack (Planned)"),
             ev(BOOT - 9 * 86400, 1074, r"C:\x\explorer.exe (H)", "Other (Unplanned)")]
    got = RV.classify_windows(chain, BOOT)
    assert (got["at"], got["reason"]) == (BOOT - 400, "update") and "mousocoreworker" in got["detail"]
    user = RV.classify_windows([ev(BOOT - 50, 6006), ev(BOOT - 90, 1074, r"C:\x\explorer.exe (H)", "Other")], BOOT)
    assert (user["at"], user["reason"]) == (BOOT - 90, "user-restart")
    off = RV.classify_windows([ev(BOOT - 90, 1074, r"C:\x\explorer.exe (H)", "Other", "power off")], BOOT)
    assert off["reason"] == "user-shutdown"
    lost = RV.classify_windows([ev(BOOT + 40, 6008), ev(BOOT - 5 * 86400, 1074, "a", "b")], BOOT)
    assert (lost["at"], lost["reason"]) == (None, "power-loss")
    assert RV.classify_windows([], BOOT)["reason"] == "unknown"


def test_the_shut_down_can_be_given_for_tests(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_SHUTDOWN", json.dumps({"at": SHUT, "reason": "update"}))
    assert RV.shutdown_info(BOOT) == {"at": SHUT, "reason": "update", "detail": "", "source": "environment"}
    monkeypatch.setenv("GNOMONKIT_DISPATCH_SHUTDOWN", json.dumps({"reason": "nonsense"}))
    assert RV.shutdown_info(BOOT)["reason"] == "unknown"


def test_the_heartbeat_keeps_the_last_sighting_from_before_the_boot(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    assert RV.note_alive(["a", "b"], now=SHUT - 60, boot=BOOT - 5 * 86400)
    assert RV.last_sighting(BOOT) == {"at": SHUT - 60, "ids": {"a", "b"}}
    assert RV.note_alive(["c"], now=BOOT + 600, boot=BOOT)                     # the first sighting after the boot
    assert RV.note_alive(["d"], now=BOOT + 900, boot=BOOT)
    assert RV.last_sighting(BOOT) == {"at": SHUT - 60, "ids": {"a", "b"}}
    assert RV.last_sighting(BOOT - 5 * 86400) == {}


# ---- the command, against the fake claude -----------------------------------------------------------------
def busy(env, i, folder, age_h=3.0):
    """A primary that was mid-turn: its job record (when Claude Code wrote one) says failed at the shut down."""
    return dead(env, i, "failed", folder, age_h)


def restart_env(env, boot_ago=600, shut_before=120, ids=()):
    """A restart `boot_ago` seconds ago whose shut down began `shut_before` seconds before the boot, with the
    heartbeat's last sighting from just before it."""
    boot = time.time() - boot_ago
    home = env["home"] / "dispatch"
    home.mkdir(parents=True, exist_ok=True)
    (home / "alive.json").write_text(json.dumps({"at": RV.iso(boot - shut_before - 30), "ids": list(ids)}),
                                     encoding="utf-8")
    return boot_env(GNOMONKIT_DISPATCH_BOOT_TIME=str(boot),
                    GNOMONKIT_DISPATCH_SHUTDOWN=json.dumps({"at": boot - shut_before, "reason": "update",
                                                            "detail": "a planned update"}))


def test_revive_resumes_a_busy_primary_and_counts_primaries_before_and_after(env):
    p = busy(env, 1, "alpha-shop")
    agents(env, [p])
    record(env, p, role="primary")
    extra = restart_env(env, ids=[p["sessionId"]])
    rc, out, err = env["run"]("revive", env_extra=extra)
    assert rc == 0, err
    assert [c["args"][c["args"].index("--resume") + 1] for c in resumes(env)] == ["2222-1"]
    assert "1 project(s) had one when the computer went down, 1 have one running now" in out
    rc, out, err = env["run"]("revive", "--status", env_extra=extra)
    assert rc == 0, err
    assert "why it restarted: a planned restart for updates (a planned update)" in out
    assert "shut down 20" in out and "1 have one running now" in out
    st = json.loads((env["home"] / "dispatch" / "revive.json").read_text(encoding="utf-8"))
    assert st["restart"]["reason"] == "update" and st["primaries"]["before"] == 1 and st["primaries"]["after"] == 1


def test_a_paused_project_is_left_and_counted_as_left(env):
    p = busy(env, 1, "alpha-shop")
    agents(env, [p])
    record(env, p, role="primary")
    extra = dict(restart_env(env, ids=[p["sessionId"]]),
                 GNOMONKIT_DISPATCH_PAUSED_PROJECTS=str(env["projects"] / "alpha-shop"))
    rc, out, err = env["run"]("revive", env_extra=extra)
    assert rc == 0, err
    assert resumes(env) == [] and spawned(env) == []
    assert "1 left on purpose" in out and "0 have one running now" in out


def test_a_primary_that_cannot_be_resumed_gets_a_successor_seeded_with_its_brief(env):
    p = busy(env, 1, "beta-site")
    p.pop("startedAt")                                  # revive cannot tell when it started, so it never resumes it
    brief = env["home"] / "dispatch" / "old-brief.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("# Task\n\nKeep the shop running.\n", encoding="utf-8")
    agents(env, [p])
    record(env, p, role="primary", brief=str(brief))
    extra = restart_env(env, ids=[p["sessionId"]])
    rc, out, err = env["run"]("revive", env_extra=extra)
    assert rc == 0, err
    assert resumes(env) == []
    [start] = spawned(env)
    assert Path(start["cwd"]).resolve() == (env["projects"] / "beta-site").resolve()
    [prompt] = [a for a in start["args"] if " is in " in a]
    text = Path(prompt.split(" is in ", 1)[1].split(". Read", 1)[0]).read_text(encoding="utf-8")
    assert "Started after a restart" in text and str(brief) in text and "a planned restart for updates" in text
    assert "successor" in out and "1 have one running now" in out


def test_a_done_primary_seen_by_the_heartbeat_gets_no_successor(env):
    p = busy(env, 1, "beta-site")
    agents(env, [p])
    record(env, p, role="primary", done="2026-01-01T00:00:00Z")
    rc, out, err = env["run"]("revive", env_extra=restart_env(env, ids=[p["sessionId"]]))
    assert rc == 0, err
    assert spawned(env) == [] and "primaries:" not in out


def test_a_primary_whose_resume_was_refused_gets_no_successor(env):
    p = busy(env, 1, "alpha-shop")
    p["cwd"] = str(env["projects"] / "no-such-folder")
    agents(env, [p])
    record(env, p, role="primary")
    rc, out, err = env["run"]("revive", env_extra=restart_env(env, ids=[p["sessionId"]]))
    assert rc == 0, err
    assert spawned(env) == []
    assert "refused" in out and "1 left on purpose" in out


def test_the_start_rules_judge_a_successor_revive_did_not_choose(monkeypatch):
    D = load_dispatch()
    row = {"key": "kb01", "id": "kb01", "sessionId": "3333-1", "name": "proj1:main", "role": "primary",
           "project": "/somewhere/p1", "folder": "/somewhere/p1", "action": "skip", "reason": "its start time is unknown",
           "killed": "its process ran", "started": 0}
    monkeypatch.setattr(D.LR, "paused_list", lambda v: [])
    started = []
    monkeypatch.setattr(D, "_restart_successor", lambda *a, **k: started.append(a) or {"name": "proj1:main-v2"})
    monkeypatch.setattr(D.GR, "audit_append", lambda rec: True)

    def leave(event, rows, *a, **k):
        return {"rows": [dict(r, decision="leave", rule="stop-leaves-everything") for r in rows]}
    monkeypatch.setattr(D, "_decide", leave)
    got = D._ensure_primaries([dict(row)], [], {"kb01": {}}, BOOT, {}, {}, False, True, BOOT + 60)
    assert started == [] and got["projects"]["p1"] == "left by rule stop-leaves-everything"

    def resume(event, rows, *a, **k):
        return {"rows": [dict(r, decision="resume", rule="restart-resumes") for r in rows]}
    monkeypatch.setattr(D, "_decide", resume)
    got = D._ensure_primaries([dict(row)], [], {"kb01": {}}, BOOT, {}, {}, False, True, BOOT + 60)
    assert len(started) == 1 and got["after"] == 1 and got["projects"]["p1"].startswith("successor")


def test_a_session_quiet_long_before_the_restart_is_not_counted(env):
    p = dead(env, 1, "failed", "alpha-shop", age_h=30)
    agents(env, [p])
    record(env, p, role="primary")
    rc, out, err = env["run"]("revive", env_extra=restart_env(env))
    assert rc == 0, err
    assert spawned(env) == [] and "primaries:" not in out


# ---- cleanup waits for revive --------------------------------------------------------------------------------
def load_dispatch():
    spec = importlib.util.spec_from_file_location(
        "ij_dispatch_853", ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cleanup_does_not_settle_a_sub_the_restart_ended_until_revive_has_run(tmp_path, monkeypatch):
    D = load_dispatch()
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    monkeypatch.setattr(D.RV, "boot_time", lambda: BOOT)
    monkeypatch.setattr(D.R, "last_active", lambda e: SHUT - 60)
    e = {"id": "x"}
    assert "revive has not run" in D.awaits_revive(e, now=BOOT + 3 * H)
    D.RV.save_state({"anchor": RV.iso(BOOT)})                                 # revive ran for this restart
    assert D.awaits_revive(e, now=BOOT + 3 * H) is None
    D.RV.save_state({"anchor": RV.iso(BOOT - 9 * 86400)})
    assert D.awaits_revive(e, now=BOOT + 2 * 86400) is None                   # it waits a day at most
    monkeypatch.setattr(D.R, "last_active", lambda e: BOOT + 60)
    assert D.awaits_revive(e, now=BOOT + 3 * H) is None                       # it ran after the boot
    monkeypatch.setattr(D.R, "last_active", lambda e: SHUT - 60)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_REVIVE", "false")
    assert D.awaits_revive(e, now=BOOT + 3 * H) is None


# ---- 3. the "orchestrator is not running" step names the newest listed primary --------------------------------
def test_the_orchestrator_step_names_the_newest_primary_in_the_session_list():
    D = load_dispatch()
    proj = "/somewhere/orch"
    old_unlisted = {"role": "primary", "project": proj, "name": "orch:usage-check", "sessionId": "4444-1",
                    "started": "2026-01-01T00:00:00Z"}
    older = {"role": "primary", "project": proj, "name": "orch:main-v1", "sessionId": "4444-2",
             "started": "2026-01-02T00:00:00Z"}
    newest = {"role": "primary", "project": proj, "name": "orch:main-v2", "sessionId": "4444-3",
              "started": "2026-01-03T00:00:00Z"}
    gone = {"role": "primary", "project": proj, "name": "orch:main-v3", "sessionId": "4444-4", "done": "x",
            "started": "2026-01-04T00:00:00Z"}
    entries = [{"id": "or02", "sessionId": "4444-2", "kind": "background", "state": "failed", "startedAt": 1000},
               {"id": "or03", "sessionId": "4444-3", "kind": "background", "state": "failed", "startedAt": 2000},
               {"id": "or04", "sessionId": "4444-4", "kind": "background", "state": "done", "startedAt": 3000}]
    src = {"orch": proj, "orch_sids": [("or01", "4444-1", old_unlisted), ("or02", "4444-2", older),
                                       ("or03", "4444-3", newest), ("or04", "4444-4", gone)]}
    rows = D._reach_rows(src, entries)
    assert [r["id"] for r in rows] == ["or03", "or02"]
    ok, step = SP.reachability(rows, True)
    assert ok is False and step["command"].endswith("--only or03") and "orchestrator is not running" in step["title"]
    ok, step = SP.reachability(D._reach_rows(dict(src, orch_sids=src["orch_sids"][:1]), entries), True)
    assert step["key"] == "no-primary"                                        # never a session the list lacks
