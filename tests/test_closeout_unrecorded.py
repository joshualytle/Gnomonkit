"""Finished sessions are cleaned up by the close-out pass, which the detached watcher runs (#991).

- a checkout's uncommitted work is read from its files alone (interjector/gitfiles.py): no git in its folder;
- an ended sub no record names is archived by the pass once its work is saved and merged (its branch on the
  default branch, or its pull request merged), and kept, named once by its id, while it is not;
- a session that could be the owner's own (not titled as a sub) is never archived by the pass, only named;
- `dispatch.sub_remote_control = off` starts subs without Remote Control (no Claude app entry); primaries keep it.

Synthetic data only, on the fixtures of test_session_cleanup: throwaway repositories, made-up session ids, a fake
`claude` and a fake `gh`. Nothing here can reach a real session.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_session_cleanup as T  # noqa: E402
from test_session_cleanup import env, gone, rec  # noqa: E402,F401  (env is the shared fixture)

FAKE_WITH_RM = T.FAKE_CLAUDE.replace('elif args[:1] == ["stop"]:', 'elif args[:1] in (["stop"], ["rm"]):')


@pytest.fixture(autouse=True)
def _old_boot(request, monkeypatch):
    """revive_hold reads the machine's boot time: on a host started in the last two hours the close-out pass would
    wait for revive and archive nothing. No test here is about that wait (test_closeout_respawn.py tests it), so
    the machine started long ago. Set after `env`, which clears every GNOMONKIT_ variable, and `env` only after
    `rm_claude`, whose fake `claude` it writes."""
    if "env" in request.fixturenames:
        if "rm_claude" in request.fixturenames:
            request.getfixturevalue("rm_claude")
        request.getfixturevalue("env")
        monkeypatch.setenv("GNOMONKIT_DISPATCH_BOOT_TIME", "1000")


@pytest.fixture
def rm_claude(monkeypatch):
    monkeypatch.setattr(T, "FAKE_CLAUDE", FAKE_WITH_RM)


def rms(env):
    return [c for c in env["calls"]() if c[:1] == ["rm"]]


def sub_gone(i, cwd, name=None):
    """An ended background session titled as a sub (no record names it), started long ago."""
    return dict(gone(i, cwd), name=name or "sub:old-primary/job-%d" % i)


def branch_prs(env, data):
    """{branch: [(state, number, head commit, from a fork)]} as the fake `gh pr list --head` answers it."""
    out = {b: [{"state": p[0], "number": p[1], "headRefOid": p[2], "isCrossRepository": p[3],
                "baseRefName": p[4] if len(p) > 4 else "main"} for p in prs] for b, prs in data.items()}
    (Path(os.environ["FAKE_CLAUDE_STATE"]) / "branch_prs.json").write_text(json.dumps(out), encoding="utf-8")


def head(env, where):
    return env["git"](where, "rev-parse", "HEAD")


def closeout(env):
    rc, out, err = env["run"]("tick-closeout", "--json")
    assert rc == 0, err or out          # the pass reports its errors in its JSON, not on stderr
    return json.loads(out)


# ---- reading a checkout from its files ---------------------------------------------------------------------------

def _gf():
    from interjector import gitfiles as GF
    return GF


def test_a_fresh_checkout_reads_clean_and_each_kind_of_change_is_found(env, tmp_path):
    GF = _gf()
    wt = env["worktree"]("files", "feat/files")
    assert GF.changes(str(wt)) == ([], None)                  # written with the index: hashed, found equal
    (wt / "README.md").write_text("changed\n", encoding="utf-8")
    (wt / "new.txt").write_text("new\n", encoding="utf-8")
    found, unsure = GF.changes(str(wt))
    assert unsure is None
    assert "changed README.md" in found and "untracked new.txt" in found
    env["git"](wt, "checkout", "--", "README.md")
    (wt / "README.md").unlink()
    found, _ = GF.changes(str(wt))
    assert "deleted README.md" in found


def test_a_touched_file_with_the_same_content_is_not_a_change(env):
    GF = _gf()
    wt = env["worktree"]("touched", "feat/touched")
    t = time.time() + 5
    os.utime(wt / "README.md", (t, t))
    assert GF.changes(str(wt)) == ([], None)


def test_index_version_four_is_read(env):
    GF = _gf()
    wt = env["worktree"]("v4", "feat/v4")
    (wt / "deep" / "deeper").mkdir(parents=True)
    for n in ("a.txt", "deep/b.txt", "deep/deeper/c.txt"):
        (wt / n).write_text(n + "\n", encoding="utf-8")
    env["git"](wt, "add", "-A")
    env["git"](wt, "commit", "-q", "-m", "files")
    env["git"](wt, "update-index", "--index-version", "4")
    index, why = GF.read_index(GF.admin_of(str(wt)) + "/index")
    assert why is None and {"a.txt", "deep/b.txt", "deep/deeper/c.txt", "README.md"} <= set(index)
    assert GF.changes(str(wt)) == ([], None)


@pytest.mark.parametrize("rules, names", [
    ("*.log\n", ["x.log", "keep.txt"]),                       # a plain rule
    ("build/\n", ["build/out.bin", "src/build.txt"]),         # a folder rule: the folder is not read
    ("docs/*.md\n", ["docs/top.md", "docs/sub/new.md"]),      # * never crosses a folder
    ("\\*foo\n", ["*foo" if os.name != "nt" else "plainfoo", "barfoo"]),   # an escaped wildcard
    ("  build\n", ["build"]),                                 # a leading space is part of the name
    ("a**b/c\n", ["ax/yb/c", "ab/c"]),                        # ** inside a name is a plain *
    ("*.log\n!keep.log\n", ["x.log", "keep.log"]),            # a re-include
])
def test_git_itself_says_what_is_ignored_and_the_answer_matches_git_status(env, rules, names):
    """Which untracked files are ignored is git's own answer (check-ignore), never a copy of its rules (#991)."""
    GF = _gf()
    wt = env["worktree"]("rules", "feat/rules")
    (wt / ".gitignore").write_text(rules, encoding="utf-8")
    env["git"](wt, "add", ".gitignore")
    env["git"](wt, "commit", "-q", "-m", "rules")
    for name in names:
        (wt / name).parent.mkdir(parents=True, exist_ok=True)
        (wt / name).write_text("work\n", encoding="utf-8")
    found, unsure = GF.changes(str(wt))
    assert unsure is None
    ours = {f.split(" ", 1)[1] for f in found}
    theirs = {ln[3:].strip('"') for ln in env["git"](wt, "status", "--porcelain", "-uall").splitlines()}
    assert ours == theirs


