"""A background primary that ended its turn: still a session, still holding its slot, and not left to idle.

Synthetic data only: made-up sessions in a fake agent list, records written into a temp home. Nothing here
touches a live session.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import roles as R  # noqa: E402
from test_session_dispatch import env  # noqa: E402,F401  (env is a fixture)

HOOK = ROOT / "plugins" / "interjector" / "hooks" / "interject_hook.py"


def entry(i, state="done", status="idle", kind="background", pid=True):
    e = {"id": "te%02d" % i, "sessionId": "2222-%d" % i, "name": "proj%d:main-v1" % i, "kind": kind,
         "cwd": "/somewhere/p%d" % i, "state": state, "startedAt": 1}
    if pid:
        e.update(pid=700 + i, status=status)
    return e


def rec(e, **fields):
    return dict({"role": "primary", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"]}, **fields)


def put_roles(env, store):
    d = env["home"] / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "roles.json").write_text(json.dumps(store), encoding="utf-8")


def read_roles(env):
    return json.loads((env["home"] / "dispatch" / "roles.json").read_text(encoding="utf-8"))


def rows(env, *args):
    rc, out, err = env["run"]("list", "--json", "--local", *args)
    assert rc == 0, err
    return {r["id"]: r for r in json.loads(out)}


# ---- 1. turn-ended is told from finished ---------------------------------------------------------
def test_turn_ended_needs_done_a_process_and_a_live_record():
    e = entry(1)
    assert R.turn_ended(e, rec(e))
    assert not R.turn_ended(entry(1, pid=False), rec(e))               # no process: a restart, not a turn end
    assert not R.turn_ended(entry(1, state="working", status="busy"), rec(e))
    assert not R.turn_ended(e, None)                                   # not a session dispatch started
    for field in ({"done": True}, {"merged": True}, {"stopped": "x"}, {"retired": True}):
        assert not R.turn_ended(e, rec(e, **field)), field


def test_list_shows_done_with_a_live_record_as_idle_and_keeps_its_slot(env):
    e = entry(1)
    env["agents"]([e])
    put_roles(env, {e["id"]: rec(e)})
    r = rows(env)[e["id"]]
    assert r["state"] == "idle" and r["waiting_for"] == "turn ended"
    rc, out, _ = env["run"]("list", "--local")
    assert "1 of 8 background slots in use" in out


def test_list_drops_done_with_a_retired_record(env):
    e = entry(2)
    env["agents"]([e])
    put_roles(env, {e["id"]: rec(e, retired=True)})
    assert e["id"] not in rows(env)
    rc, out, _ = env["run"]("list", "--local")
    assert "no open sessions" in out


# ---- 2. client/bg come from how the session runs -------------------------------------------------
def test_stale_tab_record_of_a_background_session_is_corrected(env):
    e = entry(3, state="working", status="busy")
    env["agents"]([e])
    put_roles(env, {e["id"]: rec(e, client="tab", bg=False)})
    env["run"]("list", "--local")     # --json reads without side effects; the plain list corrects
    fixed = read_roles(env)[e["id"]]
    assert fixed["bg"] is True and fixed["client"] == "background" and fixed["kind_was"] == "tab/not bg"
    from interjector import revive as RV
    assert RV.why_not_live(fixed) is None


def test_a_tab_the_list_shows_as_a_tab_is_left_alone(env):
    e = entry(4, state="working", status="busy")
    tab = dict(entry(4, kind="interactive"), id=None)
    env["agents"]([e, tab])
    put_roles(env, {e["id"]: rec(e, client="tab", bg=False)})
    env["run"]("list", "--local")
    assert read_roles(env)[e["id"]]["client"] == "tab"


# ---- 3. the Stop nudge ----------------------------------------------------------------------------
def stop(env, sid, prompt_id="t1", **extra):
    payload = {"hook_event_name": "Stop", "session_id": sid, "prompt_id": prompt_id, "stop_hook_active": False,
               "last_assistant_message": "Done for tonight."}
    e = dict(env["env"], **extra)
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=e)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def sub_rec(parent, name, **fields):
    return dict({"role": "sub", "project": parent["project"], "name": name, "bg": True, "client": "background",
                 "parent": parent["name"], "parent_id": parent["sessionId"], "sessionId": "9-" + name}, **fields)


def put_startable(env, key, refs, age_s=0):
    d = env["home"] / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "keep-working-startable.json").write_text(json.dumps({key: {"t": time.time() - age_s, "refs": refs}}),
                                                     encoding="utf-8")


def sub_entry(name, i=1, state="working"):
    return {"id": "s%d" % i, "sessionId": "9-" + name, "name": name, "kind": "background", "state": state,
            "status": "busy", "pid": 800 + i}


def reminders(env, sid):
    inbox = env["home"] / "interjector" / sid / "inbox"
    return [json.loads(f.read_text(encoding="utf-8")) for f in inbox.glob("*.json")
            if json.loads(f.read_text(encoding="utf-8")).get("kind") == "comment"]


def test_running_subs_and_startable_work_hold_the_turn_end(env):
    e = entry(5)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one"), "s2": sub_rec(p, "sub:main-v1/two", done=True)})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    put_startable(env, p["sessionId"], ["acme/widgets#12"])
    out = stop(env, e["sessionId"])
    assert out and out["decision"] == "block" and "sub:main-v1/one" in out["reason"]
    assert "acme/widgets#12" in out["reason"] and "1 sub-session(s)" in out["reason"]
    assert "sub:main-v1/two" not in out["reason"]


def test_running_subs_with_nothing_startable_never_hold_and_remind_once(env):
    e = entry(9)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    held = [stop(env, e["sessionId"], prompt_id="t%d" % n) for n in range(5)]   # five turn ends, nothing to start
    assert held == [None] * 5
    notes = reminders(env, e["sessionId"])
    assert len(notes) == 1 and "sub:main-v1/one" in notes[0]["text"]           # one reminder, no turn of its own
    put_startable(env, p["sessionId"], [])                                         # read, and empty: still no hold
    assert stop(env, e["sessionId"], prompt_id="t9") is None


def test_reminder_comes_again_after_its_interval(env):
    e = entry(10)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    assert stop(env, e["sessionId"], prompt_id="a", GNOMONKIT_DISPATCH_TURN_END_REMIND_MINUTES="0.0001") is None
    time.sleep(0.05)
    assert stop(env, e["sessionId"], prompt_id="b", GNOMONKIT_DISPATCH_TURN_END_REMIND_MINUTES="0.0001") is None
    assert len(reminders(env, e["sessionId"])) == 2


def test_the_same_hold_is_never_given_twice_in_a_row(env):
    e = entry(11)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    put_startable(env, p["sessionId"], ["acme/widgets#7"])
    first = stop(env, e["sessionId"], prompt_id="a")
    assert first and first["decision"] == "block"
    assert stop(env, e["sessionId"], prompt_id="b") is None                     # same text: not again
    put_startable(env, p["sessionId"], ["acme/widgets#7", "acme/widgets#8"])
    again = stop(env, e["sessionId"], prompt_id="c")                            # new work: a new hold
    assert again and "acme/widgets#8" in again["reason"]


def test_stale_or_unknown_startable_work_never_holds(env):
    e = entry(12)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    put_startable(env, p["sessionId"], ["acme/widgets#3"], age_s=3 * 3600)          # read hours ago
    assert stop(env, e["sessionId"]) is None


def test_a_wake_up_set_this_turn_is_never_held(env, monkeypatch):
    import ij_turn_end as T
    e = entry(13)
    p = rec(e)
    monkeypatch.setenv("GNOMONKIT_HOME", str(env["home"]))
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    put_startable(env, p["sessionId"], ["acme/widgets#4"])
    assert T.check(e["sessionId"], "t1", ("ScheduleWakeup",)) is None


def test_a_sub_is_counted_once_and_a_retired_one_not_at_all(env):
    import ij_turn_end as T
    e = entry(14)
    p = rec(e)
    twin = dict(sub_rec(p, "sub:main-v1/one"), sessionId="9-other-id")      # a resume left a second record
    store = {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one"), "s1b": twin,
             "s3": sub_rec(p, "sub:main-v1/old", retired=True)}
    assert T.running_subs(store, e["id"], p, e["sessionId"]) == ["sub:main-v1/one"]
    listed = [sub_entry("sub:main-v1/one"), dict(sub_entry("sub:main-v1/old", 3))]
    assert T.running_subs(store, e["id"], p, e["sessionId"], listed) == ["sub:main-v1/one"]


def test_nudge_skips_a_sub_the_session_list_no_longer_shows(env):
    e = entry(8)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/gone")})     # the record says it runs
    env["agents"]([e])                                                       # the list has no such session
    assert stop(env, e["sessionId"]) is None


def test_nudge_is_off_for_tab_primaries_subs_and_the_setting(env):
    e = entry(6)
    p = rec(e)
    kids = {"s1": sub_rec(p, "sub:main-v1/one")}
    put_roles(env, {e["id"]: rec(e, client="tab", bg=False), **kids})
    assert stop(env, e["sessionId"]) is None                                  # a tab primary
    put_roles(env, {e["id"]: p, **kids})
    assert stop(env, "9-sub:main-v1/one") is None                             # a sub
    assert stop(env, e["sessionId"], GNOMONKIT_DISPATCH_TURN_END_NUDGE="off") is None
    put_startable(env, p["sessionId"], ["acme/widgets#1"])
    put_roles(env, {e["id"]: p})
    assert stop(env, e["sessionId"]) is None                                  # no subs running


def test_the_tick_records_startable_work_and_it_ages_out(env, monkeypatch):
    from interjector import keepgoing as KG
    monkeypatch.setenv("GNOMONKIT_HOME", str(env["home"]))
    now = 1_000_000.0
    KG.save_startable({"proj:main-v1": ["acme/widgets#5"], "": ["ignored"]}, now)
    assert KG.startable_for(("nobody", "proj:main-v1"), now + 60) == ["acme/widgets#5"]
    assert KG.startable_for(("proj:main-v1",), now + KG.STARTABLE_MAX_AGE_S + 1) is None
    KG.save_startable({"other:main-v1": []}, now + KG.STARTABLE_MAX_AGE_S + 1)   # the old entry is dropped
    assert KG.startable_for(("proj:main-v1",), now + KG.STARTABLE_MAX_AGE_S + 2) is None
    assert KG.startable_for(("other:main-v1",), now + KG.STARTABLE_MAX_AGE_S + 2) == []


def test_without_a_startable_record_the_reminder_says_work_is_not_tracked(env):
    """Review of #974, must-fix 2: a missing record is never silent."""
    e = entry(15)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    assert stop(env, e["sessionId"], GNOMONKIT_DISPATCH_KEEP_WORKING="false") is None
    notes = reminders(env, e["sessionId"])
    assert len(notes) == 1 and "not tracked" in notes[0]["text"] and "keep_working" in notes[0]["text"]


