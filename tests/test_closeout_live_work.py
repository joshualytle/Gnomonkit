"""The close-out pass leaves a running session's work alone: a worktree with a running or waiting queue job in it,
the working folder of a live session or its sub, a branch checked out there, recorded by a running session or
carrying an open pull request, and a remote branch whose tip moved (or that is already gone) are kept, with
the reason, and never reported as a failed step.

Synthetic data only: the throwaway repositories, fake `claude` and `gh`, and made-up sessions of
test_session_cleanup, plus a made-up queue state file.
"""
import json
import os
import subprocess
import sys
import time

import pytest

from test_session_cleanup import bg, gone, rec, sid  # noqa: F401
from test_session_cleanup import env  # noqa: F401 - the fixture

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def quiet(env, wt, days=2):
    gitdir = env["git"](wt, "rev-parse", "--path-format=absolute", "--git-dir")
    old = time.time() - days * 86400
    for name in ("logs/HEAD", "HEAD"):
        p = os.path.join(gitdir, name)
        if os.path.exists(p):
            os.utime(p, (old, old))


def queue(env, *jobs):
    """A made-up heavy-job queue: (state, folder) pairs."""
    rows = [{"id": i + 1, "state": st, "cwd": str(cwd), "label": "tests", "est": 0, "seq": i}
            for i, (st, cwd) in enumerate(jobs)]
    p = env["home"] / "queue" / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"jobs": rows}), encoding="utf-8")


def heads(env, data):
    (env["tmp"] / "state" / "heads.json").write_text(json.dumps(data), encoding="utf-8")


def sweep(env, *args):
    rc, out, err = env["run"]("sweep", "--no-fetch", "--json", *args)
    assert rc == 0, (out, err)
    return json.loads(out)


def mine(data, path):
    want = str(path).replace("\\", "/").lower()
    return [i for i in data["items"] if str(i.get("path") or "").replace("\\", "/").lower() == want]


def local_branches(env):
    return env["git"](env["repo"], "branch", "--format=%(refname:short)").split()


def remote_branches(env):
    return env["git"](env["origin"], "branch", "--format=%(refname:short)").split()


def merged_sub(env, name="job-4", branch="feat/job-4"):
    """A finished sub whose pull request merged: its worktree, local branch and remote branch are all SAFE."""
    wt = env["worktree"](name, branch, commit=True, label=sid(4))
    env["git"](wt, "push", "-q", "-u", "origin", branch)
    env["git"](env["repo"], "merge", "-q", "--ff-only", branch)
    env["git"](env["repo"], "push", "-q", "origin", "main")
    env["prs"]({"40": "MERGED"})
    env["roles"]({"bg04": rec("sub", env["repo"], 4, pr="40", pr_dir=str(env["repo"]))})
    env["agents"]([gone(4, wt)])
    return wt


# ---- 1. a queue job runs or waits in the worktree ------------------------------------------------------
@pytest.mark.parametrize("state", ["running", "waiting"])
def test_a_worktree_with_a_queue_job_in_it_is_kept_with_its_branch(env, state):
    wt = merged_sub(env)
    queue(env, (state, wt / "src"))                      # the job's folder is inside the worktree
    (wt / "src").mkdir()
    data = sweep(env)
    got = mine(data, wt)
    assert [(i["kind"], i["class"]) for i in got] == [("worktree", "review")], got
    assert "queue job" in got[0]["reason"] and state in got[0]["reason"]
    assert not [i for i in data["items"] if i["class"] == "safe" and i["kind"] in ("branch", "remote-branch")]
    rc, out, err = env["run"]("sweep", "--apply")
    assert rc == 0, (out, err)
    assert wt.exists() and "feat/job-4" in local_branches(env) and "feat/job-4" in remote_branches(env)
    assert not [a for a in env["audit"]() if a.get("event") == "cleanup" and a.get("action") == "worktree"
                and str(a.get("result", "")).startswith(("moved", "error"))]


