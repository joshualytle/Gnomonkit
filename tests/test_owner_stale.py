"""Owner-queue asks nobody waits on any more (interjector/ownerstale.py): marked by the tick, folded off the board.

Synthetic only: made-up records, session-list entries and asks.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import ownerq as OQ  # noqa: E402
from interjector import ownerstale as OS  # noqa: E402

NOW = 2_000_000.0
OLD = NOW - 3 * 3600


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


def live(rec):
    return None if not (rec.get("done") or rec.get("stopped") or rec.get("retired")) else "ended"


def ask(n, sessions, asked=OLD):
    return {"ref": f"example-org/notes#{n}", "title": f"Synthetic step {n}", "sessions": sessions, "last_asked": asked}


STORE = {
    # demo-repo: its primary main-v2 runs, so whatever its sessions asked is still someone's.
    "s1": {"name": "demo-repo:sub-a", "role": "sub", "project": "/work/demo-repo", "done": True},
    "s2": {"name": "demo-repo:sub-b", "role": "sub", "project": "/work/demo-repo", "work": "example-org/notes#41"},
    "p1": {"name": "demo-repo:main-v1", "role": "primary", "project": "/work/demo-repo", "retired": True},
    "p2": {"name": "demo-repo:main-v2", "role": "primary", "project": "/work/demo-repo"},
    # quiet-repo: nothing of it runs any more.
    "q1": {"name": "quiet-repo:sub-c", "role": "sub", "project": "/work/quiet-repo", "done": True},
    "q2": {"name": "quiet-repo:main-v4", "role": "primary", "project": "/work/quiet-repo", "stopped": True},
    "q3": {"name": "quiet-repo:sub-d", "role": "sub", "project": "/work/quiet-repo", "done": True,
           "work": "example-org/notes#50"},
}


def test_an_ask_whose_project_has_nothing_running_is_stale():
    out = OS.mark([ask(1, ["quiet-repo:sub-c"]), ask(2, ["quiet-repo:main-v4"])], STORE, [], live, now=NOW)
    assert out["marked"]["example-org/notes#1"]["why"] == OS.WHY_GONE and out["stale"] == 2 and out["open"] == 0


def test_a_finished_sub_or_retired_primary_is_not_gone_while_its_project_has_a_primary():
    # A sub that filed a step and ran `done --leaving`: the step passed to the primary.
    assert OS.mark([ask(1, ["demo-repo:sub-a"])], STORE, [], live, now=NOW)["stale"] == 0
    assert OS.mark([ask(2, ["demo-repo:main-v1"])], STORE, [], live, now=NOW)["stale"] == 0


def test_a_running_asker_keeps_it_live_and_a_session_list_entry_counts_as_running():
    assert OS.mark([ask(1, ["demo-repo:sub-b"])], STORE, [], live, now=NOW)["stale"] == 0
    entries = [{"name": "quiet-repo:sub-c", "state": "working"}]
    assert OS.mark([ask(1, ["quiet-repo:sub-c"])], STORE, entries, live, now=NOW)["stale"] == 0


def test_an_unknown_asker_a_young_ask_or_an_unreadable_session_list_marks_nothing_new():
    assert OS.mark([ask(1, ["somewhere-else:tab"])], STORE, [], live, now=NOW)["stale"] == 0
    assert OS.mark([ask(1, ["quiet-repo:sub-c"], asked=NOW - 60)], STORE, [], live, now=NOW)["stale"] == 0
    OS.mark([ask(1, ["quiet-repo:sub-c"])], STORE, [], live, now=NOW)
    kept = OS.mark([ask(1, ["quiet-repo:sub-c"])], STORE, None, live, now=NOW)       # list unreadable
    assert kept["stale"] == 1                                                         # the last marks stand


def test_an_ask_whose_work_items_are_all_closed_is_stale_only_if_their_repository_was_read():
    open_work = {"example-org/notes#99"}
    unread = OS.mark([ask(1, ["demo-repo:sub-b"])], STORE, [], live, open_work=open_work, now=NOW)
    assert unread["stale"] == 0                                   # its repository's list was not read in full
    out = OS.mark([ask(1, ["demo-repo:sub-b"])], STORE, [], live, open_work=open_work, now=NOW,
                  read_repos=["example-org/notes"])
    assert out["marked"]["example-org/notes#1"]["why"] == OS.WHY_WORK
    open_work.add("example-org/notes#41")
    assert OS.mark([ask(1, ["demo-repo:sub-b"])], STORE, [], live, open_work=open_work, now=NOW,
                   read_repos=["example-org/notes"])["stale"] == 0


def test_split_folds_marked_asks_and_asking_again_brings_one_back():
    items = [ask(1, ["quiet-repo:sub-c"]), ask(2, ["demo-repo:sub-b"])]
    OS.mark(items, STORE, [], live, now=NOW)
    live_rows, stale = OS.split(items)
    assert [r["ref"] for r in live_rows] == ["example-org/notes#2"] and stale[0]["stale"] == OS.WHY_GONE
    again = [dict(items[0], last_asked=NOW), items[1]]
    assert len(OS.split(again)[0]) == 2


def test_the_text_lines_put_stale_asks_on_one_line():
    items = [ask(1, ["quiet-repo:sub-c"]), ask(2, ["demo-repo:sub-b"])]
    OS.mark(items, STORE, [], live, now=NOW)
    lines = OQ.text_lines(items)
    assert lines[0].startswith("Needs you: 1 step") and "1 stale ask not shown" in lines[-1]
    assert not any("notes#1 " in ln for ln in lines)


# ---- whether a read of the owner queue was whole ----------------------------------------------------------------
def fetch(answers, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "on")
    calls = []

    def runner(cwd, *argv):
        calls.append(argv)
        key = argv[argv.index("--repo") + 1] if "--repo" in argv else "default"
        return answers.get((argv[0], key), (0, '{"items": []}', ""))
    return OQ.fetch(["/work/a", "/work/b"], with_work=True, runner=runner,
                    repo_of=lambda f: {"/work/a": "example-org/a", "/work/b": "example-org/b"}[f])


def test_a_public_repository_refused_for_good_leaves_the_read_whole(monkeypatch, tmp_path):
    monkeypatch.setattr(OQ.os.path, "isdir", lambda p: True)
    got = fetch({("owner", "example-org/b"): (2, "", "the owner queue refuses a public repository")}, monkeypatch)
    assert got["complete"] is True and got["work_repos"] == ["example-org/a", "example-org/b"]


def test_a_rate_limited_or_timed_out_lookup_leaves_the_read_not_whole(monkeypatch):
    monkeypatch.setattr(OQ.os.path, "isdir", lambda p: True)
    got = fetch({("owner", "example-org/b"): (2, "", "gh issue list failed: API rate limit already exceeded")},
                monkeypatch)
    assert got["complete"] is False
    got = fetch({("owner", "default"): (0, '{"items": [], "unread": ["example-org/c"]}', "")}, monkeypatch)
    assert got["complete"] is False
    got = fetch({("list", "example-org/a"): (1, "", "gnomonkit work could not run (TimeoutExpired)")}, monkeypatch)
    assert got["complete"] is False and got["work_repos"] == ["example-org/b"]
