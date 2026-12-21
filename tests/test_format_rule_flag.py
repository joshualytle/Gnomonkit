"""A format rule (the heredoc guard) is told apart from a protective guard in the block log and the session
list, a session's recovery is seen, the rule reaches a subagent at start, and the turn-end nudge names only
subs the session list still shows.

Synthetic data only: made-up session ids, a temp Gnomonkit home and log. Payloads are Python objects.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(CORE / "hooks"))
sys.path.insert(0, str(IJ))
sys.path.insert(0, str(IJ / "hooks"))
import gk_blocks as B  # noqa: E402

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NOW = 1_800_000_000.0
BS = chr(92)


def sid(n):
    return "ffff%04d-0000-4000-8000-000000000000" % n


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "blocks.jsonl"
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(path))
    return path


def refuse(n, t):
    B.record("heredoc", "backslash", sid(n), "shell", now=NOW - t)


def settle(n, t):
    assert B.settle("heredoc", sid(n), now=NOW - t)


# ---- the list line ---------------------------------------------------------------------------------
def test_recovered_format_refusals_raise_no_line(log):
    t = 3000
    for n in range(1, 5):                      # four sessions, each refused twice, each recovering in between
        for _ in range(2):
            refuse(n, t)
            t -= 10
            settle(n, t)
            t -= 10
    assert B.alerts(NOW) == [] and B.alert_lines(NOW) == []


def test_a_stuck_session_is_flagged_and_never_called_a_bug(log):
    for i in range(3):
        refuse(1, 100 - i)
    (a,) = B.alerts(NOW)
    assert (a["kind"], a["count"], a["sessions"]) == ("stuck", 3, 1)
    (line,) = B.alert_lines(NOW)
    assert line.startswith("agent stuck on a format rule") and "guard bug" not in line
    assert "write the text to a file" in line


def test_a_session_that_recovers_after_two_refusals_is_not_stuck(log):
    refuse(1, 100)
    refuse(1, 90)
    settle(1, 80)
    refuse(1, 70)
    assert B.alerts(NOW) == []


def test_stuck_means_in_a_row_not_in_total(log):
    for i in range(4):                         # four refusals, but a recovery between each pair
        refuse(1, 400 - i * 100)
        settle(1, 350 - i * 100)
    assert B.alerts(NOW) == []


def test_many_recovered_retries_add_up_to_a_wasted_retries_line(log):
    t = 3000
    for n in range(1, 13):
        refuse(n, t)
        t -= 10
        settle(n, t)
        t -= 10
    (a,) = B.alerts(NOW)
    assert (a["kind"], a["count"]) == ("retries", 12)
    (line,) = B.alert_lines(NOW)
    assert line.startswith("wasted retries") and "12 retries" in line and "guard bug" not in line
    assert "Not a guard fault" in line


def test_the_retry_threshold_is_higher_than_the_protective_one(log):
    assert B.FORMAT_RETRY_COUNT > B.ALERT_COUNT
    t = 3000
    for n in range(1, B.FORMAT_RETRY_COUNT):   # one short of the threshold
        refuse(n, t)
        settle(n, t - 5)
        t -= 20
    assert B.alerts(NOW) == []


def test_a_protective_guard_repeating_is_still_a_probable_bug(log):
    for n in (1, 2):
        B.record("grants", "no-grant", sid(n), "message", now=NOW - n)
    (line,) = B.alert_lines(NOW)
    assert line.startswith("guard is blocking") and "probably a guard bug" in line


def test_settle_without_a_pending_refusal_writes_nothing(log):
    assert not B.settle("heredoc", sid(1), now=NOW)
    assert not log.exists()


def test_the_format_rows_say_what_they_are(log):
    refuse(1, 10)
    settle(1, 5)
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [r.get("kind") for r in rows] == ["format", "format"]
    assert [r.get("outcome") for r in rows] == [None, "recovered"]


# ---- the hook records the recovery -----------------------------------------------------------------
def _env(home, log_path):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GNOMONKIT_") and not k.startswith("CLAUDE")}
    e.update(HOME=str(home), USERPROFILE=str(home), GNOMONKIT_HOME=str(home / ".gnomonkit"),
             GNOMONKIT_PERSONAL_PROFILE=str(home / "personal.toml"), GNOMONKIT_BLOCK_LOG=str(log_path))
    return e


def _guard(cmd, home, log_path, session):
    payload = {"tool_name": "Bash", "session_id": session, "tool_input": {"command": cmd}}
    r = subprocess.run([sys.executable, str(CORE / "hooks" / "heredoc_guard.py")], input=json.dumps(payload),
                       capture_output=True, text=True, encoding="utf-8", env=_env(home, log_path),
                       creationflags=NOWIN)
    return r.returncode


def test_the_guard_marks_a_recovery_when_the_next_call_goes_through(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    log_path = tmp_path / "log.jsonl"
    bad = "cat <<EOF\na" + BS + "nb\nEOF"
    assert _guard(bad, home, log_path, sid(1)) == 2
    assert _guard(bad, home, log_path, sid(1)) == 2          # refused again: still not recovered
    assert _guard("python script.py", home, log_path, sid(1)) == 0
    rows = [json.loads(x) for x in log_path.read_text(encoding="utf-8").splitlines()]
    assert [r.get("outcome") for r in rows] == [None, None, "recovered"]
    assert _guard("python script.py", home, log_path, sid(1)) == 0     # a second plain call adds nothing
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 3


def test_another_sessions_call_does_not_settle_this_one(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    log_path = tmp_path / "log.jsonl"
    assert _guard("cat <<EOF\na" + BS + "nb\nEOF", home, log_path, sid(1)) == 2
    assert _guard("python script.py", home, log_path, sid(2)) == 0
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 1


# ---- the rule reaches a subagent at start ----------------------------------------------------------
def _dispatch(event, home, extra_env=None):
    env = _env(home, home / "x.jsonl")
    env.update(extra_env or {})
    payload = {"hook_event_name": event, "session_id": sid(7), "cwd": str(home)}
    r = subprocess.run([sys.executable, str(CORE / "hooks" / "dispatch.py")], input=json.dumps(payload),
                       capture_output=True, text=True, encoding="utf-8", env=env, creationflags=NOWIN)
    return r.returncode, r.stdout, r.stderr


@pytest.mark.parametrize("event", ["SubagentStart", "SessionStart"])
def test_the_start_of_work_line_reaches_the_session(tmp_path, event):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    rc, out, err = _dispatch(event, home)
    assert rc == 0, err
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "backslash or triple quotes" in ctx and "Write tool" in ctx and "file" in ctx


def test_the_line_stays_quiet_when_the_guard_is_off(tmp_path):
    home = tmp_path / "h"
    (home / ".gnomonkit").mkdir(parents=True)
    rc, out, err = _dispatch("SubagentStart", home, {"GNOMONKIT_HEREDOC_GUARD": "off"})
    assert rc == 0 and out.strip() == "", err


def test_the_subagent_hook_is_registered():
    hooks = json.loads((CORE / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert "SubagentStart" in hooks and "dispatch.py" in hooks["SubagentStart"][0]["hooks"][0]["command"]


# ---- the turn-end nudge ----------------------------------------------------------------------------
def test_the_nudge_does_not_name_a_sub_the_list_no_longer_shows():
    import ij_turn_end as TE
    store = {
        "k-live": {"role": "sub", "bg": True, "name": "p:live", "parent_id": "kp", "sessionId": "sess-live"},
        "k-gone": {"role": "sub", "bg": True, "name": "p:gone", "parent_id": "kp", "sessionId": "sess-gone"},
        "k-ended": {"role": "sub", "bg": True, "name": "p:ended", "parent_id": "kp", "sessionId": "sess-end"},
    }
    prim = {"sessionId": "sess-p", "name": "p:main"}
    entries = [{"id": "k-live", "sessionId": "sess-live", "kind": "background", "status": "idle", "pid": 5},
               {"id": "k-ended", "sessionId": "sess-end", "kind": "background", "state": "stopped"}]
    assert TE.running_subs(store, "kp", prim, "sess-p") == ["p:ended", "p:gone", "p:live"]     # records alone
    assert TE.running_subs(store, "kp", prim, "sess-p", entries) == ["p:live"]
    assert TE.running_subs(store, "kp", prim, "sess-p", []) == []


def test_an_unreadable_session_list_leaves_the_records_to_decide(monkeypatch):
    import ij_turn_end as TE
    from interjector import board
    monkeypatch.setattr(board, "fetch_agents", lambda timeout=None: ([], "claude agents exited 1"))
    assert TE._fetch_entries() is None
