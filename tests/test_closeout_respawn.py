"""Every replaced or ended session is closed out: handoff --retire, --replace, resumes, subs that end without
`done`, superseded primaries, the tick's close-out pass, the Claude app entries left behind, and the branches and
worktrees `reconcile` finds safe.

Synthetic data only, on the fixtures of test_session_cleanup: throwaway repositories, made-up session ids and a
fake `claude` that records every call (`rm` included). Nothing here can reach a real session or GitHub.
"""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_session_cleanup as T
from test_session_cleanup import bg, env, gone, rec, sid  # noqa: F401  (env is the shared fixture)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import poll as TK  # noqa: E402

OLD = "2026-01-02T00:00:00Z"
NEWER = "2026-01-05T00:00:00Z"
FAKE_WITH_RM = T.FAKE_CLAUDE.replace('elif args[:1] == ["stop"]:', 'elif args[:1] in (["stop"], ["rm"]):')


@pytest.fixture
def rm_claude(monkeypatch):
    monkeypatch.setattr(T, "FAKE_CLAUDE", FAKE_WITH_RM)


@pytest.fixture
def quick(env, monkeypatch):
    """The machine started long ago (revive has had its turn) and no grace after a session ends: the rules that
    judge a session ended act at once. The tests of the waits leave this out."""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOOT_TIME", "1000")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ORPHAN_GRACE_MINUTES", "0")


@pytest.fixture
def old_boot(env, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOOT_TIME", "1000")


def rms(env):
    return [c for c in env["calls"]() if c[:1] == ["rm"]]


def dispatch_module():
    spec = importlib.util.spec_from_file_location("dispatch_closeout_under_test", T.SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_closeout_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def tick(env, *extra):
    rc, out, err = env["run"]("tick-closeout", "--json", *extra)
    assert rc in (0, 1), (out, err)
    return json.loads(out)


# ---- path 4: a sub that ends without `done` ---------------------------------------------------------------------

def test_an_ended_sub_is_kept_until_its_work_is_handed_on_then_archived(rm_claude, env, quick):
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})          # no done, no pull request: it just ended
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all", "--no-fetch")
    assert rc == 0 and rms(env) == []
    assert "not handed on yet" in out
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert env["roles"]()["bg01"].get("closed")                 # the handoff stamps an end time
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg01"]] and "ended without `done`" in out


def test_an_ended_sub_with_unmerged_work_is_kept_until_handed_on(rm_claude, env, quick):
    wt = env["worktree"]("job", "feat/job", commit=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([gone(1, wt)])
    env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rms(env) == []
    env["run"]("sweep", "--apply", "--no-fetch")
    assert wt.is_dir()                                          # unmerged work is never removed
    env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rms(env) == [["rm", "bg01"]]                         # its work is the primary's now


def test_an_ended_sub_in_a_paused_project_is_left(rm_claude, env, quick):
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([gone(1, env["repo"])])
    env["run"]("sweep", "--apply", "--no-fetch")
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all", "--no-fetch",
                            GNOMONKIT_DISPATCH_PAUSED_PROJECTS="demo-repo")
    assert rc == 0 and rms(env) == [] and "paused" in out


# ---- path 5: a superseded primary --------------------------------------------------------------------------------

def test_an_older_primary_nothing_retired_is_superseded_and_the_newest_is_kept(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD),
                  "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([gone(1, r), gone(2, r)])                     # neither has a process
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg01"]]
    assert "superseded by the newer primary" in out and "newest primary" in out
    got = env["roles"]()["bg01"]
    assert got["retired_by"] == "superseded" and got["archived"]


def test_a_superseded_primary_with_a_process_is_kept(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD), "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([bg(1, r), gone(2, r)])
    env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rms(env) == []


