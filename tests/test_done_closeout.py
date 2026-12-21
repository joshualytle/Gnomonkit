"""`dispatch.py done` checks what a sub leaves before marking it: refused while its own work is unfinished
(an open pull request, uncommitted changes, commits no pull request carries), with `--leaving` as the recorded
escape; the finished part (a merged branch, a clean worktree, the remote branch) is removed by `done` itself,
and a work item the sub still holds moves to review.

Synthetic data only: the throwaway repositories, fake `claude` and fake `gh` of test_session_cleanup, and
tests/fake_gh.py for work items.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_session_cleanup import NO_WINDOW, ROOT, bg, branches, env, gone, rec, sid  # noqa: F401 - env is a fixture

CORE = ROOT / "plugins" / "core" / "gnomonkit.py"
WORK_REPO = "example-org/work-notes"


def remote_branches(env):
    return env["git"](env["origin"], "branch", "--format=%(refname:short)").split()


def merged_worktree(env, name, branch, pr):
    """A worktree whose one commit is on origin's main, its branch pushed with an upstream, its PR merged."""
    wt = env["worktree"](name, branch, commit=True, label=sid(1))
    env["git"](wt, "push", "-q", "-u", "origin", branch)
    env["git"](env["repo"], "merge", "-q", "--ff-only", branch)
    env["git"](env["repo"], "push", "-q", "origin", "main")
    env["prs"]({pr: "MERGED"})
    return wt