def test_a_queue_job_that_starts_after_the_plan_still_stops_the_removal(env):
    from interjector import cleanup as C
    wt = merged_sub(env)
    ctx = C.Ctx(entries=[gone(4, wt)], fetch=False, by="test")
    it = C._item("worktree", C.SAFE, "clean", "bg04", "n", str(env["repo"]), path=str(wt), branch="feat/job-4",
                 repo=str(env["repo"]), target="origin/main", head=env["git"](wt, "rev-parse", "HEAD"))
    queue(env, ("running", wt))                          # the job began between the plan and the act
    result = C._act(ctx, it, C.Holder())
    assert result.startswith("kept") and "queue job" in result and wt.exists()


# ---- 2. a live session, or a live session's sub, works in it --------------------------------------------
def test_a_worktree_a_live_sub_of_a_live_session_works_in_is_kept(env):
    wt = merged_sub(env)
    inner = wt / "pkg"
    inner.mkdir()
    env["roles"]({"bg04": rec("sub", env["repo"], 4, pr="40", pr_dir=str(env["repo"])),
                  "bg05": rec("sub", env["repo"], 5, parent="bg06"),
                  "bg06": rec("primary", env["repo"], 6)})
    env["agents"]([gone(4, wt), bg(5, inner, status="busy"), bg(6, env["repo"])])
    data = sweep(env)
    got = mine(data, wt)
    assert [(i["kind"], i["class"]) for i in got] == [("worktree", "review")], got
    rc, out, err = env["run"]("sweep", "--apply")
    assert rc == 0, (out, err)
    assert wt.exists() and "feat/job-4" in local_branches(env) and "feat/job-4" in remote_branches(env)


def test_close_by_name_keeps_a_worktree_another_live_session_works_in(env):
    wt = env["worktree"]("job-1", "feat/job-1", label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z"),
                  "bg02": rec("sub", env["repo"], 2)})
    env["agents"]([bg(1, wt), bg(2, wt / "sub", status="busy")])
    (wt / "sub").mkdir()
    rc, out, err = env["run"]("close", "bg01")
    assert rc == 0, (out, err)
    assert wt.exists() and "feat/job-1" in local_branches(env)


# ---- 3. a branch checked out there, recorded by a running session, or with an open pull request ----------
def test_a_branch_with_an_open_pull_request_is_kept(env):
    wt = merged_sub(env)
    heads(env, {"feat/job-4": [77]})
    data = sweep(env)
    branch = [i for i in data["items"] if i["kind"] in ("branch", "remote-branch")]
    assert branch and all(i["class"] == "review" and "open pull request" in i["reason"] for i in branch), branch
    rc, out, err = env["run"]("sweep", "--apply")
    assert rc == 0, (out, err)
    assert "feat/job-4" in local_branches(env) and "feat/job-4" in remote_branches(env)


def test_settle_keeps_a_branch_a_running_session_recorded_even_when_it_is_contained(env):
    from interjector import livework as LW
    from interjector import settle as ST
    repo = str(env["repo"])
    env["git"](env["repo"], "branch", "feat/fresh")      # cut, no commits of its own: contained in main
    (env["repo"] / "later.txt").write_text("x\n", encoding="utf-8")
    env["git"](env["repo"], "add", "-A")
    env["git"](env["repo"], "commit", "-q", "-m", "main moved on")
    sha = env["git"](env["repo"], "rev-parse", "feat/fresh")
    tip = env["git"](env["repo"], "rev-parse", "HEAD")
    finding = {"project": "demo-repo", "kind": "local-branch", "item": "feat/fresh", "path": repo,
               "facts": {"how": "contained", "branch": "feat/fresh", "sha": sha, "target": "main", "tip": tip}}
    running = rec("sub", env["repo"], 7, branch="feat/fresh")
    guard = LW.Guard(entries=[bg(7, env["repo"], status="busy")], store={"bg07": running})
    rows = ST.run([finding], apply=True, by="test", guard=guard)
    assert [r["action"] for r in rows] == ["delete branch"]
    assert rows[0]["result"].startswith("kept") and "running session" in rows[0]["result"], rows
    assert "feat/fresh" in local_branches(env)
    # control: the same branch with no running session behind it is deleted
    rows = ST.run([finding], apply=True, by="test", guard=LW.Guard(entries=[], store={}))
    assert rows[0]["result"] == "deleted" and "feat/fresh" not in local_branches(env)