def test_a_retired_or_gone_newer_primary_supersedes_nothing(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD),
                  "bg02": rec("primary", r, 2, started=NEWER, retired=NEWER),       # retired since
                  "bg03": rec("primary", r, 3, started="2026-01-06T00:00:00Z")})    # not in the list any more
    env["agents"]([gone(1, r), gone(2, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all", "--no-fetch")
    assert rc == 0, out
    assert ["rm", "bg01"] not in rms(env)                   # the project keeps the only primary that can stand


# ---- a retired primary's leftover worktrees no longer keep it for ever ------------------------------------------

def test_a_retired_primary_whose_worktree_is_clean_and_merged_is_settled_then_archived(rm_claude, env, quick):
    r = env["repo"]
    wt = env["worktree"]("prim-done", "feat/prim-done", label=sid(1))          # clean, every commit on main
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD, retired=OLD, retired_by="handoff"),
                  "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([gone(1, r), bg(2, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--all", "--no-fetch")
    assert rc == 0 and "belongs to a primary" not in out
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert not wt.exists()                                                     # moved to holding, restorable
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rc == 0 and rms(env) == [["rm", "bg01"]] and "retired by a handoff" in out


def test_a_retired_primary_with_unfinished_work_keeps_it_and_hands_it_on(rm_claude, env, quick):
    r = env["repo"]
    wt = env["worktree"]("prim-wip", "feat/prim-wip", commit=True, dirty=True, label=sid(1))
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD, retired=OLD, retired_by="handoff"),
                  "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([gone(1, r), bg(2, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--all", "--no-fetch")
    assert rc == 0 and rms(env) == [] and "unfinished work remains" in out
    assert "belongs to a primary" not in out
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert wt.is_dir() and (wt / "scratch-note.txt").exists()                 # unfinished work is never removed
    assert any(v.get("kind") == "worktree" for v in env["ledger"]().values())  # handed to the primary
    env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rms(env) == [["rm", "bg01"]] and wt.is_dir()


def test_a_running_retired_primary_and_the_current_primary_keep_their_worktrees(rm_claude, env, quick):
    r = env["repo"]
    w1 = env["worktree"]("old-prim", "feat/old-prim", label=sid(1))
    w2 = env["worktree"]("cur-prim", "feat/cur-prim", label=sid(2))
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD, retired=OLD, retired_by="handoff"),
                  "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([bg(1, r), bg(2, r)])                                        # the retired one still runs
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert w1.is_dir() and w2.is_dir() and out.count("belongs to a primary") == 2


def test_a_superseded_primary_with_a_clean_merged_worktree_is_archived(rm_claude, env, quick):
    r = env["repo"]
    env["worktree"]("sup-done", "feat/sup-done", label=sid(1))
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD), "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([gone(1, r), bg(2, r)])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rc == 0, out
    assert rms(env) == [["rm", "bg01"]] and "superseded" in out


# ---- the waits: revive's turn after a start of the machine, and the grace after a session ends -----------------

def test_nothing_ended_is_removed_before_revive_has_had_its_turn(rm_claude, env, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOOT_TIME", str(time.time() - 120))   # started two minutes ago
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ORPHAN_GRACE_MINUTES", "0")
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1),                                       # may be resumed by revive
                  "bg02": rec("sub", r, 2, done=OLD, stopped=OLD)})               # finished: goes anyway
    env["agents"]([gone(1, r), gone(2, r)])
    out = tick(env)
    assert rms(env) == [["rm", "bg02"]]
    assert out["sweep_skipped"] and "revive" in out["hold"]
    assert env["ledger"]() == {}                                                  # its task was not handed on


def test_an_ended_sub_waits_the_grace_after_its_handoff(rm_claude, env, old_boot):
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})
    env["agents"]([gone(1, env["repo"])])
    out = tick(env)                                                               # hands it on: closed just now
    assert out["handed"] == 1 and rms(env) == []
    assert out["kept"].get("ended") == 1                                          # "ended, but active 0 min ago"
    assert out["ended"] == []                                                     # waiting is not stuck


