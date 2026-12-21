"""Tests for plugins/core/hooks/release_gap.py: the gap between a development branch and its last
public release, and the once-a-day session-start nudge. Synthetic throwaway repositories only."""
import importlib.util
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "plugins", "core", "hooks", "release_gap.py")
SPEC = importlib.util.spec_from_file_location("release_gap_under_test", HOOK)
rg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rg)

DAY = 86400
T0 = 1_700_000_000  # a fixed synthetic epoch; every commit date is relative to it

MANIFEST = "README.md\nCHANGELOG.md\nplugins/**\n!plugins/**/__pycache__/**\n"
CONFIG = {"public_repo": "someone/thing", "dev_remote": "origin", "public_branch": "public/main",
          "source_ref": "origin/main"}


def sh(repo, *args, when=None):
    env = dict(os.environ)
    if when is not None:
        stamp = "@%d +0000" % when
        env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def write(repo, files):
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def commit(repo, files, msg, when, delete=()):
    write(repo, files)
    for name in delete:
        sh(repo, "rm", "-q", name)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", msg, when=when)
    sh(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return sh(repo, "rev-parse", "HEAD")


def release(repo, version, when):
    """A public release commit holding exactly the manifest's files of HEAD, on origin/public/main."""
    manifest = rg.load_manifest(MANIFEST)
    lines = []
    for line in sh(repo, "ls-tree", "-r", "-z", "HEAD").split("\0"):
        if line:
            meta, path = line.split("\t", 1)
            if rg.allowed(path, manifest):
                lines.append(line)
    env = dict(os.environ, GIT_INDEX_FILE=str(repo / ".git" / "release-index"))
    subprocess.run(["git", "read-tree", "--empty"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=repo, env=env, check=True,
                   input="\0".join(lines) + "\0", text=True)
    tree = subprocess.run(["git", "write-tree"], cwd=repo, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()
    parent = sh(repo, "rev-parse", "--verify", "-q", "refs/remotes/origin/public/main^{commit}") if \
        subprocess.run(["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/public/main"], cwd=repo,
                       capture_output=True).returncode == 0 else None
    args = ["commit-tree", tree, "-m", "Release " + version] + (["-p", parent] if parent else [])
    rel = sh(repo, *args, when=when)
    sh(repo, "update-ref", "refs/remotes/origin/public/main", rel)
    sh(repo, "tag", "v" + version, rel)
    return rel


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "dev"
    r.mkdir()
    sh(r, "init", "-q", "-b", "main")
    for k, v in (("user.name", "someone"), ("user.email", "1+someone@users.noreply.github.com"),
                 ("commit.gpgsign", "false"), ("tag.gpgsign", "false")):
        sh(r, "config", k, v)
    commit(r, {
        "README.md": "A generic tool.\n",
        "CHANGELOG.md": "# Changelog\n\n## core 1.0.0\n\n- first\n",
        "plugins/core/.claude-plugin/plugin.json": json.dumps({"name": "core", "version": "1.0.0"}),
        "plugins/core/hooks/a.py": "print('a')\n",
        "CLAUDE.md": "working notes\n",
        "release/public-manifest.txt": MANIFEST,
        "release/config.json": json.dumps(CONFIG),
    }, "start", T0)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    return r


def test_nothing_waiting_right_after_a_release(repo):
    release(repo, "0.1.0", T0 + 3600)
    gap = rg.compute(str(repo), now=T0 + 30 * DAY)
    assert gap["changes"] == 0 and gap["files_differ"] == 0 and not gap["due"]
    assert gap["last_tag"] == "v0.1.0" and gap["base_exact"]
    assert gap["verdict"] == "0 public-facing changes since v0.1.0: the public repository is current"


def test_only_commits_touching_published_paths_count(repo):
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"CLAUDE.md": "more notes\n"}, "private notes", T0 + 2 * DAY)
    commit(repo, {"plugins/core/hooks/__pycache__/a.pyc": "x"}, "cache", T0 + 3 * DAY)  # excluded by `!`
    commit(repo, {"plugins/core/hooks/a.py": "print('b')\n",
                  "plugins/core/.claude-plugin/plugin.json": json.dumps({"name": "core", "version": "1.1.0"}),
                  "CHANGELOG.md": "# Changelog\n\n## core 1.1.0\n\n- second\n\n## core 1.0.0\n\n- first\n"},
           "core 1.1.0", T0 + 4 * DAY)
    commit(repo, {"README.md": "A generic tool, documented.\n"}, "docs", T0 + 5 * DAY)
    gap = rg.compute(str(repo), now=T0 + 14 * DAY + 60)
    assert gap["changes"] == 2
    assert [c["subject"] for c in gap["commits"]] == ["core 1.1.0", "docs"]
    assert gap["oldest_days"] == 10 and gap["due"]
    assert gap["changelog"] == ["core 1.1.0"]
    assert gap["plugins"] == {"core": {"dev": "1.1.0", "public": "1.0.0"}}
    assert gap["next_version"] == "0.1.1"
    assert gap["verdict"] == ("2 public-facing changes since v0.1.0 (oldest 10 days ago); "
                              "next release 0.1.1: run release_public.py build 0.1.1")


def test_the_base_is_exact_after_a_later_manifest_publishes_more(repo):
    base = commit(repo, {"extras/ci.yml": "weekly: true\n"}, "a config, private for now", T0 + 60)
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"release/public-manifest.txt": MANIFEST + "extras/ci.yml\n"}, "publish the config", T0 + 2 * DAY)
    gap = rg.compute(str(repo), now=T0 + 3 * DAY)
    assert gap["base"] == base and gap["base_exact"]
    assert gap["files_differ"] == 1                         # extras/ci.yml, new on the public side