def test_when_git_cannot_answer_nothing_is_ignored(env):
    GF = _gf()
    wt = env["worktree"]("noanswer", "feat/noanswer")
    (wt / ".gitignore").write_text("*.log\n", encoding="utf-8")
    env["git"](wt, "add", ".gitignore")
    env["git"](wt, "commit", "-q", "-m", "rules")
    (wt / "x.log").write_text("work\n", encoding="utf-8")

    def broken(argv, **kw):
        raise OSError("no git")
    assert GF.ignored_by_git(str(wt), GF.admin_of(str(wt)), ["x.log"], runner=broken) == set()
    found, _ = GF.changes(str(wt), ignored=lambda *a: set())
    assert "untracked x.log" in found


def test_a_nested_repository_keeps_it_and_only_the_agents_permission_file_is_left_out(env, tmp_path):
    GF = _gf()
    repo = env["repo"]
    since = time.time() - 60
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude" / "settings.local.json").write_text("{}", encoding="utf-8")      # Claude Code's own
    assert GF.changes(str(repo), since=since) == ([], None)
    (repo / ".claude" / "worktrees").mkdir()
    env["git"](tmp_path, "init", "-q", "-b", "main", str(repo / ".claude" / "worktrees" / "job"))
    assert GF.changes(str(repo), since=since)[1]               # a worktree inside the shared checkout: unsure
    wt = env["worktree"]("nested", "feat/nested")
    env["git"](tmp_path, "init", "-q", "-b", "main", str(wt / "inner"))
    assert GF.changes(str(wt))[1]                              # in a worktree too


def test_what_it_cannot_read_for_certain_is_unsure(env, tmp_path):
    GF = _gf()
    wt = env["worktree"]("unsure", "feat/unsure")
    assert GF.changes(str(wt), budget_s=0)[1]                  # out of time: unsure, never "clean"
    assert GF.changes(str(tmp_path / "no-repo"))[1]