def test_close_out_now_removes_nothing_when_cleanup_is_off(rm_claude, env, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_CLEANUP", "off")
    env["roles"]({"bg01": rec("primary", env["repo"], 1, retired=OLD)})
    env["agents"]([gone(1, env["repo"])])
    D = dispatch_module()
    rows = D.close_out_now(["bg01"], "retired")
    assert rms(env) == [] and "dispatch.cleanup is off" in rows[0]["reason"]


# ---- paths 1 and 2: a handoff's --retire and --replace mark what they stop -------------------------------------

@pytest.mark.parametrize("by,retired_by", [("retire", "handoff"), ("replace", "replace")])
def test_a_primary_stopped_by_retire_or_replace_is_retired_and_closed_out_at_once(rm_claude, env, by, retired_by):
    r = env["repo"]
    env["roles"]({"bg01": rec("primary", r, 1, started=OLD), "bg02": rec("primary", r, 2, started=NEWER)})
    env["agents"]([gone(1, r), bg(2, r)])
    D = dispatch_module()
    entries, _ = D.B.fetch_agents()
    D._mark_stopped(entries, "bg01", by)
    got = env["roles"]()["bg01"]
    assert got["retired_by"] == retired_by and got["stopped_by"] == by
    rows = D.close_out_now(["bg01"], by)
    assert [r_["result"] for r_ in rows] == ["archived"]
    assert rms(env) == [["rm", "bg01"]]
    assert "removed from the session list" in D.closed_out_line(rows)


def test_a_sub_replaced_by_replace_counts_as_finished(rm_claude, env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1, stopped=OLD, stopped_by="replace")})
    env["agents"]([gone(1, env["repo"])])
    rc, out, _ = env["run"]("archive", "--finished", "--apply", "--no-fetch")
    assert rc == 0 and rms(env) == [["rm", "bg01"]] and "replaced" in out


def test_close_out_now_leaves_a_session_whose_process_still_exits_for_the_tick(rm_claude, env):
    env["roles"]({"bg01": rec("primary", env["repo"], 1, retired=OLD)})
    env["agents"]([bg(1, env["repo"])])
    D = dispatch_module()
    rows = D.close_out_now(["bg01"], "retired")
    assert rms(env) == [] and rows[0]["action"] == "keep"
    assert "the tick's close-out pass retries" in D.closed_out_line(rows)


# ---- path 3: resumes leave no old rows ---------------------------------------------------------------------------

def test_every_row_a_twice_resumed_session_left_is_removed(rm_claude, env, quick):
    r = env["repo"]
    first, second = gone(1, r), gone(2, r)
    first["name"] = second["name"] = "s3"
    fork = bg(3, r)
    fork["name"] = "s3"
    env["roles"]({"bg03": rec("sub", r, 3, resumed_from=sid(2), resumed_ids=[sid(1)], remote=True,
                              title="demo-repo › job")})
    env["agents"]([first, second, fork])
    out = tick(env)
    assert sorted(rms(env)) == [["rm", "bg01"], ["rm", "bg02"]]
    assert out["twins"] == 2
    rc, txt, _ = env["run"]("app-entries", "--list")
    assert rc == 0 and txt.count("demo-repo › job") == 2     # each resume left an entry in the app


def test_resumed_history_keeps_every_id_once(env):
    sys.path.insert(0, str(T.IJ))
    from interjector import revive as RV
    assert RV.resumed_history({"resumed_from": "a"}, "b") == ["a", "b"]
    assert RV.resumed_history({"resumed_ids": ["a"], "resumed_from": "a"}, "b") == ["a", "b"]
    assert len(RV.resumed_history({"resumed_ids": [str(i) for i in range(40)]}, "x")) == RV.HISTORY_MAX


# ---- path 6: the tick ---------------------------------------------------------------------------------------------

