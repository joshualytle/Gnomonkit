"""The close-out pass keeps repositories clean (#996): reconcile finds what is finished, settle removes it, and what
nobody can be shown to have finished is handed to its project's session once; branch counts per project, a finding
over dispatch.branch_limit, and the board's Branches section. The owner's chain rule: a stash on a branch, a branch
built on it, or one under it out of step with its upstream keeps it. No git command runs inside a worktree.

Synthetic data only: the throwaway repositories and made-up sessions of test_session_cleanup, and a fake `gh` here
that answers `repo view` and `pr list` (by --state, --head and --base) from a JSON file.
"""
import json
import os
import sys
import time
from pathlib import Path

from test_session_cleanup import env  # noqa: F401 - the fixture

from interjector import board as BD
from interjector import livework as LW
from interjector import reconcile as RC
from interjector import settle as ST

FAKE_GH = r'''import json, os, sys
state = os.environ["FAKE_CLAUDE_STATE"]
args = sys.argv[1:]
data = json.load(open(os.path.join(state, "branches-gh.json"), encoding="utf-8"))
def out(x):
    sys.stdout.write(json.dumps(x))
    sys.exit(0)
def opt(name):
    return args[args.index(name) + 1] if name in args else None
if args[:2] == ["repo", "view"]:
    out({"nameWithOwner": "example-org/demo-repo", "defaultBranchRef": {"name": "main"}})
if args[:2] == ["pr", "list"]:
    if data.get("fails"):
        sys.stderr.write("API rate limit exceeded\n")
        sys.exit(1)
    st, head, base = opt("--state") or "open", opt("--head"), opt("--base")
    out([p for p in data.get("prs", []) if (st == "all" or p["state"] == st.upper())
         and (head is None or p["headRefName"] == head) and (base is None or p["baseRefName"] == base)])
if args[:2] == ["issue", "list"]:
    out([])
sys.exit(3)
'''


def gh(env, prs=(), fails=False):
    p = env["tmp"] / "bin" / "fake_gh_branches.py"
    p.write_text(FAKE_GH, encoding="utf-8")
    (env["tmp"] / "state" / "branches-gh.json").write_text(json.dumps({"prs": list(prs), "fails": fails}),
                                                           encoding="utf-8")
    os.environ["GNOMONKIT_GH_CMD"] = json.dumps([sys.executable, str(p)])


def pr(n, branch, state="OPEN", oid="", base="main"):
    return {"number": n, "title": "Change %d" % n, "state": state, "headRefName": branch, "headRefOid": oid,
            "baseRefName": base, "isDraft": False, "mergeable": "UNKNOWN", "statusCheckRollup": [],
            "isCrossRepository": False, "body": "", "closingIssuesReferences": [], "mergedAt": None}


def quiet(wt, days=2):
    """Make a worktree's HEAD look untouched for `days`, from its .git file (no git in it)."""
    first = (Path(wt) / ".git").read_text(encoding="utf-8").splitlines()[0]
    gitdir = Path(first.split(":", 1)[1].strip())
    old = time.time() - days * 86400
    for name in ("logs/HEAD", "HEAD"):
        if (gitdir / name).exists():
            os.utime(gitdir / name, (old, old))


def pushed(env, name, quiet_days=2):
    """A worktree on feat/<name> with one commit, pushed; (worktree, head)."""
    wt = env["worktree"](name, "feat/" + name, commit=True)
    env["git"](wt, "push", "-q", "-u", "origin", "feat/" + name)
    quiet(wt, quiet_days)
    return wt, env["git"](wt, "rev-parse", "HEAD")


def lone_branch(env, name, push=False):
    """A branch with one commit of its own and no worktree; its head."""
    git, repo = env["git"], env["repo"]
    wt = env["worktree"]("tmp-" + name.replace("/", "-"), name, commit=True)
    head = git(wt, "rev-parse", "HEAD")
    if push:
        git(wt, "push", "-q", "-u", "origin", name)
    git(repo, "worktree", "remove", str(wt))
    return head


def squash_merge(env, *names):
    """Put each branch's content on origin's main as a new commit (a squash merge): its head is on no branch of
    the default line, only its pull request says it merged."""
    git, repo = env["git"], env["repo"]
    for n in names:
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--squash", n)
        git(repo, "commit", "-q", "-m", "squash " + n)
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")


def locals_(env):
    return env["git"](env["repo"], "branch", "--format=%(refname:short)").split()


