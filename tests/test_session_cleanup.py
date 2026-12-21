"""Session-lifecycle cleanup in session-dispatch: `close`, `sweep`, handoffs to the primary, the SessionStart
pickup and nudge, worktree labels, and dispatch.cleanup on a sub that settles.

Synthetic data only: throwaway git repositories (a bare origin and a clone) under a temp folder, made-up
session ids, a fake `claude` that records every call and prints sessions from a JSON file, and a fake `gh`
that prints a pull request's state. Nothing here can reach a real session, repository or GitHub.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IJ = ROOT / "plugins" / "interjector"
SCRIPT = IJ / "skills" / "session-dispatch" / "dispatch.py"
LEFTOVERS_HOOK = IJ / "hooks" / "ij_leftovers.py"
MAKE_SCRATCH = ROOT / "plugins" / "core" / "skills" / "folder-placement" / "make_scratch.py"
for p in (str(IJ), str(IJ / "hooks"), str(ROOT / "plugins" / "core" / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

FAKE_CLAUDE = r'''import json, os, sys
state = os.environ["FAKE_CLAUDE_STATE"]
args = sys.argv[1:]
with open(os.path.join(state, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"args": args, "cwd": os.getcwd()}) + "\n")
if args[:1] == ["agents"]:
    p = os.path.join(state, "agents.json")
    sys.stdout.write(open(p, encoding="utf-8").read() if os.path.exists(p) else "[]")
elif args[:1] == ["stop"]:
    sys.stdout.write("stopped\n")
else:
    sys.exit(3)
'''

FAKE_GH = r'''import json, os, re, sys
state = os.environ["FAKE_CLAUDE_STATE"]
args = sys.argv[1:]
if args[:2] == ["pr", "list"] and "--head" in args and "--state" in args and args[args.index("--state") + 1] == "all":
    # every pull request from a branch (archive.branch_pr): branch_prs.json maps it to a list of
    # {number, state, headRefOid, isCrossRepository}, or to "fail"
    path = os.path.join(state, "branch_prs.json")
    known = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    got = known.get(args[args.index("--head") + 1], [])
    if got == "fail":
        sys.exit(1)
    sys.stdout.write(json.dumps(got))
    sys.exit(0)
if args[:2] == ["pr", "list"]:
    # open pull requests whose base is --base: stacked.json maps a branch to their numbers, or to "fail"
    # --head asks for the open pull requests FROM a branch (heads.json), --base for those onto it (stacked.json)
    flag = "--head" if "--head" in args else "--base"
    path = os.path.join(state, "heads.json" if flag == "--head" else "stacked.json")
    stacked = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    got = stacked.get(args[args.index(flag) + 1], [])
    if got == "fail":
        sys.exit(1)
    sys.stdout.write(json.dumps([{"number": n} for n in got]))
    sys.exit(0)
with open(os.path.join(state, "prs.json"), encoding="utf-8") as fh:
    states = json.load(fh)
num = re.search(r"(\d+)$", args[2]).group(1)
if num not in states:
    sys.exit(1)
full = {"state": states[num], "url": "https://example.invalid/pull/%s" % num}
sys.stdout.write(json.dumps({k: full[k] for k in args[4].split(",")}))
'''

SCRUB = ("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDE_CONFIG_DIR")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAIL = "test" + "@" + "example.invalid"        # built at runtime: a made-up committer


def sid(i):
    return "%08d-0000-4000-8000-000000000000" % i


def bg(i, cwd, status="idle", **kw):
    e = {"pid": 300 + i, "cwd": str(cwd), "kind": "background", "startedAt": 1000 + i, "id": "bg%02d" % i,
         "sessionId": sid(i), "name": "s%d" % i, "status": status, "state": "working"}
    e.update(kw)
    return e


def gone(i, cwd):
    """A background session that was stopped: listed, no process."""
    return {"cwd": str(cwd), "kind": "background", "startedAt": 1000 + i, "id": "bg%02d" % i,
            "sessionId": sid(i), "name": "s%d" % i, "state": "stopped"}


def tab(i, cwd, status="idle"):
    return {"pid": 300 + i, "cwd": str(cwd), "kind": "interactive", "startedAt": 1000 + i, "sessionId": sid(i),
            "name": "s%d" % i, "status": status}


def rec(role, project, i, **kw):
    r = {"role": role, "project": str(project), "task": "a task", "name": "%s:demo-repo/job-%d" % (role, i),
         "parent": None, "started": "2026-01-01T00:00:00Z", "pr": None, "done": None, "stopped": None,
         "bg": True, "via": "task", "sessionId": sid(i), "client": "terminal"}
    r.update(kw)
    return r


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE, encoding="utf-8")
    gh = bindir / "fake_gh.py"
    gh.write_text(FAKE_GH, encoding="utf-8")
    (state / "prs.json").write_text("{}", encoding="utf-8")
    home = tmp_path / "home"
    (home / ".gnomonkit").mkdir(parents=True)
    projects = tmp_path / "projects"
    projects.mkdir()
    cfg = tmp_path / "cfg"
    gitcfg = tmp_path / "gitconfig"
    gitcfg.write_text("", encoding="utf-8")
    for k in list(os.environ):
        if k.startswith(SCRUB) or k in SESSION_VARS:
            monkeypatch.delenv(k, raising=False)
    values = {
        "HOME": str(home), "USERPROFILE": str(home),
        "FAKE_CLAUDE_STATE": str(state),
        "GNOMONKIT_CLAUDE_CMD": json.dumps([sys.executable, str(fake)]),
        "GNOMONKIT_GH_CMD": json.dumps([sys.executable, str(gh)]),
        "GNOMONKIT_HOME": str(home / ".gnomonkit"),
        "GNOMONKIT_PROJECTS_ROOT": str(projects),
        "GNOMONKIT_SCRATCH_ROOT": str(tmp_path / "scratch"),
        "CLAUDE_CONFIG_DIR": str(cfg),
        "GNOMONKIT_DISPATCH_PRIMARY_CLIENT": "terminal",
        "GNOMONKIT_CODE_CMD": "[]", "GNOMONKIT_OWNER_QUEUE": "off",
        "GIT_CONFIG_GLOBAL": str(gitcfg), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test Person", "GIT_AUTHOR_EMAIL": MAIL,
        "GIT_COMMITTER_NAME": "Test Person", "GIT_COMMITTER_EMAIL": MAIL,
    }
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    import gk_grants as G
    monkeypatch.setattr(G, "at_terminal", lambda stdin=None, stdout=None: True)
    froms = [G.resolve(tmp_path), G.resolve(tmp_path) + "/**", G.repo_root(os.getcwd())]
    (home / ".gnomonkit" / "grants.toml").write_text("version = 1\n" + "".join(
        '\n[[grant]]\nfrom = %s\nto = ["*"]\nactions = %s\nagents = ["claude"]\n'
        % (json.dumps(f), json.dumps(list(G.ACTIONS))) for f in froms), encoding="utf-8")

    def git(cwd, *args):
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                           creationflags=NO_WINDOW)
        assert r.returncode == 0, (args, r.stderr)
        return r.stdout.strip()

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, creationflags=NO_WINDOW)
    repo = projects / "demo-repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, creationflags=NO_WINDOW)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")

    def worktree(name, branch, commit=False, dirty=False, label=None):
        wt = projects / "demo-repo.worktrees" / name
        git(repo, "worktree", "add", "-q", "-b", branch, str(wt), "main")
        if commit:
            (wt / ("%s.txt" % name)).write_text("work\n", encoding="utf-8")
            git(wt, "add", "-A")
            git(wt, "commit", "-q", "-m", "work on %s" % name)
        if dirty:
            (wt / "scratch-note.txt").write_text("not committed\n", encoding="utf-8")
        if label:
            import ij_labels as LB
            assert LB.write(str(wt), label, "job")
        return wt

    def run(*args, stdin="", **extra):
        e = dict(os.environ, **extra)
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=e,
                           input=stdin, encoding="utf-8", cwd=str(tmp_path), creationflags=NO_WINDOW)
        return r.returncode, r.stdout, r.stderr

    def calls():
        p = state / "calls.jsonl"
        return [json.loads(x)["args"] for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def stops():
        return [c for c in calls() if c[:1] == ["stop"]]

    def agents(entries):
        (state / "agents.json").write_text(json.dumps(entries), encoding="utf-8")

    def roles(data=None):
        path = home / ".gnomonkit" / "dispatch" / "roles.json"
        if data is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def prs(data):
        (state / "prs.json").write_text(json.dumps(data), encoding="utf-8")

    def stacked(data):
        (state / "stacked.json").write_text(json.dumps(data), encoding="utf-8")

    def audit():
        p = home / ".gnomonkit" / "dispatch" / "audit.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def ledger():
        p = home / ".gnomonkit" / "dispatch" / "handoffs.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def notes(i):
        return sorted((home / ".gnomonkit" / "interjector" / sid(i) / "inbox").glob("*.json"))

    def scratch(name, session, expired=False):
        d = tmp_path / "scratch" / name
        d.mkdir(parents=True)
        now = time.time()
        (d / ".gnomonkit-made.json").write_text(json.dumps(
            {"by": "test", "purpose": name, "created": now - 99, "expires": now - 9 if expired else now + 86400,
             "session": session}), encoding="utf-8")
        return d

    def state_dir(i):
        """The interjector's notes for a session, last written an hour ago (recent notes keep a session)."""
        d = home / ".gnomonkit" / "interjector" / sid(i)
        (d / "inbox").mkdir(parents=True, exist_ok=True)
        (d / "events.jsonl").write_text("{}\n", encoding="utf-8")
        old = time.time() - 3600
        for p in (d / "events.jsonl", d / "inbox", d):
            os.utime(p, (old, old))
        return d

    def transcript(i):
        d = cfg / "projects" / "p"            # any project folder: a short path keeps Windows under MAX_PATH
        d.mkdir(parents=True, exist_ok=True)
        p = d / ("%s.jsonl" % sid(i))
        p.write_text(json.dumps({"type": "assistant", "message": {"id": "m1", "role": "assistant", "content": [
            {"type": "text", "text": "The change is in and the tests pass."}]}}) + "\n", encoding="utf-8")
        return p

    return {"run": run, "calls": calls, "stops": stops, "agents": agents, "roles": roles, "prs": prs, "stacked": stacked, "git": git,
            "worktree": worktree, "repo": repo, "origin": origin, "home": home / ".gnomonkit", "audit": audit,
            "ledger": ledger, "notes": notes, "scratch": scratch, "state_dir": state_dir, "transcript": transcript,
            "tmp": tmp_path}


