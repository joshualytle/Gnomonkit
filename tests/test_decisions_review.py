"""Decision entries: the cases the review of the first version found (broken file, concurrent writers, bold
question line, trailing prose, probe errors, re-asking, re-holding). Synthetic data only."""
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))

from interjector import decisions as D  # noqa: E402

SID = "aaaa1111-0000-4000-8000-000000000001"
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


def test_broken_file_is_kept_aside_not_overwritten(home):
    D.path().parent.mkdir(parents=True)
    D.path().write_text("{broken", encoding="utf-8")
    assert D.raise_from_reply(SID, REPLY)
    kept = list(D.path().parent.glob("decisions.json.broken-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{broken"


def test_concurrent_writers_lose_nothing(home):
    ids = [f"bbbb{i:04d}-0000-4000-8000-000000000000" for i in range(8)]
    ts = [threading.Thread(target=D.raise_from_reply, args=(s, REPLY)) for s in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(D.load()["entries"]) == 8


def test_a_lock_being_deleted_is_busy_not_a_crash(home, monkeypatch):
    # On Windows, creating the lock while the last holder's copy is still being deleted raises PermissionError,
    # not FileExistsError: the writer waits and takes the lock, it does not fail.
    real, refusals = os.open, [2]

    def flaky(path, flags, *a):
        if str(path).endswith("decisions.json.lock") and refusals[0]:
            refusals[0] -= 1
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, flags, *a)
    monkeypatch.setattr(D.os, "open", flaky)
    D.raise_from_reply("cccc0000-0000-4000-8000-000000000000", REPLY)
    assert refusals[0] == 0 and len(D.load()["entries"]) == 1


def test_bold_question_line_is_a_question_not_a_heading():
    p = D.parse("## Decision for you\n\n**Which way do we go?**\n\n1. Ship it (recommended)\n2. Wait\n")
    assert p and p["question"] == "Which way do we go?" and p["recommended"] == 1


def test_trailing_prose_is_not_part_of_the_last_option():
    p = D.parse("## Decision for you\nQ?\n1. A\n2. B\n\nLet me know.\n")
    assert [o["text"] for o in p["options"]] == ["A", "B"]


def test_wrapped_option_continues_on_an_indented_line():
    p = D.parse("## Decision for you\nQ?\n1. A long\n   option text\n2. B\n")
    assert p["options"][0]["text"] == "A long option text"


def test_probe_error_or_stale_game_state_is_not_play_ended(home):
    p = home / "ram" / "game-state.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"on": False, "error": "OSError", "time": time.time()}))
    assert D.playing() is None
    p.write_text(json.dumps({"on": False, "time": time.time() - 3600}))
    assert D.playing() is None
    p.write_text(json.dumps({"on": False, "time": time.time()}))
    assert D.playing() is False
    D.hold(SID, "run it", "play-ended")
    assert len(D.raise_held()) == 1


def test_same_question_after_close_reopens(home):
    D.raise_from_reply(SID, REPLY)
    D.clear_session(SID)
    assert D.raise_from_reply(SID, REPLY) is not None and len(D.open_entries()) == 1


def test_refiling_a_raised_hold_makes_a_new_one(home):
    a = D.hold(SID, "run it", "play-ended", now=1000.0)
    D.raise_held(play=False)
    b = D.hold(SID, "run it", "play-ended", now=2000.0)
    assert a != b and D.load()["holds"][b]["state"] == "holding"


def test_drop_only_by_the_owning_session(home):
    hid = D.hold(SID, "run it", "play-ended")
    assert not D.drop(hid, session="someone-else") and D.drop(hid, session=SID)