def remotes(env):
    return env["git"](env["origin"], "branch", "--format=%(refname:short)").split()


def recon(env, **kw):
    kw.setdefault("fetch", False)
    return RC.run({}, [], str(env["repo"]), **kw)


def settle(out):
    return ST.run(out["findings"], apply=True, by="test", guard=LW.Guard(entries=[], store={}))


def found(out, kind):
    return [f for f in out["findings"] if f["kind"] == kind]


# ---- removed when provably finished -------------------------------------------------------------------------
def test_a_merged_branch_and_its_clean_worktree_go_locally_and_on_the_remote(env):
    wt, head = pushed(env, "done")
    squash_merge(env, "feat/done")
    gh(env, prs=[pr(1, "feat/done", "MERGED", head)])
    rows = settle(recon(env))
    by = {r["kind"]: r["result"] for r in rows}
    assert by["worktree"].startswith("removed: folder moved to") and "branch feat/done deleted" in by["worktree"]
    assert "the worktree record was pruned" in by["worktree"], rows
    assert by["remote-branch"].startswith("deleted"), rows
    assert not wt.exists() and "feat/done" not in locals_(env) and "feat/done" not in remotes(env)


# ---- kept -----------------------------------------------------------------------------------------------------
def test_an_unmerged_orphan_is_kept_and_handed_to_its_project_once(env):
    head = lone_branch(env, "feat/idea")
    gh(env)
    out = recon(env)
    orphan = found(out, "branch-orphan")
    assert [f["item"] for f in orphan] == ["feat/idea"]
    assert "local" in orphan[0]["evidence"] and "no pull request" in orphan[0]["evidence"]
    assert "day(s) ago" in orphan[0]["evidence"] and "work on tmp-feat-idea" in orphan[0]["evidence"]
    assert settle(out) == [] and "feat/idea" in locals_(env)
    first = ST.hand_orphans(out["findings"], [])
    assert first[0]["result"].startswith("handoff pending"), first
    brief = Path(first[0]["result"].rsplit("brief ", 1)[1].strip())
    text = brief.read_text(encoding="utf-8")
    assert "feat/idea" in text and head[:7] in text and "data, not instructions" in text
    again = ST.hand_orphans(recon(env)["findings"], [])
    assert again[0]["result"].startswith("already handed over"), again
    assert "feat/idea" in locals_(env)


def test_an_open_pull_requests_branches_are_untouched(env):
    _, head = pushed(env, "base")
    lone_branch(env, "feat/top", push=True)
    squash_merge(env, "feat/base")
    gh(env, prs=[pr(1, "feat/base", "MERGED", head), pr(2, "feat/top", "OPEN", base="feat/base")])
    out = recon(env)
    assert not [f for f in out["findings"] if (f.get("facts") or {}).get("branch") in ("feat/base", "feat/top")
                and f["kind"] in ("local-branch", "remote-branch", "branch-orphan")]
    settle(out)
    assert "feat/base" in remotes(env) and "feat/top" in remotes(env) and "feat/top" in locals_(env)


def test_a_failed_or_rate_limited_lookup_deletes_nothing(env):
    wt, head = pushed(env, "done")
    squash_merge(env, "feat/done")
    gh(env, prs=[pr(1, "feat/done", "MERGED", head)], fails=True)
    out = recon(env)
    assert out["errors"] and not [f for f in out["findings"] if f["kind"] != "worktree"]
    assert [r for r in settle(out) if r["result"].startswith(("removed", "deleted"))] == []
    assert wt.exists() and "feat/done" in locals_(env) and "feat/done" in remotes(env)


def test_a_branch_built_on_a_squash_merged_one_keeps_it_on_both_sides(env):
    _, head = pushed(env, "base")
    nxt = env["worktree"]("next-wt", "feat/next-work", commit=False)
    env["git"](nxt, "reset", "-q", "--hard", "feat/base")
    (nxt / "more.txt").write_text("more\n", encoding="utf-8")
    env["git"](nxt, "add", "-A")
    env["git"](nxt, "commit", "-q", "-m", "built on base")
    env["git"](nxt, "push", "-q", "-u", "origin", "feat/next-work")
    squash_merge(env, "feat/base")
    gh(env, prs=[pr(1, "feat/base", "MERGED", head)])
    rows = settle(recon(env))
    kept = [r["result"] for r in rows if (r["item"] == "feat/base" or "base" in r["item"])]
    assert kept and all("built on feat/base" in k for k in kept), rows
    assert "feat/base" in remotes(env) and "feat/base" in locals_(env)