def branches(env):
    return env["git"](env["repo"], "branch", "--format=%(refname:short)").split()


def held(env):
    return [p for p in (env["home"] / "holding").glob("*/*") if p.name != "manifest.json"] \
        if (env["home"] / "holding").exists() else []


def snapshot(*roots):
    """Every file and folder with its mtime; git's index files are left out (`git status` refreshes their
    stat cache, which is not a change to anything in the worktree)."""
    out = {}
    for root in roots:
        for p in Path(root).rglob("*"):
            if p.name == "index" and ".git" in p.parts:
                continue
            out[str(p)] = p.stat().st_mtime_ns if p.is_file() else "dir"
    return out


# ---- close ---------------------------------------------------------------------------------------
def test_close_finished_sub_stops_it_and_removes_what_is_safe(env):
    wt = env["worktree"]("job-1", "feat/job-1", label=sid(1))
    sc = env["scratch"]("job-1-data", sid(1))
    st = env["state_dir"](1)
    tr = env["transcript"](1)
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z")})
    env["agents"]([bg(1, wt)])
    rc, out, err = env["run"]("close", "bg01")
    assert rc == 0, (out, err)
    assert env["stops"]() == [["stop", "bg01"]]
    assert not wt.exists() and not sc.exists() and not st.exists()
    assert tr.exists()                                     # transcripts are never touched
    assert {p.name for p in held(env)} == {"job-1", "job-1-data"}   # moved to holding, restorable
    assert "feat/job-1" not in branches(env)
    assert str(wt) not in env["git"](env["repo"], "worktree", "list")
    acts = {(a.get("action"), a.get("result", "")[:7]) for a in env["audit"]() if a.get("event") == "cleanup"}
    assert {("stop", "stopped"), ("worktree", "moved t"), ("branch", "deleted"), ("scratch", "moved t"),
            ("state", "deleted")} <= acts
    r = env["roles"]()["bg01"]
    assert r.get("closed") and r.get("stopped")


