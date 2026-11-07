"""`dispatch.py archive`: finished dispatch-started sessions older than an age leave the session list.

Synthetic data only, on the fixtures of test_session_cleanup: throwaway repositories, made-up session ids and a
fake `claude` that records every call, including `rm`. Nothing here can reach a real session.
"""
import json
import os
import time
from pathlib import Path

import pytest

import test_session_cleanup as T
from test_session_cleanup import bg, env, gone, rec, sid, tab  # noqa: F401  (env is the shared fixture)

OLD = "2026-01-02T00:00:00Z"
FAKE_WITH_RM = T.FAKE_CLAUDE.replace('elif args[:1] == ["stop"]:',
                                     'elif args[:1] in (["stop"], ["rm"]):')


@pytest.fixture
def rm_claude(monkeypatch):
    monkeypatch.setattr(T, "FAKE_CLAUDE", FAKE_WITH_RM)


def rms(env):
    return [c for c in env["calls"]() if c[:1] == ["rm"]]


def now_iso(days_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days_ago * 86400))


def test_a_dry_run_counts_and_removes_nothing(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    rc, out, err = env["run"]("archive", "--older-than", "7")
    assert rc == 0, (out, err)
    assert "would archive: bg01" in out and "1 would be archived, 0 kept" in out and "Dry run" in out
    assert rms(env) == []


def test_apply_copies_the_transcript_then_removes_and_logs(rm_claude, env, tmp_path):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    proj = tmp_path / "cfg" / "projects" / "x"
    proj.mkdir(parents=True)
    (proj / (sid(1) + ".jsonl")).write_text('{"type":"user"}\n', encoding="utf-8")
    rc, out, err = env["run"]("archive", "--older-than", "7", "--apply")
    assert rc == 0, (out, err)
    assert rms(env) == [["rm", "bg01"]]
    assert (tmp_path / "home" / ".gnomonkit" / "dispatch" / "archive" / (sid(1) + ".jsonl")).is_file()
    assert (proj / (sid(1) + ".jsonl")).is_file()           # the original is not ours to touch
    assert "1 archived, 0 failed" in out
    assert any(a.get("event") == "archive" and a.get("result") == "archived" for a in env["audit"]())
    assert env["roles"]()["bg01"].get("archived")


def test_a_recent_finish_is_kept(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=now_iso(1), stopped=now_iso(1))})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply", "--all")
    assert rc == 0 and rms(env) == []
    assert "only 1.0 days ago" in out and "0 archived" in out


def test_never_a_running_session_a_tab_or_an_unreported_one(rm_claude, env):
    r = env["repo"]
    env["roles"]({
        "bg01": rec("sub", r, 1, done=OLD),                                  # reported done, still running
        "bg02": rec("sub", r, 2, stopped=OLD),                               # stopped without reporting done
        "s3": rec("sub", r, 3, done=OLD, stopped=OLD, client="vscode", bg=False),   # a tab
        "bg04": rec("primary", r, 4, stopped=OLD),                           # a primary that was not retired
        "bg05": rec("sub", r, 5, done=OLD, stopped=OLD),                     # qualifies, no end time kept below
    })
    env["agents"]([bg(1, r), gone(2, r), tab(3, r), gone(4, r), gone(6, r)])   # 5 is not listed at all
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply", "--all")
    assert rc == 0, out
    assert rms(env) == []
    for why in ("still running", "not finished", "close its tab", "was not retired", "not in the session list"):
        assert why in out, (why, out)


def test_a_session_dispatch_did_not_start_is_never_listed(rm_claude, env):
    env["roles"]({})
    env["agents"]([gone(9, env["repo"])])
    rc, out, _ = env["run"]("archive", "--older-than", "1", "--apply")
    assert rc == 0 and rms(env) == []
    assert "nothing to archive" in out


def test_a_retired_background_primary_qualifies(rm_claude, env):
    env["roles"]({"bg04": rec("primary", env["repo"], 4, retired=OLD)})
    env["agents"]([gone(4, env["repo"])])
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg04"]]


def test_unfinished_work_keeps_the_session(rm_claude, env):
    wt = env["worktree"]("job", "feat/job", commit=True, label=sid(1))     # a commit not on main
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, wt)])
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply", "--no-fetch", "--all")
    assert rc == 0, out
    assert rms(env) == [] and "unfinished work remains" in out


def test_a_failed_removal_is_reported_and_the_rest_go_on(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD),
                  "bg02": rec("sub", env["repo"], 2, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"]), gone(2, env["repo"])])
    bad = T.FAKE_CLAUDE.replace('elif args[:1] in (["stop"], ["rm"]):',
                                'elif args[:1] == ["rm"] and args[1] == "bg01":\n    sys.exit(4)\n'
                                'elif args[:1] in (["stop"], ["rm"]):')
    assert bad != T.FAKE_CLAUDE
    fake = Path(json.loads(os.environ["GNOMONKIT_CLAUDE_CMD"])[1])
    fake.write_text(bad, encoding="utf-8")          # the fixture already wrote the plain one
    rc, out, _ = env["run"]("archive", "--older-than", "7", "--apply")
    assert rc == 1, out
    assert len(rms(env)) == 2 and "1 archived, 1 failed" in out


def test_the_default_age_is_the_setting_else_fourteen_days(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=now_iso(10), stopped=now_iso(10))})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--json")
    assert json.loads(out)["older_than_days"] == 14 and json.loads(out)["rows"][0]["action"] == "keep"
    rc, out, _ = env["run"]("archive", "--json", GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS="5")
    assert json.loads(out)["older_than_days"] == 5 and json.loads(out)["rows"][0]["action"] == "archive"


def test_sweep_archives_only_when_the_age_is_set(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0 and rms(env) == [] and "Archive" not in out
    rc, out, _ = env["run"]("sweep", "--apply", "--no-fetch", GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS="7")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg01"]] and "Archive (older than 7 days): 1 archived" in out


def test_a_sweep_dry_run_counts_the_archive_without_removing(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD, stopped=OLD)})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("sweep", "--no-fetch", GNOMONKIT_DISPATCH_ARCHIVE_AFTER_DAYS="7")
    assert rc == 0 and rms(env) == [] and "1 would be archived" in out


def test_finished_archives_a_recent_finish_and_one_with_no_end_time(rm_claude, env):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done=now_iso(0.01), stopped=now_iso(0.01)),
                  "bg02": rec("sub", r, 2, done=OLD),                    # reported done, no stop time kept
                  "bg03": rec("sub", r, 3, stopped=now_iso(0.01))})      # stopped without reporting: not finished
    env["agents"]([gone(1, r), gone(2, r), gone(3, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply")
    assert rc == 0, out
    assert sorted(rms(env)) == [["rm", "bg01"], ["rm", "bg02"]]
    assert "Finished, any age: 2 archived" in out


def test_finished_still_keeps_a_running_sub(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done=OLD)})
    env["agents"]([bg(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all")
    assert rc == 0 and rms(env) == [] and "still running" in out
