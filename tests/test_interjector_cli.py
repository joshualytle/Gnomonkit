"""Interjector CLI: the user writes comment/block/hold notes into a session's inbox."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDECODE", raising=False)   # the user at a terminal: no grant check
    import importlib
    import gk_grants
    monkeypatch.setattr(gk_grants, "at_terminal", lambda stdin=None, stdout=None: True)   # pytest has no console
    import ij_store
    importlib.reload(ij_store)
    import interjector.__main__ as cli
    importlib.reload(cli)
    return tmp_path, ij_store, cli


def _session(store, sid, when):
    store.append_event(sid, {"event": "PreToolUse", "tool": "Bash", "target": "ls"})
    p = store.session_dir(sid) / "events.jsonl"
    os.utime(p, (when, when))


def _inbox(store, sid):
    return [json.loads(p.read_text(encoding="utf-8")) for p in (store.session_dir(sid) / "inbox").glob("*.json")]


def test_say_block_hold_write_user_notes(home):
    _, store, cli = home
    _session(store, "s1", time.time())
    assert cli.main(["say", "--session", "s1", "check the tests"]) == 0
    assert cli.main(["block", "--session", "s1", "--match", r"\brm\b", "list first"]) == 0
    assert cli.main(["hold", "--session", "s1", "update CHANGES.md before stopping"]) == 0
    notes = sorted(_inbox(store, "s1"), key=lambda n: n["created"])
    assert [(n["kind"], n["source"]) for n in notes] == [("comment", "user"), ("block", "user"), ("hold", "user")]
    assert notes[1]["match"] == r"\brm\b"


def test_latest_resolves_to_the_newest_session(home):
    _, store, cli = home
    _session(store, "old", time.time() - 600)
    _session(store, "new", time.time())
    assert cli.main(["say", "--session", "latest", "hi"]) == 0
    assert len(_inbox(store, "new")) == 1 and _inbox(store, "old") == []


def test_unknown_session_exits_2(home, capsys):
    _, store, cli = home
    assert cli.main(["say", "--session", "nope", "hi"]) == 2
    assert "no such session" in capsys.readouterr().err


def test_block_requires_match(home):
    _, store, cli = home
    _session(store, "s1", time.time())
    with pytest.raises(SystemExit):
        cli.main(["block", "--session", "s1", "no pattern"])


def test_sessions_lists_pending_counts(home, capsys):
    _, store, cli = home
    _session(store, "s1", time.time())
    store.write_note("s1", "comment", "x", "user")
    assert cli.main(["sessions"]) == 0
    out = capsys.readouterr().out
    assert "s1" in out and "1 pending" in out


# ---- short ids, titles, and a retired primary's successor (say) ----------------------------------
SID_OLD = "aaaa1111-0000-4000-8000-000000000001"
SID_NEW = "bbbb2222-0000-4000-8000-000000000002"


def _agents(monkeypatch, entries):
    from interjector import board
    monkeypatch.setattr(board, "fetch_agents", lambda: (entries, None))


def _roles(home_dir, store):
    p = Path(home_dir) / "dispatch" / "roles.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(store), encoding="utf-8")


def _entry(i, sid, name, cwd, live=True):
    e = {"cwd": str(cwd), "kind": "background", "startedAt": 1000 + i, "id": "bg%02d" % i, "sessionId": sid,
         "name": name}
    e.update({"pid": 300 + i, "status": "idle", "state": "working"} if live else {"state": "stopped"})
    return e


def test_say_accepts_the_eight_character_id_list_shows(home, monkeypatch):
    tmp, store, cli = home
    _session(store, SID_OLD, time.time())
    _agents(monkeypatch, [])
    assert cli.main(["say", "--session", SID_OLD[:8], "hi"]) == 0
    assert [n["text"] for n in _inbox(store, SID_OLD)] == ["hi"]


def test_say_accepts_a_session_title(home, monkeypatch):
    tmp, store, cli = home
    _agents(monkeypatch, [_entry(1, SID_NEW, "demo-repo:main-v2", tmp)])
    assert cli.main(["say", "--session", "demo-repo:main-v2", "hi"]) == 0
    assert [n["text"] for n in _inbox(store, SID_NEW)] == ["hi"]


def test_say_refuses_an_ambiguous_short_id(home, monkeypatch, capsys):
    tmp, store, cli = home
    _session(store, SID_OLD[:8] + "-x", time.time())
    _session(store, SID_OLD[:8] + "-y", time.time())
    _agents(monkeypatch, [])
    assert cli.main(["say", "--session", SID_OLD[:8], "hi"]) == 2
    assert "no such session" in capsys.readouterr().err


def test_say_to_a_retired_primary_reaches_its_projects_current_primary(home, monkeypatch, capsys):
    tmp, store, cli = home
    project = tmp / "demo-repo"
    project.mkdir()
    _session(store, SID_OLD, time.time() - 60)
    _roles(tmp, {"bg01": {"role": "primary", "project": str(project), "name": "demo-repo:main-v1",
                          "sessionId": SID_OLD, "retired": "2026-01-01T00:00:00Z", "retired_by": "handoff"},
                 "bg02": {"role": "primary", "project": str(project), "name": "demo-repo:main-v2",
                          "sessionId": SID_NEW}})
    _agents(monkeypatch, [_entry(1, SID_OLD, "demo-repo:main-v1", project, live=False),
                          _entry(2, SID_NEW, "demo-repo:main-v2", project)])
    assert cli.main(["say", "--session", SID_OLD[:8], "the review is done"]) == 0
    assert _inbox(store, SID_OLD) == []
    [note] = _inbox(store, SID_NEW)
    assert "the review is done" in note["text"] and "redirected" in note["text"] and SID_OLD[:8] in note["text"]
    out = capsys.readouterr().out
    assert "redirected" in out and SID_NEW in out


def test_say_to_a_retired_primary_with_no_successor_is_refused(home, monkeypatch, capsys):
    tmp, store, cli = home
    project = tmp / "demo-repo"
    project.mkdir()
    _session(store, SID_OLD, time.time())
    _roles(tmp, {"bg01": {"role": "primary", "project": str(project), "name": "demo-repo:main-v1",
                          "sessionId": SID_OLD, "retired": "2026-01-01T00:00:00Z"}})
    _agents(monkeypatch, [_entry(1, SID_OLD, "demo-repo:main-v1", project, live=False)])
    assert cli.main(["say", "--session", SID_OLD, "hi"]) == 2
    assert "retired" in capsys.readouterr().err and _inbox(store, SID_OLD) == []


def test_say_to_a_project_name_reaches_its_current_primary(home, monkeypatch):
    tmp, store, cli = home
    project = tmp / "demo-repo"
    project.mkdir()
    _roles(tmp, {"bg01": {"role": "primary", "project": str(project), "name": "demo-repo:main-v1",
                          "sessionId": SID_OLD, "retired": "2026-01-01T00:00:00Z"},
                 "bg02": {"role": "primary", "project": str(project), "name": "demo-repo:main-v2",
                          "sessionId": SID_NEW}})
    _agents(monkeypatch, [_entry(1, SID_OLD, "demo-repo:main-v1", project, live=False),
                          _entry(2, SID_NEW, "demo-repo:main-v2", project)])
    assert cli.main(["say", "--session", "Demo-Repo", "relay this"]) == 0
    assert [n["text"] for n in _inbox(store, SID_NEW)] == ["relay this"]


def test_say_to_a_project_name_with_no_running_primary_is_refused(home, monkeypatch, capsys):
    tmp, store, cli = home
    project = tmp / "demo-repo"
    project.mkdir()
    _roles(tmp, {"bg02": {"role": "primary", "project": str(project), "name": "demo-repo:main-v2",
                          "sessionId": SID_NEW}})
    _agents(monkeypatch, [_entry(2, SID_NEW, "demo-repo:main-v2", project, live=False)])
    assert cli.main(["say", "--session", "demo-repo", "hi"]) == 2
    assert "no such session" in capsys.readouterr().err


def test_say_to_a_project_name_two_folders_share_is_refused(home, monkeypatch):
    tmp, store, cli = home
    a, b = tmp / "one" / "demo-repo", tmp / "two" / "demo-repo"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    _roles(tmp, {"bg01": {"role": "primary", "project": str(a), "name": "demo-repo:main-v1", "sessionId": SID_OLD},
                 "bg02": {"role": "primary", "project": str(b), "name": "demo-repo:main-v1", "sessionId": SID_NEW}})
    _agents(monkeypatch, [_entry(1, SID_OLD, "x", a), _entry(2, SID_NEW, "y", b)])
    assert cli.main(["say", "--session", "demo-repo", "hi"]) == 2