def test_close_refuses_a_primary_and_touches_nothing(env):
    wt = env["worktree"]("main-work", "feat/main-work", label=sid(5))
    env["roles"]({"bg05": rec("primary", env["repo"], 5, done="2026-01-02T00:00:00Z")})
    env["agents"]([bg(5, env["repo"])])
    rc, out, err = env["run"]("close", "bg05")
    assert rc == 2 and "primary" in err
    assert env["stops"]() == [] and wt.exists() and "feat/main-work" in branches(env)


def test_close_refuses_a_session_dispatch_did_not_start(env):
    env["agents"]([bg(9, env["repo"])])
    rc, _, err = env["run"]("close", "bg09")
    assert rc == 2 and "never closed" in err
    assert env["stops"]() == []


# ---- kept and handed off -------------------------------------------------------------------------
def test_dirty_and_unmerged_worktrees_are_kept_and_handed_to_the_running_primary(env):
    dirty = env["worktree"]("job-1a", "feat/job-1a", dirty=True, label=sid(1))
    ahead = env["worktree"]("job-1b", "feat/job-1b", commit=True, label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z"),
                  "bg05": rec("primary", env["repo"], 5)})
    env["agents"]([bg(1, dirty), bg(5, env["repo"])])
    rc, out, err = env["run"]("close", "bg01")
    assert rc == 0, (out, err)
    assert env["stops"]() == [["stop", "bg01"]]            # the sub is stopped; its work is kept
    assert dirty.exists() and ahead.exists()
    assert (dirty / "scratch-note.txt").exists()
    assert {"feat/job-1a", "feat/job-1b"} <= set(branches(env))
    led = env["ledger"]()
    assert len(led) == 2 and {v["status"] for v in led.values()} == {"delivered"}
    briefs = [Path(v["brief"]) for v in led.values()]
    assert all(b.exists() and b.parent == env["home"] / "dispatch" / "handoffs" for b in briefs)
    text = "\n".join(b.read_text(encoding="utf-8") for b in briefs)
    assert "feat/job-1b" in text and "work on job-1b" in text and "uncommitted" in text
    assert len(env["notes"](5)) == 2                       # delivered to the primary's inbox
    assert [a for a in env["audit"]() if a.get("event") == "handoff" and a.get("status") == "delivered"]

    # Never twice: a later sweep finds the same unfinished work and hands nothing over again.
    env["agents"]([gone(1, dirty), bg(5, env["repo"])])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert "already handed over" in out
    assert len(env["ledger"]()) == 2 and len(env["notes"](5)) == 2
    assert dirty.exists() and ahead.exists()

    # A dry run shows them as handed off, not as still to hand off.
    rc, out, err = env["run"]("sweep", "--json", "--no-fetch")
    got = json.loads(out)
    assert got["counts"]["handoff"] == 0 and got["counts"]["handed"] == 2
    rc, out, err = env["run"]("sweep", "--no-fetch")
    assert "HANDED OFF" in out and "0 to hand off, 2 handed off already" in out


