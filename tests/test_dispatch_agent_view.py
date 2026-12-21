"""session-dispatch's agent-view mode: board/status, pins, adopt, attach and the registry fallback.

Synthetic data only: a recorded-shape `claude agents --json --all` payload (agent_view_payload.json) with
made-up ids and the test's own temp project folders, run against the fake `claude` and the env fixture of
test_session_roles.py. Pins go to the temp CLAUDE_CONFIG_DIR; nothing here can reach a real session.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_session_roles import env  # noqa: E402,F401  - the shared fixture

PAYLOAD = Path(__file__).with_name("agent_view_payload.json")


def payload(env):
    text = PAYLOAD.read_text(encoding="utf-8")
    text = text.replace("{demo}", json.dumps(str(env["demo"]))[1:-1]).replace("{other}",
                                                                               json.dumps(str(env["other"]))[1:-1])
    return json.loads(text)


def by_name(entries, name):
    return next(e for e in entries if e.get("name") == name)


def record(e, role, project, **kw):
    return dict({"role": role, "project": str(project), "task": "t", "name": e["name"], "parent": None,
                 "started": "2026-01-01T00:00:00Z", "pr": None, "done": None, "merged": None, "stopped": None,
                 "bg": e["kind"] == "background", "via": "spawn", "sessionId": e["sessionId"]}, **kw)


def pins_file(env):
    return Path(os.environ["CLAUDE_CONFIG_DIR"]) / "jobs" / "pins.json"


@pytest.fixture
def board_env(env):
    entries = payload(env)
    env["agents"](entries)
    store = {"a1b2c3d4": record(by_name(entries, "demo-repo:release"), "primary", env["demo"], pinned=True)}
    for n in ("sub:release/fix-totals", "sub:release/docs-pass", "sub:release/old-probe", "sub:release/flaky"):
        e = by_name(entries, n)
        store[e["id"]] = record(e, "sub", env["demo"], parent="demo-repo:release",
                                stopped="2026-01-01T02:00:00Z" if n.endswith("old-probe") else None)
    lint = by_name(entries, "sub:release/lint")
    store[lint["id"]] = record(lint, "sub", env["demo"], parent="demo-repo:release", done="2026-01-01T01:00:00Z",
                               pr="https://github.com/example-org/demo-repo/pull/7")
    env["roles"](store)
    pins_file(env).parent.mkdir(parents=True, exist_ok=True)
    pins_file(env).write_text(json.dumps(["a1b2c3d4"]), encoding="utf-8")
    ledger = env["home"] / "dispatch" / "handoffs.json"
    ledger.write_text(json.dumps({"pr:7": {"status": "pending", "project": str(env["demo"]), "name": "pr:7"},
                                  "pr:3": {"status": "delivered", "project": str(env["demo"]), "name": "pr:3"}}),
                      encoding="utf-8")
    return env


def test_board_is_one_screen_of_what_needs_the_owner(board_env):
    rc, out, err = board_env["run"]("board")
    assert rc == 0, err
    lines = out.splitlines()
    assert lines[0] == "needs you 1 · working 1 · ready for review 1 · handoffs waiting 1"
    demo = next(ln for ln in lines if ln.startswith("demo-repo:"))
    assert "demo-repo:release [working, pinned]" in demo
    assert "  needs you: sub:release/docs-pass" in lines
    assert "  working: sub:release/fix-totals" in lines
    assert "  review: sub:release/lint (https://github.com/example-org/demo-repo/pull/7)" in lines
    assert "  handoffs waiting: pr:7" in lines
    assert "old-probe" not in out and "flaky" not in out       # stopped and failed: agent view's "completed"
    assert len(lines) <= 20
    rc, out2, _ = board_env["run"]("status")
    assert rc == 0 and out2 == out


def test_board_json_is_always_the_documented_shape(board_env):
    """`board --json` and `board --json --html` print the same board.collect() keys (the shape in
    docs/WHAT-NEEDS-YOU.md), not the text board's summary; /board.json serves the same. Since
    interjector 1.80.43 the shape carries `projects[]` (pick-list rows), which is not the summary's
    `projects` (sessions grouped per project, next to `totals`)."""
    rc, out, err = board_env["run"]("board", "--json")
    assert rc == 0, err
    data = json.loads(out)
    assert {"generated", "error", "counts", "sessions", "hidden", "hosts", "owner_queue", "open_work",
            "projects"} <= set(data)
    assert "totals" not in data                                  # not the text board's summary
    assert isinstance(data["projects"], list)
    assert all(set(p) == {"name", "folder", "repo", "has_primary", "paused"} for p in data["projects"])
    rc, out2, err = board_env["run"]("board", "--json", "--html")
    assert rc == 0, err
    assert set(json.loads(out2)) == set(data)


def test_groups_follow_agent_view():
    from interjector import cockpit as K
    groups = {e["name"]: K.group(e) for e in json.loads(PAYLOAD.read_text(encoding="utf-8"))}
    assert groups == {"demo-repo:release": K.WORKING, "sub:release/fix-totals": K.WORKING,
                      "sub:release/docs-pass": K.NEEDS, "sub:release/lint": K.REVIEW,
                      "sub:release/old-probe": K.COMPLETED, "sub:release/flaky": K.COMPLETED,
                      "other-repo:notes": K.IDLE, "other-repo:busy-tab": K.WORKING}


def test_without_claude_agents_board_and_list_fall_back_to_the_records(board_env):
    board_env["put"]("agents.json", "not a list")
    rc, out, err = board_env["run"]("board")
    assert rc == 0, err
    assert "session state unknown" in out and "demo-repo:release [unknown" in out
    assert "old-probe" not in out                       # dispatch stopped it: not a stand-in
    rc, out, err = board_env["run"]("list")
    assert rc == 0 and "showing dispatch's own records" in err
    assert "unknown" in out and "sub:release/fix-totals" in out and "old-probe" not in out
    assert [a for a in board_env["calls"]() if a[:1] == ["stop"]] == []     # nothing is stopped on a guess


def test_pin_and_unpin_write_agent_views_list(board_env):
    rc, out, err = board_env["run"]("pin", "a1b2c3d5")
    assert rc == 0, err
    assert json.loads(pins_file(board_env).read_text(encoding="utf-8")) == ["a1b2c3d4", "a1b2c3d5"]
    assert board_env["roles"]()["a1b2c3d5"]["pinned"] is True
    rc, _, _ = board_env["run"]("pin", "a1b2c3d5")              # already pinned: nothing changes
    assert rc == 0 and json.loads(pins_file(board_env).read_text(encoding="utf-8")).count("a1b2c3d5") == 1
    rc, out, err = board_env["run"]("unpin", "a1b2c3d4")
    assert rc == 0, err
    assert json.loads(pins_file(board_env).read_text(encoding="utf-8")) == ["a1b2c3d5"]
    assert not pins_file(board_env).with_name("pins.json.lock").exists()


def test_a_pins_file_agent_view_did_not_write_is_left_alone(board_env):
    pins_file(board_env).write_text('{"not": "a list"}', encoding="utf-8")
    rc, _, err = board_env["run"]("pin", "a1b2c3d5")
    assert rc == 1 and "left alone" in err
    assert pins_file(board_env).read_text(encoding="utf-8") == '{"not": "a list"}'


def test_a_tab_cannot_be_pinned(board_env):
    rc, _, err = board_env["run"]("pin", "22222222-0000-4000-8000-000000000007")
    assert rc == 2 and "not a background session" in err


def test_a_held_lock_is_waited_for_then_reported(board_env, monkeypatch):
    from interjector import cockpit as K
    monkeypatch.setattr(K, "LOCK_WAIT_S", 0.2)
    lock = pins_file(board_env).with_name("pins.json.lock")
    lock.mkdir()
    assert "held by another process" in K.set_pin("a1b2c3d5")
    assert json.loads(pins_file(board_env).read_text(encoding="utf-8")) == ["a1b2c3d4"]
    lock.rmdir()
    assert K.set_pin("a1b2c3d5") is None


def test_a_terminal_primary_is_pinned_and_unpinned_when_stopped(env):
    rc, out, err = env["run"]("spawn", "demo-repo", "--role", "primary", "--task", "release", "--json",
                              "--no-work", "test")
    assert rc == 0, err
    plan = json.loads(out)
    assert plan["pinned"] is True and plan["remote_control"] is True
    [cmd] = [a for a in env["calls"]() if "--bg" in a]
    assert cmd[cmd.index("--remote-control") + 1] == "★ demo-repo"          # the phone title: role first
    assert cmd[cmd.index("--name") + 1] == "demo-repo:release"               # the session name is unchanged
    assert plan["title"] == "★ demo-repo" and env["roles"]()["bg42"]["title"] == "★ demo-repo"
    assert json.loads(pins_file(env).read_text(encoding="utf-8")) == ["bg42"]
    assert env["roles"]()["bg42"]["pinned"] is True
    env["agents"]([{"pid": 9, "cwd": str(env["demo"]), "kind": "background", "id": "bg42", "startedAt": 1,
                    "sessionId": "33333333-0000-4000-8000-000000000001", "name": "demo-repo:release",
                    "status": "idle", "state": "working"}])
    rc, _, err = env["run"]("stop", "bg42")
    assert rc == 0, err
    assert json.loads(pins_file(env).read_text(encoding="utf-8")) == []
    assert env["roles"]()["bg42"]["pinned"] is False


def test_the_default_mode_pins_nothing(env):
    cfg = Path(os.environ["CLAUDE_CONFIG_DIR"])
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "settings.json").write_text(json.dumps({"remoteControlAtStartup": True}), encoding="utf-8")
    rc, out, err = env["run"]("spawn", "demo-repo", "--role", "primary", "--task", "release", "--json",
                              "--no-work", "test", GNOMONKIT_DISPATCH_PRIMARY_CLIENT="any")
    assert rc == 0, err
    assert "pinned" not in json.loads(out)
    assert not pins_file(env).exists()
    assert "pinned" not in env["roles"]()["bg42"]


def test_adopt_moves_an_idle_tab_into_the_background(env):
    entries = payload(env)
    env["agents"](entries)
    tab = by_name(entries, "other-repo:notes")
    rc, out, err = env["run"]("adopt", tab["sessionId"][:12])
    assert rc == 2 and "more than one session" in err           # a prefix two tabs share is refused
    rc, out, err = env["run"]("adopt", tab["sessionId"])
    assert rc == 0, err
    [cmd] = [a for a in env["calls"]() if "--bg" in a]
    assert cmd[cmd.index("--resume") + 1] == tab["sessionId"]
    assert cmd[cmd.index("--name") + 1] == "other-repo:notes" and "--remote-control" in cmd
    assert cmd[cmd.index("--resume") + 2].startswith("A new brief for this session is in ")
    assert "--model" not in cmd and "--effort" not in cmd       # it keeps its own model
    rec = env["roles"]()[tab["sessionId"]]
    assert rec["role"] == "primary" and rec["bg"] is True and rec["pinned"] is True and rec["via"] == "adopt"
    assert json.loads(pins_file(env).read_text(encoding="utf-8")) == [tab["sessionId"]]
    assert "close the window it was open in" in out


def test_adopt_refuses_a_busy_tab_and_a_running_background_session(env):
    entries = payload(env)
    env["agents"](entries)
    rc, _, err = env["run"]("adopt", by_name(entries, "other-repo:busy-tab")["sessionId"])
    assert rc == 2 and "mid-turn" in err
    rc, _, err = env["run"]("adopt", "a1b2c3d4")
    assert rc == 2 and "already runs in the background" in err
    assert [a for a in env["calls"]() if "--bg" in a] == []


def test_adopt_dry_run_starts_nothing(env):
    entries = payload(env)
    env["agents"](entries)
    rc, out, err = env["run"]("adopt", by_name(entries, "other-repo:notes")["sessionId"], "--dry-run")
    assert rc == 0, err
    assert "would adopt other-repo:notes" in out and "--resume" in out
    assert [a for a in env["calls"]() if "--bg" in a] == [] and not pins_file(env).exists()


def test_attach_opens_a_background_session_and_refuses_a_tab(board_env):
    rc, _, err = board_env["run"]("attach", "22222222-0000-4000-8000-000000000008")
    assert rc == 2 and "not a background session" in err
    rc, _, err = board_env["run"]("attach", "a1b2c3d5")
    assert ["attach", "a1b2c3d5"] in board_env["calls"]()


def test_board_and_list_warn_when_a_primarys_phone_title_has_no_mark(board_env):
    store = board_env["roles"]()
    store["a1b2c3d4"]["remote"] = True                   # started before titles led with the role
    board_env["roles"](store)
    rc, out, err = board_env["run"]("board")
    assert rc == 0, err
    assert 'warning: primary "demo-repo:release" has no ★ in its phone title' in out
    assert "next handoff" in out
    rc, out, err = board_env["run"]("list")
    assert rc == 0 and 'warning: primary "demo-repo:release" has no ★' in out
    store["a1b2c3d4"]["title"] = "★ demo-repo"
    board_env["roles"](store)
    rc, out, _ = board_env["run"]("board")
    assert "warning" not in out


def test_a_handoff_names_the_retired_primarys_title_to_ignore(env):
    tab = {"kind": "interactive", "startedAt": 1, "sessionId": "44444444-0000-4000-8000-000000000001",
           "name": "demo-repo:main-v1", "cwd": str(env["demo"]), "pid": 77, "status": "idle"}
    env["agents"]([tab])
    rc, out, err = env["run"]("handoff", "demo-repo", "--text", "State: half done. Next: finish.", "--retire",
                              tab["sessionId"], "--json")
    assert rc == 0, err
    plan = json.loads(out)
    assert plan["name"] == "demo-repo:main-v2" and plan["title"] == "★ demo-repo v2"
    assert '"demo-repo:main-v1"' in plan["retired_title"] and "/rename demo-repo v1 (retired)" in plan["retired_title"]
    brief = Path(plan["brief"]).read_text(encoding="utf-8")
    assert "## Your title on the phone" in brief and '"demo-repo:main-v1"' in brief and '"★ demo-repo v2"' in brief
    assert '`/rename demo-repo v1 (retired)`' in brief or '/rename demo-repo v1 (retired)' in brief


def test_naming_shows_the_phone_titles(env):
    rc, out, err = env["run"]("naming", "--json")
    data = json.loads(out)
    assert data["phone_primary"].startswith("★ ") and " › fix-login" in data["phone_sub"]


def test_phone_title_carries_the_primarys_version():
    from interjector import roles as R
    assert R.phone_title(R.PRIMARY, "/x/demo-repo", "t", "demo-repo:main-v12") == "★ demo-repo v12"
    assert R.phone_title(R.PRIMARY, "/x/demo-repo", "release", "demo-repo:release") == "★ demo-repo"
    assert R.phone_title(R.PRIMARY, "/x/demo-repo", "release") == "★ demo-repo"
    assert R.phone_title(R.SUB, "/x/demo-repo", "fix", "sub:main-v12/fix") == "demo-repo › fix"
    assert R.old_title("★ demo-repo v1") == "demo-repo v1 (retired)" and R.old_title("") == "(retired)"


def test_next_primary_name_is_always_numbered():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "dispatch_mod", Path(__file__).resolve().parents[1] / "plugins/interjector/skills/session-dispatch/dispatch.py")
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    proj = Path("/x/demo-repo")
    assert D.next_primary_name(proj, "demo-repo:main-v1") == "demo-repo:main-v2"
    assert D.next_primary_name(proj, "demo-repo:main-v9") == "demo-repo:main-v10"
    for retiring in ("demo-repo:fix-login", "ad-hoc title"):              # task-named, foreign
        assert D.next_primary_name(proj, retiring) == "demo-repo:main-v2"
    assert D.next_primary_name(proj, None) == D.next_primary_name(proj, "") == "demo-repo:main-v1"


def test_a_handoff_from_a_task_named_primary_is_numbered(env):
    tab = {"kind": "interactive", "startedAt": 1, "sessionId": "44444444-0000-4000-8000-000000000002",
           "name": "demo-repo:fix-login", "cwd": str(env["demo"]), "pid": 78, "status": "idle"}
    env["agents"]([tab])
    rc, out, err = env["run"]("handoff", "demo-repo", "--text", "State: half done. Next: finish.", "--retire",
                              tab["sessionId"], "--json")
    assert rc == 0, err
    plan = json.loads(out)
    assert plan["name"] == "demo-repo:main-v2" and plan["title"] == "★ demo-repo v2"


def test_retired_primary_title_is_renamed_retired_without_the_mark():
    from interjector import roles as R
    assert R.old_title("★ demo-repo v3") == "demo-repo v3 (retired)"
    assert R.old_title("demo-repo v3 (retired)") == "demo-repo v3 (retired)"      # not renamed twice
    assert R.old_title("demo-repo v3 (old)") == "demo-repo v3 (old)"
    assert not R.has_mark(R.old_title("★ demo-repo"))
    assert R.phone_title(R.SUB, "/x/demo-repo", "fix-login") == "demo-repo › fix-login"