def test_a_shared_checkout_counts_only_what_changed_while_the_session_ran(env):
    GF = _gf()
    repo = env["repo"]
    (repo / "older.txt").write_text("before\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(repo / "older.txt", (old, old))
    since = time.time() - 60
    assert GF.changes(str(repo), since=since) == ([], None)
    (repo / "mine.txt").write_text("during\n", encoding="utf-8")
    assert GF.changes(str(repo), since=since)[0] == ["untracked mine.txt"]


def test_the_check_runs_no_process_in_the_sessions_folder(env, monkeypatch):
    """The ended sub's own worktree is read from files; git and gh run only in the main checkout."""
    from interjector import archive as AR
    from interjector import cleanup as C
    wt = env["worktree"]("spied", "feat/spied", commit=True)
    calls = []
    real = subprocess.run

    def spy(args, *a, **k):
        calls.append([str(x) for x in args] + [str(k.get("cwd") or "")])
        return real(args, *a, **k)
    monkeypatch.setattr(subprocess, "run", spy)
    ctx = C.Ctx(entries=[sub_gone(9, wt)], store={}, alive=lambda e: False, fetch=False, by="test")
    rows = AR.plan(ctx, 0.0, finished=True, unrecorded="tick", grace_s=0)
    assert [r["action"] for r in rows] == ["keep"] and rows[0]["left"]
    norm = os.path.normcase(str(wt))
    assert not [c for c in calls if any(os.path.normcase(x).startswith(norm) for x in c)], calls
    assert calls                                               # the branch was compared from the main checkout


# ---- the close-out pass (what the watcher runs) -----------------------------------------------------------------

def test_an_ended_sub_whose_branch_is_on_main_is_archived_by_the_pass(rm_claude, env):
    wt = env["worktree"]("landed", "feat/landed", commit=True)
    env["git"](env["repo"], "merge", "-q", "--ff-only", "feat/landed")
    env["git"](env["repo"], "push", "-q", "origin", "main")
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [["rm", "bg09"]], out
    assert out["named"] == []


def test_an_ended_sub_with_a_merged_pull_request_is_archived_although_no_record_names_it(rm_claude, env):
    wt = env["worktree"]("squashed", "feat/squashed", commit=True)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/squashed")
    branch_prs(env, {"feat/squashed": [("MERGED", 41, head(env, wt), False)]})
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    closeout(env)
    assert rms(env) == [["rm", "bg09"]]


def test_a_reused_branch_name_or_a_forks_merged_pull_request_does_not_pass_new_commits(rm_claude, env):
    wt = env["worktree"]("reused", "feat/reused", commit=True)
    old = head(env, wt)
    (wt / "more.txt").write_text("after the merge\n", encoding="utf-8")
    env["git"](wt, "add", "-A")
    env["git"](wt, "commit", "-q", "-m", "more work on the same branch name")
    env["git"](wt, "push", "-q", "-u", "origin", "feat/reused")
    branch_prs(env, {"feat/reused": [("MERGED", 30, old, False), ("MERGED", 31, head(env, wt), True)]})
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == []                                      # #30 merged an older head; #31 is a fork's
    assert "its merged pull request #30 did not bring" in out["named"][0]["reason"]


def test_a_sub_in_the_shared_checkout_with_unpushed_commits_is_kept(rm_claude, env):
    repo = env["repo"]
    env["git"](repo, "checkout", "-q", "-b", "feat/in-main")
    (repo / "work.txt").write_text("committed, never pushed\n", encoding="utf-8")
    env["git"](repo, "add", "-A")
    env["git"](repo, "commit", "-q", "-m", "work in the shared checkout")
    env["roles"]({})
    env["agents"]([sub_gone(9, repo)])                         # a clean tree, but the commit is only here
    out = closeout(env)
    assert rms(env) == []
    assert "not pushed" in out["named"][0]["reason"]
    env["git"](repo, "checkout", "-q", "main")
    env["git"](repo, "merge", "-q", "--ff-only", "feat/in-main")
    (repo / "local.txt").write_text("x\n", encoding="utf-8")
    env["git"](repo, "add", "-A")
    env["git"](repo, "commit", "-q", "-m", "unpushed on the default branch")
    out = closeout(env)
    assert rms(env) == []                                      # on main but not on origin/main: still kept


def test_a_session_that_runs_again_before_its_removal_is_not_removed(env, monkeypatch):
    """The verdict was made on the list read at the start; the list read just before removal says it runs."""
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "plugins" / "interjector" / "skills" / "session-dispatch" / \
        "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_991_reread", path)
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    ended = sub_gone(9, env["repo"])
    reads = []

    def fetch():
        reads.append(1)
        return ([ended] if len(reads) == 1 else [dict(ended, pid=4242, status="busy", state="working")]), None
    removed = []
    monkeypatch.setattr(D.B, "fetch_agents", fetch)
    monkeypatch.setattr(D.AR, "plan", lambda *a, **k: [{"key": "bg09", "id": "bg09", "name": ended["name"],
                                                         "role": None, "action": "archive", "reason": "test",
                                                         "unrecorded": True}])
    monkeypatch.setattr(D, "_remove_with_duplicates", lambda *a, **k: removed.append(a) or None)
    rows = D.run_archive(0.0, True, fetch=False, finished=True, unrecorded="tick")
    assert removed == [] and len(reads) == 2
    assert rows[0]["result"] == "kept" and "running again" in rows[0]["reason"]


