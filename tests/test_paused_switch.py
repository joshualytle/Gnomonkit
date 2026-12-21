"""The paused projects as an owner's switch (issue 950): `gnomonkit paused set FOLDER on|off`, through the board
server's pause action with the board's proof, logged in the switch log with Undo, and refused to an agent.

Synthetic data only: the made-up home, folders and board token of test_switches.py.
"""
import json
import os
from pathlib import Path

import pytest

from test_switches import (_forge, at_terminal, board, changes, cli, home, log, phone, seed_token,  # noqa: F401
                           work)

pytestmark = pytest.mark.real_caller


def _paused():
    from gnomonkit_cmds import paused as PZ
    return PZ.view()["paused"]


def _profile(text):
    Path(os.environ["GNOMONKIT_PERSONAL_PROFILE"]).write_text(text, encoding="utf-8")


def _root(monkeypatch, work):  # noqa: F811
    monkeypatch.setenv("GNOMONKIT_PROJECTS_ROOT", str(work))     # the projects the board lists: alpha, beta, hub


def test_pausing_and_resuming_a_project_through_the_board_with_undo(board, monkeypatch, work):  # noqa: F811
    _root(monkeypatch, work)
    phone(monkeypatch)
    alpha = str(work / "alpha")
    code, j = board["post"]("pause", {"folder": alpha, "on": True})
    assert code == 200 and j["ok"], j
    assert _paused() == [alpha]
    row = changes()[-1]
    assert row["kind"] == "paused-set" and row["via"] == "board" and "loosened" not in row
    assert board["post"]("pause", {"folder": alpha, "on": True})[0] == 200      # already paused: no change
    assert len(changes()) == 1
    assert board["post"]("pause", {"folder": alpha, "on": False})[0] == 200
    assert _paused() == []
    assert board["post"]("switch-undo", {"id": changes()[-1]["id"]})[0] == 200     # the resume undone
    assert _paused() == [alpha]
    assert board["calls"][0] == ("core", ["paused", "set", alpha, "on", "--from-board"])


def test_resuming_by_folder_removes_an_entry_that_names_it(board, monkeypatch, work):  # noqa: F811
    _profile('[dispatch]\npaused_projects = ["alpha", "beta"]\n')
    phone(monkeypatch)
    assert board["post"]("pause", {"folder": str(work / "alpha"), "on": False})[0] == 200
    assert _paused() == ["beta"]
    assert board["post"]("pause", {"folder": str(work / "hub"), "on": False})[0] == 200   # not listed: nothing
    assert _paused() == ["beta"] and len(changes()) == 1


def test_an_undo_after_a_later_change_is_refused(board, monkeypatch, work):  # noqa: F811
    _root(monkeypatch, work)
    phone(monkeypatch)
    assert board["post"]("pause", {"folder": "alpha", "on": True})[0] == 200
    first = changes()[-1]["id"]
    assert board["post"]("pause", {"folder": "beta", "on": True})[0] == 200
    assert board["post"]("switch-undo", {"id": first})[0] == 502
    assert _paused() == ["alpha", "beta"]


@pytest.mark.parametrize("folder", ["nonexistent", "alph", "alpha-typo", "work-elsewhere/alpha"])
def test_the_board_pauses_only_a_listed_project(folder, board, monkeypatch, work):  # noqa: F811
    _root(monkeypatch, work)
    phone(monkeypatch)
    if "/" in folder:
        folder = str(work.parent / folder)                  # an absolute folder outside the projects root
    code, j = board["post"]("pause", {"folder": folder, "on": True})
    assert code == 400 and not j["ok"]
    assert "is not one of the projects in the projects folder, so it was not paused" in j["error"]
    assert _paused() == [] and log() == [] and board["calls"] == []


def test_resuming_a_stale_entry_stays_open(board, monkeypatch, work):  # noqa: F811
    _root(monkeypatch, work)
    _profile('[dispatch]\npaused_projects = ["gone", "beta"]\n')
    phone(monkeypatch)
    code, j = board["post"]("pause", {"folder": "gone", "on": False})      # not a project any more
    assert code == 200 and j["ok"] and _paused() == ["beta"]