def test_done_refuses_uncommitted_work_and_marks_nothing(env):
    wt = env["worktree"]("job-1", "feat/job-1", dirty=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([bg(1, env["repo"])])
    rc, out, err = env["run"]("done", "--session", "bg01")
    assert rc == 2
    assert "uncommitted change" in err and "demo-repo.worktrees/job-1" in err.replace("\\", "/")
    assert '--leaving "<why>"' in err                      # every refusal names the way out
    assert not env["roles"]()["bg01"].get("done")
    assert wt.exists()


def test_done_refuses_commits_no_pull_request_carries(env):
    env["worktree"]("job-1", "feat/job-1", commit=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([bg(1, env["repo"])])
    rc, _, err = env["run"]("done", "--session", "bg01")
    assert rc == 2 and "not on origin/main" in err and "`pr <n>`" in err
    assert not env["roles"]()["bg01"].get("done")


def test_done_refuses_an_open_pull_request_but_records_it(env):
    env["worktree"]("job-1", "feat/job-1", commit=True, label=sid(1))
    env["prs"]({"7": "OPEN"})
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([bg(1, env["repo"])])
    rc, _, err = env["run"]("done", "--session", "bg01", "--pr", "7")
    assert rc == 2 and "still open" in err and "--delete-branch" in err
    r = env["roles"]()["bg01"]
    assert not r.get("done") and r.get("pr")                 # the pull request is recorded all the same


def test_done_leaving_marks_it_records_why_and_hands_the_work_on(env):
    wt = env["worktree"]("job-1", "feat/job-1", dirty=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([bg(1, env["repo"])])
    rc, out, err = env["run"]("done", "--session", "bg01", "--leaving", "the user reviews it first")
    assert rc == 0, (out, err)
    r = env["roles"]()["bg01"]
    assert r.get("done") and r["done_leaving"] == "the user reviews it first" and r["done_left"]
    assert any(a.get("event") == "done-leaving" for a in env["audit"]())
    [h] = env["ledger"]().values()
    assert h["kind"] == "worktree" and h["from"] == r["name"]
    assert wt.exists()                                       # handed on, never deleted


def test_done_after_a_merge_removes_the_branch_worktree_and_remote_branch(env):
    wt = merged_worktree(env, "job-1", "feat/job-1", "9")
    env["roles"]({"bg01": rec("sub", env["repo"], 1, pr="9", pr_dir=str(env["repo"]))})
    env["agents"]([bg(1, env["repo"])])
    rc, out, err = env["run"]("done", "--session", "bg01")
    assert rc == 0, (out, err)
    assert not wt.exists() and "feat/job-1" not in branches(env)
    assert "feat/job-1" not in remote_branches(env)
    r = env["roles"]()["bg01"]
    assert r.get("done") and not r.get("closeout")


def test_done_in_its_own_worktree_leaves_it_for_the_stop_which_removes_it(env):
    wt = merged_worktree(env, "job-1", "feat/job-1", "9")
    env["roles"]({"bg01": rec("sub", env["repo"], 1, pr="9", pr_dir=str(env["repo"]))})
    env["agents"]([bg(1, wt)])                               # it runs in that worktree: not moved under it
    rc, out, err = env["run"]("done", "--session", "bg01")
    assert rc == 0, (out, err)
    assert wt.exists() and "go once it stops" in out
    assert "feat/job-1" not in remote_branches(env)          # the remote branch goes at once
    assert env["roles"]()["bg01"]["closeout"] == "safe"
    rc, out, err = env["run"]("stop-finished", GNOMONKIT_DISPATCH_CLEANUP="off")
    assert rc == 0, (out, err)
    assert env["stops"]() == [["stop", "bg01"]]
    assert not wt.exists() and "feat/job-1" not in branches(env)   # removed whatever dispatch.cleanup says


def test_a_primary_is_marked_without_checks(env):
    env["worktree"]("job-5", "feat/job-5", dirty=True, label=sid(5))
    env["roles"]({"bg05": rec("primary", env["repo"], 5)})
    env["agents"]([bg(5, env["repo"])])
    rc, out, err = env["run"]("done", "--session", "bg05")
    assert rc == 0, (out, err)


@pytest.fixture
def work_env(env, tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import fake_gh
    gh = fake_gh.install(tmp_path / "gh")
    monkeypatch.setenv("PATH", str(gh.bindir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_GH_DIR", str(gh.folder))
    monkeypatch.setenv("GNOMONKIT_MACHINE_LABEL", "lab-box")
    gh.repo(WORK_REPO, labels=("gk:work", "gk:open", "gk:active", "gk:blocked", "gk:review"))
    gh.issue(WORK_REPO, 12, "Fix the totals", "## Goal\n\nx\n\n## Done when\n\ny\n\n## State\n\nopen.\n",
             labels=("gk:work", "gk:open"))
    gh.issue(WORK_REPO, 13, "Someone else's", "## Goal\n\nx\n\n## Done when\n\ny\n\n## State\n\nopen.\n",
             labels=("gk:work", "gk:open"))
    env["gh"] = gh
    return env


def core_work(env, session, *args):
    e = dict(os.environ, CLAUDE_CODE_SESSION_ID=session)
    r = subprocess.run([sys.executable, str(CORE), "work", *args], capture_output=True, text=True, env=e,
                       encoding="utf-8", cwd=str(env["tmp"]), creationflags=NO_WINDOW)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_done_moves_the_item_it_still_holds_to_review(work_env):
    env = work_env
    core_work(env, sid(1), "claim", WORK_REPO + "#12", "--as", "sub:demo-repo/job-1")
    core_work(env, sid(2), "claim", WORK_REPO + "#13", "--as", "sub:demo-repo/job-2")
    core_work(env, sid(1), "note", WORK_REPO + "#13", "seen it")          # written to, not held
    rows = json.loads(core_work(env, sid(1), "list", "--mine", "--json"))["items"]
    assert {r["number"]: r["held"] for r in rows} == {12: True, 13: False}
    env["roles"]({"bg01": rec("sub", env["repo"], 1, work=WORK_REPO + "#12")})
    env["agents"]([bg(1, env["repo"])])
    rc, out, err = env["run"]("done", "--session", "bg01", CLAUDE_CODE_SESSION_ID=sid(1))
    assert rc == 0, (out, err)
    assert "moved to review" in out
    assert "gk:review" in env["gh"].labels_of(WORK_REPO, 12)
    assert "gk:active" in env["gh"].labels_of(WORK_REPO, 13)        # another session's claim is left alone