def test_a_session_that_runs_again_while_its_transcript_is_copied_is_not_removed(env, monkeypatch):
    """The last read is just before the removal: a resume during the grants check or the copy still keeps it."""
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "plugins" / "interjector" / "skills" / "session-dispatch" / \
        "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_991_reread2", path)
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    ended = sub_gone(9, env["repo"])
    reads, removed = [], []

    def fetch():
        reads.append(1)
        return ([ended] if len(reads) <= 2 else [dict(ended, pid=4242, status="busy", state="working")]), None
    monkeypatch.setattr(D.B, "fetch_agents", fetch)
    monkeypatch.setattr(D.AR, "plan", lambda *a, **k: [{"key": "bg09", "id": "bg09", "name": ended["name"],
                                                         "role": None, "action": "archive", "reason": "test",
                                                         "unrecorded": True}])
    monkeypatch.setattr(D, "park", lambda *a, **k: type("Decision", (), {"allowed": True, "reason": ""})())
    monkeypatch.setattr(D, "keep_transcript", lambda *a, **k: (True, None))
    monkeypatch.setattr(D, "_remove_with_duplicates", lambda *a, **k: removed.append(a) or None)
    rows = D.run_archive(0.0, True, fetch=False, finished=True, unrecorded="tick")
    assert removed == [] and len(reads) == 3
    assert rows[0]["result"] == "kept" and "running again" in rows[0]["reason"]


def test_a_pull_request_merged_into_another_branch_does_not_settle_it(rm_claude, env):
    wt = env["worktree"]("stacked", "feat/stacked", commit=True)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/stacked")
    branch_prs(env, {"feat/stacked": [("MERGED", 61, head(env, wt), False, "feat/base")]})
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "#61 did not bring" in out["named"][0]["reason"]


def test_with_no_default_branch_to_compare_with_a_merged_pull_request_settles_nothing(rm_claude, env):
    wt = env["worktree"]("nobase", "feat/nobase", commit=True)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/nobase")
    env["git"](env["repo"], "remote", "set-head", "origin", "-d")
    env["git"](env["repo"], "update-ref", "-d", "refs/remotes/origin/main")
    env["git"](env["repo"], "branch", "-m", "main", "trunk")      # no origin/HEAD, origin/main, main or master
    branch_prs(env, {"feat/nobase": [("MERGED", 71, head(env, wt), False, "feat/other")]})
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "default branch" in out["named"][0]["reason"]


def test_a_worktree_outside_its_projects_folder_counts_as_paused(rm_claude, env, tmp_path):
    elsewhere = tmp_path / "wt-root" / "job"
    env["git"](env["repo"], "worktree", "add", "-q", "-b", "feat/elsewhere", str(elsewhere), "main")
    env["roles"]({})
    env["agents"]([sub_gone(9, elsewhere)])
    rc, out, err = env["run"]("archive", "--finished", "--all", "--no-fetch",
                              GNOMONKIT_DISPATCH_PAUSED_PROJECTS=str(env["repo"]))
    assert rc == 0, err or out          # the pass reports its errors in its JSON, not on stderr
    assert "its project is paused" in out and rms(env) == []