def test_a_resume_a_parent_entry_still_covers_says_which(board, monkeypatch, work, capsys):  # noqa: F811
    _root(monkeypatch, work)
    _profile('[dispatch]\npaused_projects = [%s]\n' % json.dumps(str(work)))
    phone(monkeypatch)
    alpha = str(work / "alpha")
    code, j = board["post"]("pause", {"folder": alpha, "on": False})
    assert code == 200, j
    assert "stays paused: the entry %s covers it, so nothing changed" % work in capsys.readouterr().out
    assert _paused() == [str(work)] and log() == []


def test_a_resume_that_removes_an_entry_says_a_parent_still_covers_it(board, monkeypatch, work, capsys):  # noqa: F811
    _root(monkeypatch, work)
    _profile('[dispatch]\npaused_projects = [%s, "alpha"]\n' % json.dumps(str(work)))
    phone(monkeypatch)
    code, j = board["post"]("pause", {"folder": str(work / "alpha"), "on": False})
    assert code == 200, j
    assert "resumed %s (it stays paused: the entry %s covers it)" % (work / "alpha", work) in capsys.readouterr().out
    assert _paused() == [str(work)]


@pytest.mark.parametrize("token", [None, "wrong-" + "t" * 20])
def test_the_pause_action_needs_the_boards_token(token, board, monkeypatch, work):  # noqa: F811
    _root(monkeypatch, work)
    phone(monkeypatch)
    code, _j = board["post"]("pause", {"folder": "alpha", "on": True}, token=token or "")
    assert code == 401
    assert _paused() == [] and board["calls"] == []


@pytest.mark.parametrize("folder", ["C:" + "\\" + "work" + "\\" + "al" + '"' + "pha",
                                    "/work/o'brien" + "\\" + "x", "tab" + "\\" + "t" + "\\" + "n"])
def test_a_folder_with_a_backslash_or_a_quote_survives_the_profile(folder, monkeypatch):
    phone(monkeypatch)
    assert cli("paused", "set", folder, "on", "--from-board") == 0
    assert _paused() == [folder]
    assert cli("paused", "set", folder, "off", "--from-board") == 0
    assert _paused() == []


def test_pause_without_the_boards_token_changes_nothing(monkeypatch, capsys):
    seed_token()
    assert cli("paused", "set", "alpha", "on", "--from-board") == 2
    assert cli("paused", "set", "alpha", "on") == 2               # an agent's shell: the board route
    assert "on the board" in capsys.readouterr().err
    assert _paused() == [] and log() == []


def test_pause_at_a_terminal_asks_for_the_word(monkeypatch):
    at_terminal(monkeypatch, "confirm\n")
    assert cli("paused", "set", "alpha", "on") == 0
    assert _paused() == ["alpha"] and changes()[-1]["via"] == "terminal"


def test_the_paused_list_reads_without_proof(capsys):
    _profile('[dispatch]\npaused_projects = "alpha, beta"\n')
    assert cli("paused", "list", "--json") == 0
    assert json.loads(capsys.readouterr().out)["paused"] == ["alpha", "beta"]


def test_the_environment_variable_wins_and_set_says_so(monkeypatch, capsys):
    phone(monkeypatch)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_PAUSED_PROJECTS", "gamma")
    assert cli("paused", "set", "alpha", "on", "--from-board") == 0
    assert "wins over the profile" in capsys.readouterr().out
    from gnomonkit_cmds import paused as PZ
    v = PZ.view()
    assert v["paused"] == ["gamma"] and v["from_env"] is True and v["profile"] == ["alpha"]


@pytest.mark.parametrize("bad", ["a,b", "", "a" * 300])   # "-x" is refused by the server first (its own test)
def test_a_bad_folder_is_refused(bad, monkeypatch):
    phone(monkeypatch)
    assert cli("paused", "set", bad, "on", "--from-board") == 2
    assert _paused() == []


@pytest.mark.parametrize("undo", [{"old": "alpha", "new": []}, {"old": None, "new": "x"},
                                  {"old": [1], "new": []}, {"old": None, "new": ["a" * 400]}])
def test_a_forged_pause_row_is_never_undone(undo, monkeypatch):
    phone(monkeypatch)
    rid = _forge("paused-set", undo)
    assert cli("switches", "undo", rid, "--from-board") == 2
    assert _paused() == []