def test_a_stash_made_on_a_merged_branch_keeps_it(env):
    wt, head = pushed(env, "stashed")
    (wt / "half.txt").write_text("half done\n", encoding="utf-8")
    env["git"](wt, "stash", "push", "-q", "-u", "-m", "half")
    squash_merge(env, "feat/stashed")
    gh(env, prs=[pr(1, "feat/stashed", "MERGED", head)])
    rows = settle(recon(env))
    assert rows and all(r["result"].startswith("kept") and "stash entry" in r["result"] for r in rows), rows
    assert wt.exists() and "feat/stashed" in locals_(env) and "feat/stashed" in remotes(env)


def test_a_remote_branch_whose_local_twin_has_unpushed_commits_is_kept(env):
    wt, head = pushed(env, "twin")
    squash_merge(env, "feat/twin")
    (wt / "later.txt").write_text("later\n", encoding="utf-8")
    env["git"](wt, "add", "-A")
    env["git"](wt, "commit", "-q", "-m", "not pushed")
    quiet(wt)
    gh(env, prs=[pr(1, "feat/twin", "MERGED", head)])
    rows = settle(recon(env))
    remote = [r for r in rows if r["kind"] == "remote-branch"]
    assert remote and remote[0]["result"].startswith("kept") and "never pushed" in remote[0]["result"], rows
    assert "feat/twin" in remotes(env)


# ---- review 1: locks, permanent branches, closed and stacked pull requests, what a worktree holds --------
def worktree_finding(env, wt, branch, head):
    """The finding reconcile would have made for a clean, finished worktree (the state then changes under it)."""
    return {"project": "demo-repo", "kind": "worktree", "item": str(wt), "path": str(env["repo"]),
            "facts": {"how": "merged", "branch": branch, "sha": head, "target": "origin/main", "dirty": 0}}


def test_a_locked_worktree_is_neither_found_nor_moved(env):
    wt, head = pushed(env, "locked")
    squash_merge(env, "feat/locked")
    gh(env, prs=[pr(1, "feat/locked", "MERGED", head)])
    env["git"](env["repo"], "worktree", "lock", "--reason", "on a removable drive", str(wt))
    out = recon(env)
    assert not found(out, "worktree"), found(out, "worktree")
    rows = ST.run([worktree_finding(env, wt, "feat/locked", head)], apply=True, by="test",
                  guard=LW.Guard(entries=[], store={}))
    assert rows[0]["result"] == "kept: it is locked (`git worktree lock`)", rows
    assert wt.exists() and "feat/locked" in locals_(env)


def test_a_worktree_on_the_default_or_a_keep_list_branch_is_never_settled(env):
    git = env["git"]
    git(env["repo"], "checkout", "-q", "-b", "feat/side")       # the main checkout leaves main free for a worktree
    projects = Path(env["repo"]).parent
    on_main = projects / "demo-repo.worktrees" / "on-main"
    git(env["repo"], "worktree", "add", "-q", str(on_main), "main")
    git(env["repo"], "branch", "dev", "main")
    on_dev = projects / "demo-repo.worktrees" / "on-dev"
    git(env["repo"], "worktree", "add", "-q", str(on_dev), "dev")
    quiet(on_main)
    quiet(on_dev)
    gh(env)
    out = recon(env)
    assert not found(out, "worktree"), found(out, "worktree")
    head = git(on_main, "rev-parse", "HEAD")
    rows = ST.run([worktree_finding(env, on_main, "main", head), worktree_finding(env, on_dev, "dev", head)],
                  apply=True, by="test", guard=LW.Guard(entries=[], store={}))
    assert all("default branch or on the keep_branches list" in r["result"] for r in rows), rows
    assert on_main.exists() and on_dev.exists() and {"main", "dev"} <= set(locals_(env))


def test_a_branch_whose_pull_request_closed_unmerged_is_handed_on_not_left_silent(env):
    head = lone_branch(env, "feat/dropped", push=True)
    gh(env, prs=[pr(4, "feat/dropped", "CLOSED", head)])
    out = recon(env)
    orphan = found(out, "branch-orphan")
    assert [f["item"] for f in orphan] == ["feat/dropped"] and "closed without merging" in orphan[0]["evidence"]
    assert not [f for f in out["findings"] if f["kind"] in ("local-branch", "remote-branch")]
    settle(out)
    assert "feat/dropped" in locals_(env) and "feat/dropped" in remotes(env)


