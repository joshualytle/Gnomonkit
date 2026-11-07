"""gnomonkit project new / sync against a fake `gh` whose repositories are local bare git repos.

Synthetic data only: made-up repositories under example-org, served by tests/fake_gh.py and
tests/fake_gh_repos.py, the only `gh` on PATH, so nothing reaches GitHub.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins", "core"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_gh  # noqa: E402
import fake_gh_repos  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402

REF = "example-org/template-app"
SETTINGS = {"enabledPlugins": {"core@example-market": True, "memory@example-market": True},
            "extraKnownMarketplaces": {"example-market": {"source": {"source": "github", "repo": "example-org/market"}}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_")):
            monkeypatch.delenv(k, raising=False)
    fake = fake_gh.install(tmp_path / "gh")
    monkeypatch.setenv("PATH", str(fake.bindir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_GH_DIR", str(fake.folder))
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.chdir(tmp_path)
    C._CACHE.clear()
    d = fake.load()
    d["repos"][REF] = fake_gh_repos.new_repo()
    ref = d["repos"][REF]
    ref["settings"] = {"allow_rebase_merge": True, "allow_squash_merge": False, "allow_merge_commit": False,
                       "delete_branch_on_merge": True, "has_wiki": False, "node_id": "ignored-by-the-command"}
    ref["rulesets"] = [{"id": 1, "name": "main", "target": "branch", "enforcement": "active",
                        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                        "rules": [{"type": "required_linear_history"}, {"type": "pull_request"}],
                        "bypass_actors": [{"actor_id": 999, "actor_type": "RepositoryRole"}]}]
    ref["labels"] += [{"name": "gk:owner", "color": "123456", "description": "Needs the owner"}]
    ref["files"] = {
        ".claude/settings.json": json.dumps(dict(SETTINGS, permissions={"allow": ["Bash(rm:*)"]})),
        ".github/ISSUE_TEMPLATE/bug.md": "---\nname: Bug\n---\n",
        ".github/workflows/ci.yml": "jobs:\n  t:\n    runs-on: [self-hosted, lab]\n",
        ".github/workflows/hosted.yml": "jobs:\n  t:\n    runs-on: ubuntu-latest\n"}
    fake.save(d)
    fake.root = tmp_path / "projects"
    yield fake


def run(capsys, *argv):
    rc = gnomonkit.main(["project", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def new(capsys, env, *extra, name="fresh-app"):
    return run(capsys, "new", name, "--reference", REF, "--root", str(env.root), *extra)


def git(path, *args):
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout.strip()


def test_new_without_yes_prints_the_plan_and_creates_nothing(env, capsys):
    rc, out, err = new(capsys, env)
    assert rc == 0, err
    assert "nothing has been created" in out and "--yes" in out
    assert "example-org/fresh-app" in out and "memory:integrate-memory" in out
    assert "example-org/fresh-app" not in env.load()["repos"]
    assert not env.root.exists()
    assert not [a for a in env.writes() if a[:2] == ["repo", "create"]]
    assert not [c for c in env.calls() if c["args"][:2] == ["repo", "create"]]


def test_new_creates_a_private_repo_copies_the_setup_and_opens_a_pr(env, capsys):
    rc, out, err = new(capsys, env, "--yes")
    assert rc == 0, err
    d = env.load()
    r = d["repos"]["example-org/fresh-app"]
    assert r["visibility"] == "PRIVATE"
    assert any(c["args"][:3] == ["repo", "create", "example-org/fresh-app"] and "--private" in c["args"]
               for c in env.calls())
    # merge settings: only the known keys, none of the reference's other fields
    assert r["settings"] == {"allow_rebase_merge": True, "allow_squash_merge": False, "allow_merge_commit": False,
                             "delete_branch_on_merge": True, "has_wiki": False}
    # ruleset copied without the reference's bypass list
    assert [x["name"] for x in r["rulesets"]] == ["main"] and "bypass_actors" not in r["rulesets"][0]
    names = {x["name"]: x for x in r["labels"]}
    assert names["gk:owner"]["color"] == "123456" and {"gk:work", "gk:open", "gk:review"} <= set(names)
    # the work happens through one pull request
    assert len(r["prs"]) == 1 and r["prs"][0]["head"] == "chore/bootstrap" and r["prs"][0]["base"] == "main"
    assert "pull/1" in out and "memory:integrate-memory" in out
    clone = env.root / "fresh-app"
    assert git(clone, "log", "main", "--format=%s") == "Initial commit"
    assert git(clone, "ls-remote", "--heads", "origin").count("refs/heads/") == 2
    files = git(clone, "ls-tree", "-r", "--name-only", "chore/bootstrap").split("\n")
    assert sorted(files) == [".claude/settings.json", ".github/ISSUE_TEMPLATE/bug.md", ".github/workflows/ci.yml",
                             "CLAUDE.md"]
    settings = json.loads((clone / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings == SETTINGS      # the plugins, and nothing else of the reference's permissions
    assert "fresh-app" in (clone / "CLAUDE.md").read_text(encoding="utf-8")
    assert git(clone, "log", "-1", "--format=%ae") == "42+synthetic-user@users.noreply.github.com"


def test_new_falls_back_to_branch_protection_when_there_are_no_rulesets(env, capsys):
    d = env.load()
    d["repos"][REF]["rulesets"] = []
    d["repos"][REF]["protection"] = {"required_linear_history": {"enabled": True}, "enforce_admins": {"enabled": True},
                                     "allow_force_pushes": {"enabled": False},
                                     "required_status_checks": {"strict": True, "contexts": ["test"]}}
    env.save(d)
    rc, out, err = new(capsys, env, "--yes")
    assert rc == 0, err
    prot = env.load()["repos"]["example-org/fresh-app"]["protection"]
    assert prot["required_linear_history"] is True and prot["enforce_admins"] is True
    assert prot["required_status_checks"] == {"strict": True, "contexts": ["test"]}
    assert prot["restrictions"] is None


def test_new_refuses_a_repo_that_already_exists_and_a_folder_in_the_way(env, capsys):
    d = env.load()
    d["repos"]["example-org/fresh-app"] = fake_gh_repos.new_repo()
    env.save(d)
    rc, out, err = new(capsys, env, "--yes")
    assert rc == 2 and "already exists on GitHub" in err and "project sync" in err
    (env.root / "other-app").mkdir(parents=True)
    rc, out, err = new(capsys, env, "--yes", name="other-app")
    assert rc == 2 and "already exists" in err
    assert "example-org/other-app" not in env.load()["repos"]


def test_new_needs_a_reference_and_a_root(env, capsys):
    rc, out, err = run(capsys, "new", "x-app", "--root", str(env.root))
    assert rc == 2 and "projects.reference_repo" in err
    rc, out, err = run(capsys, "new", "x-app", "--reference", REF)
    assert rc == 2 and "projects.root" in err
    rc, out, err = run(capsys, "new", "bad name!", "--reference", REF, "--root", str(env.root))
    assert rc == 2 and "not a repository name" in err


def test_new_reads_the_reference_and_root_from_the_profile(env, capsys):
    assert gnomonkit.main(["profile", "set", "projects.reference_repo=" + REF,
                           "projects.root=" + str(env.root)]) == 0
    capsys.readouterr()
    C._CACHE.clear()
    rc, out, err = run(capsys, "new", "fresh-app")
    assert rc == 0, err
    assert "nothing has been created" in out and str(env.root) in out


def test_gh_failure_is_reported_not_a_traceback(env, capsys):
    env.fail("auth")
    rc, out, err = new(capsys, env, "--yes")
    assert rc == 2 and "gh auth login" in err


def seed_remote(env, capsys, name="existing-app"):
    rc, out, err = new(capsys, env, "--yes", name=name)
    assert rc == 0, err
    return env.root / name


def test_sync_clones_a_repo_that_is_not_local_and_wires_the_plugins(env, capsys):
    clone = seed_remote(env, capsys)
    import shutil
    shutil.rmtree(clone, onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
    rc, out, err = run(capsys, "sync", "existing-app", "--reference", REF, "--root", str(env.root))
    assert rc == 0, err
    assert "existing-app: cloned" in out and "memory:integrate-memory" in out
    local = json.loads((clone / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert local["enabledPlugins"] == SETTINGS["enabledPlugins"]
    assert "example-market" in local["extraKnownMarketplaces"]
    # the tracked settings file is untouched
    assert git(clone, "status", "--porcelain", "--", ".claude/settings.json") == ""


def test_sync_fast_forwards_a_clean_clone_and_never_overwrites(env, capsys):
    clone = seed_remote(env, capsys)
    git(clone, "switch", "main")
    other = env.root / "second"
    git(env.root, "clone", "-q", git(clone, "remote", "get-url", "origin"), str(other))
    git(other, "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "--allow-empty", "-m", "more")
    git(other, "push", "-q", "origin", "main")
    rc, out, err = run(capsys, "sync", "existing-app", "--reference", REF, "--root", str(env.root))
    assert rc == 0, err
    assert "existing-app: updated" in out
    assert git(clone, "log", "-1", "--format=%s") == "more"
    # an existing local plugin entry keeps its value
    p = clone / ".claude" / "settings.local.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    data["enabledPlugins"]["core@example-market"] = False
    p.write_text(json.dumps(data), encoding="utf-8")
    assert run(capsys, "sync", "existing-app", "--reference", REF, "--root", str(env.root))[0] == 0
    assert json.loads(p.read_text(encoding="utf-8"))["enabledPlugins"]["core@example-market"] is False


def test_sync_only_fetches_a_dirty_clone_or_one_on_another_branch(env, capsys):
    clone = seed_remote(env, capsys)           # left on chore/bootstrap
    rc, out, err = run(capsys, "sync", "existing-app", "--reference", REF, "--root", str(env.root))
    assert rc == 0 and "not updated: on chore/bootstrap" in out
    git(clone, "switch", "main")
    (clone / "scratch.txt").write_text("keep me", encoding="utf-8")
    rc, out, err = run(capsys, "sync", "existing-app", "--reference", REF, "--root", str(env.root))
    assert "not updated: uncommitted changes" in out
    assert (clone / "scratch.txt").read_text(encoding="utf-8") == "keep me"


def test_sync_all_uses_the_profile_list_and_reports_each_failure(env, capsys):
    seed_remote(env, capsys, "app-one")
    assert gnomonkit.main(["profile", "set", "projects.repos=example-org/app-one,example-org/missing-app"]) == 0
    capsys.readouterr()
    C._CACHE.clear()
    rc, out, err = run(capsys, "sync", "--all", "--reference", REF, "--root", str(env.root), "--json")
    assert out, err
    data = json.loads(out)
    assert rc == 2
    by = {r["repo"]: r for r in data["results"]}
    assert by["example-org/app-one"]["status"].startswith("fetched")
    assert by["example-org/missing-app"]["status"] == "failed"
    assert data["memory_integration"] is True


def test_sync_wants_a_name_or_all(env, capsys):
    rc, out, err = run(capsys, "sync", "--reference", REF, "--root", str(env.root))
    assert rc == 2 and "NAME, or --all" in err
    rc, out, err = run(capsys, "sync", "--all", "--reference", REF, "--root", str(env.root))
    assert rc == 2 and "projects.repos is empty" in err
