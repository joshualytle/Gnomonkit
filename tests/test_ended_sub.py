"""A sub whose session ended without `done` is settled by the stop pass the first time it sees it: handed to the
project's primary, naming its work item, and marked `ended_undone`, once; one that reported done is cleaned up
as a stopped sub is; one a restart may have ended waits for orphan_grace_minutes. And `pr` with a new pull
request clears the merge recorded for the last one.

Synthetic data only: the throwaway repositories, fake `claude` and fake `gh` of test_session_cleanup.
"""
import json
from pathlib import Path

from test_session_cleanup import bg, branches, env, gone, rec, sid  # noqa: F401 - env is a fixture

ITEM = "example-org/work-notes#12"


def rows(env, *extra):
    rc, out, err = env["run"]("stop-finished", "--json", *extra)
    assert rc == 0, (out, err)
    return json.loads(out) if out.strip().startswith("[") else []


def test_a_sub_stopped_without_done_is_handed_on_once_naming_its_work_item(env):
    wt = env["worktree"]("job-1", "feat/job-1", dirty=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, work=ITEM)})
    env["agents"]([gone(1, env["repo"])])
    [r] = rows(env, "--dry-run")
    assert r["action"] == "would hand off" and ITEM in r["reason"]
    assert not env["roles"]()["bg01"].get("stopped")            # a dry run marks nothing
    [r] = rows(env)
    assert r["action"] == "handed off" and r["kind"] == "ended-undone"
    rec1 = env["roles"]()["bg01"]
    assert rec1["ended_undone"] and rec1["stopped_by"] == "ended"
    [h] = env["ledger"]().values()
    assert h["from"] == rec1["name"]
    assert ITEM in Path(h["brief"]).read_text(encoding="utf-8")
    assert any(a.get("event") == "ended" and a.get("work") == ITEM for a in env["audit"]())
    assert wt.exists()                                         # handed on, never deleted
    assert rows(env) == [] and len(env["ledger"]()) == 1       # once: the next pass has nothing to do
    assert env["stops"]() == []                                # it had ended: nothing to stop


def test_a_sub_that_ended_after_done_is_cleaned_up(env):
    wt = env["worktree"]("job-1", "feat/job-1", label=sid(1))   # no commits of its own: finished
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-01T00:00:00Z")})
    env["agents"]([gone(1, env["repo"])])
    [r] = rows(env)
    assert r["action"] == "settled" and r["kind"] == "ended"
    assert env["roles"]()["bg01"]["stopped_as"] == "ended"
    assert env["ledger"]() == {}                               # nothing handed on


def test_a_sub_a_restart_may_have_ended_waits_for_the_grace(env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, work=ITEM)})
    e = gone(1, env["repo"])
    e["state"] = "done"         # idle with no process: a restart may have ended it, and revive brings it back
    env["agents"]([e])
    [r] = rows(env)
    assert r["action"] == "skip" and "quiet" in r["reason"]
    assert not env["roles"]()["bg01"].get("stopped") and env["ledger"]() == {}


def test_pr_with_a_new_pull_request_clears_the_last_merge(env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, pr="7", pr_dir=str(env["repo"]),
                              merged="2026-01-01T00:00:00Z")})
    env["agents"]([bg(1, env["repo"])])
    rc, out, err = env["run"]("pr", "8", "--session", "bg01")
    assert rc == 0, (out, err)
    r = env["roles"]()["bg01"]
    assert not r.get("merged") and r["pr"] != "7"
    rc, out, err = env["run"]("pr", "8", "--session", "bg01")  # the same one again changes nothing else
    assert rc == 0, (out, err)