def test_the_tick_hands_off_archives_and_reports_counts(rm_claude, env, quick):
    r = env["repo"]
    env["roles"]({"bg01": rec("sub", r, 1),                                     # ended without done
                  "bg02": rec("sub", r, 2, done=OLD, stopped=OLD),              # finished
                  "bg03": rec("primary", r, 3, started=NEWER)})                 # the newest primary
    env["agents"]([gone(1, r), gone(2, r), gone(3, r)])
    out = tick(env)
    assert out["applied"] and out["handed"] == 1
    assert sorted(rms(env)) == [["rm", "bg01"], ["rm", "bg02"]]
    assert out["removed"] == 2
    assert any("newest primary" in k for k in out["kept"])                    # kept, with why
    assert out["ended"] == []                       # kept on purpose: not counted as stuck, so no wake-up
    rc, txt, _ = env["run"]("tick-closeout")
    assert "close-out pass:" in txt and "kept:" in txt


def test_the_tick_reports_only_when_cleanup_is_off(rm_claude, env):
    env["roles"]({"bg02": rec("sub", env["repo"], 2, done=OLD, stopped=OLD)})
    env["agents"]([gone(2, env["repo"])])
    rc, txt, err = env["run"]("tick-closeout", "--json", GNOMONKIT_DISPATCH_CLEANUP="off")
    out = json.loads(txt)
    assert rms(env) == [] and not out["applied"] and "report only" in out["report_only"]
    assert out["would_remove"] == 1


def test_a_dry_run_changes_nothing(rm_claude, env):
    env["roles"]({"bg02": rec("sub", env["repo"], 2, done=OLD, stopped=OLD)})
    env["agents"]([gone(2, env["repo"])])
    out = tick(env, "--dry-run")
    assert rms(env) == [] and out["would_remove"] == 1


def test_zero_removed_while_ended_sessions_stay_is_a_finding_once():
    D = dispatch_module()
    out = {"removed": 0, "ended": [{"id": "bg01", "name": "s1", "reason": "not finished: it ended"}], "errors": []}
    found = D.tick_closeout_findings(out)
    assert len(found) == 1 and "0 removed while 1 ended" in found[0][1]
    assert D.tick_closeout_findings(out)[0][0] == found[0][0]                  # the same key every run
    assert D.tick_closeout_findings(dict(out, removed=1)) == []
    errs = D.tick_closeout_findings({"removed": 3, "ended": [], "errors": ["archive s1: error: x"]})
    assert errs and "failed a step" in errs[0][1]


def test_the_poll_wakes_on_a_close_out_finding_once(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    calls = []

    def closeout():
        calls.append(1)
        return [("closeout:stuck:abc", "close-out pass: 0 removed while 2 ended session(s) stay listed")]
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: None, closeout=closeout)
    state = {}
    first = t.poll(state)
    assert any("0 removed" in x for x in first)
    assert t.poll(state) == [] and len(calls) == 2                             # runs every poll, wakes once
    t2 = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: None, closeout=lambda: 1 / 0)
    assert t2.poll(state) == [] and "closeout:stuck:abc" in state["reported"]  # a failed pass keeps what it had


def test_the_health_timer_runs_the_pass_when_no_poll_has(rm_claude, env, quick):
    env["roles"]({"bg02": rec("sub", env["repo"], 2, done=OLD, stopped=OLD)})
    env["agents"]([gone(2, env["repo"])])
    rc, out, err = env["run"]("health-check", "--scheduled")
    assert rms(env) == [["rm", "bg02"]], (out, err)
    last = json.loads((env["home"] / "dispatch" / "closeout.json").read_text(encoding="utf-8"))
    assert last["by"] == "health-timer" and last["removed"] == 1
    env["agents"]([gone(2, env["repo"]), gone(4, env["repo"])])
    env["roles"](dict(env["roles"](), bg04=rec("sub", env["repo"], 4, done=OLD, stopped=OLD)))
    env["run"]("health-check", "--scheduled")
    assert len(rms(env)) == 1                                                  # a pass ran less than an hour ago


# ---- path 7: the Claude app entries ------------------------------------------------------------------------------

