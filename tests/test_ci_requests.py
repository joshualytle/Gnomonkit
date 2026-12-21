"""`gnomonkit ci`: an agent requests a CI runner, only the user approves or denies it.

Synthetic data only: made-up repositories (example-org/...) in the JSON file tests/fake_gh.py serves as the
only `gh` on PATH, a made-up Gnomonkit home, personal profile and project folders under a temp dir.
Token-shaped strings are built from fragments at run time.
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "core" / "hooks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_gh  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import ci as CI  # noqa: E402
from gnomonkit_cmds import work  # noqa: E402
import ci_guard as G  # noqa: E402

REPO = "example-org/private-notes"


@pytest.fixture
def gh(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")):
            monkeypatch.delenv(k, raising=False)
    fake = fake_gh.install(tmp_path / "gh")
    monkeypatch.setenv("PATH", str(fake.bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_GH_DIR", str(fake.folder))
    gk = tmp_path / "gk"
    gk.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    monkeypatch.setenv("GNOMONKIT_MACHINE_LABEL", "lab-box")
    monkeypatch.setenv("GNOMONKIT_CI_JUSTIFICATION_LOG", str(gk / "ci-justifications.jsonl"))
    profile = tmp_path / "personal.toml"
    profile.write_text('[delivery]\nci_runner_projects = ["alpha-app"]\n', encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(profile))
    projects = tmp_path / "projects"
    for name in ("alpha-app", "beta-tool", "gamma-lib"):
        (projects / name / ".git").mkdir(parents=True)
    monkeypatch.chdir(projects / "beta-tool")
    C._CACHE.clear()
    work._VISIBILITY.clear()
    fake.repo(REPO)
    fake.gk, fake.profile, fake.projects = gk, profile, projects
    yield fake
    C._CACHE.clear()
    work._VISIBILITY.clear()


def ci(capsys, *argv):
    rc = gnomonkit.main(["ci", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def request(capsys, folder, reason="the arm build needs arm hardware", *more):
    return ci(capsys, "request", "--project", str(folder), "--reason", reason, "--repo", REPO, *more)


def owner_shell(monkeypatch):
    """The owner's own shell: a made-up process table with no Claude session among this process's parents (the
    owner checks read ancestry, not just the terminal), and no agent variables."""
    import gk_grants as GK
    for v in GK.HINT_VARS:
        monkeypatch.delenv(v, raising=False)
    me = os.getpid()
    monkeypatch.setattr(GK, "process_table", lambda: [
        {"pid": me, "ppid": 990202, "name": "python.exe", "created": 300},
        {"pid": 990202, "ppid": 990201, "name": "bash.exe", "created": 200},
        {"pid": 990201, "ppid": 1, "name": "explorer.exe", "created": 100, "exe": "C:\\Windows\\explorer.exe"}])
    monkeypatch.setattr(GK, "_system_exe", lambda exe, windows=None: bool(exe))   # a root must sit in a system folder
    monkeypatch.setattr(GK, "_console", lambda stream: True)    # the owner is at a console
    GK.forget_caller()
    monkeypatch.setattr(GK, "runtime_sessions", lambda: [])


def as_terminal(monkeypatch):
    owner_shell(monkeypatch)
    monkeypatch.setattr(C, "is_terminal", lambda *a, **k: True)
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)


# ---- request --------------------------------------------------------------------------------------------
def test_request_files_one_owner_item_per_project(gh, capsys):
    beta = gh.projects / "beta-tool"
    rc, out, err = request(capsys, beta)
    assert rc == 0, err
    assert "Requested" in out and "stays blocked" in out
    issue = gh.get(REPO, 1)
    assert issue["title"] == "Allow CI runners in beta-tool?"
    assert "gk:owner" in gh.labels_of(REPO, 1)
    text = issue["comments"][0]["body"]
    assert "ci allow" in text and str(beta) in text and "arm hardware" in text and "ci deny" in text
    rc, out, err = request(capsys, beta, "the second ask, same project")
    assert rc == 0, err
    d = gh.load()["repos"][REPO]["issues"]
    assert list(d) == ["1"] and len(d["1"]["comments"]) == 2           # deduplicated: same item
    reqs = CI.load_requests()
    (r,) = reqs.values()
    assert r["ref"] == REPO + "#1" and r["asks"] == 2 and r["state"] == "open"


def test_a_worktree_requests_for_its_project(gh, capsys, tmp_path):
    beta = gh.projects / "beta-tool"
    (beta / ".git" / "worktrees" / "fix-1").mkdir(parents=True)
    wt = tmp_path / "wt" / "fix-1"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: %s\n" % (beta / ".git" / "worktrees" / "fix-1"), encoding="utf-8")
    assert request(capsys, wt)[0] == 0
    assert gh.get(REPO, 1)["title"] == "Allow CI runners in beta-tool?"


def test_request_needs_a_real_reason_and_scrubs_tokens(gh, capsys):
    for bad in ("short", "<why it can't be verified locally>", ""):
        rc, _out, err = request(capsys, gh.projects / "beta-tool", bad)
        assert rc == 2 and "--reason" in err, bad
    assert gh.writes() == []
    tok = "ghp" + "_" + "Ab3" * 12
    assert request(capsys, gh.projects / "beta-tool", "needs the arm runner, see %s" % tok)[0] == 0
    assert tok not in json.dumps(gh.load()) and tok not in json.dumps(CI.load_requests())


def test_nothing_to_request_where_runners_are_allowed(gh, capsys):
    rc, out, _ = request(capsys, gh.projects / "alpha-app")
    assert rc == 0 and "already" in out and gh.writes() == []


def test_request_is_kept_while_the_guard_is_off(gh, capsys):
    gh.profile.write_text("[delivery]\n", encoding="utf-8")
    rc, out, _ = request(capsys, gh.projects / "beta-tool")
    assert rc == 0 and "guard is off" in out and gh.get(REPO, 1)["state"] == "OPEN"


# ---- the user's answer -------------------------------------------------------------------------------
def test_an_agent_cannot_allow_or_deny(gh, capsys):
    request(capsys, gh.projects / "beta-tool")
    for verb in ("allow", "deny"):
        rc, _out, err = ci(capsys, verb, str(gh.projects / "beta-tool"))
        assert rc == 2 and "on the board" in err and "terminal" not in err and "Nothing was changed" in err
    assert not os.path.exists(G.approved_path())
    assert gh.get(REPO, 1)["state"] == "OPEN"


def test_allow_adds_the_project_and_closes_the_request(gh, capsys, monkeypatch):
    beta = gh.projects / "beta-tool"
    request(capsys, beta)
    as_terminal(monkeypatch)
    rc, out, err = ci(capsys, "allow", str(beta))
    assert rc == 0, err
    assert "Closed %s#1" % REPO in out
    assert gh.get(REPO, 1)["state"] == "CLOSED"
    assert "Approved" in gh.get(REPO, 1)["comments"][-1]["body"]
    assert [os.path.normcase(f) for f in G.approved_folders()] == [os.path.normcase(str(beta))]
    assert G.allowed(G.allow_list() + G.approved_folders(), str(beta))
    assert CI.state_of(str(beta)) == "allowed"
    rc, out, _ = request(capsys, beta)
    assert "already" in out and len(gh.load()["repos"][REPO]["issues"]) == 1
    _rc, out, _ = ci(capsys, "list")
    assert "allowed" in out and "No open requests" in out


def test_deny_keeps_it_blocked_and_refuses_new_requests(gh, capsys, monkeypatch):
    beta = gh.projects / "beta-tool"
    request(capsys, beta)
    as_terminal(monkeypatch)
    assert ci(capsys, "deny", str(beta))[0] == 0
    assert gh.get(REPO, 1)["state"] == "CLOSED" and "Declined" in gh.get(REPO, 1)["comments"][-1]["body"]
    assert G.approved_folders() == [] and CI.state_of(str(beta)) == "denied"
    rc, out, _ = request(capsys, beta)
    assert rc == 1 and out.startswith("No:") and len(gh.load()["repos"][REPO]["issues"]) == 1
    assert ci(capsys, "allow", str(beta))[0] == 0                   # the user can change their answer
    assert CI.state_of(str(beta)) == "allowed"
    assert (Path(G.approved_path()).with_name("ci-runners.toml.bak")).exists()


def test_an_unanswered_request_stays_blocked(gh, capsys):
    request(capsys, gh.projects / "beta-tool")
    assert CI.state_of(str(gh.projects / "beta-tool")) == "blocked"
    rc, out, _ = ci(capsys, "list", "--json")
    data = json.loads(out)
    assert data["setting"] == ["alpha-app"] and len(data["requests"]) == 1 and data["answers"] == []


# ---- old justifications become requests ---------------------------------------------------------------
def test_from_log_turns_old_justifications_into_requests(gh, capsys):
    log = gh.gk / "ci-justifications.jsonl"
    rows = [{"project": "beta-tool", "rule": "trigger", "reason": "a two-hour battery on four cores", "session": "s1"},
            {"project": "beta-tool", "rule": "workflow", "reason": "a two-hour battery on four cores", "session": "s1"},
            {"project": "gamma-lib", "rule": "workflow", "reason": "the release is signed on the runner"}]
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    os.chdir(gh.projects / "alpha-app")
    rc, out, err = ci(capsys, "request", "--from-log", "--repo", REPO)
    assert rc == 0, err
    titles = sorted(i["title"] for i in gh.load()["repos"][REPO]["issues"].values())
    assert titles == ["Allow CI runners in beta-tool?", "Allow CI runners in gamma-lib?"]
    assert not log.exists() and (gh.gk / "ci-justifications.jsonl.converted").exists()
    assert ci(capsys, "request", "--from-log")[1].startswith("No old ci-justification")
