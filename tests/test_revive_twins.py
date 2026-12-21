"""A revive resumes a session as a fork (new id, same name); the old row must not stay in the list.

Synthetic data only: made-up folders, a fake `claude` that records its calls (with `rm`), made-up ids.
Nothing here can reach a real session.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_session_dispatch as D  # noqa: E402
from test_session_dispatch import env  # noqa: E402,F401  (env is a fixture)
from test_session_revive import agents, boot_env, dead, record  # noqa: E402

FAKE_WITH_RM = D.FAKE.replace('elif args[:1] == ["stop"]:', 'elif args[:1] in (["stop"], ["rm"]):')


@pytest.fixture
def rm_claude(monkeypatch):
    monkeypatch.setattr(D, "FAKE", FAKE_WITH_RM)


def rms(env):
    return [c["args"] for c in env["calls"]() if c["args"][:1] == ["rm"]]


def fork_of(old, running=True):
    """The row the fork shows in the session list: new id and session id, same name."""
    row = dict(old, id="rs" + old["sessionId"], sessionId="fk-" + old["sessionId"])
    if running:
        row.update(pid=4321, status="idle")
    else:
        row.pop("pid", None)
    return row


def test_revive_removes_the_old_row_once_the_fork_runs(rm_claude, env):
    old = dead(env, 1)
    agents(env, [old, fork_of(old)])
    record(env, old)
    rc, out, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert rms(env) == [["rm", "rv01"]]
    assert "removed" in out and "rv01" in out
    audit = (env["home"] / "dispatch" / "audit.jsonl").read_text(encoding="utf-8")
    assert '"event": "revive"' in audit and '"action": "rm"' in audit


def test_revive_keeps_the_old_row_while_the_fork_is_not_confirmed_running(rm_claude, env):
    old = dead(env, 1)
    agents(env, [old, fork_of(old, running=False)])
    record(env, old)
    rc, out, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert rms(env) == []


def test_revive_never_removes_a_row_that_still_has_a_process(rm_claude, env):
    old = dead(env, 1)
    agents(env, [dict(old, pid=777, status="busy"), fork_of(old)])
    record(env, old)
    env["run"]("revive", env_extra=boot_env())
    assert rms(env) == []


def test_a_failed_removal_is_reported_and_does_not_fail_the_revive(monkeypatch, env):
    monkeypatch.setattr(D, "FAKE", D.FAKE.replace('elif args[:1] == ["stop"]:',
                                                   'elif args[:1] == ["rm"]:\n    sys.exit(4)\nelif args[:1] == ["stop"]:'))
    old = dead(env, 1)
    agents(env, [old, fork_of(old)])
    record(env, old)
    rc, out, err = env["run"]("revive", env_extra=boot_env())
    assert rc == 0, err
    assert "error: claude rm exited" in out


def test_list_shows_one_row_per_name_after_the_removal(rm_claude, env):
    old = dead(env, 1)
    agents(env, [old, fork_of(old)])
    record(env, old)
    env["run"]("revive", env_extra=boot_env())
    # the fake list keeps both rows (it is a file); the list itself must not show the dead twin
    rc, out, err = env["run"]("list", env_extra=boot_env())
    assert rc == 0, err
    table = [ln for ln in out.splitlines() if ln.startswith(("waiting", "idle", "busy", "ended"))]
    assert len(table) == 1 and "rs2222-1" in table[0], out


def test_archive_apply_removes_a_twin_a_past_restart_left(rm_claude, env):
    old = dead(env, 1)
    fork = fork_of(old)
    agents(env, [old, fork])
    record(env, fork, resumed_from=old["sessionId"])
    rc, out, err = env["run"]("archive", "--apply", "--finished")
    assert rc == 0, err
    assert rms(env) == [["rm", "rv01"]]


def test_a_dead_blocked_retired_primary_is_not_counted_as_running(rm_claude, env):
    """The context-limit handoff case: the predecessor was retired, its row says blocked, nothing runs it."""
    old = dead(env, 1)
    record(env, old, role="primary", retired="2026-01-01T00:00:00Z", retired_by="handoff",
           done="2026-01-01T00:00:00Z")
    agents(env, [old])
    rc, out, err = env["run"]("archive", "--finished")
    assert rc == 0, err
    assert "still running" not in out
    assert "would archive: rv01" in out