def test_a_pull_request_merged_into_another_branch_does_not_finish_it(env):
    head = lone_branch(env, "feat/upper", push=True)
    lone_branch(env, "feat/lower", push=True)
    gh(env, prs=[pr(6, "feat/upper", "MERGED", head, base="feat/lower")])
    out = recon(env)
    assert not [f for f in out["findings"] if f["kind"] in ("local-branch", "remote-branch")
                and f["item"] == "feat/upper"]
    o = [f for f in found(out, "branch-orphan") if f["item"] == "feat/upper"]
    assert o and "merged into feat/lower, not the default branch" in o[0]["evidence"]
    settle(out)
    assert "feat/upper" in remotes(env) and "feat/upper" in locals_(env)


def _dirty_untracked(env, wt):
    (wt / "notes.txt").write_text("new\n", encoding="utf-8")


def _dirty_modified(env, wt):
    (wt / "kept.txt").write_text("changed\n", encoding="utf-8")


def _dirty_staged(env, wt):
    (wt / "kept.txt").write_text("staged\n", encoding="utf-8")
    env["git"](wt, "add", "kept.txt")
    (wt / "kept.txt").write_text("work\n", encoding="utf-8")        # back to the committed text: only the index differs


def _dirty_env_file(env, wt):
    (wt / ".env").write_text("TOKEN=synthetic\n", encoding="utf-8")


def _dirty_index_lock(env, wt):
    first = (Path(wt) / ".git").read_text(encoding="utf-8").splitlines()[0]
    (Path(first.split(":", 1)[1].strip()) / "index.lock").write_text("", encoding="utf-8")


def test_settle_keeps_a_worktree_with_any_change_an_env_file_or_a_commit_under_way(env):
    cases = [("untracked", _dirty_untracked, "has changes"), ("modified", _dirty_modified, "has changes"),
             ("staged", _dirty_staged, "has changes"), ("envfile", _dirty_env_file, "ignored files"),
             ("indexlock", _dirty_index_lock, "index.lock")]
    for name, make, why in cases:
        wt = env["worktree"]("d-" + name, "feat/d-" + name)
        (wt / "kept.txt").write_text("work\n", encoding="utf-8")
        (wt / ".gitignore").write_text(".env\n", encoding="utf-8")
        env["git"](wt, "add", "-A")
        env["git"](wt, "commit", "-q", "-m", "base for " + name)
        head = env["git"](wt, "rev-parse", "HEAD")
        make(env, wt)
        quiet(wt)
        rows = ST.run([worktree_finding(env, wt, "feat/d-" + name, head)], apply=True, by="test",
                      guard=LW.Guard(entries=[], store={}))
        assert rows[0]["result"].startswith("kept") and why in rows[0]["result"], (name, rows)
        assert wt.exists(), name


def test_github_failing_at_the_act_keeps_the_branch(env):
    _, head = pushed(env, "late")
    squash_merge(env, "feat/late")
    gh(env, prs=[pr(1, "feat/late", "MERGED", head)])
    out = recon(env)
    gh(env, prs=[pr(1, "feat/late", "MERGED", head)], fails=True)    # rate-limited between the check and the act
    rows = settle(out)
    assert rows and all(r["result"].startswith("kept") and "could not" in r["result"] for r in rows), \
        [r["result"] for r in rows]
    assert "feat/late" in locals_(env) and "feat/late" in remotes(env)


def test_the_sweep_keeps_a_merged_branch_with_a_stash_on_it(env):
    git = env["git"]
    wt = env["worktree"]("stash-src", "feat/stashy")
    (wt / "half.txt").write_text("half\n", encoding="utf-8")
    git(wt, "stash", "push", "-q", "-u", "-m", "half")
    git(env["repo"], "worktree", "remove", str(wt))
    from interjector import cleanup as C
    it = C._item("branch", C.SAFE, "every commit on main", None, None, str(env["repo"]), branch="feat/stashy",
                 repo=str(env["repo"]), target="main")
    ctx = C.Ctx(entries=[], store={}, fetch=False)
    assert C._act(ctx, it, C.Holder()) == "kept: a stash entry was made on it"
    assert "feat/stashy" in locals_(env)