def test_a_sub_that_stopped_mid_task_is_handed_on_pending_and_picked_up_at_session_start(env):
    env["roles"]({"bg01": rec("sub", env["repo"], 1)})       # never reported done, no pull request
    env["agents"]([gone(1, env["repo"])])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    [entry] = env["ledger"]().values()
    assert entry["status"] == "pending" and entry["kind"] == "session"
    assert "handoff pending" in out

    def start(i, **extra):
        e = dict(os.environ, **extra)
        r = subprocess.run([sys.executable, str(LEFTOVERS_HOOK)], capture_output=True, text=True, env=e,
                           input=json.dumps({"hook_event_name": "SessionStart", "session_id": sid(i),
                                             "cwd": str(env["repo"])}), encoding="utf-8", creationflags=NO_WINDOW)
        assert r.returncode == 0, r.stderr
        return r.stdout

    assert start(8, GNOMONKIT_DISPATCH_ROLE="sub") == ""     # a sub never takes the project's handoffs
    got = start(7)
    ctx = json.loads(got)["hookSpecificOutput"]["additionalContext"]
    assert entry["brief"] in ctx
    [after] = env["ledger"]().values()
    assert after["status"] == "delivered" and after["to"] == sid(7)
    assert start(7) == ""                                  # once


def test_an_open_pull_request_is_handed_off_and_its_worktree_kept(env):
    wt = env["worktree"]("job-2", "feat/job-2", commit=True, label=sid(2))
    env["prs"]({"21": "OPEN"})
    env["roles"]({"bg02": rec("sub", env["repo"], 2, pr="21", pr_dir=str(env["repo"]))})
    env["agents"]([gone(2, wt)])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    kinds = {v["kind"] for v in env["ledger"]().values()}
    assert kinds == {"worktree", "pr"}
    assert wt.exists() and "feat/job-2" in branches(env)


# ---- never touched -------------------------------------------------------------------------------
def test_sweep_never_touches_a_primary_or_an_interactive_tab(env):
    pw = env["worktree"]("prim", "feat/prim", label=sid(5))
    tw = env["worktree"]("tabbed", "feat/tabbed", label=sid(6))
    env["roles"]({"bg05": rec("primary", env["repo"], 5, done="2026-01-02T00:00:00Z"),
                  "s6": rec("sub", env["repo"], 6, done="2026-01-02T00:00:00Z", client="vscode", bg=False)})
    env["agents"]([bg(5, pw), tab(6, tw)])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert env["stops"]() == []
    assert pw.exists() and tw.exists() and {"feat/prim", "feat/tabbed"} <= set(branches(env))
    assert "belongs to a primary" in out and "interactive" in out
    assert env["ledger"]() == {}


def test_a_busy_sub_is_left_alone(env):
    wt = env["worktree"]("busy", "feat/busy", label=sid(3))
    env["roles"]({"bg03": rec("sub", env["repo"], 3, done="2026-01-02T00:00:00Z")})
    env["agents"]([bg(3, wt, status="busy")])
    rc, out, err = env["run"]("close", "bg03")
    assert rc == 0, (out, err)
    assert env["stops"]() == [] and wt.exists()
    assert "busy" in out


def test_an_idle_sub_marked_done_by_the_daemon_is_still_running(env):
    # The session list marks a background session whose turn ended `done` while its process still runs:
    # it is idle, not closed, so its notes stay and nothing calls it closed.
    st = env["state_dir"](3)
    env["roles"]({"bg03": rec("sub", env["repo"], 3)})            # never reported done
    env["agents"]([bg(3, env["repo"], state="done")])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert st.exists() and env["stops"]() == []
    assert "session that is closed" not in out
    assert not env["roles"]()["bg03"].get("closed")
    assert env["ledger"]() == {}

    # Reported done but still open: a sweep leaves it running with its notes; `close` by name stops it.
    env["roles"]({"bg03": rec("sub", env["repo"], 3, done="2026-01-02T00:00:00Z")})
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert st.exists() and env["stops"]() == [] and not env["roles"]()["bg03"].get("closed")


def test_a_session_gone_from_the_list_but_writing_recently_is_kept(env):
    # The backstop: the list no longer shows it, but its transcript changed minutes ago.
    wt = env["worktree"]("job-4", "feat/job-4", label=sid(4))
    st = env["state_dir"](4)
    env["transcript"](4)
    env["roles"]({"bg04": rec("sub", env["repo"], 4)})
    env["agents"]([gone(4, env["repo"])])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert st.exists() and wt.exists() and "active in the last 15 minutes" in out
    assert env["ledger"]() == {} and not env["roles"]()["bg04"].get("closed")


def test_unlabelled_worktrees_are_only_listed(env):
    wt = env["worktree"]("stray", "feat/stray")
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert wt.exists() and "unlabelled" in out


# ---- dry runs ------------------------------------------------------------------------------------
def test_dry_runs_change_nothing(env):
    wt = env["worktree"]("job-1", "feat/job-1", label=sid(1))
    ahead = env["worktree"]("job-1b", "feat/job-1b", commit=True, label=sid(1))
    env["scratch"]("job-1-data", sid(1))
    env["scratch"]("old-thing", "", expired=True)
    env["state_dir"](1)
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z"),
                  "bg05": rec("primary", env["repo"], 5)})
    env["agents"]([gone(1, wt), bg(5, env["repo"])])
    roots = [env["tmp"] / "projects", env["tmp"] / "scratch", env["home"] / "interjector", env["origin"]]
    before, roles_before, refs = snapshot(*roots), env["roles"](), branches(env)
    rc, out, err = env["run"]("sweep", "--no-fetch")
    assert rc == 0, (out, err)
    assert "Dry run: nothing changed" in out and "SAFE" in out and "HAND OFF" in out
    assert "sweep --apply --only" in out
    rc, out, err = env["run"]("close", "bg01", "--dry-run", "--no-fetch")
    assert rc == 0, (out, err)
    assert "Dry run" in out
    assert snapshot(*roots) == before and env["roles"]() == roles_before and branches(env) == refs
    assert env["stops"]() == [] and env["ledger"]() == {} and held(env) == []
    assert wt.exists() and ahead.exists()
    assert not [a for a in env["audit"]() if a.get("event") in ("cleanup", "handoff")]


