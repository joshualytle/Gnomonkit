"""`dispatch.py merge <pr>`: the stacked-PR check, the repository's merge method, the remote branch deleted,
the local branch and its clean worktree removed, the merge recorded for the sub, and open items the pull
request names but did not close.

Synthetic data only: the throwaway repositories and fake `claude` of test_session_cleanup, and a fake `gh`
here that reads one pull request from a JSON file and records each call.
"""
import json
import os
import subprocess
import sys
import time

from test_session_cleanup import NO_WINDOW, SCRIPT, bg, branches, env, rec, sid  # noqa: F401 - env is a fixture

FAKE_GH = r'''import json, os, subprocess, sys
state = os.environ["FAKE_CLAUDE_STATE"]
args = sys.argv[1:]
path = os.path.join(state, "merge.json")
data = json.load(open(path, encoding="utf-8"))
with open(os.path.join(state, "gh-calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\n")
def out(x):
    sys.stdout.write(json.dumps(x))
    sys.exit(0)
if args[:2] == ["pr", "list"] and "--head" in args:
    out([])                                  # no open pull request comes from the branch being cleaned up
if args[:2] == ["pr", "list"]:
    out([{"number": n} for n in data.get("stacked", {}).get(args[args.index("--base") + 1], [])])
if args[:2] == ["pr", "view"]:
    fields = args[args.index("--json") + 1].split(",")
    pr = data["pr"]
    out({k: pr.get(k) for k in fields} if len(fields) > 1 else {fields[0]: pr.get(fields[0])})
if args[:2] == ["repo", "view"]:
    out(data["repo"])
if args[:2] == ["issue", "view"]:
    st = data.get("issues", {}).get(args[2])
    if st is None:
        sys.exit(1)
    out({"state": st, "title": "an item"})
if args[:2] == ["pr", "merge"]:
    pr = data["pr"]
    origin = data["origin"]
    subprocess.run(["git", "-C", origin, "update-ref", "refs/heads/main", pr["headRefOid"]], check=True)
    if "--delete-branch" in args:
        subprocess.run(["git", "-C", origin, "branch", "-D", pr["headRefName"]], check=True,
                       capture_output=True)
    pr["state"] = "MERGED"
    json.dump(data, open(path, "w", encoding="utf-8"))
    sys.exit(0)
sys.exit(3)
'''
URL = "https://example.invalid/example-org/demo-repo/pull/9"


def setup(env, branch="feat/job-1", dirty=False, state="OPEN", body="Part of #5. Closes #6.", repo_methods=None,
          stacked=None):
    wt = env["worktree"]("job-1", branch, commit=True, dirty=dirty, label=sid(1))
    env["git"](wt, "push", "-q", "-u", "origin", branch)
    oid = env["git"](wt, "rev-parse", "HEAD")
    gh = env["tmp"] / "bin" / "fake_gh_merge.py"
    gh.write_text(FAKE_GH, encoding="utf-8")
    data = {"origin": str(env["origin"]), "stacked": stacked or {},
            "repo": repo_methods or {"rebaseMergeAllowed": True, "squashMergeAllowed": False,
                                     "mergeCommitAllowed": False},
            "issues": {"5": "OPEN", "6": "OPEN"},
            "pr": {"number": 9, "url": URL, "state": state, "headRefName": branch, "headRefOid": oid,
                   "baseRefName": "main", "isCrossRepository": False, "title": "Fix the totals", "body": body,
                   "closingIssuesReferences": [{"number": 6}]}}
    (env["tmp"] / "state" / "merge.json").write_text(json.dumps(data), encoding="utf-8")
    env["roles"]({"bg01": rec("sub", env["repo"], 1, pr=URL)})
    env["agents"]([bg(1, env["repo"])])
    return wt, gh


def merge(env, gh, *args):
    e = dict(os.environ, GNOMONKIT_GH_CMD=json.dumps([sys.executable, str(gh)]))
    r = subprocess.run([sys.executable, str(SCRIPT), "merge", *args], capture_output=True, text=True, env=e,
                       encoding="utf-8", cwd=str(env["repo"]), creationflags=NO_WINDOW)
    return r.returncode, r.stdout, r.stderr


def gh_calls(env):
    p = env["tmp"] / "state" / "gh-calls.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def remote_branches(env):
    return env["git"](env["origin"], "branch", "--format=%(refname:short)").split()


def test_merge_merges_and_removes_the_branch_worktree_and_remote_branch(env):
    wt, gh = setup(env)
    rc, out, err = merge(env, gh, "9")
    assert rc == 0, (out, err)
    [m] = [c for c in gh_calls(env) if c[:2] == ["pr", "merge"]]
    assert "--rebase" in m and "--delete-branch" in m and m[m.index("--repo") + 1] == "example-org/demo-repo"
    assert "feat/job-1" not in remote_branches(env)
    assert not wt.exists() and "feat/job-1" not in branches(env)
    assert env["roles"]()["bg01"].get("merged")
    assert "#5 is still open" in out and "#6" not in out          # #6 is closed by the merge itself


def test_merge_refuses_while_pull_requests_are_stacked_on_it(env):
    wt, gh = setup(env, stacked={"feat/job-1": [11]})
    rc, _, err = merge(env, gh, "9")
    assert rc == 2 and "gh pr edit <n> --base main" in err
    assert not [c for c in gh_calls(env) if c[:2] == ["pr", "merge"]]
    assert wt.exists() and "feat/job-1" in remote_branches(env)


