"""The board's data for a client's pick-lists (issue 950): every project under the projects root
(board.json "projects"), dispatch's paused projects ("paused_projects") and the pause action that changes them,
the usage lifts in force ("usage_orders.limits.lifts") and the user's GitHub repositories ("repos").

Synthetic data only: made-up folders, owners and repository names built from fragments under pytest's
tmp_path, a fake `gh`, a made-up board token. No real board, GitHub login or session.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT / "plugins" / "interjector"), str(ROOT / "plugins" / "interjector" / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

OWNER = "exa" + "mple-" + "owner"
REPO_A = OWNER + "/" + "alpha-" + "tool"
REPO_B = OWNER + "/" + "beta-" + "lib"


# ---- the projects under the projects root ------------------------------------------------------------
def _origin(folder: Path, url: str) -> None:
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "config").write_text(
        '[core]\n\tbare = false\n[remote "origin"]\n\turl = %s\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
        % url, encoding="utf-8")


@pytest.fixture
def board(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_DISPATCH_") or k in ("GNOMONKIT_PROJECTS_ROOT", "GNOMONKIT_PERSONAL_PROFILE",
                                                         "CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gkhome"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "personal.toml"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claudecfg"))     # no real trust records
    import importlib
    import ij_store
    importlib.reload(ij_store)
    from interjector import board as B
    importlib.reload(B)
    return B


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "work"
    for n in ("alpha", "beta", "gamma", ".hidden", "alpha.worktrees"):
        (r / n).mkdir(parents=True)
    (r / "notes.txt").write_text("not a folder\n", encoding="utf-8")
    _origin(r / "alpha", "https://github.com/%s.git" % REPO_A)
    _origin(r / "gamma", "ssh://git" + "@" + "elsewhere.invalid/team/gamma.git")     # not GitHub
    return r


def test_every_project_folder_is_listed_with_its_repo_primary_and_pause(board, root):
    rows = [{"role": "primary", "state": "idle", "cwd": str(root / "alpha.worktrees" / "feat-x")},
            {"role": "primary", "state": "ended", "cwd": str(root / "beta")},
            {"role": "sub", "state": "busy", "cwd": str(root / "gamma")}]
    got = board.projects_view(rows, ["beta"], root=str(root))
    assert [p["name"] for p in got] == ["alpha", "beta", "gamma"]       # no hidden, worktree or plain files
    by = {p["name"]: p for p in got}
    assert by["alpha"] == {"name": "alpha", "folder": str(root / "alpha"), "repo": REPO_A, "has_primary": True,
                           "paused": False}
    assert by["beta"]["repo"] is None and by["beta"]["has_primary"] is False and by["beta"]["paused"] is True
    assert by["gamma"]["repo"] is None and by["gamma"]["has_primary"] is False   # a sub is not a primary


def test_folders_set_aside_in_the_trust_records_are_left_out(board, root):
    import gk_grants as GR
    import gk_trustwatch as TM
    # beta: marked ignore (left untrusted on purpose); gamma: under a root whose folder-trust level is never.
    assert TM.save_ignores({GR.norm(str(root / "beta")): {"folder": str(root / "beta"), "at": "x", "why": "sdk"}})
    Path(GR.grants_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(GR.grants_path()).write_text('version = 1\n\n[[trust]]\nroot = %s\nlevel = "never"\n'
                                      % json.dumps(str(root / "gamma")), encoding="utf-8")
    assert [p["name"] for p in board.projects_view([], [], root=str(root))] == ["alpha"]
    assert board.known_project("beta", root=str(root)) is None and board.known_project("gamma", root=str(root)) is None


def test_unreadable_trust_records_leave_nothing_out(board, root):
    import gk_grants as GR
    import gk_trust as T
    Path(T.trust_home()).mkdir(parents=True, exist_ok=True)
    Path(T.trust_home(), "monitor-ignore.json").write_text("{not json", encoding="utf-8")
    Path(GR.grants_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(GR.grants_path()).write_text("not = [valid", encoding="utf-8")
    assert [p["name"] for p in board.projects_view([], [], root=str(root))] == ["alpha", "beta", "gamma"]


def test_known_project_matches_a_folder_or_a_name(board, root):
    r = str(root)
    assert board.known_project(str(root / "alpha"), root=r)["name"] == "alpha"
    assert board.known_project("beta", root=r)["folder"] == str(root / "beta")
    for no in ("delta", "alpha.worktrees", ".hidden", "notes.txt", str(root.parent / "alpha"), ""):
        assert board.known_project(no, root=r) is None, no
    # Other spellings of the same folder: forward slashes and a trailing separator everywhere; case only where
    # the file system ignores it (Windows).
    alpha = str(root / "alpha")
    for same in (alpha.replace("\\", "/"), alpha + os.sep, alpha.replace("\\", "/") + "/"):
        assert board.known_project(same, root=r)["name"] == "alpha", same
    if os.name == "nt":
        assert board.known_project(alpha.upper(), root=r)["name"] == "alpha"
        assert board.known_project(alpha[0].swapcase() + alpha[1:], root=r)["name"] == "alpha"
        assert board.known_project("ALPHA", root=r)["name"] == "alpha"
    else:
        assert board.known_project("ALPHA", root=r) is None


def test_a_paused_absolute_folder_covers_its_project(board, root):
    got = board.projects_view([], [str(root / "gamma")], root=str(root))
    assert [p["name"] for p in got if p["paused"]] == ["gamma"]


def test_no_projects_root_or_an_unreadable_one_is_an_empty_list(board, tmp_path, monkeypatch):
    import gk_grants as GR
    monkeypatch.setattr(GR, "default_root", lambda: None)
    assert board.projects_view([], []) == []
    assert board.projects_view([], [], root=str(tmp_path / "missing")) == []


# ---- the projects the records name (issue 970) ------------------------------------------------------------
def _records(tmp_path, sessions=(), trusted=(), untrusted=()):
    """Synthetic dispatch session records and Claude Code trust entries."""
    d = tmp_path / "gkhome" / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "roles.json").write_text(json.dumps({"s%d" % i: {"project": str(f), "role": "primary"}
                                              for i, f in enumerate(sessions)}), encoding="utf-8")
    cfg = tmp_path / "claudecfg"
    cfg.mkdir(parents=True, exist_ok=True)
    entries = {str(f).replace("\\", "/"): {"hasTrustDialogAccepted": True} for f in trusted}
    entries.update({str(f).replace("\\", "/"): {"hasTrustDialogAccepted": False} for f in untrusted})
    (cfg / ".claude.json").write_text(json.dumps({"projects": entries}), encoding="utf-8")


@pytest.fixture
def elsewhere(tmp_path):
    """Project folders outside any projects root: two git checkouts, a plain folder, a worktree of one."""
    e = tmp_path / "else"
    _origin(e / "delta", "https://github.com/%s.git" % REPO_B)
    (e / "epsilon" / ".git").mkdir(parents=True)
    for n in ("delta", "epsilon"):
        (e / n / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (e / "plain").mkdir(parents=True)
    (e / "delta.worktrees" / "feat-y").mkdir(parents=True)
    return e


def _no_root(monkeypatch):
    import gk_grants as GR
    monkeypatch.setattr(GR, "default_root", lambda: None)


def test_no_root_lists_the_projects_the_records_name(board, tmp_path, elsewhere, monkeypatch):
    _no_root(monkeypatch)
    _records(tmp_path, sessions=[elsewhere / "delta.worktrees" / "feat-y", elsewhere / "plain"],
             trusted=[elsewhere / "epsilon", elsewhere / "delta", tmp_path / "else"],   # a non-git folder: not a project
             untrusted=[tmp_path])
    got = board.projects_view([], [])
    assert [p["name"] for p in got] == ["delta", "epsilon", "plain"]
    by = {p["name"]: p for p in got}
    assert by["delta"]["repo"] == REPO_B and by["epsilon"]["repo"] is None
    import gk_grants as GR
    assert GR.norm(by["delta"]["folder"]) == GR.norm(str(elsewhere / "delta"))     # a worktree counts as its checkout
    assert board.known_project("epsilon")["name"] == "epsilon"
    assert board.known_project(str(elsewhere / "plain"))["name"] == "plain"
    assert board.known_project("missing") is None


def test_no_root_and_no_records_is_an_empty_list(board, tmp_path, monkeypatch):
    _no_root(monkeypatch)
    _records(tmp_path, sessions=[tmp_path / "gone"])                  # a folder that no longer exists
    assert board.projects_view([], []) == []


def test_a_root_alone_still_lists_its_folders(board, root, tmp_path):
    _records(tmp_path)
    assert [p["name"] for p in board.projects_view([], [], root=str(root))] == ["alpha", "beta", "gamma"]


def test_a_root_and_records_give_the_union_without_duplicates(board, root, tmp_path, elsewhere):
    alpha = str(root / "alpha")
    spellings = [alpha.replace("\\", "/") + "/", alpha + os.sep]
    if os.name == "nt":
        spellings += [alpha.upper(), alpha[0].swapcase() + alpha[1:]]
    _records(tmp_path, sessions=spellings + [elsewhere / "plain"], trusted=[elsewhere / "delta", alpha])
    got = board.projects_view([], [], root=str(root))
    assert [p["name"] for p in got] == ["alpha", "beta", "delta", "gamma", "plain"]
    assert next(p for p in got if p["name"] == "alpha")["folder"] == alpha          # the root's own entry is kept


def test_the_records_lists_leave_out_ignored_and_never_trust_folders(board, tmp_path, elsewhere, monkeypatch):
    import gk_grants as GR
    import gk_trustwatch as TM
    _no_root(monkeypatch)
    _records(tmp_path, sessions=[elsewhere / "plain"], trusted=[elsewhere / "delta", elsewhere / "epsilon"])
    assert TM.save_ignores({GR.norm(str(elsewhere / "delta")): {"folder": str(elsewhere / "delta"), "at": "x",
                                                                "why": "sdk"}})
    Path(GR.grants_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(GR.grants_path()).write_text('version = 1\n\n[[trust]]\nroot = %s\nlevel = "never"\n'
                                      % json.dumps(str(elsewhere / "epsilon")), encoding="utf-8")
    assert [p["name"] for p in board.projects_view([], [])] == ["plain"]
    assert board.known_project("delta") is None and board.known_project("epsilon") is None


def test_the_records_are_read_again_when_they_change(board, tmp_path, elsewhere, monkeypatch):
    _no_root(monkeypatch)
    _records(tmp_path, sessions=[elsewhere / "plain"])
    assert [p["name"] for p in board.projects_view([], [])] == ["plain"]
    _records(tmp_path, sessions=[elsewhere / "plain"], trusted=[elsewhere / "epsilon"])
    assert [p["name"] for p in board.projects_view([], [])] == ["epsilon", "plain"]


def test_the_health_check_names_a_missing_root_once_as_a_note(board, tmp_path, root, monkeypatch):
    from interjector import health as HL
    _no_root(monkeypatch)
    notes = HL.notes()
    assert len(notes) == 1 and "projects root" in notes[0]
    shown = HL.lines({"ran": 1.0, "ago": "now", "findings": [], "projects": [], "changes": [],
                      "notes": notes + notes})
    assert sum("projects root" in x for x in shown) == 1 and "all healthy" in shown[0]
    monkeypatch.setattr(sys.modules["gk_grants"], "default_root", lambda: str(root))
    assert HL.notes() == []


def test_the_projects_root_comes_from_the_setting(board, root, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_PROJECTS_ROOT", str(root))
    assert [p["name"] for p in board.projects_view([], [])] == ["alpha", "beta", "gamma"]


def test_the_origin_is_read_again_when_the_config_changes(board, root):
    assert board.origin_repo(str(root / "alpha")) == REPO_A
    cfg = root / "alpha" / ".git" / "config"
    cfg.write_text('[remote "origin"]\n\turl = git' + "@" + 'github.com:%s.git\n' % REPO_B, encoding="utf-8")
    later = time.time() + 5
    os.utime(cfg, (later, later))
    assert board.origin_repo(str(root / "alpha")) == REPO_B


def test_paused_projects_from_the_profile_and_from_the_environment(board, tmp_path, monkeypatch):
    (tmp_path / "personal.toml").write_text('[dispatch]\npaused_projects = ["beta", "gamma"]\n', encoding="utf-8")
    assert board.paused_view() == (["beta", "gamma"], False)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_PAUSED_PROJECTS", "delta")
    assert board.paused_view() == (["delta"], True)


# ---- the lifts in force --------------------------------------------------------------------------
def test_lift_until_reads_both_week_forms(board):
    assert board.lift_until("2026-W01") == "2026-01-05T00:00:00Z"
    assert board.lift_until("plan-2026-03-04T0500Z") == "2026-03-04T05:00:00Z"
    assert board.lift_until("not-a-week") is None and board.lift_until(None) is None


def test_only_lifts_still_in_force_are_listed(board):
    now = 1767225600.0           # 2026-01-01 00:00 UTC, in ISO week 2026-W01
    data = {"lift": [{"folder": "alpha", "week": "2026-W01"}, {"folder": "beta", "week": "2025-W40"},
                     {"folder": "gamma", "week": "plan-2026-01-03T1200Z"}, {"folder": "delta", "week": "junk"},
                     {"folder": "", "week": "2026-W01"}, "not-a-table"]}
    assert board.lifts_view(data, now=now) == [
        {"folder": "alpha", "week": "2026-W01", "until": "2026-01-05T00:00:00Z"},
        {"folder": "gamma", "week": "plan-2026-01-03T1200Z", "until": "2026-01-03T12:00:00Z"}]


def test_no_allocation_file_means_no_lifts(board, tmp_path):
    lim = board.usage_limits_view(str(tmp_path / "nowhere"))
    assert lim["lifts"] == [] and lim["ceilings"] == [] and lim["shares"] == []


def test_the_limits_view_carries_this_weeks_lift(board, tmp_path):
    import datetime as dt
    y, w, _ = dt.datetime.now(dt.timezone.utc).isocalendar()
    week = "%04d-W%02d" % (y, w)
    home = tmp_path / "gk2"
    home.mkdir()
    (home / "usage-allocation.toml").write_text(
        'version = 1\n[budget]\nweekly = 100\nunit = "usd"\n[[project]]\nfolder = "alpha"\nshare = 40\n'
        '[[lift]]\nfolder = "alpha"\nweek = "%s"\n' % week, encoding="utf-8")
    lim = board.usage_limits_view(str(home))
    assert [(x["folder"], x["week"]) for x in lim["lifts"]] == [("alpha", week)]
    assert lim["lifts"][0]["until"] == board.lift_until(week)


# ---- the repository list ---------------------------------------------------------------------------
class FakeGh:
    def __init__(self, rc=0, out="", err=""):
        self.rc, self.out, self.err, self.calls = rc, out, err, []
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self, args, timeout=None):
        self.calls.append(list(args))
        self.gate.wait(5)
        return self.rc, self.out, self.err


@pytest.fixture
def RL(board):
    from interjector import repolist
    return repolist


def test_a_fetch_is_one_paced_call_and_keeps_names_only(RL, tmp_path):
    gh = FakeGh(out="%s\n%s\n%s\nnot a name\n" % (REPO_B, REPO_A, REPO_A))
    data = RL.refresh(gh, tmp_path / "r.json", now=1000.0)
    assert gh.calls == [RL.API] and gh.calls[0][:2] == ["api", "--paginate"]
    assert data["repos"] == [REPO_A, REPO_B] and data["error"] is None and data["fetched"] == 1000.0
    repos, state = RL.view(RL.read(tmp_path / "r.json"))
    assert repos == [{"full_name": REPO_A}, {"full_name": REPO_B}]
    assert state == {"fetched": 1000.0, "error": None, "loading": False, "truncated": False}


def test_the_default_fetch_goes_through_the_shared_pace(RL, monkeypatch):
    from interjector import roles as R
    seen = []
    monkeypatch.setattr(R, "gh", lambda args, timeout=None, **kw: seen.append(args) or (0, REPO_A + "\n", ""))
    assert RL.fetch() == ([REPO_A], None) and seen == [RL.API]


def test_no_github_login_is_an_empty_list_with_the_reason(RL, tmp_path):
    gh = FakeGh(rc=4, err="To get started with GitHub CLI, please run:  gh auth login")
    data = RL.refresh(gh, tmp_path / "r.json", now=1000.0)
    assert data["repos"] == [] and data["fetched"] is None and "no GitHub login" in data["error"]
    assert RL.view(RL.read(tmp_path / "r.json"))[1]["error"] == data["error"]


def test_a_failed_refresh_keeps_the_last_list(RL, tmp_path):
    p = tmp_path / "r.json"
    RL.refresh(FakeGh(out=REPO_A + "\n"), p, now=1000.0)
    data = RL.refresh(FakeGh(rc=1, err="HTTP 403: API rate limit exceeded"), p, now=2000.0)
    assert data["repos"] == [REPO_A] and data["fetched"] == 1000.0 and data["tried"] == 2000.0
    assert "rate limit" in data["error"]


def test_a_missing_or_broken_file_reads_as_never_fetched(RL, tmp_path):
    assert RL.read(tmp_path / "none.json") == {"repos": [], "fetched": None, "tried": None, "error": None,
                                                      "truncated": False}
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    assert RL.read(tmp_path / "bad.json")["repos"] == []


def test_refresh_is_due_only_when_old_and_not_just_tried(RL):
    assert RL.due({"fetched": None, "tried": None}, 1000.0, 3600)
    assert not RL.due({"fetched": 900.0, "tried": 900.0}, 1000.0, 3600)            # fresh
    assert RL.due({"fetched": 0.0, "tried": 0.0}, 5000.0, 3600)                     # old
    assert not RL.due({"fetched": 0.0, "tried": 4900.0}, 5000.0, 3600)              # failed a moment ago
    assert RL.due({"fetched": 0.0, "tried": 5000.0 - RL.RETRY_S}, 5000.0, 3600)


def test_the_server_cache_never_waits_and_starts_one_refresh_at_a_time(RL, tmp_path):
    gh = FakeGh(out=REPO_A + "\n")
    gh.gate.clear()                                   # the call hangs until released
    cache = RL.RepoCache(gh=gh, path=tmp_path / "r.json", ttl_s=3600)
    for _ in range(20):                               # many board requests while the one call runs
        repos, state = cache.get()
        assert repos == [] and state["loading"] is True
    gh.gate.set()
    cache.wait()
    assert len(gh.calls) == 1
    for _ in range(20):                               # fresh now: no more calls
        repos, state = cache.get()
    assert repos == [{"full_name": REPO_A}] and state["loading"] is False and len(gh.calls) == 1


def test_a_failure_is_not_retried_on_every_request_even_after_a_restart(RL, tmp_path):
    gh = FakeGh(rc=1, err="gh auth login")
    p = tmp_path / "r.json"
    cache = RL.RepoCache(gh=gh, path=p, ttl_s=3600)
    cache.get()
    cache.wait()
    for _ in range(10):
        cache.get()
    RL.RepoCache(gh=gh, path=p, ttl_s=3600).get()      # a restarted server reads the attempt from the file
    assert len(gh.calls) == 1


def test_an_unwritable_copy_still_holds_back_the_next_call(RL, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    p = blocker / "r.json"                              # its folder is a file: every save fails
    for gh in (FakeGh(out=REPO_A + "\n"), FakeGh(rc=1, err="HTTP 403: API rate limit exceeded")):
        cache = RL.RepoCache(gh=gh, path=p, ttl_s=3600)
        cache.get()
        cache.wait()
        for _ in range(10):
            repos, state = cache.get()
        assert len(gh.calls) == 1 and state["loading"] is False
    assert repos == [] and "rate limit" in state["error"]
    good = RL.RepoCache(gh=FakeGh(out=REPO_A + "\n"), path=p, ttl_s=3600)
    good.get()
    good.wait()
    assert good.get()[0] == [{"full_name": REPO_A}]     # the list kept in memory is served


def test_a_list_cut_at_the_maximum_says_so(RL, tmp_path, monkeypatch):
    monkeypatch.setattr(RL, "MAX_REPOS", 3)
    names = ["%s/r%d" % (OWNER, i) for i in range(5)]
    data = RL.refresh(FakeGh(out="\n".join(names) + "\n"), tmp_path / "r.json", now=1000.0)
    assert data["truncated"] is True and data["repos"] == names[:3]
    repos, state = RL.view(RL.read(tmp_path / "r.json"))
    assert len(repos) == 3 and state["truncated"] is True
    RL.refresh(FakeGh(out="\n".join(names[:2]) + "\n"), tmp_path / "r.json", now=2000.0)
    assert RL.view(RL.read(tmp_path / "r.json"))[1]["truncated"] is False
    RL.refresh(FakeGh(rc=1, err="boom"), tmp_path / "r.json", now=3000.0)    # a failure keeps the flag as it was
    assert RL.read(tmp_path / "r.json")["truncated"] is False


def test_ttl_setting(RL, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOARD_REPOS_TTL", "7200")
    assert RL.ttl() == 7200
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BOARD_REPOS_TTL", "nonsense")
    assert RL.ttl() == RL.DEFAULT_TTL_S


# ---- board.json end to end -----------------------------------------------------------------------
@pytest.fixture
def full(board, root, tmp_path, monkeypatch):
    fake = tmp_path / "fake_claude.py"
    fake.write_text("print('[]')\n", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_CLAUDE_CMD", json.dumps([sys.executable, str(fake)]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GNOMONKIT_PROJECTS_ROOT", str(root))
    from interjector import roles as R

    def no_github(*a, **k):
        raise AssertionError("a board request called GitHub")
    monkeypatch.setattr(R, "gh", no_github)
    return board


OLD_KEYS = ("generated", "error", "counts", "sessions", "hidden", "hosts", "owner_queue", "open_work",
            "usage_orders", "switches")


def test_board_json_has_the_new_fields_and_keeps_the_old_ones(full, root):
    b = full.collect(hosts=False, queue=False)
    for k in OLD_KEYS:
        assert k in b
    assert [p["name"] for p in b["projects"]] == ["alpha", "beta", "gamma"]
    assert b["paused_projects"] == [] and b["paused_projects_from_env"] is False
    assert b["repos"] == [] and b["repos_state"] == {"fetched": None, "error": None, "loading": False,
                                                    "truncated": False}
    assert b["usage_orders"]["limits"]["lifts"] == []
    assert isinstance(b["usage_orders"]["on"], bool) and "session" not in b["usage_orders"]
    json.dumps(b)                                       # serves as JSON


def test_board_json_reads_the_kept_repository_list_without_calling_github(full):
    from interjector import repolist as RL
    RL._write({"repos": [REPO_B], "fetched": 1.0, "tried": 1.0, "error": None})    # older than any time to live
    b = full.collect(hosts=False, queue=False)
    assert b["repos"] == [{"full_name": REPO_B}]


# ---- the pause action on the board server -------------------------------------------------------------
def test_the_pause_action_builds_the_owner_command(board, root, monkeypatch):
    from interjector import boardserver as BS
    monkeypatch.setenv("GNOMONKIT_PROJECTS_ROOT", str(root))
    folder = str(root / "alpha")
    assert BS.build("pause", {"folder": folder, "on": True}) == (
        "core", ["paused", "set", folder, "on", "--from-board"])
    assert BS.build("pause", {"folder": "beta", "on": True})[1][2] == "beta"
    with pytest.raises(BS.BadRequest, match="not one of the projects"):
        BS.build("pause", {"folder": "delta", "on": True})
    assert BS.build("pause", {"folder": "delta", "on": False})[1][3] == "off"    # a stale entry can go
    assert BS.build("pause", {"folder": "alpha", "on": False}) == (
        "core", ["paused", "set", "alpha", "off", "--from-board"])
    for bad in ({"folder": "alpha"}, {"folder": "alpha", "on": "yes"}, {"folder": "-x", "on": True},
                {"folder": "a,b", "on": True}, {"on": True}, {"folder": "a\nb", "on": True}):
        with pytest.raises(BS.BadRequest):
            BS.build("pause", bad)