def test_an_archived_remote_control_session_names_its_app_entry_until_cleared(rm_claude, env):
    env["roles"]({"bg02": rec("sub", env["repo"], 2, done=OLD, stopped=OLD, remote=True, title="demo-repo › job"),
                  "bg05": rec("sub", env["repo"], 5, done=OLD, stopped=OLD)})       # no Remote Control
    env["agents"]([gone(2, env["repo"]), gone(5, env["repo"])])
    env["run"]("archive", "--finished", "--apply", "--no-fetch")
    rc, out, _ = env["run"]("list")
    assert rc == 0 and "Claude app: 1 offline entry is left" in out and "demo-repo › job" not in out   # a count only
    assert "Only a person can archive them" in out and "claude-code-on-the-web" in out
    rc, out, _ = env["run"]("app-entries")
    assert rc == 0 and "Claude app: 1 offline entry" in out and "demo-repo › job" not in out
    rc, out, _ = env["run"]("app-entries", "--list")
    assert rc == 0 and "demo-repo › job" in out and "Claude app: 1 offline entry" in out
    rc, out, _ = env["run"]("app-entries", "--cleared")
    assert "1 app entry marked archived" in out
    rc, out, _ = env["run"]("list")
    assert "Claude app:" not in out


# ---- path 8: reconcile's safe findings are settled by the tick ---------------------------------------------------

def _age(path, seconds):
    rc = subprocess.run(["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-dir"],
                        capture_output=True, text=True, creationflags=T.NO_WINDOW)
    gitdir = Path(rc.stdout.strip())
    old = time.time() - seconds
    for name in ("logs/HEAD", "HEAD"):
        p = gitdir / name
        if p.exists():
            os.utime(p, (old, old))