def test_sweep_only_acts_on_the_one_item_named(env):
    env["scratch"]("old-a", "", expired=True)
    env["scratch"]("old-b", "", expired=True)
    rc, out, err = env["run"]("sweep", "--json", "--no-fetch")
    items = json.loads(out)["items"]
    pick = next(i for i in items if i["path"].endswith("old-a"))
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--only", pick["id"])
    assert rc == 0, (out, err)
    assert not (env["tmp"] / "scratch" / "old-a").exists() and (env["tmp"] / "scratch" / "old-b").exists()


# ---- a merged pull request -----------------------------------------------------------------------
def test_merged_pull_request_deletes_the_local_and_remote_branch(env):
    wt = env["worktree"]("job-4", "feat/job-4", commit=True, label=sid(4))
    env["git"](wt, "push", "-q", "-u", "origin", "feat/job-4")
    env["git"](env["repo"], "merge", "-q", "--ff-only", "feat/job-4")
    env["git"](env["repo"], "push", "-q", "origin", "main")
    env["prs"]({"40": "MERGED"})
    env["roles"]({"bg04": rec("sub", env["repo"], 4, pr="40", pr_dir=str(env["repo"]))})
    env["agents"]([gone(4, wt)])
    rc, out, err = env["run"]("sweep", "--apply")
    assert rc == 0, (out, err)
    assert not wt.exists() and "feat/job-4" not in branches(env)
    assert "feat/job-4" not in env["git"](env["origin"], "branch", "--format=%(refname:short)")
    assert env["ledger"]() == {}


@pytest.mark.parametrize("open_on_it, why", [([41], "1 open pull request targets it"),
                                              ("fail", "could not check")])
def test_a_merged_branch_other_pull_requests_target_is_kept(env, open_on_it, why):
    # deleting a pull request's base branch closes every open pull request stacked on it
    wt = env["worktree"]("job-4", "feat/job-4", commit=True, label=sid(4))
    env["git"](wt, "push", "-q", "-u", "origin", "feat/job-4")
    env["git"](env["repo"], "merge", "-q", "--ff-only", "feat/job-4")
    env["git"](env["repo"], "push", "-q", "origin", "main")
    env["prs"]({"40": "MERGED"})
    env["stacked"]({"feat/job-4": open_on_it})
    env["roles"]({"bg04": rec("sub", env["repo"], 4, pr="40", pr_dir=str(env["repo"]))})
    env["agents"]([gone(4, wt)])
    rc, out, err = env["run"]("sweep", "--apply")
    assert rc == 0, (out, err)
    assert "feat/job-4" in env["git"](env["origin"], "branch", "--format=%(refname:short)")
    assert why in out


# ---- a sub settling, by dispatch.cleanup ----------------------------------------------------------
@pytest.mark.parametrize("mode", ["off", "safe"])
def test_a_settling_sub_is_cleaned_only_when_cleanup_is_safe(env, mode):
    wt = env["worktree"]("job-1", "feat/job-1", label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z")})
    env["agents"]([bg(1, wt)])
    rc, out, err = env["run"]("stop-finished", GNOMONKIT_DISPATCH_CLEANUP=mode)
    assert rc == 0, (out, err)
    assert env["stops"]() == [["stop", "bg01"]]
    if mode == "safe":
        assert not wt.exists() and "feat/job-1" not in branches(env)
    else:
        assert wt.exists() and "feat/job-1" in branches(env)
        left = json.loads((env["home"] / "dispatch" / "leftovers.json").read_text(encoding="utf-8"))
        assert left["counts"]["safe"] >= 2 and "sweep" in out


# ---- the nudge -----------------------------------------------------------------------------------
def test_nudge_at_most_once_a_day_and_only_past_the_threshold(env):
    from interjector import cleanup as C
    p = C.leftovers_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"counts": {"safe": 3, "handoff": 0, "review": 9}}), encoding="utf-8")
    assert C.nudge(now=1000.0) is None                     # 3 is not more than the default threshold of 3
    p.write_text(json.dumps({"counts": {"safe": 5, "handoff": 0, "review": 0}}), encoding="utf-8")
    assert C.nudge(now=1000.0) == "5 leftovers: run dispatch sweep"
    assert C.nudge(now=2000.0) is None
    assert C.nudge(now=1000.0 + 86400 + 1) == "5 leftovers: run dispatch sweep"


def test_settings_accept_the_cleanup_modes_only(monkeypatch):
    from interjector import roles as R
    monkeypatch.setattr(R, "_profile_table", lambda: {})     # a user's own profile may set another mode
    monkeypatch.delenv("GNOMONKIT_DISPATCH_CLEANUP", raising=False)
    assert R.setting("cleanup") == "safe"          # the default: only merged, clean, labelled leftovers
    monkeypatch.setenv("GNOMONKIT_DISPATCH_CLEANUP", "off")
    assert R.setting("cleanup") == "off"
    monkeypatch.setenv("GNOMONKIT_DISPATCH_CLEANUP", "everything")
    assert R.setting("cleanup") == "safe"          # not a mode: the default applies