def test_settle_keeps_a_worktree_with_a_queue_job_a_live_session_or_an_open_pull_request(env):
    from interjector import livework as LW
    from interjector import settle as ST
    wt = env["worktree"]("stray", "feat/stray")
    quiet(env, wt)
    head = env["git"](wt, "rev-parse", "HEAD")
    finding = {"project": "demo-repo", "kind": "worktree", "item": str(wt), "path": str(env["repo"]),
               "facts": {"how": "contained", "branch": "feat/stray", "sha": head, "target": "main", "dirty": 0}}
    queue(env, ("running", wt))
    rows = ST.run([finding], apply=True, by="test", guard=LW.Guard(entries=[], store={}))
    assert rows[0]["result"].startswith("kept") and "queue job" in rows[0]["result"] and wt.exists()
    queue(env)
    rows = ST.run([finding], apply=True, by="test",
                  guard=LW.Guard(entries=[bg(8, wt, status="busy")], store={}))
    assert rows[0]["result"].startswith("kept") and "running session" in rows[0]["result"] and wt.exists()
    heads(env, {"feat/stray": [9]})                      # an open pull request keeps the branch, not the clean folder
    rows = ST.run([finding], apply=True, by="test", guard=LW.Guard(entries=[], store={}))
    assert rows[0]["result"].startswith("removed") and "kept" in rows[0]["result"] \
        and "open pull request" in rows[0]["result"] and not wt.exists() and "feat/stray" in local_branches(env)


def test_settle_keeps_everything_when_the_session_list_cannot_be_read(env):
    from interjector import livework as LW
    from interjector import settle as ST
    wt = env["worktree"]("stray", "feat/stray")
    quiet(env, wt)
    head = env["git"](wt, "rev-parse", "HEAD")
    finding = {"project": "demo-repo", "kind": "worktree", "item": str(wt), "path": str(env["repo"]),
               "facts": {"how": "contained", "branch": "feat/stray", "sha": head, "target": "main", "dirty": 0}}
    rows = ST.run([finding], apply=True, by="test", guard=LW.Guard(entries=None, store={}))
    assert rows[0]["result"].startswith("kept") and "session list" in rows[0]["result"] and wt.exists()


# ---- 4. the remote branch: moved tip, already gone, refused -------------------------------------------------
def test_a_remote_branch_whose_tip_moved_since_the_last_fetch_is_kept(env):
    wt = merged_sub(env)
    other = env["tmp"] / "other-clone"
    subprocess.run(["git", "clone", "-q", str(env["origin"]), str(other)], check=True, creationflags=NO_WINDOW)
    env["git"](other, "checkout", "-q", "feat/job-4")
    (other / "more.txt").write_text("someone pushed more\n", encoding="utf-8")
    env["git"](other, "add", "-A")
    env["git"](other, "commit", "-q", "-m", "more work on the branch")
    env["git"](other, "push", "-q", "origin", "feat/job-4")
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--json")
    assert rc == 0, (out, err)
    items = [i for i in json.loads(out)["items"] if i["kind"] == "remote-branch"]
    assert items and all(str(i["result"]).startswith("kept") and "moved" in i["result"] for i in items), items
    assert "feat/job-4" in remote_branches(env)
    assert not any(str(i["result"]).startswith("error") for i in json.loads(out)["items"])