def test_the_tick_settles_a_clean_merged_worktree_and_branch_but_keeps_the_rest(rm_claude, env, quick):
    git, repo = env["git"], env["repo"]
    merged = env["worktree"]("merged", "feat/merged", commit=True)
    (merged / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(merged, "add", ".gitignore")
    git(merged, "commit", "-q", "-m", "ignore caches")
    git(repo, "merge", "-q", "--ff-only", "feat/merged")
    git(repo, "push", "-q", "origin", "main")
    git(merged, "push", "-q", "origin", "feat/merged")
    fresh = env["worktree"]("fresh", "feat/fresh", commit=True)
    git(repo, "merge", "-q", "--ff-only", "feat/fresh")
    git(repo, "push", "-q", "origin", "main")
    dirty = env["worktree"]("dirty", "feat/dirty", dirty=True)
    unmerged = env["worktree"]("unmerged", "feat/unmerged", commit=True)
    secret = env["worktree"]("secret", "feat/secret", commit=True)            # merged, but holds an ignored .env
    git(repo, "merge", "-q", "--ff-only", "feat/secret")
    git(repo, "push", "-q", "origin", "main")
    (secret / ".gitignore").write_text(".env\n__pycache__/\n", encoding="utf-8")
    git(secret, "add", ".gitignore")
    git(secret, "commit", "-q", "-m", "ignore")
    git(repo, "merge", "-q", "--ff-only", "feat/secret")
    git(repo, "push", "-q", "origin", "main")
    (secret / ".env").write_text("TOKEN=made-up\n", encoding="utf-8")
    (merged / "__pycache__").mkdir()                                           # a cache never keeps one
    (merged / "__pycache__" / "x.pyc").write_text("", encoding="utf-8")
    git(repo, "branch", "feat/loose", "main~1")                               # contained, checked out nowhere
    git(repo, "branch", "feat/cut", "main")                                   # just cut at the tip: no commits
    git(repo, "push", "-q", "origin", "main:refs/heads/feat/at-tip")          # just pushed, no commits yet
    for wt in (merged, dirty, unmerged, secret):
        _age(wt, 7200)
    _age(fresh, 60)                                                            # moved a minute ago
    env["roles"]({"bg09": rec("primary", repo, 9, started=NEWER)})
    env["agents"]([bg(9, repo)])
    out = tick(env)
    wts = {Path(r["item"]).name: r["result"] for r in out["settle"] if r["kind"] == "worktree"}
    locals_ = {r["item"]: r["result"] for r in out["settle"] if r["kind"] == "local-branch"}
    remotes = {r["item"]: r["result"] for r in out["settle"] if r["kind"] == "remote-branch"}
    assert not merged.exists() and wts["merged"].startswith("removed"), wts
    assert fresh.exists() and dirty.exists() and unmerged.exists()
    assert secret.exists() and "ignored files" in wts["secret"]
    assert not git(repo, "branch", "--list", "feat/merged")
    assert locals_.get("feat/loose") == "deleted"
    assert "feat/cut" not in locals_ and git(repo, "branch", "--list", "feat/cut")
    assert remotes == {}                                                       # contained only: never deleted
    assert git(repo, "ls-remote", "--heads", "origin", "feat/merged")
    assert git(repo, "ls-remote", "--heads", "origin", "feat/at-tip")
    assert out["settled"] >= 2
    audit = [a for a in env["audit"]() if a.get("event") == "settle"]
    assert audit and all(a["by"] == "command" for a in audit) and all("sha" in a for a in audit)


def test_settle_deletes_a_remote_branch_only_when_its_pull_request_merged_at_that_head():
    sys.path.insert(0, str(T.IJ / "hooks"))
    from interjector import settle as ST
    base = {"project": "demo-repo", "path": "/nowhere", "kind": "remote-branch", "item": "feat/x"}
    facts = {"branch": "feat/x", "sha": "a" * 40, "target": "origin/main", "tip": "b" * 40}
    plan = ST.plan([dict(base, facts=dict(facts, how="merged")),
                    dict(base, item="feat/y", facts=dict(facts, branch="feat/y", how="contained")),
                    dict(base, item="feat/z", facts=dict(facts, branch="feat/z", how="closed"))])
    assert [(f["item"], a) for f, a in plan] == [("feat/x", "delete remote branch")]
    closed = ST.plan([dict(base, kind="local-branch", facts=dict(facts, how="closed"))])
    assert closed == []                                                        # closed unmerged: commits on no branch


def test_a_merged_remote_branch_is_deleted_with_a_lease(rm_claude, env):
    git, repo = env["git"], env["repo"]
    git(repo, "push", "-q", "origin", "main:refs/heads/feat/x")
    sha = git(repo, "rev-parse", "main")
    sys.path.insert(0, str(T.IJ / "hooks"))
    from interjector import settle as ST
    f = {"project": "demo-repo", "path": str(repo), "kind": "remote-branch", "item": "feat/x",
         "facts": {"branch": "feat/x", "sha": sha, "how": "merged", "target": "origin/main", "tip": sha}}
    git(repo, "fetch", "-q", "origin")
    (repo / "later.txt").write_text("pushed after the check\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/feat/x")                 # someone pushed since the check
    [row] = ST.run([f], apply=True, by="test")
    assert not row["result"].startswith("deleted")                              # the re-check or the lease refuses
    assert git(repo, "ls-remote", "--heads", "origin", "feat/x")


def test_a_dry_run_settles_nothing(rm_claude, env, quick):
    git, repo = env["git"], env["repo"]
    merged = env["worktree"]("merged", "feat/merged", commit=True)
    git(repo, "merge", "-q", "--ff-only", "feat/merged")
    git(repo, "push", "-q", "origin", "main")
    _age(merged, 7200)
    env["roles"]({"bg09": rec("primary", repo, 9, started=NEWER)})       # reconcile checks the recorded projects
    env["agents"]([bg(9, repo)])
    rc, txt, _ = env["run"]("tick-closeout", "--json", "--dry-run")
    out = json.loads(txt)
    assert merged.exists() and any(r["result"] == "would remove worktree" for r in out["settle"])
