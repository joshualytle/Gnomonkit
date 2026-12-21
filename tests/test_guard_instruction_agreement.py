"""Guards and the instructions sessions get must say the same thing (#640).

Two cases where an instruction told sessions to do what a guard refuses:

- checker write guard: callers named a checker's findings file in the dispatch folder or a job's tmp folder,
  and the guard allows only the reviews folder. The rule stays one folder; the caller text now names it, and
  the refusal names the same file there.
- destructive interlock, branch delete: sessions deleting their own merged branch, as every merge section
  says, were refused, `git branch -d` (git's own safe delete) included. A delete git shows loses no commit
  now passes; one that may lose work is still refused.

Synthetic data only: temp repositories with made-up branch names, a temp Gnomonkit home.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE_HOOKS = ROOT / "plugins" / "core" / "hooks"
SD = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"
sys.path.insert(0, str(CORE_HOOKS))

import checker_guard as CG  # noqa: E402
import destructive_interlock as DI  # noqa: E402

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REVIEWS = "~/.gnomonkit/reviews/"


# --- checker write guard ------------------------------------------------------------------------------------

def _checker_write(path):
    return {"session_id": "s1", "tool_name": "Write", "agent_type": "core:checker",
            "tool_input": {"file_path": str(path), "content": "x"}}


@pytest.fixture
def gkhome(tmp_path, monkeypatch):
    home = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    return home


@pytest.mark.parametrize("where", [
    ("dispatch", "reviews", "demo-pr12.md"),          # a findings file in the dispatch folder
    ("dispatch", "review-demo-app-topic.md"),
])
def test_checker_findings_in_the_dispatch_folder_are_refused_and_pointed_home(gkhome, where):
    p = _checker_write(gkhome.joinpath(*where))
    assert CG.refused(p)
    msg = CG.message(p)
    assert os.path.join(str(gkhome), "reviews", where[-1]) in msg


def test_checker_findings_in_a_job_tmp_folder_are_refused_and_pointed_home(gkhome, tmp_path):
    p = _checker_write(tmp_path / "jobs" / "abc123" / "tmp" / "review-findings.md")
    assert CG.refused(p)
    assert os.path.join(str(gkhome), "reviews", "review-findings.md") in CG.message(p)


def test_checker_scratch_scripts_get_the_generic_name(gkhome, tmp_path):
    p = _checker_write(tmp_path / "jobs" / "abc123" / "tmp" / "probe.py")
    assert CG.refused(p)
    assert "probe.py" not in CG.message(p) and "<short-slug>.md" in CG.message(p)


def test_a_refused_checker_is_told_to_say_so(gkhome, tmp_path):
    msg = CG.message(_checker_write(tmp_path / "elsewhere" / "findings.md"))
    assert "VERDICT: NOT WRITTEN" in msg
    assert "VERDICT: NOT WRITTEN" in (ROOT / "plugins" / "core" / "agents" / "checker.md").read_text(encoding="utf-8")


def test_checker_findings_under_reviews_pass(gkhome):
    assert not CG.refused(_checker_write(gkhome / "reviews" / "demo-pr12.md"))


def test_the_default_reviews_folder_is_the_one_the_instructions_name(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_HOME", raising=False)
    assert CG.reviews_dir().replace("\\", "/").endswith("/.gnomonkit/reviews")


@pytest.mark.parametrize("path", [
    SD / "SKILL.md",
    ROOT / "plugins" / "core" / "agents" / "checker.md",
])
def test_instruction_files_name_the_reviews_folder(path):
    assert REVIEWS in path.read_text(encoding="utf-8")


def test_primary_brief_names_the_reviews_folder():
    text = (SD / "dispatch.py").read_text(encoding="utf-8")
    start = text.index("PRIMARY_RULES = ")
    rules = text[start:text.index('"""', text.index('"""', start) + 3)]
    assert "VERDICT" in rules and REVIEWS in rules


def test_the_merge_note_says_what_a_refused_merge_does():
    text = (SD / "dispatch.py").read_text(encoding="utf-8")
    start = text.index("MERGE_NOTE = ")
    note = text[start:text.index('"""', text.index('"""', start) + 3)]
    assert "merge <n>" in note and "refuses the merge" in note and "done --leaving" in note
    assert "do not try another route" in note


# --- destructive interlock: branch delete -------------------------------------------------------------------

def _labels(cmd):
    return [h[0] for h in DI.classify(cmd)]


@pytest.mark.parametrize("cmd", [
    "git branch -d feature-one",
    "git branch --delete feature-one",
    "git branch -d feature-one feature-two",
])
def test_git_safe_delete_is_not_a_hit(cmd):
    assert "branch delete" not in _labels(cmd)


@pytest.mark.parametrize("cmd", [
    "git branch -D feature-one",
    "git branch -d -f feature-one",
    "git branch --delete --force feature-one",
    "git branch -df feature-one",
    "git -C /x/demo branch -D feature-one",
    "git push origin --delete feature-one",
])
def test_forced_deletes_are_hits(cmd):
    assert "branch delete" in _labels(cmd)


def _run(args, cwd, env):
    r = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, creationflags=NOWIN)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A bare remote and a clone. On the remote's main: a merge-committed branch and a rebase-merged one."""
    MAIL = "demo" + chr(64) + "example.invalid"   # built at run time: no address in the source
    gcfg = tmp_path / "gitconfig"
    gcfg.write_text("", encoding="utf-8")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(gcfg), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Demo", "GIT_AUTHOR_EMAIL": MAIL,
           "GIT_COMMITTER_NAME": "Demo", "GIT_COMMITTER_EMAIL": MAIL}
    remote, clone = tmp_path / "remote.git", tmp_path / "demo"
    _run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], tmp_path, env)
    _run(["git", "clone", "-q", str(remote), str(clone)], tmp_path, env)
    g = lambda *a: _run(["git", *a], clone, env)  # noqa: E731

    def commit(name):
        (clone / name).write_text(name, encoding="utf-8")
        g("add", name)
        g("commit", "-q", "-m", name)

    g("checkout", "-q", "-b", "main")
    commit("base.txt")
    g("push", "-q", "-u", "origin", "main")
    # Merged with a merge commit: the branch's commits are on origin/main as they are.
    g("checkout", "-q", "-b", "merged-feature")
    commit("one.txt")
    g("push", "-q", "origin", "merged-feature")
    g("checkout", "-q", "main")
    g("merge", "-q", "--no-ff", "-m", "merge", "merged-feature")
    g("push", "-q", "origin", "main")
    # Rebase-merged: main gets a copy under a new id; the remote branch is deleted, as a merge does.
    g("checkout", "-q", "-b", "rebased-feature")
    commit("two.txt")
    g("push", "-q", "origin", "rebased-feature")
    g("checkout", "-q", "main")
    commit("main-moves.txt")
    g("cherry-pick", "rebased-feature")
    g("push", "-q", "origin", "main")
    g("push", "-q", "origin", "--delete", "rebased-feature")
    # Never pushed: the only copy of its commit.
    g("checkout", "-q", "-b", "unpushed-work")
    commit("three.txt")
    g("checkout", "-q", "main")
    g("remote", "set-head", "origin", "main")
    return clone, env