def test_a_labelled_worktree_of_an_ended_sub_is_checked_not_left_unreadable(rm_claude, env):
    wt = env["worktree"]("label-merged", "feat/label-merged", label=T.sid(9))
    env["roles"]({})
    env["agents"]([sub_gone(9, env["repo"])])                  # it ran in the shared checkout
    closeout(env)
    assert rms(env) == [["rm", "bg09"]]
    assert wt.exists()                                         # archive removes the session, never the folder


@pytest.mark.parametrize("make, why", [
    (lambda env: env["worktree"]("unpushed", "feat/unpushed", commit=True), "not pushed"),
    (lambda env: env["worktree"]("dirty", "feat/dirty", dirty=True), "uncommitted change"),
])
def test_an_ended_sub_with_unsaved_work_is_kept_and_named_once_by_its_id(rm_claude, env, make, why):
    wt = make(env)
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == []
    [n] = out["named"]
    assert n["id"] == "bg09" and why in n["reason"]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins" / "interjector"))
    from interjector import routine as RT
    again = closeout(env)                                      # a second pass: the same one finding, same key
    assert again["named"] == out["named"]
    assert RT.classify("closeout:kept:bg09") == "decide"


def test_an_open_pull_request_keeps_it_and_says_so(rm_claude, env):
    wt = env["worktree"]("review", "feat/review", commit=True)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/review")
    branch_prs(env, {"feat/review": [("OPEN", 52, head(env, wt), False)]})
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "#52" in out["named"][0]["reason"] and "is open" in out["named"][0]["reason"]


def test_one_that_may_be_the_owners_own_is_never_archived_by_the_pass(rm_claude, env):
    wt = env["worktree"]("mine", "feat/mine")
    env["roles"]({})
    env["agents"]([gone(9, wt)])                               # titled "s9": not a sub
    out = closeout(env)
    assert rms(env) == []
    [n] = out["named"]
    assert "not titled as a sub" in n["reason"] and "--unrecorded --apply --only bg09" in n["how"]


def test_a_recently_active_sub_or_a_paused_project_waits(rm_claude, env):
    wt = env["worktree"]("fresh", "feat/fresh")
    env["roles"]({})
    env["agents"]([dict(sub_gone(9, wt), startedAt=int(time.time() * 1000))])
    out = closeout(env)
    assert rms(env) == [] and out["named"] == []               # time settles it: nothing to tell
    env["agents"]([sub_gone(9, wt)])
    rc, out, err = env["run"]("tick-closeout", "--json", GNOMONKIT_DISPATCH_PAUSED_PROJECTS="demo-repo")
    assert rc == 0, err or out          # the pass reports its errors in its JSON, not on stderr
    assert rms(env) == []


def test_a_finished_sub_and_a_retired_primary_go_in_one_pass(rm_claude, env):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1, done="2026-01-02T00:00:00Z"),
                  "bg02": rec("primary", r, 2, retired="2026-01-02T00:00:00Z"),
                  "bg03": rec("primary", r, 3)})
    env["agents"]([gone(1, r), gone(2, r), gone(3, r)])
    closeout(env)
    assert sorted(rms(env)) == [["rm", "bg01"], ["rm", "bg02"]]   # the newest primary stays


def test_the_watcher_pass_runs_the_close_out_pass(env, monkeypatch):
    """`watch` builds the same tick as `poll`, close-out pass included (no poll needs to run)."""
    import argparse
    import importlib.util
    path = Path(__file__).resolve().parents[1] / "plugins" / "interjector" / "skills" / "session-dispatch" / \
        "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_991_watch", path)
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    D._check_args(sub.add_parser("watch"))
    args = p.parse_args(["watch"])
    tick = D._make_tick(args, wake=("decide",))
    assert tick.closeout is D._poll_closeout


# ---- the app-entries line (Remote Control for subs: test_sub_remote_control.py) ----------------------------------------------------------

def test_the_app_entries_line_says_how_many_and_what_only_a_person_can_do(env, monkeypatch):
    from interjector import appentries as APP
    for i in range(3):
        APP.left_behind({"remote": True, "name": "sub:p/t%d" % i, "project": "/x/demo"}, "id%d" % i, None)
    line = APP.line()
    assert "3 offline entries are left" in line and "Only a person can archive them" in line
    assert "sub_remote_control is `follow`" in line
    monkeypatch.setenv("GNOMONKIT_DISPATCH_SUB_REMOTE_CONTROL", "off")
    assert "New subs make none" in APP.line()


