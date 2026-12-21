"""Direct asks: a session records "I need this from the user's own word" as a `direct` entry in the decisions
record (interjector/decisions.py, docs/DECISIONS.md). Synthetic data only."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))

from interjector import answers as A  # noqa: E402
from interjector import board as BD  # noqa: E402
from interjector import decisions as D  # noqa: E402

DISPATCH = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
SID = "bbbb2222-0000-4000-8000-000000000002"
OTHER = "cccc3333-0000-4000-8000-000000000003"
ASK = "Delete the old build folder?"
REPLY = ("## Decision for you\nShip the cache change in this release?\n"
         "1. Ship it now (recommended)\n2. Wait for the next release\n")


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")):
            monkeypatch.delenv(k, raising=False)
    h = tmp_path / "home"
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    return h


def test_a_direct_ask_is_an_open_entry_with_its_reason_and_options(home):
    eid = D.ask_direct(SID, ASK, "delete", ["Delete it", "Keep it"])
    e = D.open_entries()[0]
    assert e["id"] == eid and e["kind"] == "direct" and e["session"] == SID
    assert e["question"] == ASK and e["reason"] == "delete" and e["state"] == "open"
    assert [o["text"] for o in e["options"]] == ["Delete it", "Keep it"] and e["recommended"] is None
    assert e["phone_answerable"] and e["answer_item"] == "decision:" + eid
    assert D.load()["version"] == 1


def test_options_are_optional_and_the_reason_is_checked(home):
    D.ask_direct(SID, "Sign in to the vendor portal?", "credential")
    assert D.open_entries()[0]["options"] == []
    with pytest.raises(ValueError):
        D.ask_direct(SID, "Fine?", "because")
    with pytest.raises(ValueError):
        D.ask_direct(SID, "  ", "other")
    with pytest.raises(ValueError):
        D.ask_direct(SID, "Fine?", "other", ["only one"] * 10)


def test_the_same_ask_from_the_same_session_is_one_entry(home):
    first = D.ask_direct(SID, ASK, "delete")
    again = D.ask_direct(SID, "  " + ASK.upper(), "delete")      # same words, other case and spacing
    assert again == first and len(D.open_entries()) == 1
    other = D.ask_direct(OTHER, ASK, "delete")                   # another session's is its own
    assert other != first and len(D.open_entries()) == 2


def test_a_direct_ask_survives_the_next_turn_and_other_entries(home):
    eid = D.ask_direct(SID, ASK, "delete")
    D.raise_from_reply(SID, REPLY)
    assert D.clear_session(SID) == 1                              # the reply's decision clears, the ask does not
    assert [e["id"] for e in D.open_entries()] == [eid]
    D.raise_from_reply(SID, REPLY.replace("cache change", "docs pass"))
    assert eid in [e["id"] for e in D.open_entries()]             # a new decision does not supersede it


def test_marking_it_answered_closes_it_and_a_repeat_opens_a_new_one(home):
    eid = D.ask_direct(SID, ASK, "delete")
    assert D.answer_direct(eid) and D.open_entries() == []
    assert D.load()["entries"][eid]["state"] == "answered"
    assert not D.answer_direct(eid)                               # already closed
    assert D.ask_direct(SID, ASK, "delete") == eid                # asked again later: open again, one entry
    assert [e["state"] for e in D.open_entries()] == ["open"]


def test_only_the_asker_may_mark_its_own_ask_when_a_session_is_named(home):
    eid = D.ask_direct(SID, ASK, "delete")
    assert not D.answer_direct(eid, session=OTHER)
    assert D.answer_direct(eid, session=SID)


def test_an_answer_from_the_app_closes_it_like_any_decision(home):
    eid = D.ask_direct(SID, ASK, "delete", ["Delete it", "Keep it"])
    A.add([{"id": "a1", "session": SID, "item": "decision:" + eid, "answer": "2"}],
          recipient_of=lambda s: s, proven=True, by="board", key="test-key")
    assert D.open_entries() == []
    assert D.load()["entries"][eid]["answer_id"] == "a1"


def test_existing_kinds_are_unchanged(home):
    eid = D.raise_from_reply(SID, REPLY)
    e = D.load()["entries"][eid]
    assert e["kind"] == "decision" and "reason" not in e
    assert D.clear_session(SID) == 1


@pytest.fixture
def dp(home, monkeypatch):
    import importlib.util
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_direct_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_direct_under_test"] = mod
    spec.loader.exec_module(mod)
    mod._caller = SID
    monkeypatch.setattr(mod, "caller_session", lambda: mod._caller)
    return mod


def run(dp, capsys, *argv, session=SID):
    dp._caller = session
    rc = 0
    try:
        rc = dp.cmd_decisions(dp.parser().parse_args(["decisions", *argv]))
    except dp.Refused as e:
        rc = 1
        print(str(e), file=sys.stderr)
    return rc, capsys.readouterr().out


def test_the_commands_file_list_and_answer_one(dp, capsys):
    rc, _ = run(dp, capsys, "direct", "--question", ASK, "--reason", "delete", "--option", "Delete it",
                "--option", "Keep it")
    assert rc == 0
    run(dp, capsys, "direct", "--question", ASK, "--reason", "delete")       # a repeat is not a second item
    _, out = run(dp, capsys, "list", "--json")
    rows = [e for e in json.loads(out)["entries"] if e["kind"] == "direct"]
    assert len(rows) == 1 and rows[0]["session"] == SID and len(rows[0]["options"]) == 2
    assert "needs your own word" in run(dp, capsys, "list")[1]
    assert run(dp, capsys, "answered", rows[0]["id"])[0] == 0
    assert json.loads(run(dp, capsys, "list", "--json")[1])["entries"] == []


def test_the_command_refuses_a_missing_question_or_reason_and_a_stranger(dp, capsys):
    assert run(dp, capsys, "direct", "--reason", "delete")[0] != 0
    assert run(dp, capsys, "direct", "--question", ASK, "--reason", "nope")[0] != 0
    run(dp, capsys, "direct", "--question", ASK, "--reason", "delete")
    eid = D.open_entries()[0]["id"]
    assert run(dp, capsys, "answered", eid, session=OTHER)[0] != 0           # not its own ask
    assert D.open_entries()


def test_the_board_names_the_session_under_needs_you(home):
    D.ask_direct(SID, ASK, "credential", ["Go ahead"])
    board = {"generated": 0, "error": None, "counts": {}, "sessions": [], "hidden": 0, "hosts": [],
             "owner_queue": [], "owner_stale": [], "open_work": [], "decisions": D.open_entries()}
    page = BD.render(board)
    assert "Needs you" in page and ASK in page and "credential" in page
    assert "Nothing is waiting on you" not in page                     # a direct ask counts as waiting
