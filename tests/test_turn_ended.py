"""A background primary that ended its turn: still a session, still holding its slot, and not left to idle.

Synthetic data only: made-up sessions in a fake agent list, records written into a temp home. Nothing here
touches a live session.
"""
import json
import os
import subprocess
import sys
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
def stop(env, sid, **extra):
    payload = {"hook_event_name": "Stop", "session_id": sid, "prompt_id": "t1", "stop_hook_active": False,
               "last_assistant_message": "Done for tonight."}
    e = dict(env["env"], **extra)
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=e)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def sub_rec(parent, name, **fields):
    return dict({"role": "sub", "project": parent["project"], "name": name, "bg": True, "client": "background",
                 "parent": parent["name"], "parent_id": parent["sessionId"], "sessionId": "9-" + name}, **fields)


def test_background_primary_with_running_subs_is_nudged_once(env):
    e = entry(5)
    p = rec(e)
    put_roles(env, {e["id"]: p, "s1": sub_rec(p, "sub:main-v1/one"), "s2": sub_rec(p, "sub:main-v1/two", done=True)})
    out = stop(env, e["sessionId"])
    assert out and out["decision"] == "block" and "sub:main-v1/one" in out["reason"]
    assert "sub:main-v1/two" not in out["reason"]


def test_nudge_is_off_for_tab_primaries_subs_and_the_setting(env):
    e = entry(6)
    p = rec(e)
    kids = {"s1": sub_rec(p, "sub:main-v1/one")}
    put_roles(env, {e["id"]: rec(e, client="tab", bg=False), **kids})
    assert stop(env, e["sessionId"]) is None                                  # a tab primary
    put_roles(env, {e["id"]: p, **kids})
    assert stop(env, "9-sub:main-v1/one") is None                             # a sub
    assert stop(env, e["sessionId"], GNOMONKIT_DISPATCH_TURN_END_NUDGE="off") is None
    put_roles(env, {e["id"]: p})
    assert stop(env, e["sessionId"]) is None                                  # no subs running