# ---- the owner's condition: nothing that would break a chain of branches ---------------------------------------

def _landed(env, name):
    """A worktree whose branch is fast-forwarded onto main and pushed: on its own, settled."""
    wt = env["worktree"](name, "feat/" + name, commit=True)
    env["git"](env["repo"], "merge", "-q", "--ff-only", "feat/" + name)
    env["git"](env["repo"], "push", "-q", "origin", "main")
    return wt


def test_a_stash_made_on_its_branch_keeps_it(rm_claude, env):
    wt = _landed(env, "stashed")
    (wt / "README.md").write_text("half done\n", encoding="utf-8")
    env["git"](wt, "stash", "push", "-q", "-m", "later")
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "stash entry was made on branch feat/stashed" in out["named"][0]["reason"]


def test_an_open_pull_request_based_on_its_branch_keeps_it(rm_claude, env):
    wt = _landed(env, "based")
    (Path(os.environ["FAKE_CLAUDE_STATE"]) / "stacked.json").write_text(json.dumps({"feat/based": [77]}),
                                                                        encoding="utf-8")
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "based on branch feat/based" in out["named"][0]["reason"]


def test_a_branch_built_on_its_squash_merged_branch_keeps_it(rm_claude, env):
    wt = env["worktree"]("parent", "feat/parent", commit=True)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/parent")
    env["git"](env["repo"], "branch", "feat/child", "feat/parent")
    child = env["repo"].parent / "demo-repo.worktrees" / "child"
    env["git"](env["repo"], "worktree", "add", "-q", str(child), "feat/child")
    (child / "child.txt").write_text("more\n", encoding="utf-8")
    env["git"](child, "add", "-A")
    env["git"](child, "commit", "-q", "-m", "built on the parent")
    branch_prs(env, {"feat/parent": [("MERGED", 81, head(env, wt), False)]})
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "feat/child is built on feat/parent" in out["named"][0]["reason"]


def test_an_unsynced_branch_under_its_branch_keeps_it(rm_claude, env):
    env["git"](env["repo"], "branch", "feat/base", "main")
    base = env["repo"].parent / "demo-repo.worktrees" / "base"
    env["git"](env["repo"], "worktree", "add", "-q", str(base), "feat/base")
    (base / "base.txt").write_text("base\n", encoding="utf-8")
    env["git"](base, "add", "-A")
    env["git"](base, "commit", "-q", "-m", "base work, never pushed")
    env["git"](env["repo"], "branch", "feat/top", "feat/base")
    top = env["repo"].parent / "demo-repo.worktrees" / "top"
    env["git"](env["repo"], "worktree", "add", "-q", str(top), "feat/top")
    (top / "top.txt").write_text("top\n", encoding="utf-8")
    env["git"](top, "add", "-A")
    env["git"](top, "commit", "-q", "-m", "top work")
    env["git"](top, "push", "-q", "-u", "origin", "feat/top")
    branch_prs(env, {"feat/top": [("MERGED", 82, head(env, top), False)]})
    env["roles"]({})
    env["agents"]([sub_gone(9, top)])
    out = closeout(env)
    assert rms(env) == [] and "feat/base, under feat/top" in out["named"][0]["reason"]