def test_the_health_check_names_the_nudge_without_keep_working(monkeypatch):
    from interjector import health as HL
    monkeypatch.setenv("GNOMONKIT_DISPATCH_KEEP_WORKING", "false")
    found = HL.nudge_findings()
    assert len(found) == 1 and found[0]["kind"] == "nudge-blind"
    monkeypatch.setenv("GNOMONKIT_DISPATCH_KEEP_WORKING", "true")
    assert HL.nudge_findings() == []
    monkeypatch.setenv("GNOMONKIT_DISPATCH_TURN_END_NUDGE", "off")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_KEEP_WORKING", "false")
    assert HL.nudge_findings() == []


def test_the_same_work_is_not_held_again_when_only_the_sub_list_changes(env):
    """Review of #974, nice-to-have 4 and 5: the hold is about the work, held once until it changes."""
    e = entry(16)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one"), "s2": sub_rec(p, "sub:main-v1/two")})
    env["agents"]([e, sub_entry("sub:main-v1/one"), sub_entry("sub:main-v1/two", 2)])
    put_startable(env, p["sessionId"], ["acme/widgets#7"])
    assert stop(env, e["sessionId"], prompt_id="a")["decision"] == "block"
    env["agents"]([e, sub_entry("sub:main-v1/one")])                        # one sub ended: the text differs
    assert stop(env, e["sessionId"], prompt_id="b") is None
    assert stop(env, e["sessionId"], prompt_id="c") is None                 # and not every second turn end


def test_a_broken_state_file_or_record_never_breaks_the_reminder(env):
    e = entry(17)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one")})
    env["agents"]([e, sub_entry("sub:main-v1/one")])
    d = env["home"] / "interjector" / e["sessionId"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text("[1, 2]", encoding="utf-8")
    (env["home"] / "dispatch" / "keep-working-startable.json").write_text("[]", encoding="utf-8")
    assert stop(env, e["sessionId"]) is None
    assert len(reminders(env, e["sessionId"])) == 1