def _hook(cmd, cwd, env):
    payload = {"tool_name": "Bash", "session_id": "s1", "cwd": str(cwd), "tool_input": {"command": cmd}}
    r = subprocess.run([sys.executable, str(CORE_HOOKS / "destructive_interlock.py")],
                       input=json.dumps(payload), capture_output=True, text=True,
                       env={**env, "GNOMONKIT_MEMORY_GLOB": "", "GNOMONKIT_BLOCK_LOG": "off"},
                       creationflags=NOWIN, timeout=60)
    return r.returncode, r.stderr


def test_force_deleting_a_merge_committed_branch_passes(repo):
    clone, env = repo
    assert _hook("git branch -D merged-feature", clone, env)[0] == 0


def test_force_deleting_a_rebase_merged_branch_passes(repo):
    clone, env = repo
    assert _hook("git branch -D rebased-feature", clone, env)[0] == 0


def test_the_cleanup_line_after_a_merge_passes(repo, tmp_path):
    clone, env = repo
    cmd = "cd %s && git fetch -q --prune origin; git branch -D rebased-feature merged-feature && git log -1" % (
        clone.as_posix())
    assert _hook(cmd, tmp_path, env)[0] == 0


def test_deleting_a_merged_remote_branch_passes(repo):
    clone, env = repo
    assert _hook("git push origin --delete merged-feature", clone, env)[0] == 0


def test_force_deleting_unpushed_work_is_still_refused(repo):
    clone, env = repo
    code, err = _hook("git branch -D unpushed-work", clone, env)
    assert code == 2 and "branch delete" in err and "merge <n>" in err


def test_one_unmerged_branch_in_the_list_keeps_the_block(repo):
    clone, env = repo
    assert _hook("git branch -D merged-feature unpushed-work", clone, env)[0] == 2


@pytest.mark.parametrize("cmd", [
    "git branch -D $B",
    "git branch -D merged-*",
    "for d in a b; do cd $d; done; git branch -D merged-feature",
    "(cd elsewhere && git branch -D merged-feature)",
    "bash -c 'git branch -D unpushed-work'",
    "git branch -D merged-feature; rm -rf build/out",
])
def test_what_the_guard_cannot_read_keeps_the_block(repo, cmd):
    clone, env = repo
    assert _hook(cmd, clone, env)[0] == 2


def test_the_wrong_folder_keeps_the_block(repo, tmp_path):
    clone, env = repo
    assert _hook("git branch -D merged-feature", tmp_path, env)[0] == 2