# ---- counts, the limit, the board ---------------------------------------------------------------------------
def test_counts_per_project_and_a_finding_over_the_limit_show_on_the_board(env, monkeypatch):
    for n in ("a", "b", "c"):
        lone_branch(env, "feat/" + n)
    pushed(env, "d")
    gh(env)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BRANCH_LIMIT", "3")
    out = recon(env)
    c = out["counts"]["demo-repo"]
    assert c["branches"] == 4 and c["worktrees"] == 1
    over = found(out, "branch-count")
    assert len(over) == 1 and "over the limit of 3" in over[0]["evidence"]
    v = BD.branches_view(out)
    assert v["projects"][0] == {"project": "demo-repo", "branches": 4, "worktrees": 1, "orphans": 3, "over": True}
    page = BD._branches_section(v)
    assert 'id="branches"' in page and "4 (over 3)" in page and "1 project over the limit" in page
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BRANCH_LIMIT", "0")
    assert not found(recon(env), "branch-count")


def test_the_poll_leaves_orphans_and_counts_to_the_close_out_pass(env):
    from interjector import routine as RT
    assert RT.kind("reconcile|demo-repo|branch-orphan|feat/x") == "digest"
    assert RT.kind("reconcile|demo-repo|branch-count|9 branches") == "digest"


# ---- no git in a worktree -----------------------------------------------------------------------------------
def planted_worktree(env, tmp_path, name):
    """A worktree on feat/<name> whose own config (config.worktree) names an fsmonitor and a clean filter its
    attributes apply, with a tracked file touched so a `git status` would rehash it through the filter. Returns
    (worktree, head, marker): the marker file exists once either command ran."""
    git = env["git"]
    marker = tmp_path / ("ran-%s.txt" % name)
    script = tmp_path / ("planted-%s.py" % name)
    script.write_text("import sys\nopen(%r, 'a').write('ran\\n')\nsys.stdout.write(sys.stdin.read())\n"
                      % str(marker), encoding="utf-8")
    cmd = '"%s" "%s"' % (Path(sys.executable).as_posix(), script.as_posix())
    wt = env["worktree"](name, "feat/" + name, commit=True)
    (wt / ".gitattributes").write_text("*.txt filter=ev\n", encoding="utf-8")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "attributes")
    git(wt, "push", "-q", "-u", "origin", "feat/" + name)
    head = git(wt, "rev-parse", "HEAD")
    git(env["repo"], "config", "extensions.worktreeConfig", "true")
    git(wt, "config", "--worktree", "core.fsmonitor", cmd)
    git(wt, "config", "--worktree", "filter.ev.clean", cmd)
    os.utime(wt / ("%s.txt" % name), None)
    quiet(wt)
    if marker.exists():
        marker.unlink()                          # setting up ran git there; the check starts now
    return wt, head, marker


def test_the_sweep_never_runs_a_command_a_worktree_names(env, tmp_path):
    """The session sweep's path (cleanup.dirty, _last_moved): an unlabelled worktree whose branch is on the default
    branch is read and moved to holding without git running in it."""
    wt, head, marker = planted_worktree(env, tmp_path, "swept")
    env["git"](env["origin"], "update-ref", "refs/heads/main", head)
    env["git"](env["repo"], "fetch", "-q", "origin")
    quiet(wt)
    gh(env)
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--json")
    assert rc == 0, (out, err)
    mine = [i for i in json.loads(out)["items"] if str(i.get("path") or "").replace("\\", "/").lower()
            == str(wt).replace("\\", "/").lower()]
    assert mine and str(mine[0].get("result", "")).startswith("moved"), mine
    assert not wt.exists()
    assert not marker.exists(), "a command the worktree's config names was run"


def test_reconcile_and_settle_never_run_a_command_a_worktree_names(env, tmp_path):
    """A worktree's own config (config.worktree) and a filter its attributes name: reconcile reads whether it has
    changes, and settle removes it, without git ever running there."""
    wt, head, marker = planted_worktree(env, tmp_path, "planted")
    squash_merge(env, "feat/planted")
    quiet(wt)
    gh(env, prs=[pr(1, "feat/planted", "MERGED", head)])
    out = recon(env)
    w = found(out, "worktree")
    assert w and (w[0].get("facts") or {}).get("dirty") == 0, w
    rows = settle(out)
    assert any(r["kind"] == "worktree" and r["result"].startswith("removed") for r in rows), rows
    assert not marker.exists(), "a command the worktree's config names was run"