def test_merge_asks_for_a_method_when_the_repository_allows_several(env):
    _, gh = setup(env, repo_methods={"rebaseMergeAllowed": True, "squashMergeAllowed": True,
                                     "mergeCommitAllowed": False})
    rc, _, err = merge(env, gh, "9")
    assert rc == 2 and "--method" in err
    rc, out, err = merge(env, gh, "9", "--method", "squash")
    assert rc == 0, (out, err)
    assert "--squash" in [c for c in gh_calls(env) if c[:2] == ["pr", "merge"]][0]


def test_merge_of_an_already_merged_pr_clears_what_is_left(env):
    wt, gh = setup(env, state="MERGED")         # merged elsewhere, as a squash: its commit is not on main
    rc, out, err = merge(env, gh, "9")
    assert rc == 0, (out, err)
    assert not [c for c in gh_calls(env) if c[:2] == ["pr", "merge"]]
    assert not wt.exists() and "feat/job-1" not in branches(env)  # the tip is the commit the PR merged
    assert "feat/job-1" not in remote_branches(env)


def test_merge_keeps_a_worktree_with_uncommitted_changes(env):
    wt, gh = setup(env, dirty=True)
    rc, out, err = merge(env, gh, "9")
    assert rc == 0, (out, err)
    assert wt.exists() and "uncommitted" in out and "feat/job-1" in branches(env)


def test_merge_is_a_priority_call_in_the_shared_github_pace(env, monkeypatch):
    # The pace is on and empty, and GNOMONKIT_GH_PACE_MAX_WAIT=0 lets a routine call wait not at all: only
    # a priority call gets through. (Each priority call waits about 0.1 s of real time.)
    wt, gh = setup(env)
    home = os.environ["GNOMONKIT_HOME"]
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, "gh-pace.json"), "w", encoding="utf-8") as fh:
        json.dump({"tokens": 0.0, "at": time.time()}, fh)
    for k, v in {"GNOMONKIT_GH_PACE": "on", "GNOMONKIT_GH_PACE_PER_MINUTE": "600", "GNOMONKIT_GH_PACE_BURST": "1",
                 "GNOMONKIT_GH_PACE_MAX_WAIT": "0", "GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT": "30"}.items():
        monkeypatch.setenv(k, v)
    rc, out, err = merge(env, gh, "9")
    assert rc == 0, (out, err)
    assert [c for c in gh_calls(env) if c[:2] == ["pr", "list"]]      # the stacked-PR check ran, as priority
    assert [c for c in gh_calls(env) if c[:2] == ["pr", "merge"]]
    assert "GNOMONKIT_GH_PACE" not in err                 # nothing was refused


def test_merge_reads_the_pull_request_as_priority_and_the_named_items_as_routine(monkeypatch, tmp_path):
    import importlib.util
    import types
    spec = importlib.util.spec_from_file_location("dispatch_merge_pace_under_test", SCRIPT)
    D = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_merge_pace_under_test"] = D
    spec.loader.exec_module(D)
    seen = []

    def fake_gh(args, cwd=None, timeout=None, priority=False, cache=False):
        seen.append((args[0], args[1], priority))
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"number": 9, "url": URL, "state": "MERGED", "headRefName": "feat/x",
                                  "isCrossRepository": True, "title": "t", "body": "Part of #5.",
                                  "closingIssuesReferences": []}), ""
        return 0, json.dumps({"state": "OPEN", "title": "an item"}), ""
    monkeypatch.setattr(D.R, "gh", fake_gh)
    monkeypatch.setattr(D.R, "load", lambda: {})
    monkeypatch.chdir(tmp_path)
    assert D.cmd_merge(types.SimpleNamespace(pr="9", method=None, dry_run=False)) == 0
    assert seen == [("pr", "view", True), ("issue", "view", False)]   # the note after the merge yields


def test_every_read_an_open_merge_rests_on_is_a_priority_call(monkeypatch, tmp_path):
    # #903: the stacked-PR check (`gh pr list --base <head>`) was a routine read, so an empty pace refused
    # it and the merge refused itself. Every GitHub read before the merge itself now takes its priority.
    import importlib.util
    import types
    spec = importlib.util.spec_from_file_location("dispatch_merge_pace_open_under_test", SCRIPT)
    D = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_merge_pace_open_under_test"] = D
    spec.loader.exec_module(D)
    seen = []

    def fake_gh(args, cwd=None, timeout=None, priority=False, cache=False):
        seen.append((args[0], args[1], priority))
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"number": 9, "url": URL, "state": "OPEN", "headRefName": "feat/x",
                                  "baseRefName": "main", "isCrossRepository": True, "title": "t", "body": "",
                                  "closingIssuesReferences": []}), ""
        if args[:2] == ["pr", "list"]:
            return 0, "[]", ""
        if args[:2] == ["repo", "view"]:
            return 0, json.dumps({"rebaseMergeAllowed": True, "squashMergeAllowed": False,
                                  "mergeCommitAllowed": False}), ""
        return 1, "", "unexpected call"
    monkeypatch.setattr(D.R, "gh", fake_gh)
    monkeypatch.setattr(D.R, "load", lambda: {})
    monkeypatch.chdir(tmp_path)
    assert D.cmd_merge(types.SimpleNamespace(pr="9", method=None, dry_run=True)) == 0
    assert ("pr", "list", True) in seen
    assert all(p for _a, _b, p in seen), seen