# --- protected-file guard, rule roles: a variable the line sets to literal names ----------------------------

import grants_guard as GG  # noqa: E402


@pytest.fixture
def dispatch_dir(tmp_path, monkeypatch):
    """A made-up Gnomonkit home whose dispatch folder holds the session records and two notes."""
    home = tmp_path / "gk"
    d = home / "dispatch"
    d.mkdir(parents=True)
    for name in ("roles.json", "notes-one.md", "notes-two.md"):
        (d / name).write_text("{}" if name.endswith(".json") else "# note\n", encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    return d.as_posix()


@pytest.mark.parametrize("line", [
    # A note edited in place through a variable set to its literal name.
    "cd {d}; f=notes-one.md; sed -i 's/a/b/' $f; sed -n 1,3p $f; grep -c x $f",
    # A loop over literal names, printing part of each.
    "cd {d}; for f in notes-one.md notes-two.md; do echo \"=== $f\"; sed -n '1,/^## End/p' $f | grep -v '^$'; done",
    "cd {d} && f=notes-two.md && sed -i 's/a/b/' ${{f}}",
])
def test_literal_variables_naming_other_files_pass(dispatch_dir, line):
    assert GG.command_hit(line.format(d=dispatch_dir), "bash") is None


@pytest.mark.parametrize("line", [
    "cd {d}; f=roles.json; sed -i 's/a/b/' $f",                                  # the value is the records
    "cd {d}; for f in notes-one.md roles.json; do sed -i 's/a/b/' $f; done",   # one value is
    "cd {d}; sed -i 's/a/b/' $f; f=notes-one.md",                              # used before it is set
    "cd {d}; read f; sed -i 's/a/b/' $f",                                      # set by another command
    "cd {d}; f=notes-one.md; read f; sed -i 's/a/b/' $f",
    "cd {d}; f=notes-one.md; export f=roles.json; sed -i 's/a/b/' $f",
    "cd {d}; f=notes-one.md; printf -v f %s roles.json; sed -i 's/a/b/' $f",
    "cd {d}; f=notes-one.md; f+=x; sed -i 's/a/b/' $f",
    "cd {d}; f=$(ls | head -1); sed -i 's/a/b/' $f",                           # not a literal value
    "cd {d}; f=*.json; sed -i 's/a/b/' $f",
    "cd {d}; for f in *; do sed -i 's/a/b/' $f; done",
    "cd {d}; f=notes-one.md | true; sed -i 's/a/b/' $f",                       # set in a pipeline
    "cd {d}; (f=notes-one.md); sed -i 's/a/b/' $f",                            # set in a subshell
    "cd {d}; f=notes-one.md; sed -i 's/a/b/' $g",                              # another, unset variable
    "cd {d}; p=rol; sed -i 's/a/b/' ${{p}}es.json",                              # a name built from parts
])
def test_variables_the_guard_cannot_pin_keep_the_refusal(dispatch_dir, line):
    assert GG.command_hit(line.format(d=dispatch_dir), "bash") == "roles"


# --- #792: two refusals that were wrong ---------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "git branch -D merged-feature 2>&1 | tail -1",
    "git branch -D rebased-feature merged-feature 2>/dev/null; git log -1",
    "git branch -D merged-feature >/dev/null 2>&1",
    "git branch -D merged-feature -q",
])
def test_a_redirect_on_a_lossless_branch_delete_does_not_keep_the_block(repo, cmd):
    clone, env = repo
    assert _hook(cmd, clone, env)[0] == 0


def test_a_redirect_does_not_hide_unpushed_work(repo):
    clone, env = repo
    assert _hook("git branch -D unpushed-work 2>&1 | tail -1", clone, env)[0] == 2


def test_a_redirect_to_a_variable_stays_unreadable(repo):
    clone, env = repo
    assert _hook("git branch -D merged-feature >$LOG", clone, env)[0] == 2


@pytest.mark.parametrize("texts", [
    ["$PY", "/x/gnomonkit.py", "usage", "--help", "2>&1"],
    ["${PY}", "/x/gnomonkit.py", "usage", "ceiling", "--help"],
    ["python", "/x/gnomonkit.py", "usage", "-h"],
])
def test_usage_help_through_a_variable_interpreter_passes(texts):
    assert GG.gk_hit(texts) is None


@pytest.mark.parametrize("texts", [
    ["$PY", "/x/gnomonkit.py", "usage", "ceiling", "all", "80"],
    ["$PY", "/x/gnomonkit.py", "usage", "ceiling"],
    ["find", ".", "-exec", "$PY", "/x/gnomonkit.py", "usage", "ceiling", ";", "--help"],
])
def test_usage_writes_stay_refused_without_help(texts):
    assert GG.gk_hit(texts) == "usage"
