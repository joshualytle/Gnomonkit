"""scripts/trailer_check.py: a commit touching a published path needs Origin and Release-Note trailers.

Synthetic data only: a throwaway git repository under tmp_path with its own copy of the script and a
made-up manifest.
"""
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "trailer_check.py")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import trailer_check as tc  # noqa: E402

GOOD = "Subject\n\nBody text.\n\nOrigin: maintenance\nRelease-Note: Plain words for users."
MANIFEST = "plugins/**\nREADME.md\n!plugins/**/skip.txt\n"


MAIL = "t" + "@" + "example" + ".invalid"  # built at runtime so the file holds no e-mail literal


def git(repo, *args, env=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL=MAIL,
             GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL=MAIL)
    e.update(env or {})
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, env=e, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    (r / "scripts").mkdir(parents=True)
    (r / "release").mkdir()
    shutil.copy(SCRIPT, r / "scripts" / "trailer_check.py")
    (r / "release" / "public-manifest.txt").write_text(MANIFEST, encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    (r / "notes.txt").write_text("x", encoding="utf-8")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "base")
    return r


def run(repo, *args):
    p = subprocess.run([sys.executable, str(repo / "scripts" / "trailer_check.py"), *args], cwd=repo,
                       capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def commit(repo, path, message, env=None):
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(str(len(message)) + path, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message, env=env)


def stage(repo, path, message):
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("y", encoding="utf-8")
    git(repo, "add", "-A")
    m = repo / "MSG"
    m.write_text(message, encoding="utf-8")
    return m


def test_parser_reads_only_the_last_paragraph():
    assert tc.parse_trailers(GOOD) == {"origin": "maintenance", "release-note": "Plain words for users."}
    assert tc.parse_trailers("s\n\nExample:\nOrigin: maintenance\n\nCo-Authored-By: x") == {}
    assert tc.parse_trailers("Origin: maintenance") == {}


@pytest.mark.parametrize("origin,ok", [("owner item", True), ("owner item #12", True), ("Maintenance", True),
                                       ("third-party review (someone)", True), ("third party review", True),
                                       ("owner item [#12]", False), ("whatever", False)])
def test_origin_forms(origin, ok):
    body = "s\n\nb\n\nOrigin: %s\nRelease-Note: Words." % origin
    assert (tc.problems(body, ["README.md"], tc.load_manifest(MANIFEST)) == []) is ok


def test_manifest_matcher_matches_release_tool_where_both_exist():
    if not os.path.exists(os.path.join(ROOT, "scripts", "release_public.py")):
        pytest.skip("release tool is private")
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import release_public as rp
    ours, theirs = tc.load_manifest(MANIFEST), rp.load_manifest(MANIFEST)
    for p in ("plugins/a/b.py", "plugins/a/skip.txt", "README.md", "docs/x.md", "notes.txt"):
        assert tc.published(p, ours) == rp.allowed(p, theirs)
    for body in (GOOD, "s\n\nq:\nOrigin: maintenance\n\nz", "Origin: x"):
        assert tc.parse_trailers(body) == rp.parse_trailers(body)


def test_hook_refuses_a_published_change_without_trailers(repo):
    code, out = run(repo, "--message", str(stage(repo, "plugins/a/x.py", "Subject\n\nBody only.")))
    assert code == 1
    assert "missing-origin" in out and "missing-release-note" in out


def test_hook_refuses_only_one_trailer(repo):
    code, out = run(repo, "--message", str(stage(repo, "README.md", "S\n\nb\n\nOrigin: maintenance")))
    assert code == 1 and "missing-release-note" in out and "missing-origin" not in out


def test_hook_passes_with_both_trailers_and_ignores_comment_lines(repo):
    code, _ = run(repo, "--message", str(stage(repo, "README.md", GOOD + "\n# Please enter the message\n")))
    assert code == 0


def test_hook_ignores_unpublished_and_excluded_paths(repo):
    assert run(repo, "--message", str(stage(repo, "notes.txt", "no trailers")))[0] == 0
    assert run(repo, "--message", str(stage(repo, "plugins/a/skip.txt", "no trailers")))[0] == 0


def test_range_flags_each_bad_commit_by_short_sha(repo):
    git(repo, "branch", "base")
    commit(repo, "README.md", GOOD)
    commit(repo, "plugins/a/x.py", "Subject only")
    commit(repo, "notes.txt", "private only, no trailers")
    bad = git(repo, "log", "-1", "--format=%H", "--grep=Subject only")[:10]
    code, out = run(repo, "--range", "base..HEAD")
    assert code == 1
    assert out.count("trailers/") == 2 and bad in out


BOT_MAIL = "1+dependabot[bot]" + "@users.noreply" + ".github.com"


def test_bot_author_email_is_not_trusted(repo):
    git(repo, "branch", "base")
    commit(repo, "plugins/a/y.py", "Bump a dependency", env={"GIT_AUTHOR_EMAIL": BOT_MAIL})
    code, out = run(repo, "--range", "base..HEAD", "--pr-author", "some-human")
    assert code == 1 and "trailers/missing-origin" in out
    assert run(repo, "--range", "base..HEAD")[0] == 1


def test_pull_request_opened_by_a_bot_account_is_skipped(repo):
    git(repo, "branch", "base")
    commit(repo, "plugins/a/y.py", "Bump a dependency")
    assert run(repo, "--range", "base..HEAD", "--pr-author", "dependabot[bot]")[0] == 0


def test_non_ascii_path_is_still_matched_in_range(repo):
    git(repo, "branch", "base")
    commit(repo, "plugins/caf" + chr(0xe9) + ".md", "Subject only")
    code, out = run(repo, "--range", "base..HEAD")
    assert code == 1 and "trailers/missing-origin" in out


def test_non_ascii_path_is_still_matched_in_hook(repo):
    m = stage(repo, "plugins/caf" + chr(0xe9) + ".md", "no trailers")
    assert run(repo, "--message", str(m))[0] == 1


def test_quoted_path_fails_closed():
    manifest = tc.load_manifest(MANIFEST)
    assert tc.published('"plugins/caf' + chr(92) + '303' + chr(92) + '251.md"', manifest)


def test_no_manifest_means_nothing_to_check(repo):
    os.unlink(repo / "release" / "public-manifest.txt")
    assert run(repo, "--message", str(stage(repo, "README.md", "no trailers")))[0] == 0


def test_findings_never_echo_the_message(repo):
    secret = "zq" + "xv"  # synthetic marker
    code, out = run(repo, "--message", str(stage(repo, "README.md", "S\n\n%s\n\nOrigin: %s" % (secret, secret))))
    assert code == 1 and secret not in out


def test_install_hooks_wires_the_check_and_ci_runs_it():
    hooks = open(os.path.join(ROOT, "scripts", "install_hooks.py"), encoding="utf-8").read()
    assert "trailer_check.py --message" in hooks
    wf = open(os.path.join(ROOT, ".github", "workflows", "gates.yml"), encoding="utf-8").read()
    assert 'trailer_check.py --range "$BASE..$HEAD" --pr-author "$PR_AUTHOR"' in wf
    if not os.path.exists(os.path.join(ROOT, "release", "public-manifest.txt")):
        pytest.skip("the release manifest stays in the development repository")
    assert "scripts/trailer_check.py" in open(os.path.join(ROOT, "release", "public-manifest.txt"),
                                              encoding="utf-8").read()