# ---- labels --------------------------------------------------------------------------------------
def test_a_worktree_add_is_labelled_after_the_command(env):
    import ij_labels as LB
    wt = env["tmp"] / "projects" / "demo-repo.worktrees" / "fresh"
    cmd = 'git worktree add -b feat/fresh "%s" main' % wt
    subprocess.run(["git", "-C", str(env["repo"]), "worktree", "add", "-q", "-b", "feat/fresh", str(wt), "main"],
                   check=True, creationflags=NO_WINDOW)
    assert LB.after_bash("git status", str(env["repo"]), "sess-x") == []
    done = LB.after_bash(cmd, str(env["repo"]), "sess-x", "job")
    assert [Path(p).resolve() for p in done] == [wt.resolve()]
    assert LB.read(str(wt))["session"] == "sess-x"
    assert env["git"](wt, "status", "--porcelain") == ""   # the label never shows as a change
    assert LB.after_bash(cmd, str(env["repo"]), "sess-y") == []   # an existing label is kept
    assert LB.write(str(env["repo"]), "sess-x") is False   # never the main checkout


def test_label_command_marks_a_worktree(env):
    wt = env["worktree"]("by-hand", "feat/by-hand")
    rc, out, err = env["run"]("label", str(wt), "--session", sid(2))
    assert rc == 0, (out, err)
    import ij_labels as LB
    assert LB.read(str(wt))["session"] == sid(2)
    rc, _, err = env["run"]("label", str(wt), "--session", sid(3))
    assert rc == 2 and "--force" in err


def test_make_scratch_records_the_session(env):
    r = subprocess.run([sys.executable, str(MAKE_SCRATCH), "qa data", "--session", "sess-q"], capture_output=True,
                       text=True, encoding="utf-8", creationflags=NO_WINDOW)
    assert r.returncode == 0, r.stderr
    marker = json.loads((Path(r.stdout.strip()) / ".gnomonkit-made.json").read_text(encoding="utf-8"))
    assert marker["session"] == "sess-q"


# ---- what still runs for a worktree a cleanup removes ------------------------------------------
def _wt_item(path, cls="safe"):
    return {"id": "abcd1234", "kind": "worktree", "class": cls, "reason": "clean", "owner": None,
            "owner_name": None, "project": None, "path": str(path), "repo": str(path), "target": "main"}


def test_running_for_names_an_editor_window_and_a_language_server_but_not_a_sibling(tmp_path):
    from interjector import cleanup as C
    wt = tmp_path / "proj.worktrees" / "wt-1"
    sib = tmp_path / "proj.worktrees" / "wt-10"
    procs = [
        {"pid": 11, "name": "Code.exe", "cmd": 'Code.exe "%s"' % wt, "cwd": ""},
        {"pid": 12, "name": "dart.exe", "cmd": "dart language-server --root=%s" % wt, "cwd": ""},
        {"pid": 13, "name": "node", "cmd": "node tsserver.js", "cwd": str(wt / "src")},
        {"pid": 14, "name": "dart.exe", "cmd": "dart language-server --root=%s" % sib, "cwd": ""},
        {"pid": 15, "name": "python", "cmd": "python build.py %s" % wt, "cwd": ""},      # not a server
        {"pid": 16, "name": "node", "cmd": "node tsserver.js", "cwd": str(sib)},
    ]
    found = C.running_for(str(wt), procs)
    assert [(f["pid"], f["what"]) for f in found] == [(11, "editor window"), (12, "language server"),
                                                      (13, "language server")]
    hint = C.stop_hint(found)
    assert "pid 12" in hint and "closes the editor window" in hint
    assert "taskkill" not in hint and "kill " not in hint            # it may be another session's: never a command


def test_note_running_reads_processes_once_and_only_for_worktrees_a_run_removes(tmp_path, monkeypatch):
    from interjector import cleanup as C
    wt = tmp_path / "wt-a"
    calls = []

    def fake():
        calls.append(1)
        return [{"pid": 21, "name": "dart", "cmd": "dart language-server %s" % wt, "cwd": ""}]

    monkeypatch.setattr(C, "processes", fake)
    assert C.note_running([{"kind": "branch", "class": "safe"}]) and calls == []      # nothing to check
    review = _wt_item(wt, cls="review")
    C.note_running([review])
    assert calls == [] and "running" not in review                                   # kept, so not asked
    safe = _wt_item(wt)
    C.note_running([safe, _wt_item(tmp_path / "other")])
    assert calls == [1] and safe["running"][0]["pid"] == 21
    assert "still running for it" in C.describe(safe)