def test_a_remote_branch_already_gone_is_settled_not_a_failed_step(env):
    wt = merged_sub(env)
    env["git"](env["origin"], "branch", "-D", "feat/job-4")      # the merge removed it there; no fetch since
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--json")
    assert rc == 0, (out, err)                                                   # rc 1 would be a failed step
    items = [i for i in json.loads(out)["items"] if i["kind"] == "remote-branch"]
    assert items and all(str(i["result"]).startswith("deleted") and "already gone" in i["result"]
                         for i in items), items
    assert not any(str(i.get("result", "")).startswith("error") for i in json.loads(out)["items"])


def test_a_remote_that_refuses_the_delete_is_kept_not_a_failed_step(env):
    wt = merged_sub(env)
    hook = env["origin"] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nwhile read old new ref; do\n  case \"$new\" in 0000*) echo refused >&2; exit 1;; esac\n"
                    "done\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--json")
    assert rc == 0, (out, err)
    items = [i for i in json.loads(out)["items"] if i["kind"] == "remote-branch"]
    assert items and all(str(i["result"]).startswith("kept") and "refused" in i["result"] for i in items), items
    assert "feat/job-4" in remote_branches(env)


def test_settle_treats_an_already_deleted_remote_branch_as_settled(env):
    from interjector import livework as LW
    from interjector import settle as ST
    wt = merged_sub(env)
    sha = env["git"](env["repo"], "rev-parse", "feat/job-4")
    env["git"](env["repo"], "push", "-q", "origin", "--delete", "feat/job-4")
    finding = {"project": "demo-repo", "kind": "remote-branch", "item": "feat/job-4", "path": str(env["repo"]),
               "facts": {"how": "merged", "branch": "feat/job-4", "sha": sha, "target": "origin/main"}}
    rows = ST.run([finding], apply=True, by="test", guard=LW.Guard(entries=[], store={}))
    assert rows[0]["result"].startswith("deleted") and "already gone" in rows[0]["result"], rows
    assert ST.settled(rows) == 1 and not str(rows[0]["result"]).startswith("error")


# ---- 5. reconcile does not suggest what settle would not do ------------------------------------------------
def test_reconcile_names_no_worktree_with_a_queue_job_or_a_live_branch(env):
    from interjector import reconcile as RC
    wt = env["worktree"]("stray", "feat/stray")
    quiet(env, wt)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/stray")
    store = {"bg01": rec("sub", env["repo"], 1)}
    found = RC.run(store, [], str(env["repo"]), fetch=False, only=("worktree",))["findings"]
    assert [f["item"].replace("\\", "/") for f in found if f["kind"] == "worktree"] == [str(wt).replace("\\", "/")], found
    queue(env, ("waiting", wt))
    found = RC.run(store, [], str(env["repo"]), fetch=False, only=("worktree",))["findings"]
    assert not [f for f in found if f["kind"] == "worktree"], found
    queue(env)
    found = RC.run(store, [bg(3, wt, status="busy")], str(env["repo"]), fetch=False)["findings"]
    assert not [f for f in found if f["kind"] in ("worktree", "remote-branch") and
                ("stray" in str(f["item"]))], found


def test_merge_keeps_everything_when_the_session_list_fails_to_read(env, monkeypatch):
    import importlib.util
    from test_session_cleanup import SCRIPT
    from interjector import board as B
    spec = importlib.util.spec_from_file_location("dispatch_under_test_848", str(SCRIPT))
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    wt = merged_sub(env)
    head = env["git"](wt, "rev-parse", "HEAD")
    monkeypatch.setattr(B, "fetch_agents", lambda *a, **k: ([], "claude agents timed out"))
    lines = D.merge_local(str(env["repo"]), "feat/job-4", head, set())
    assert wt.exists() and "feat/job-4" in local_branches(env), lines
    assert not any(l.startswith("removed") for l in lines), lines
