"""sweep and stop-finished close-out fixes: an unlabelled worktree that is provably finished is SAFE (moved
to the holding area, restorable); a handoff delivered long ago stops being listed on every sweep; one
project is written one way in --json; stop-finished's text leaves out records whose session is gone.

Synthetic data only: the throwaway repositories, fake `claude` and made-up sessions of test_session_cleanup.
"""
import json
import os
import time

from test_session_cleanup import bg, gone, rec, sid  # noqa: F401
from test_session_cleanup import env  # noqa: F401 - the fixture


def quiet(env, wt, days=2):
    """Make the worktree's HEAD look untouched for `days`."""
    gitdir = env["git"](wt, "rev-parse", "--path-format=absolute", "--git-dir")
    old = time.time() - days * 86400
    for name in ("logs/HEAD", "HEAD"):
        p = os.path.join(gitdir, name)
        if os.path.exists(p):
            os.utime(p, (old, old))


def sweep(env, *args):
    rc, out, err = env["run"]("sweep", "--no-fetch", "--json", *args)
    assert rc == 0, (out, err)
    return json.loads(out)


def item_for(data, path):
    want = str(path).replace("\\", "/").lower()
    return [i for i in data["items"] if str(i.get("path") or "").replace("\\", "/").lower() == want]


def test_an_unlabelled_finished_quiet_worktree_is_safe_and_moves_to_holding(env):
    env["agents"]([])
    wt = env["worktree"]("stray", "feat/stray")            # no commits of its own: everything is on main
    quiet(env, wt)
    items = item_for(sweep(env), wt)
    assert [(i["kind"], i["class"]) for i in items] == [("worktree", "safe")]
    assert "unlabelled" in items[0]["reason"]
    branch = [i for i in sweep(env)["items"] if i.get("branch") == "feat/stray" and i["kind"] == "branch"]
    assert branch and branch[0]["class"] == "safe"
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert not wt.exists() and "feat/stray" not in env["git"](env["repo"], "branch")
    held = list((env["home"] / "holding").rglob("stray"))
    assert held, "moved to the holding area, not deleted"


def test_an_unlabelled_worktree_with_unmerged_dirty_recent_or_used_work_is_only_listed(env):
    ahead = env["worktree"]("ahead", "feat/ahead", commit=True)     # a commit not on main
    dirty = env["worktree"]("dirty", "feat/dirty", dirty=True)
    recent = env["worktree"]("recent", "feat/recent")              # finished, but its HEAD moved today
    used = env["worktree"]("used", "feat/used")                    # a running session works in it
    for w in (ahead, dirty, used):
        quiet(env, w)
    env["agents"]([bg(7, used)])
    data = sweep(env)
    for w in (ahead, dirty, recent, used):
        got = item_for(data, w)
        assert [(i["kind"], i["class"]) for i in got] == [("worktree", "review")], (w, got)
    assert "commit(s) not on" in item_for(data, ahead)[0]["reason"]
    assert "uncommitted" in item_for(data, dirty)[0]["reason"]
    assert "used in the last day" in item_for(data, recent)[0]["reason"]
    assert "another running session" in item_for(data, used)[0]["reason"]
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0 and all(w.exists() for w in (ahead, dirty, recent, used)), (out, err)


def _ledger(env, key, status, days):
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
    p = env["home"] / "dispatch" / "handoffs.json"
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    data[key] = {"status": status, "to": "primary" if status == "delivered" else None, "at": at,
                 "brief": "brief.md", "project": str(env["repo"]), "item": "x", "kind": "session"}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data), encoding="utf-8")


def test_a_handoff_delivered_long_ago_is_no_longer_listed_but_a_recent_or_pending_one_is(env):
    repo = env["repo"]
    env["roles"]({"bg01": rec("sub", repo, 1, stopped="2026-01-01T00:00:00Z"),
                  "bg02": rec("sub", repo, 2, stopped="2026-01-01T00:00:00Z"),
                  "bg03": rec("sub", repo, 3, stopped="2026-01-01T00:00:00Z")})
    env["agents"]([gone(1, repo), gone(2, repo), gone(3, repo)])
    _ledger(env, "session:bg01", "delivered", 30)
    _ledger(env, "session:bg02", "delivered", 1)
    _ledger(env, "session:bg03", "pending", 30)
    handed = {i["owner"] for i in sweep(env)["items"] if i["class"] == "handed"}
    assert handed == {"bg02", "bg03"}


def test_sweep_json_writes_one_project_one_way(env):
    repo = env["repo"]
    wt = env["worktree"]("job-1", "feat/job-1", commit=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", str(repo).replace("/", "\\") if os.name == "nt" else str(repo), 1)})
    env["agents"]([gone(1, wt)])
    env["worktree"]("stray", "feat/stray")
    projects = {i["project"] for i in sweep(env)["items"] if i.get("project")}
    assert all("\\" not in p for p in projects), projects


def test_stop_finished_text_counts_records_whose_session_is_gone_instead_of_a_row_each(env):
    repo = env["repo"]
    env["roles"]({"bg01": rec("sub", repo, 1), "bg02": rec("sub", repo, 2)})
    env["agents"]([bg(2, repo, status="busy")])                    # bg01 is not listed at all
    rc, out, err = env["run"]("stop-finished", "--dry-run")
    assert rc == 0, (out, err)
    assert "bg01" not in out and "1 record(s) whose session is no longer in the session list" in out
    rc, out, _ = env["run"]("stop-finished", "--dry-run", "--json")
    assert any(r.get("reason") == "not in the session list" for r in json.loads(out))
