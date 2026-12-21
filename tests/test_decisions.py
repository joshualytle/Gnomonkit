"""Decision entries and held actions (interjector/decisions.py, docs/DECISIONS.md).

Synthetic data only: made-up replies, session ids and a temp GNOMONKIT_HOME.
"""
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
from interjector import decisions as D  # noqa: E402
from interjector import poll as TK  # noqa: E402

HOOK = ROOT / "plugins" / "interjector" / "hooks" / "interject_hook.py"
SID = "aaaa1111-0000-4000-8000-000000000001"

REPLY = ("Merged the parser fix.\n\n## Decision for you\nShip the cache change in this release?\n"
         "1. Ship it now (recommended)\n2. Wait for the next release\n3. Drop the change\n")


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")):
            monkeypatch.delenv(k, raising=False)
    h = tmp_path / "home"
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    return h


def hook(home, payload):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_"))}
    env.update(GNOMONKIT_HOME=str(home), GNOMONKIT_ORCHESTRATOR="off")
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                       env=env)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def test_parse_question_options_and_recommended():
    p = D.parse(REPLY)
    assert p["question"] == "Ship the cache change in this release?"
    assert [o["n"] for o in p["options"]] == [1, 2, 3]
    assert p["options"][0]["text"] == "Ship it now" and p["recommended"] == 1


@pytest.mark.parametrize("reply", [
    "Nothing to ask.\n1. a\n2. b\n",                                    # no heading
    "## Decision for you\nOnly one?\n1. only\n",                        # one option
    "## Decision for you\n1. a\n2. b\n",                               # no question
    "```\n## Decision for you\nQ?\n1. a\n2. b\n```\n",                  # inside a fence
])
def test_parse_refuses_unmarked_replies(reply):
    assert D.parse(reply) is None


def test_one_entry_per_question_no_duplicate_on_repeat(home):
    first = D.raise_from_reply(SID, REPLY)
    assert first and D.raise_from_reply(SID, REPLY) is None
    rows = D.open_entries()
    assert len(rows) == 1
    e = rows[0]
    assert e["session"] == SID and e["phone_answerable"] and e["recommended"] == 1
    assert e["answer_item"] == "decision:" + e["id"] and len(e["options"]) == 3
    assert D.load()["version"] == 1


def test_a_different_question_supersedes_the_old_one(home):
    D.raise_from_reply(SID, REPLY)
    D.raise_from_reply(SID, REPLY.replace("cache change", "docs pass"))
    data = D.load()["entries"]
    assert sorted(e["state"] for e in data.values()) == ["open", "superseded"]


def test_next_turn_clears_the_entry(home):
    D.raise_from_reply(SID, REPLY)
    assert D.clear_session(SID) == 1
    assert D.open_entries() == []
    assert D.clear_session(SID) == 0


def test_answer_reaches_the_asker_and_marks_the_entry(home):
    eid = D.raise_from_reply(SID, REPLY)
    A.add([{"id": "a1", "session": SID, "item": "decision:" + eid, "answer": "1"}],
          recipient_of=lambda s: s, proven=True, by="board", key="test-key")
    queued = A.read(SID)["records"]
    assert [r["item"] for r in queued] == ["decision:" + eid]
    assert D.open_entries() == []                       # answered: no longer waiting
    assert D.load()["entries"][eid]["state"] == "answered"
    assert D.load()["entries"][eid]["answer_id"] == "a1"
    assert D.clear_session(SID) == 0                    # an answered entry is not turned into "cleared"


def test_stop_hook_makes_one_entry_and_next_prompt_clears_it(home):
    stop = {"hook_event_name": "Stop", "session_id": SID, "prompt_id": "p1", "last_assistant_message": REPLY}
    hook(home, stop)
    hook(home, {**stop, "prompt_id": "p2"})             # a repeated turn with the same question
    assert len(D.load()["entries"]) == 1 and len(D.open_entries()) == 1
    hook(home, {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt_id": "p3", "prompt": "ok, ship it"})
    assert D.open_entries() == []


def test_a_plain_reply_makes_no_entry(home):
    hook(home, {"hook_event_name": "Stop", "session_id": SID, "prompt_id": "p1",
                "last_assistant_message": "Done. Merged the fix."})
    assert D.load()["entries"] == {}


def test_held_action_raises_once_when_play_ends(home):
    hid = D.hold(SID, "run the full build", "play-ended")
    assert D.hold(SID, "run the full build", "play-ended") == hid       # filing it twice is one hold
    assert D.raise_held(play=True) == []                                # still playing
    assert D.raise_held(play=None) == []                                # unreadable is not cleared
    made = D.raise_held(play=False)
    assert len(made) == 1
    assert D.raise_held(play=False) == []                               # raised once
    e = D.open_entries()[0]
    assert e["kind"] == "held" and e["question"].startswith("Play looks finished: run the full build")
    assert [o["text"] for o in e["options"]] == ["Run it now", "Keep holding it", "Drop it"]
    assert D.load()["holds"][hid]["state"] == "raised"


def test_held_file_and_time_conditions(home, tmp_path):
    flag = tmp_path / "ready.flag"
    D.hold(SID, "publish the notes", "file:" + str(flag))
    D.hold(SID, "check the queue", "time:2000-01-01T00:00:00Z")
    assert len(D.raise_held()) == 1                                     # the time one is past already
    flag.write_text("x")
    assert len(D.raise_held()) == 1


def test_hold_refuses_unknown_conditions(home):
    with pytest.raises(ValueError):
        D.hold(SID, "x", "whenever")
    with pytest.raises(ValueError):
        D.hold(SID, "", "play-ended")


def test_a_dropped_hold_never_raises(home):
    hid = D.hold(SID, "run it", "play-ended")
    assert D.drop(hid) and D.raise_held(play=False) == []


def test_the_poll_runs_the_held_step_without_waking(home):
    D.hold(SID, "run it", "play-ended")
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: None, held=lambda: D.raise_held(play=False))
    t.poll({})
    assert len(D.open_entries()) == 1
