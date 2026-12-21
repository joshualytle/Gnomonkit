"""Review fixes for the format-rule change: the turn-end nudge's session-list call (own short timeout, one call
per run, a fallback to records only, a running sub never hidden), the alerts judged by the guard's own
definition, empty session ids, and the pending marks of sessions that never recover.

Synthetic data only: made-up session ids, a temp Gnomonkit home and log, a fake `claude` made of a script.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(CORE / "hooks"))
sys.path.insert(0, str(IJ))
sys.path.insert(0, str(IJ / "hooks"))
import gk_blocks as B  # noqa: E402

NOW = 1_800_000_000.0


def sid(n):
    return "eeee%04d-0000-4000-8000-000000000000" % n


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "blocks.jsonl"
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(path))
    return path


def put_rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def row(block, session, t, **extra):
    return dict({"ts": NOW - t, "block": block, "rule": block, "session": session, "target": ""}, **extra)


# ---- fix 3: the guard's own definition decides what a format rule is -------------------------------
def test_a_protective_row_that_says_format_is_still_a_protective_refusal(log):
    put_rows(log, [row("grants", sid(n), 10 + n, kind="format") for n in (1, 2, 3)])
    (a,) = B.alerts(NOW)
    assert a["block"] == "grants" and "kind" not in a and a["count"] == 3
    (line,) = B.alert_lines(NOW)
    assert line.startswith("guard is blocking") and "probably a guard bug" in line


def test_a_protective_recovered_row_counts_for_nothing(log):
    put_rows(log, [row("grants", sid(1), 10 + n, kind="format", outcome="recovered") for n in range(5)])
    assert B.alerts(NOW) == []


def test_an_old_heredoc_row_without_a_kind_is_a_format_rule(log):
    put_rows(log, [row("heredoc", sid(1), 10 + n) for n in range(3)])      # written before kind existed
    (a,) = B.alerts(NOW)
    assert a["kind"] == "stuck"
    (line,) = B.alert_lines(NOW)
    assert line.startswith("agent stuck on a format rule") and "guard bug" not in line


# ---- fix 4: rows with no session id never share a streak -------------------------------------------
def test_rows_without_a_session_never_make_a_stuck_session(log):
    put_rows(log, [row("heredoc", "", 10 + n, kind="format") for n in range(B.FORMAT_STUCK_COUNT + 2)])
    assert B.alerts(NOW) == []


def test_rows_without_a_session_still_count_as_wasted_retries(log):
    put_rows(log, [row("heredoc", "", 10 + n, kind="format") for n in range(B.FORMAT_RETRY_COUNT)])
    (a,) = B.alerts(NOW)
    assert a["kind"] == "retries" and a["count"] == B.FORMAT_RETRY_COUNT


# ---- fix 5: pending marks of sessions that never recover are cleared -------------------------------
def test_old_pending_marks_are_removed_and_fresh_ones_stay(log):
    pend = Path(str(log) + ".pending")
    pend.mkdir()
    old, fresh = pend / "gone-session", pend / "live-session"
    old.write_text("backslash", encoding="utf-8")
    fresh.write_text("backslash", encoding="utf-8")
    past = time.time() - B.ALERT_WINDOW_S - 60
    os.utime(old, (past, past))
    B.record("heredoc", "backslash", sid(9))
    assert not old.exists() and fresh.exists() and (pend / sid(9)).exists()


def test_settle_also_clears_old_marks(log):
    pend = Path(str(log) + ".pending")
    pend.mkdir()
    old = pend / "gone-session"
    old.write_text("backslash", encoding="utf-8")
    past = time.time() - B.ALERT_WINDOW_S - 60
    os.utime(old, (past, past))
    assert not B.settle("heredoc", sid(8))
    assert not old.exists()


# ---- fixes 1 and 2: the turn-end nudge ---------------------------------------------------------------
import ij_turn_end as TE  # noqa: E402
from interjector import board  # noqa: E402


def fake_claude(tmp_path, body):
    script = tmp_path / "fake_claude.py"
    script.write_text(body, encoding="utf-8")
    return json.dumps([sys.executable, str(script)])


def test_the_list_call_has_its_own_short_timeout(monkeypatch):
    seen = []

    def fake(timeout=board.CLAUDE_TIMEOUT_S):
        seen.append(timeout)
        return [], None
    monkeypatch.setattr(board, "fetch_agents", fake)
    assert TE._fetch_entries() == []
    assert seen == [TE.LIST_TIMEOUT_S] and TE.LIST_TIMEOUT_S <= 5
    assert board.CLAUDE_TIMEOUT_S == 20                  # other callers keep theirs
    assert TE.LIST_TIMEOUT_S < 15                        # under the Stop hook's own timeout


def test_a_slow_list_command_falls_back_to_records_only(tmp_path, monkeypatch):
    monkeypatch.setattr(TE, "LIST_TIMEOUT_S", 1)
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", fake_claude(tmp_path, "import time\ntime.sleep(30)\n"))
    t0 = time.time()
    assert TE._fetch_entries() is None
    assert time.time() - t0 < 10


def test_a_missing_list_command_falls_back_to_records_only(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", json.dumps(["no-such-claude-binary-xyz"]))
    assert TE._fetch_entries() is None


def test_bad_json_from_the_list_falls_back_to_records_only(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", fake_claude(tmp_path, "print('not json')\n"))
    assert TE._fetch_entries() is None


def test_a_healthy_list_is_returned(tmp_path, monkeypatch):
    body = "import json\nprint(json.dumps([{'id': 'a', 'kind': 'background', 'status': 'busy'}]))\n"
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", fake_claude(tmp_path, body))
    assert TE._fetch_entries() == [{"id": "a", "kind": "background", "status": "busy"}]


def test_check_reads_the_list_once(monkeypatch, tmp_path):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))     # the hold state it saves stays in the test
    calls = []
    store = {"kp": {"role": "primary", "bg": True, "client": "background", "sessionId": "sess-p", "name": "p:main"},
             "ks": {"role": "sub", "bg": True, "name": "p:one", "parent_id": "kp", "sessionId": "sess-s"}}
    R = TE._roles()
    monkeypatch.setattr(R, "load", lambda: store)
    monkeypatch.setattr(R, "setting", lambda name: True)
    monkeypatch.setattr(TE, "_level", lambda b: "keep")
    # The turn end holds only when the tick found startable work: give it one item, so the hold names the sub.
    kg = type("KG", (), {"startable_key": staticmethod(lambda project, name: "k"),
                         "startable_for": staticmethod(lambda keys, now: ["o/r#1"])})
    monkeypatch.setattr(TE, "_keepgoing", lambda: kg)
    monkeypatch.setattr(TE, "_fetch_entries", lambda: calls.append(1) or
                        [{"id": "ks", "sessionId": "sess-s", "kind": "background", "status": "busy"}])
    assert "p:one" in TE.check("sess-p", "pid")
    assert calls == [1]


def subs_store(**sub):
    return ({"ks": dict({"role": "sub", "bg": True, "name": "p:one", "parent_id": "kp", "sessionId": "sess-s"}, **sub)},
            {"sessionId": "sess-p", "name": "p:main"})


def named(entries, **sub):
    store, prim = subs_store(**sub)
    return TE.running_subs(store, "kp", prim, "sess-p", entries)


def test_a_sub_with_no_status_is_still_named():
    assert named([{"id": "ks", "sessionId": "sess-s", "kind": "background"}]) == ["p:one"]


def test_a_sub_with_an_unknown_status_is_still_named():
    assert named([{"id": "ks", "sessionId": "sess-s", "kind": "background", "status": "starting",
                   "state": "booting"}]) == ["p:one"]


@pytest.mark.parametrize("state", sorted(board.DEAD_STATES))
def test_a_sub_in_a_dead_state_is_skipped(state):
    assert named([{"id": "ks", "sessionId": "sess-s", "kind": "background", "state": state}]) == []


def test_a_running_sub_is_named():
    assert named([{"id": "ks", "sessionId": "sess-s", "kind": "background", "status": "busy"}]) == ["p:one"]


def test_a_local_sub_absent_from_a_read_list_is_skipped():
    assert named([]) == []
    assert named([], host="local") == []


def test_a_sub_recorded_on_another_host_absent_from_the_local_list_is_still_named():
    assert named([], host="some-other-box") == ["p:one"]


def test_an_unread_list_leaves_the_records_to_decide():
    assert named(None) == ["p:one"]
    assert named(None, host="some-other-box") == ["p:one"]