def test_check_ignore_runs_no_command_the_repository_names(env, tmp_path):
    """git really answers (the ignored file comes back, the staged file is named), and no command planted in any
    config it reads runs. Everything is set up first; the plants come last, so no setup step can fire them."""
    GF = _gf()
    repo = env["repo"]
    wt = env["worktree"]("planted", "feat/planted")
    (wt / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (wt / "staged.txt").write_text("staged\n", encoding="utf-8")
    env["git"](wt, "add", "staged.txt")
    (wt / "x.log").write_text("x\n", encoding="utf-8")
    (wt / "README.md").write_text("changed, so a status would run the filter\n", encoding="utf-8")
    env["git"](repo, "config", "extensions.worktreeConfig", "true")
    marker = tmp_path / "ran.txt"
    script = tmp_path / "planted.py"
    script.write_text("open(%r, 'a').write('ran')" % str(marker), encoding="utf-8")
    cmd = '"%s" "%s"' % (Path(sys.executable).as_posix(), script.as_posix())
    for key in ("core.fsmonitor", "core.sshCommand", "core.pager", "core.editor", "core.askPass",
                "sequence.editor", "filter.ev.clean", "filter.ev.process"):
        env["git"](repo, "config", key, cmd)
    cond = tmp_path / "cond.cfg"
    env["git"](tmp_path, "config", "-f", cond.as_posix(), "core.fsmonitor", cmd)
    env["git"](repo, "config", "includeIf.gitdir:**.path", cond.as_posix())
    env["git"](wt, "config", "--worktree", "core.fsmonitor", cmd)        # the worktree's own config too
    env["git"](wt, "config", "--worktree", "core.hooksPath", str(tmp_path))
    (wt / ".gitattributes").write_text("* filter=ev\n", encoding="utf-8")
    assert not marker.exists()
    gd = GF.admin_of(str(wt))
    assert GF.ignored_by_git(str(wt), gd, ["x.log", "README.md"]) == {"x.log"}
    assert not marker.exists()                                 # check-ignore ran none
    assert GF.staged_by_git(gd, {"staged.txt": None}) == ["staged.txt"]
    assert not marker.exists()                                 # diff-index --cached ran none (fsmonitor off)
    found, unsure = GF.changes(str(wt))
    assert unsure is None and "changed README.md" in found and "staged staged.txt" in found
    assert "untracked x.log" not in found
    assert not marker.exists()
    subprocess.run(["git", "-C", str(wt), "status", "--porcelain"], capture_output=True, creationflags=T.NO_WINDOW)
    assert marker.exists()                                     # the planted commands are live: status runs them


# ---- what is staged, a mode change, a link: never read as clean (#991 review) ---------------------------------

def _committed(env, name):
    wt = env["worktree"](name, "feat/" + name)
    (wt / "a.txt").write_text("one\n", encoding="utf-8")
    env["git"](wt, "add", "a.txt")
    env["git"](wt, "commit", "-q", "-m", "a")
    return wt


def test_a_staged_edit_or_a_staged_new_file_is_work(env):
    GF = _gf()
    wt = _committed(env, "staged")
    (wt / "a.txt").write_text("two\n", encoding="utf-8")
    env["git"](wt, "add", "a.txt")
    (wt / "new.txt").write_text("new\n", encoding="utf-8")
    env["git"](wt, "add", "new.txt")
    found, unsure = GF.changes(str(wt))
    assert unsure is None and "staged a.txt" in found and "staged new.txt" in found
    env["git"](wt, "commit", "-q", "-m", "now committed")
    assert GF.changes(str(wt)) == ([], None)


def test_when_git_cannot_say_what_is_staged_it_is_unsure(env):
    GF = _gf()
    wt = _committed(env, "nostage")

    def broken(argv, **kw):
        raise OSError("no git")
    assert GF.staged_by_git(GF.admin_of(str(wt)), {"a.txt": None}, runner=broken) is None
    found, unsure = GF.changes(str(wt), staged=lambda *a: None)
    assert unsure


@pytest.mark.skipif(os.name == "nt", reason="the executable bit is not kept on Windows")
def test_a_mode_change_is_work(env):
    GF = _gf()
    wt = _committed(env, "mode")
    os.chmod(wt / "a.txt", 0o755)
    found, _ = GF.changes(str(wt))
    assert "changed a.txt" in found


def test_a_tracked_file_replaced_by_a_link_is_work(env, tmp_path):
    GF = _gf()
    wt = _committed(env, "linked")
    (wt / "a.txt").unlink()
    try:
        os.symlink(str(tmp_path), str(wt / "a.txt"))
    except (OSError, NotImplementedError):
        pytest.skip("this system cannot make a link here")
    found, _ = GF.changes(str(wt))
    assert "changed a.txt" in found


def test_a_rebase_paused_with_a_clean_tree_keeps_it(rm_claude, env):
    """A rebase stopped part way leaves a clean index on a commit that may be on the default branch: still work."""
    wt = _landed(env, "paused")
    r = subprocess.run(["git", "-C", str(wt), "rebase", "--exec", "exit 1", "HEAD~1"], capture_output=True,
                       creationflags=T.NO_WINDOW)
    assert r.returncode != 0
    env["roles"]({})
    env["agents"]([sub_gone(9, wt)])
    out = closeout(env)
    assert rms(env) == [] and "rebase in progress" in out["named"][0]["reason"]