def test_threshold_comes_from_config(repo):
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"README.md": "changed\n"}, "docs", T0 + 2 * DAY)
    assert not rg.compute(str(repo), now=T0 + 5 * DAY)["due"]                     # 3 days < 7
    cfg = dict(CONFIG, release_after_days=2)
    assert rg.compute(str(repo), cfg, now=T0 + 5 * DAY)["due"]


def test_a_change_undone_before_release_is_no_gap(repo):
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"README.md": "oops\n"}, "change", T0 + 2 * DAY)
    commit(repo, {"README.md": "A generic tool.\n"}, "revert", T0 + 3 * DAY)
    gap = rg.compute(str(repo), now=T0 + 20 * DAY)
    assert gap["files_differ"] == 0 and gap["changes"] == 0 and not gap["due"]


def test_the_latest_of_several_releases_is_the_baseline(repo):
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"README.md": "two\n"}, "docs two", T0 + 2 * DAY)
    release(repo, "0.1.1", T0 + 2 * DAY + 3600)
    commit(repo, {"README.md": "three\n"}, "docs three", T0 + 4 * DAY)
    gap = rg.compute(str(repo), now=T0 + 6 * DAY)
    assert gap["last_tag"] == "v0.1.1" and gap["base_exact"]
    assert [c["subject"] for c in gap["commits"]] == ["docs three"] and gap["next_version"] == "0.1.2"


def test_no_release_yet_counts_everything_published(repo):
    gap = rg.compute(str(repo), now=T0 + DAY)
    assert gap["last_tag"] is None and gap["public"] is None
    assert gap["changes"] == 1 and gap["next_version"] == "0.1.0"
    assert gap["verdict"].startswith("1 public-facing change since the start")


def test_missing_source_ref_is_an_error(repo):
    sh(repo, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(rg.GapError):
        rg.compute(str(repo))


# ---- the session-start nudge ---------------------------------------------------------------------

def test_nudge_only_where_release_config_exists(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    sh(plain, "init", "-q")
    assert rg.find_root(str(plain)) is None
    assert rg.nudge(str(plain)) is None


def test_nudge_says_it_once_a_day_and_only_when_due(repo):
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"README.md": "changed\n"}, "docs", T0 + DAY)
    sub = repo / "plugins" / "core"
    line = rg.nudge(str(sub), today="2030-01-02", now=T0 + 9 * DAY)
    assert line.startswith("Release waiting: 1 public-facing change since v0.1.0 (oldest 8 days ago)")
    assert rg.nudge(str(repo), today="2030-01-02", now=T0 + 9 * DAY) is None      # once a day
    assert rg.nudge(str(repo), today="2030-01-03", now=T0 + 2 * DAY) is None      # not past the threshold
    assert rg.nudge(str(repo), today="2030-01-04", now=T0 + 9 * DAY) is not None


def test_nudge_hook_output_and_off_switch(repo, tmp_path):
    release(repo, "0.1.0", T0 + 3600)
    commit(repo, {"README.md": "changed\n"}, "docs", T0 + DAY)  # long past the threshold by now
    payload = json.dumps({"hook_event_name": "SessionStart", "cwd": str(repo)})
    env = dict(os.environ, GNOMONKIT_HOME=str(tmp_path / "h1"))
    out = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, env=env)
    assert out.returncode == 0
    msg = json.loads(out.stdout)
    assert msg["systemMessage"].startswith("Release waiting: 1 public-facing change since v0.1.0")
    assert msg["hookSpecificOutput"]["additionalContext"] == msg["systemMessage"]
    env = dict(env, GNOMONKIT_HOME=str(tmp_path / "h2"), GNOMONKIT_RELEASE_GAP="off")
    out = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and out.stdout == ""


def test_nudge_hook_is_silent_on_a_broken_checkout(tmp_path):
    bad = tmp_path / "bad"
    (bad / "release").mkdir(parents=True)
    (bad / ".git").mkdir()
    (bad / "release" / "config.json").write_text("{not json", encoding="utf-8")
    payload = json.dumps({"hook_event_name": "SessionStart", "cwd": str(bad)})
    env = dict(os.environ, GNOMONKIT_HOME=str(tmp_path / "h"))
    out = subprocess.run([sys.executable, HOOK], input=payload, capture_output=True, text=True, env=env)
    assert out.returncode == 0 and out.stdout == "" and out.stderr == ""


def test_dispatch_runs_the_nudge_at_session_start():
    sys.path.insert(0, os.path.dirname(HOOK))
    try:
        import dispatch
    finally:
        sys.path.remove(os.path.dirname(HOOK))
    assert ("release_gap", None) in dispatch.HOOKS["SessionStart"]