def test_execute_names_the_language_server_left_running_and_hints_when_a_file_is_held(tmp_path, monkeypatch):
    from interjector import cleanup as C
    wt, held = tmp_path / "wt-b", tmp_path / "wt-c"
    monkeypatch.setattr(C, "processes",
                        lambda: [{"pid": 31, "name": "dart", "cmd": "dart language-server %s" % wt, "cwd": ""}])
    monkeypatch.setattr(C, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(C, "file_holders", lambda path, *a, **k: [])         # the open-file lookup completes, finds none

    def act(ctx, it, holder):
        if it["path"] == str(held):
            raise PermissionError(13, "in use")
        return "moved to somewhere"

    monkeypatch.setattr(C, "_act", act)
    monkeypatch.setattr(C, "RETRY_PAUSE_S", 0)
    a, b = _wt_item(wt), _wt_item(held)
    b["id"] = "ffff0000"
    out = C.execute(C.Ctx(entries=[], store={}, fetch=False), [], [a, b])
    assert out[0]["result"].startswith("moved to somewhere; still running for it: language server dart (pid 31)")
    assert out[1]["result"].startswith("error: PermissionError") and C.UNSEEN_HOLDER in out[1]["result"]
    assert C.NOT_LOOKED_UP not in out[1]["result"]


def test_a_held_worktree_says_not_looked_up_when_the_open_file_lookup_could_not_run(tmp_path, monkeypatch):
    from interjector import cleanup as C
    held = tmp_path / "wt-c"
    monkeypatch.setattr(C, "processes", lambda: [])
    monkeypatch.setattr(C, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(C, "file_holders", lambda path, *a, **k: None)       # not Windows, or the lookup failed
    monkeypatch.setattr(C, "RETRY_PAUSE_S", 0)

    def act(ctx, it, holder):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(C, "_act", act)
    out = C.execute(C.Ctx(entries=[], store={}, fetch=False), [], [_wt_item(held)])
    assert out[0]["result"].startswith("error: PermissionError")
    assert C.NOT_LOOKED_UP in out[0]["result"] and C.UNSEEN_HOLDER not in out[0]["result"]


# ---- a move that fails is retried once, names what holds it, and is counted ---------------------------------------
def _branch_item(path, branch="feat/held", id_="bbbb0000"):
    return {"id": id_, "kind": "branch", "class": "safe", "reason": "merged", "owner": None, "owner_name": None,
            "project": None, "branch": branch, "repo": str(path), "target": "main"}


def test_a_held_worktree_names_its_holder_and_its_branch_is_not_tried(tmp_path, monkeypatch):
    from interjector import cleanup as C
    wt = tmp_path / "wt-held"
    monkeypatch.setattr(C, "RETRY_PAUSE_S", 0)
    monkeypatch.setattr(C, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(C, "processes", lambda: [])
    monkeypatch.setattr(C, "holders",
                        lambda path: ([{"pid": 77, "name": "dart", "what": "process working in it"}], True))
    tries = []

    def act(ctx, it, holder):
        tries.append(it["kind"])
        if it["kind"] == "worktree":
            raise PermissionError(13, "Access is denied")
        return "deleted"

    monkeypatch.setattr(C, "_act", act)
    w = dict(_wt_item(wt), branch="feat/held")
    out = C.execute(C.Ctx(entries=[], store={}, fetch=False), [], [w, _branch_item(wt)])
    assert tries == ["worktree", "worktree"]                 # tried twice, and the branch not at all
    assert "held by dart (pid 77, process working in it)" in out[0]["result"]
    assert out[0]["held_by"][0]["pid"] == 77
    assert out[1]["result"].startswith("kept: its worktree did not move")
    assert [i["id"] for i in C.failed(out)] == [w["id"]]


def test_a_move_that_fails_once_is_retried_and_then_counts_as_done(tmp_path, monkeypatch):
    from interjector import cleanup as C
    monkeypatch.setattr(C, "RETRY_PAUSE_S", 0)
    monkeypatch.setattr(C, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(C, "processes", lambda: [])
    calls = []

    def act(ctx, it, holder):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError(13, "Access is denied")       # a scan let go a moment later
        return "moved to holding" if it["kind"] == "worktree" else "deleted"

    monkeypatch.setattr(C, "_act", act)
    w = dict(_wt_item(tmp_path / "wt-x"), branch="feat/x")
    out = C.execute(C.Ctx(entries=[], store={}, fetch=False), [], [w, _branch_item(tmp_path / "wt-x", "feat/x")])
    assert out[0]["result"] == "moved to holding" and out[1]["result"] == "deleted" and C.failed(out) == []


def test_running_for_names_a_process_whose_working_folder_is_inside(tmp_path):
    from interjector import cleanup as C
    wt = tmp_path / "wt-cwd"
    procs = [{"pid": 41, "name": "java.exe", "cmd": "java -jar daemon.jar", "cwd": str(wt / "app")},
             {"pid": 42, "name": "java.exe", "cmd": "java -jar daemon.jar", "cwd": str(tmp_path / "wt-cwd2")}]
    assert [(f["pid"], f["what"]) for f in C.running_for(str(wt), procs)] == [(41, "process working in it")]


def test_split_ids_takes_repeats_commas_and_spaces():
    from interjector import cleanup as C
    assert C.split_ids(["aa11", "bb22,cc33", "dd44 ee55", "aa11"]) == ["aa11", "bb22", "cc33", "dd44", "ee55"]
    assert C.split_ids(None) == [] and C.unmatched([{"id": "aa11"}], ["aa11", "zz99"]) == ["zz99"]


def test_sweep_only_refuses_an_id_it_does_not_list_and_takes_several(env):
    wt = env["worktree"]("one", "feat/one", label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z", stopped="2026-01-02T00:00:00Z")})
    env["agents"]([gone(1, wt)])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--only", "zz99zz99")
    assert rc == 2 and "zz99zz99" in err and wt.exists()
    rc, out, _ = env["run"]("sweep", "--no-fetch", "--json")
    ids = [i["id"] for i in json.loads(out)["items"] if i["class"] == "safe"]
    assert len(ids) >= 2                                      # the worktree and its branch
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--only", ",".join(ids))
    assert rc == 0, (out, err)
    assert not wt.exists() and "failed 0" in out and "Selected by --only: %d" % len(ids) in out
    assert "not selected" not in out


@pytest.mark.parametrize("empty", ["", ",", " "])
def test_sweep_only_that_names_nothing_refuses_and_never_acts_on_everything(env, empty):
    wt = env["worktree"]("two", "feat/two", label=sid(1))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z", stopped="2026-01-02T00:00:00Z")})
    env["agents"]([gone(1, wt)])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch", "--only", empty)
    assert rc == 2 and "names no id" in err
    assert wt.exists() and "feat/two" in branches(env) and env["ledger"]() == {}


def test_a_locked_worktree_whose_folder_is_there_is_never_moved(env):
    wt = env["worktree"]("locked-here", "feat/locked-here", label=sid(1))     # clean, merged: SAFE but for the lock
    env["git"](env["repo"], "worktree", "lock", "--reason", "in use elsewhere", str(wt))
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z", stopped="2026-01-02T00:00:00Z")})
    env["agents"]([gone(1, wt)])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert wt.exists() and "locked (in use elsewhere)" in out and "feat/locked-here" in branches(env)


def test_a_retired_primarys_open_pull_request_is_handed_on(env):
    env["prs"]({"31": "OPEN"})
    env["roles"]({"bg01": rec("primary", env["repo"], 1, retired="2026-01-02T00:00:00Z", pr="31",
                              pr_dir=str(env["repo"]))})
    env["agents"]([gone(1, env["repo"])])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert {v["kind"] for v in env["ledger"]().values()} == {"pr"}


def test_held_line_names_the_holder_and_gives_no_command_to_stop_it():
    from interjector import cleanup as C
    line = C.held_line([{"pid": 88, "name": "bash", "what": "process working in it"}])
    assert "bash (pid 88, process working in it)" in line
    assert "taskkill" not in line and "kill " not in line


@pytest.mark.skipif(os.name != "nt", reason="reads a Windows process's own memory")
def test_win_cwd_reads_this_processs_working_folder_and_file_holders_sees_an_open_file(tmp_path):
    from interjector import cleanup as C
    assert os.path.normcase(C._win_cwd(os.getpid()).rstrip("\\")) == os.path.normcase(os.getcwd().rstrip("\\"))
    assert C._win_cwd(0) == "" and C._win_cwd(4) == ""                    # nothing, and the System process
    d = tmp_path / "held"
    d.mkdir()
    with open(d / "open.txt", "w", encoding="utf-8") as f:
        f.write("x")
        f.flush()
        found = C.file_holders(str(d))
    assert found is None or found == []                       # our own pid is left out; None: not asked in full
    assert C.file_holders(str(tmp_path / "missing")) == []


def test_a_holder_lookup_that_did_not_run_never_claims_nobody_holds_it(tmp_path, monkeypatch):
    from interjector import cleanup as C
    monkeypatch.setattr(C, "RETRY_PAUSE_S", 0)
    monkeypatch.setattr(C, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(C, "processes", lambda: [])
    monkeypatch.setattr(C, "_act", lambda ctx, it, holder: (_ for _ in ()).throw(PermissionError(13, "denied")))
    for complete, text in ((False, C.NOT_LOOKED_UP), (True, C.UNSEEN_HOLDER)):
        monkeypatch.setattr(C, "holders", lambda path, c=complete: ([], c))
        [out] = C.execute(C.Ctx(entries=[], store={}, fetch=False), [], [_wt_item(tmp_path / "wt-q")])
        assert text in out["result"]
    assert C.UNSEEN_HOLDER not in C.NOT_LOOKED_UP


def test_execute_with_an_empty_only_selects_nothing(tmp_path, monkeypatch):
    from interjector import cleanup as C
    monkeypatch.setattr(C, "_act", lambda ctx, it, holder: "moved to holding")
    [out] = C.execute(C.Ctx(entries=[], store={}, fetch=False), [], [_wt_item(tmp_path / "wt-e")], only=[])
    assert out["result"] == "not selected"


def test_a_retired_primarys_pull_request_of_unknown_state_is_kept_for_review(env):
    env["roles"]({"bg01": rec("primary", env["repo"], 1, retired="2026-01-02T00:00:00Z", pr="99",
                              pr_dir=str(env["repo"]))})               # the fake GitHub knows no #99
    env["agents"]([gone(1, env["repo"])])
    rc, out, err = env["run"]("sweep", "--no-fetch")
    assert rc == 0, (out, err)
    assert "state could not be read" in out
    rc, out, _ = env["run"]("archive", "--finished", "--all", "--no-fetch")
    assert "unfinished work remains" in out


def test_a_locked_record_whose_folder_is_gone_is_never_reported_pruned(env):
    import shutil as _sh
    wt = env["worktree"]("locked-gone", "feat/locked-gone", label=sid(1))
    env["git"](env["repo"], "worktree", "lock", "--reason", "a check is running", str(wt))
    _sh.rmtree(wt)
    env["roles"]({"bg01": rec("sub", env["repo"], 1, done="2026-01-02T00:00:00Z", stopped="2026-01-02T00:00:00Z")})
    env["agents"]([gone(1, env["repo"])])
    rc, out, err = env["run"]("sweep", "--apply", "--no-fetch")
    assert rc == 0, (out, err)
    assert "locked (a check is running)" in out and "=> pruned" not in out
    assert "locked-gone" in env["git"](env["repo"], "worktree", "list")
