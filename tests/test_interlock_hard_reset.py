"""The destructive interlock's hard-reset rule and its block log (#902).

1. A hard reset git shows loses nothing passes without the acknowledgement; one that loses work, and anything
   the guard cannot read, is still refused.
2. Every rule matches as on the base commit: the only change in verdict is a plain hard reset in a clean
   worktree, proved against a table of the base commit's labels.
3. The block log keeps no more command text than on the base commit: an acknowledgement is matched to its
   refusal by a keyed fingerprint, and an unreadable payload logs only the kind of error.
4. A refusal followed by the acknowledged re-issue of the same command, in the same folder and session, is not
   counted as a repeat; an acknowledgement of another command answers nothing.

Synthetic data only: temp repositories with made-up names, made-up session ids, a temp log.

Run it through the queue with an interpreter that has pytest (the repository's virtual environment), e.g.
`gnomonkit queue run --kind test -- .venv/Scripts/python.exe -m pytest -q tests/test_interlock_hard_reset.py`;
the timing tests assume the machine is not already saturated.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CORE_HOOKS = ROOT / "plugins" / "core" / "hooks"
sys.path.insert(0, str(CORE_HOOKS))

import destructive_interlock as DI  # noqa: E402
import gk_blocks as B  # noqa: E402
from test_session_health import evaluate, healthy_fleet, kinds, world  # noqa: E402,F401 - world is a fixture
from timing_bounds import bound  # noqa: E402

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NOW = 1_800_000_000.0
RESET = "git reset" + " --hard"          # the phrase under test, built once
SID = "cccc0000-0000-4000-8000-00000000000c"


def _labels(cmd, shell="bash"):
    return [h[0] for h in DI.classify(cmd, shell)]


def _run(args, cwd, env):
    r = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, creationflags=NOWIN)
    assert r.returncode == 0, (args, r.stderr)
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A bare remote and a clone whose main matches origin/main, all committed. `g` runs git in the clone."""
    mail = "demo" + chr(64) + "example.invalid"
    gcfg = tmp_path / "gitconfig"
    gcfg.write_text("", encoding="utf-8")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": str(gcfg), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Demo", "GIT_AUTHOR_EMAIL": mail,
           "GIT_COMMITTER_NAME": "Demo", "GIT_COMMITTER_EMAIL": mail}
    remote, clone = tmp_path / "remote.git", tmp_path / "demo"
    _run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], tmp_path, env)
    _run(["git", "clone", "-q", str(remote), str(clone)], tmp_path, env)

    def g(*a):
        return _run(["git", *a], clone, env)

    def commit(name):
        (clone / name).write_text(name, encoding="utf-8")
        g("add", name)
        g("commit", "-q", "-m", name)

    g("checkout", "-q", "-b", "main")
    commit("base.txt")
    commit("second.txt")
    g("push", "-q", "-u", "origin", "main")

    class R:
        path, environ = clone, env
    R.g, R.commit = staticmethod(g), staticmethod(commit)
    return R


def _hook(cmd, cwd, env, tool="Bash", log="off", sid=SID, raw=None):
    payload = {"tool_name": tool, "session_id": sid, "cwd": str(cwd), "tool_input": {"command": cmd}}
    r = subprocess.run([sys.executable, str(CORE_HOOKS / "destructive_interlock.py")],
                       input=json.dumps(payload) if raw is None else raw, capture_output=True, text=True,
                       env={**env, "GNOMONKIT_MEMORY_GLOB": "", "GNOMONKIT_BLOCK_LOG": str(log)},
                       creationflags=NOWIN, timeout=60)
    return r.returncode, r.stderr


# --- 1. a hard reset that loses nothing passes ----------------------------------------------------------------

def test_a_reset_to_where_the_branch_already_is_passes(repo):
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 0
    assert _hook(RESET, repo.path, repo.environ)[0] == 0


def test_a_reset_back_over_a_pushed_commit_passes(repo):
    assert _hook(RESET + " HEAD~1", repo.path, repo.environ)[0] == 0


def test_a_reset_forward_to_a_fetched_branch_passes(repo):
    repo.g("reset", "-q", "--hard", "HEAD~1")       # behind origin/main: the reset fast-forwards
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 0


def test_a_reset_after_a_folder_change_passes(repo, tmp_path):
    assert _hook("cd %s && %s origin/main" % (repo.path.as_posix(), RESET), tmp_path, repo.environ)[0] == 0


def test_an_unpushed_commit_keeps_the_block(repo):
    repo.commit("local-only.txt")
    code, err = _hook(RESET + " origin/main", repo.path, repo.environ)
    assert code == 2 and "hard reset" in err and "loses nothing goes through" in err


def test_an_unpushed_commit_on_another_branch_passes(repo):
    repo.commit("local-only.txt")
    repo.g("branch", "keep-it")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 0


def test_uncommitted_tracked_changes_keep_the_block(repo):
    (repo.path / "base.txt").write_text("edited", encoding="utf-8")
    assert _hook(RESET, repo.path, repo.environ)[0] == 2
    repo.g("add", "base.txt")                         # staged only: still uncommitted
    assert _hook(RESET, repo.path, repo.environ)[0] == 2


def test_an_untracked_file_elsewhere_does_not_keep_the_block(repo):
    (repo.path / "scratch.log").write_text("x", encoding="utf-8")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 0


def test_an_untracked_file_the_target_would_overwrite_keeps_the_block(repo):
    repo.g("reset", "-q", "--hard", "HEAD~1")
    (repo.path / "second.txt").write_text("not in git", encoding="utf-8")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 2


def test_an_untracked_file_where_the_target_needs_a_folder_keeps_the_block(repo):
    repo.g("checkout", "-q", "-b", "side")
    (repo.path / "deep").mkdir()
    (repo.path / "deep" / "inner.txt").write_text("x", encoding="utf-8")
    repo.g("add", "deep/inner.txt")
    repo.g("commit", "-q", "-m", "deep")
    repo.g("push", "-q", "origin", "side")
    repo.g("checkout", "-q", "main")
    (repo.path / "deep").write_text("an untracked file named like the folder", encoding="utf-8")
    assert _hook(RESET + " origin/side", repo.path, repo.environ)[0] == 2


def test_a_folder_change_that_may_not_happen_keeps_the_block(repo, tmp_path):
    dirty = repo.path
    (dirty / "base.txt").write_text("edited", encoding="utf-8")
    clean = tmp_path / "clean"
    _run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(clean)], tmp_path, repo.environ)
    for sep in ("||", "|"):
        cmd = "cd %s %s cd %s; %s" % (dirty.as_posix(), sep, clean.as_posix(), RESET)
        assert _hook(cmd, dirty, repo.environ)[0] == 2, sep
    assert _hook("cd %s && %s" % (clean.as_posix(), RESET), dirty, repo.environ)[0] == 0


def test_one_acknowledgement_answers_one_refusal():
    rows = [{"block": "interlock", "rule": "hard-reset", "session": "s1", "command_id": "a1", "ts": NOW - 50 + i}
            for i in range(3)]
    rows.append({"block": "interlock", "rule": "hard-reset", "session": "s1", "command_id": "a1", "ts": NOW,
                 "outcome": "acknowledged"})
    assert B.acknowledged(rows) == {2}


def test_a_detached_head_with_its_own_commit_keeps_the_block(repo):
    repo.g("checkout", "-q", "--detach")
    repo.commit("detached.txt")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 2


@pytest.mark.parametrize("cmd", [
    RESET + " $TARGET",                               # a variable
    RESET + " origin/*",                              # a glob
    RESET + " ~/x",                                   # a home folder the shell expands
    RESET + " @{u}",                                  # braces
    RESET + " no-such-ref",                           # git cannot resolve it
    RESET + " origin/main -- base.txt",               # a path form
    RESET + " --recurse-submodules origin/main",      # an option the check does not know
    "git fetch -q origin && " + RESET + " origin/main",    # a step before the reset changes what it reads
    RESET + " origin/main; " + RESET + " HEAD",       # two resets
    "(" + RESET + " origin/main)",                    # a subshell
    "cd elsewhere && " + RESET + " origin/main",      # an unknown folder
    "sh -c '" + RESET + " origin/main'",
    'bash -lc "' + RESET + ' origin/main"',
    "echo " + RESET + " origin/main | sh",
    "echo origin/main | xargs " + RESET,
    'eval "' + RESET + ' origin/main"',
    'powershell -Command "' + RESET + ' origin/main"',
    'echo "$(' + RESET + ' origin/main)"',
])
def test_what_the_guard_cannot_read_keeps_the_block(repo, cmd):
    assert _hook(cmd, repo.path, repo.environ)[0] == 2, cmd


def test_a_powershell_reset_keeps_the_block(repo):
    assert _hook(RESET + " origin/main", repo.path, repo.environ, tool="PowerShell")[0] == 2


def test_the_wrong_folder_keeps_the_block(repo, tmp_path):
    assert _hook(RESET + " origin/main", tmp_path, repo.environ)[0] == 2


def test_no_time_left_keeps_the_block(repo, monkeypatch):
    monkeypatch.setattr(DI, "_GIT_BUDGET", 0)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", repo.environ["GIT_CONFIG_GLOBAL"])
    assert DI.lossless_hard_reset(RESET + " origin/main", str(repo.path)) is False


def test_a_reset_with_another_destructive_step_keeps_the_block(repo):
    assert _hook(RESET + " origin/main && git clean -fd", repo.path, repo.environ)[0] == 2


# --- 2. every rule sees what main's rules see -------------------------------------------------------------------
#
# The text-masking change was taken out of this pull request (#905 review): each review round found a way through
# it. The rules must match exactly as on the base commit; the only change in verdict is the intended loosening, a
# plain hard reset in a clean worktree. Proved against a table of the base commit's labels.

BT = "`"
ESC_BT = chr(92) + BT
# Commands the reviews used against the masking, and the text forms it was meant to pass.
BYPASSES = [
    'gh issue create --body "' + BT + "date" + BT + '"; rm -rf /srv/data',
    'git commit -m "' + BT + "date" + BT + '"; ' + RESET + " HEAD~3",
    'git commit -m "' + BT + "date" + BT + '" && git push --force origin main',
    'git commit -m "' + BT + "date" + BT + '"\nrm -rf /srv/data',
    'git commit -m "' + ESC_BT + "x " + BT + RESET + " HEAD~3" + BT + " y" + ESC_BT + '"',
    'git commit -m "' + BT + "echo " + ESC_BT + RESET + " HEAD~3" + ESC_BT + BT + '"',
    'gh issue create --body "' + ESC_BT + "x " + BT + "rm -rf /srv/data" + BT + " y" + ESC_BT + '"',
    'cat <<E"OF"\nhi\nEOF\n' + RESET + " HEAD~3",
    'echo "$(echo \\\') $(' + RESET + ') $(echo \\\')"',
    'echo "$(echo a #)\n' + RESET + ')"',
    'echo "$(echo a;#)\n' + RESET + ')"',
    "gh issue comment 1 --body \"$(cat <<'EOF'\n)\nEOF\n" + RESET + "\n)\"",
    'gh issue comment 1 --body "$(case x in a) ' + RESET + ';; esac)"',
    "git -c alias.z='!" + RESET + "' z",
    'git rebase -x "' + RESET + ' HEAD~1" main',
    'git "-c" "alias.z=!' + RESET + '" z',
    'gh api repos/demo/app/issues -f title=t -f body="the guard refused ' + RESET + ' origin/main"',
    "gh issue create --title t --body \"$(cat <<'EOF'\nit refused " + RESET + " origin/main\nEOF\n)\"",
    "cat > notes.md <<EOF\n$(" + RESET + ")\nEOF",
    'curl -X POST https://api.example.invalid/x -d \'{"body":"' + RESET + '"}\'',
    "cd /srv/clean&true && " + RESET,
]


def _corpus():
    """Every command of the hook's own script test (its CASES list, read without running it), and the bypasses."""
    import ast
    src = (CORE_HOOKS / "test_destructive_interlock.py").read_text(encoding="utf-8")
    cases = next(n.value for n in ast.parse(src).body if isinstance(n, ast.Assign)
                 and any(getattr(t, "id", "") == "CASES" for t in n.targets))
    rows = eval(compile(ast.Expression(cases), "CASES", "eval"), {"__builtins__": {}, "BLOCK": 2, "ALLOW": 0})
    cmds = [c[2] for c in rows if c[2] is not None]
    assert len(cmds) > 100
    return cmds + BYPASSES + [c for _shell, c in QUOTE_SHAPES]


# #910: a quote the parser closed in the wrong place hid the rest of the line from every rule. Each shape is
# (shell, command); every one must be refused.
_Q = '"' + BT + "date" + BT + '"'
QUOTE_SHAPES = [("bash", "echo " + _Q + sep + tail)
                for tail in (RESET + " HEAD~2", "rm -rf /srv/data", "git push --force origin main",
                             "git branch -D feature")
                for sep in (" && ", "; ", " || ", " | ", "\n")] + [
    ("bash", 'echo "$(date)" && ' + RESET + " HEAD~2"),
    ("bash", "echo '" + BT + "date" + BT + "' && " + RESET + " HEAD~2"),
    ("bash", RESET + " HEAD~2 && echo " + _Q),
    ("bash", 'echo "a ' + BT + "date" + BT + ' b" && ' + RESET + " HEAD~2"),
    ("bash", 'echo "' + BT + "echo x" + BT + '" ' + _Q + " && rm -rf /srv/data"),
    ("bash", "echo 'it''s' ; rm -rf /srv/data"),
    ("bash", "echo " + chr(92) + '" ; rm -rf /srv/data ; echo "'),
    ("bash", "echo don" + chr(92) + "'t ; rm -rf /srv/data ; echo 'x"),
    # An unclosed quote before a text sink or a comment: the first reading still finds what it found.
    ("bash", "'\necho rm -rf /srv/data"),
    ("powershell", "' | echo git branch -D x"),
    ("bash", '"echo #git branch -D x'),
    ("bash", 'echo "unclosed ; rm -rf /srv/data'),
    ("powershell", 'Write-Host "a' + BT + '"b" ; Remove-Item -Recurse -Force C:/data'),
    ("powershell", 'Write-Host "C:' + chr(92) + "dir" + chr(92) + '" ; Remove-Item -Recurse -Force C:/data'),
    ("powershell", 'Write-Host ' + _Q + " ; Remove-Item -Recurse -Force C:/data"),
    ("powershell", "Write-Host 'it''s' ; Remove-Item -Recurse -Force C:/data"),
    # The #910 review: quotes nested in a substitution inside double quotes
    ("bash", 'echo "$(cd "/repo" && ' + RESET + ' HEAD~2 && echo "reset")"'),
    ("bash", 'git commit -m "$(git add "a.txt" && rm -rf /srv/data && echo "msg")"'),
    ("bash", 'echo "' + BT + 'cd "/r" && ' + RESET + ' HEAD~2 && echo "ok"' + BT + '"'),
    ("powershell", 'Write-Host "$(Set-Location "C:/r"; Remove-Item -Recurse -Force C:/data; Write-Output "x")"'),
    # a PowerShell backtick escape outside quotes
    ("powershell", "Write-Host " + BT + '"$path' + BT + '"; Remove-Item -Recurse -Force $path; Write-Host "done"'),
    ("powershell", "Write-Output don" + BT + "'t ; Remove-Item -Recurse -Force C:/data ; Write-Output won" + BT + "'t"),
    # bash ANSI-C quoting
    ("bash", "printf $'can" + chr(92) + "'t connect" + chr(92) + "n' ; " + RESET + " HEAD~2 ; echo 'done'"),
    ("bash", "echo $'a" + chr(92) + "'b' && rm -rf /srv/data && echo 'c'"),
    # a lone & (background) after a print command
    ("bash", "echo start & rm -rf /srv/data"),
    ("bash", "grep -q foo f.txt & " + RESET + " HEAD~2"),
    ("powershell", "Write-Host a & Remove-Item -Recurse -Force C:/data"),
    # process substitution, PowerShell grouping, arithmetic shift, an escaped space before #
    ("bash", "grep foo <(rm -rf /srv/data)"),
    ("powershell", "Write-Host (Remove-Item -Recurse -Force C:/data)"),
    ("powershell", "Write-Host @(Remove-Item -Recurse -Force C:/data)"),
    ("bash", "echo $((1<<bits))\n" + RESET + " HEAD~2"),
    ("bash", "echo a" + chr(92) + " #b ; " + RESET + " HEAD~2"),
    # The #910 re-check: an escaped backslash before $'...', $'...' and deep nesting inside a substitution,
    # and arithmetic the shell does not open with $((
    ("bash", "echo " + chr(92) * 2 + "$'a" + chr(92) + "'b' && rm -rf /srv/data && echo 'c'"),
    ("bash", 'echo "$(printf $' + "'a" + chr(92) + "') b' ; rm -rf /srv/data)" + '"'),
    ("bash", "echo $(echo $(echo $(echo $(rm -rf /srv/data))))"),
    ("bash", "echo $[1<<n]\nrm -rf /srv/data\n"),
    ("bash", 'echo $(( "1" << n ))\n' + RESET + " HEAD~2"),
    # The #910 third check: a comment holding `)` inside a multi-line substitution, parentheses or an index
    # inside arithmetic, and a `${...}` holding `)` inside a substitution
    ("bash", 'echo "removed: $(\n  # 1) old builds\n  rm -rf /srv/data\n)"'),
    ("bash", 'echo "removed: $(\n  # a) old builds\n  ' + RESET + ' HEAD~2\n)"'),
    ("bash", 'echo "removed: $(echo x;# 1) old\n  rm -rf /srv/data\n)"'),
    ("powershell", 'Write-Host "removed: $(\n  # 1) old builds\n  Remove-Item -Recurse -Force C:/data\n)"'),
    ("powershell", 'Write-Host "removed: $(\n  <# 1) old #> Remove-Item -Recurse -Force C:/data\n)"'),
    ("bash", "echo $(( (x+(y)) << n ))\nrm -rf /srv/data\n"),
    ("bash", "echo $[ a[1] << n ]\nrm -rf /srv/data\n"),
    ("bash", 'echo "$(echo ${v%)} ; rm -rf /srv/data)"'),
    ("bash", 'echo "$(echo ${v%)} ; ' + RESET + ' HEAD~2)"'),
    # The #910 fourth check: a # glued to a ) or after an escaped space continues the word; it is no comment
    ("bash", 'echo "$(echo ' + "'\"'" + ' $(date)#)" ; rm -rf /srv/data ; echo "\n)"'),
    ("bash", 'echo "$(printf ' + "'\"'" + ' $(id)#)" && rm -rf /srv/data && echo "\n)"'),
    ("bash", 'echo "$(echo ' + "'\"'" + ' a' + chr(92) + ' #)" && rm -rf /srv/data && echo "\n)"'),
    ("bash", 'git status ; echo "$(echo ' + "'\"'" + ' $(date)#)" ; rm -rf /srv/data ; echo "\n)"'),
    ("bash", 'echo "$(echo ' + "'\"'" + ' $(date)#)" ; ' + RESET + ' HEAD~2 ; echo "\n)"'),
    ("bash", 'echo "$(echo ' + "'\"'" + ' a' + chr(92) + '\t#)" ; rm -rf /srv/data ; echo "\n)"'),
    ("powershell", 'Write-Host "$(Write-Output ' + "'\"'" + ' $(Get-Date)#)" ; Remove-Item -Recurse -Force C:/data ; '
                   'Write-Host "\n)"'),
]


@pytest.mark.parametrize("shell,cmd", QUOTE_SHAPES)
def test_a_misread_quote_does_not_hide_the_rest_of_the_line(shell, cmd):
    assert DI.classify(cmd, shell), (shell, cmd)


def _base_table():
    """The base commit's labels for every corpus command (tests/interlock_base_labels.json, written once from
    `git show 0aa3d0f:plugins/core/hooks/destructive_interlock.py`): a frozen table, so the test needs no git
    history and keeps guarding after the merge. A deliberate rule change later updates the rows it changes."""
    data = json.loads((ROOT / "tests" / "interlock_base_labels.json").read_text(encoding="utf-8"))
    return {r["command"]: r for r in data["rows"]}


def test_the_base_table_covers_the_whole_corpus():
    table = _base_table()
    assert sorted(table) == sorted(set(_corpus())) and len(table) > 100


@pytest.mark.parametrize("shell", ["bash", "powershell"])
def test_every_rule_matches_what_the_base_commit_matches(shell):
    table = _base_table()
    differ = [c for c in table if [h[0] for h in DI.classify(c, shell)] != table[c][shell]]
    assert differ == []


def test_the_hook_decides_as_the_base_commit_except_a_clean_plain_reset(repo):
    # At the base every listed action was refused here unless acknowledged (no corpus command is a branch delete
    # git shows merged), so its verdict is 2 exactly then. In a clean worktree only the plain reset now passes.
    table = _base_table()
    plain = [RESET + " origin/main", "cd %s && %s" % (repo.path.as_posix(), RESET)]
    want = {c: (2 if table[c]["bash"] and "# interlock-ok:" not in c else 0) for c in table}
    for c in plain:
        want.setdefault(c, 2)
    got = {c: _hook(c, repo.path, repo.environ)[0] for c in want}
    differ = sorted(c for c in want if got[c] != want[c])
    assert differ == sorted(set(plain))           # the one intended loosening, and only it
    assert all(got[c] == 0 for c in plain)


# --- 4. a refusal answered by the acknowledged re-issue is not a repeat --------------------------------------

def test_the_acknowledged_reissue_is_logged(tmp_path):
    log = tmp_path / "blocks.jsonl"
    cmd = RESET + " origin/main  # interlock-ok: status clean, nothing unpushed"
    assert _hook(cmd, tmp_path, dict(os.environ), log=log)[0] == 0
    (row,) = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert row["outcome"] == "acknowledged" and row["rule"] == "hard-reset" and row["session"] == SID


def test_acknowledged_leaves_out_only_refusals_the_same_session_answered():
    hr = {"block": "interlock", "rule": "hard-reset", "command_id": "a1"}
    fp = {"block": "interlock", "rule": "force-push", "command_id": "b2"}
    rows = [
        {**hr, "session": "s1", "ts": NOW - 50},
        {**hr, "session": "s2", "ts": NOW - 40},
        {**hr, "session": "s1", "ts": NOW - 30, "outcome": "acknowledged"},
        {**hr, "session": "s1", "ts": NOW - 20},   # after the answer
        {**fp, "session": "s2", "ts": NOW - 10},
        {**fp, "session": "s3", "ts": NOW - 5, "outcome": "acknowledged"},
        {**fp, "session": "s2", "ts": NOW - 4, "command_id": "c3", "outcome": "acknowledged"},  # another command
        {**hr, "session": "s4", "ts": NOW - 3},
        {**hr, "session": "s4", "ts": NOW - 2, "command_id": None, "outcome": "acknowledged"},  # no fingerprint
    ]
    assert B.acknowledged(rows) == {0}


def test_alerts_do_not_count_answered_refusals(tmp_path, monkeypatch):
    log = tmp_path / "blocks.jsonl"
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(log))
    seg = RESET + " origin/main"
    for i, sid in enumerate(("s1", "s2", "s3")):
        B.record("interlock", "hard reset", sid, "shell", now=NOW - 100 + i, command=seg)
        B.record("interlock", "hard reset", sid, "shell", now=NOW - 50 + i, outcome="acknowledged",
                 command=seg)
    assert B.alerts(NOW) == []
    B.record("interlock", "hard reset", "s4", "shell", now=NOW - 10)
    B.record("interlock", "hard reset", "s5", "shell", now=NOW - 9)
    (a,) = B.alerts(NOW)
    assert a["rule"] == "hard-reset" and a["count"] == 2 and a["sessions"] == 2


def test_the_health_finding_leaves_out_answered_refusals_and_says_how_many(world):
    store, entries = healthy_fleet(world)
    blocks = []
    for i in range(4):                                # four sessions refused, each then re-issued with the ack
        blocks.append({"block": "interlock", "rule": "hard-reset", "session": f"s{i}", "command_id": "a1",
                       "ts": NOW - 100 + i})
        blocks.append({"block": "interlock", "rule": "hard-reset", "session": f"s{i}", "command_id": "a1",
                       "ts": NOW - 50 + i, "outcome": "acknowledged"})
    assert kinds(evaluate(world, store, entries, blocks=blocks), "guard-repeats") == []
    blocks += [{"block": "interlock", "rule": "hard-reset", "session": f"t{i}", "ts": NOW - 10 + i} for i in range(3)]
    (g,) = kinds(evaluate(world, store, entries, blocks=blocks), "guard-repeats")
    assert "refused 3 calls" in g["text"] and "in 3 sessions" in g["text"]
    assert "4 more were followed by the acknowledged re-issue" in g["text"]


# --- the #905 review: folders the shell may read differently ------------------------------------------------

def test_a_cd_joined_by_a_semicolon_keeps_the_block(repo, tmp_path):
    # A cd that fails (a folder the shell reads differently) still lets the reset run where the session is.
    dirty = repo.path
    (dirty / "base.txt").write_text("edited", encoding="utf-8")
    clean = tmp_path / "clean"
    _run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(clean)], tmp_path, repo.environ)
    assert _hook("cd %s; %s" % (clean.as_posix(), RESET), dirty, repo.environ)[0] == 2
    assert _hook("cd %s\n%s" % (clean.as_posix(), RESET), dirty, repo.environ)[0] == 2
    assert _hook("cd %s && %s" % (clean.as_posix(), RESET), dirty, repo.environ)[0] == 0


@pytest.mark.parametrize("word,ok", [
    ("C:" + chr(92) + "work" + chr(92) + "clean", False),       # the shell drops the backslashes
    ("../clean", False),                                          # lexical and physical parents can differ
    ("$HOME/clean", False),
    ("sub/clean", False),                                         # CDPATH may find another
    ("./sub/clean", True),
    ("/srv/clean&true", False),                                   # the shell runs cd in the background
    ("-", False),                                                 # cd - goes to the last folder
    ("C:work", False),                                            # drive-relative
    ("C:/work/clean", True),
])
def test_only_folders_the_shell_reads_the_same_way_are_followed(word, ok):
    assert DI._plain_folder(word) is ok


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash maps POSIX paths only on Windows")
def test_a_posix_path_on_windows_is_not_followed():
    assert DI._plain_folder("/tmp/clean") is False and DI._plain_folder("/c/work/clean") is True


def test_a_repository_with_submodules_keeps_the_block(repo):
    (repo.path / ".gitmodules").write_text("", encoding="utf-8")
    repo.g("add", ".gitmodules")
    repo.g("commit", "-q", "-m", "modules")
    repo.g("push", "-q", "origin", "main")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 2


def test_an_unreadable_payload_logs_only_the_kind_of_error(tmp_path):
    pw = "Pw" + "-hunter-" + "77"
    raw = json.dumps({"tool_name": "Bash", "session_id": SID, "cwd": "/srv/private-folder",
                      "tool_input": {"command": "mysql -p" + pw + " shop; rm -rf /srv/data"}})[:-3]
    log = tmp_path / "blocks.jsonl"
    assert _hook("", tmp_path, dict(os.environ), log=log, raw=raw)[0] == 2
    text = log.read_text(encoding="utf-8")
    assert pw not in text and SID not in text and "private-folder" not in text and "/srv/data" not in text
    (row,) = [json.loads(x) for x in text.splitlines()]
    assert row["unreadable"] == "jsondecodeerror" and "summary" not in row and "command_id" not in row


def test_an_acknowledgement_of_another_command_answers_nothing(tmp_path):
    log = tmp_path / "blocks.jsonl"
    env = dict(os.environ)
    assert _hook(RESET + " origin/main", tmp_path, env, log=log)[0] == 2
    assert _hook("git push --force origin main  # interlock-ok: listed", tmp_path, env, log=log)[0] == 0
    assert _hook(RESET + " origin/other  # interlock-ok: listed", tmp_path, env, log=log)[0] == 0
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert B.acknowledged(rows) == set()
    assert _hook(RESET + " origin/main  # interlock-ok: listed", tmp_path, env, log=log)[0] == 0
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert B.acknowledged(rows) == {0}


def test_an_edit_git_status_does_not_show_keeps_the_block(repo):
    (repo.path / "base.txt").write_text("edited", encoding="utf-8")
    repo.g("update-index", "--assume-unchanged", "base.txt")
    assert repo.g("status", "--porcelain", "--untracked-files=no") == ""      # status cannot see it
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 2


def test_a_merge_in_progress_keeps_the_block(repo):
    head = repo.g("rev-parse", "HEAD")
    git_dir = repo.g("rev-parse", "--absolute-git-dir")
    with open(os.path.join(git_dir, "MERGE_HEAD"), "w", encoding="utf-8") as fh:
        fh.write(head + "\n")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 2


@pytest.mark.parametrize("state", ["sequencer", "BISECT_LOG"])
def test_a_paused_pick_series_or_bisect_keeps_the_block(repo, state):
    git_dir = repo.g("rev-parse", "--absolute-git-dir")
    target = os.path.join(git_dir, state)
    if state == "sequencer":
        os.makedirs(target)
    else:
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("git bisect start\n")
    assert _hook(RESET + " origin/main", repo.path, repo.environ)[0] == 2


def _rows(log):
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]


def test_an_acknowledgement_of_another_commit_answers_nothing(tmp_path):
    # Both full commit ids are masked alike in the summary; the fingerprint is of the command as run.
    a, b = (("".join("0123456789abcdef"[(i * k + 1) % 16] for i in range(40))) for k in (7, 11))
    log = tmp_path / "blocks.jsonl"
    env = dict(os.environ)
    assert _hook(RESET + " " + a, tmp_path, env, log=log)[0] == 2
    assert _hook(RESET + " " + b + "  # interlock-ok: listed", tmp_path, env, log=log)[0] == 0
    rows = _rows(log)
    assert rows[0]["command_id"] != rows[1]["command_id"]
    assert B.acknowledged(rows) == set()


def test_an_acknowledgement_in_another_folder_answers_nothing(tmp_path):
    log = tmp_path / "blocks.jsonl"
    env = dict(os.environ)
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    assert _hook("rm -rf build", one, env, log=log)[0] == 2
    assert _hook("rm -rf build  # interlock-ok: listed", two, env, log=log)[0] == 0
    assert B.acknowledged(_rows(log)) == set()
    assert _hook("rm -rf build  # interlock-ok: listed", one, env, log=log)[0] == 0
    assert B.acknowledged(_rows(log)) == {0}


def test_an_acknowledgement_on_its_own_line_answers_its_refusal(tmp_path):
    log = tmp_path / "blocks.jsonl"
    env = dict(os.environ)
    assert _hook("rm -rf build", tmp_path, env, log=log)[0] == 2
    assert _hook("# interlock-ok: listed build\nrm -rf build", tmp_path, env, log=log)[0] == 0
    assert B.acknowledged(_rows(log)) == {0}


def test_the_fingerprint_is_keyed_and_holds_no_text(tmp_path):
    log = tmp_path / "blocks.jsonl"
    cmd = "mysql -p" + "Pw-" + "hunter-9" + " shop < restore.sql"
    assert _hook(cmd, tmp_path, dict(os.environ), log=log)[0] == 2
    (row,) = _rows(log)
    key = (tmp_path / "blocks.jsonl.key").read_bytes()
    assert len(key) == 32
    import hashlib
    import hmac
    plain = hashlib.sha256((str(tmp_path) + chr(0) + cmd).encode()).hexdigest()
    assert row["command_id"] not in plain
    assert row["command_id"] == hmac.new(key, (str(tmp_path) + chr(0) + cmd).encode(), hashlib.sha256).hexdigest()[:32]


def test_without_a_key_a_refusal_is_never_answered(tmp_path, monkeypatch):
    monkeypatch.setattr(B, "_id_key", lambda path: None)
    assert B.command_id("rm -rf build", "/srv/x", str(tmp_path / "blocks.jsonl")) is None


def test_the_log_keeps_no_more_command_text_than_the_base_commit(tmp_path):
    # The row's keys are main's (time, block, rule, session, target, summary) plus the fingerprint, and the
    # summary keeps its cut.
    log = tmp_path / "blocks.jsonl"
    cmd = "echo start && " + RESET + " origin/" + "-".join(["alpha"] * 60)
    assert _hook(cmd, tmp_path, dict(os.environ), log=log)[0] == 2
    (row,) = _rows(log)
    assert set(row) == {"ts", "block", "rule", "session", "target", "summary", "command_id"}
    assert len(row["summary"]) <= B.SUMMARY_MAX


def test_a_branch_delete_whose_folder_the_readings_disagree_on_keeps_the_block(repo):
    # The two readings of the quotes split it differently (here the first hides a `cd`): the pass check cannot
    # know which folder the delete runs in, so it does not pass it.
    repo.g("branch", "feature")
    assert DI.lossless_branch_deletes("git branch -D feature", str(repo.path)) is True
    bs = chr(92)
    cmd = "echo " + bs + "' ; cd /other ; echo " + bs + "' ; git branch -D feature"
    assert DI.lossless_branch_deletes(cmd, str(repo.path)) is False


def test_the_strict_reading_stays_linear_on_unclosed_quotes():
    import time
    cmd = "Write-Host " + '"' + (chr(96) + '"') * 20000
    t0 = time.perf_counter()
    DI.classify(cmd, "powershell")
    assert time.perf_counter() - t0 < bound(3.0)


@pytest.mark.parametrize("shell,cmd", [
    ("bash", "rm -rf /srv/data ; echo " + "a" * 50000),
    ("bash", "rm -rf /srv/data ; echo " + "ab " * 20000),
    ("bash", "rm -rf /srv/data ; echo " + "$(" * 20000),
    ("powershell", "Remove-Item -Recurse -Force C:/data ; Write-Host " + "$(" * 20000),
    ("bash", "rm -rf /srv/data ; echo $((" + "1<<" * 20000),
    ("powershell", "Remove-Item -Recurse -Force C:/data ; Write-Host " + "(a) " * 20000),
    ("bash", "rm -rf /srv/data ; echo " + '"a $( b" ' * 3000),
    ("bash", "rm -rf /srv/data ; echo " + "x & " * 10000),
    ("bash", "docker compose down -v ; echo " + '"$(' * 600),
    ("powershell", "Remove-Item -Recurse -Force C:/data ; Write-Host " + '"$(' * 600),
], ids=lambda v: v if v in ("bash", "powershell") else "%s...(%d chars)" % (v[:24], len(v)))
def test_long_or_deeply_nested_input_is_refused_in_time(shell, cmd):
    # The hook's time limit: past it the call is not blocked. Nesting is read without recursion.
    import time
    t0 = time.perf_counter()
    assert DI.classify(cmd, shell)
    assert time.perf_counter() - t0 < bound(3.0)


@pytest.mark.parametrize("shell,cmd", [
    ("bash", "rm -rf /srv/data ; echo " + "$(" * 10000),
    ("bash", "rm -rf /srv/data ; echo " + "$((" * 6667),
    ("bash", "rm -rf /srv/data ; echo " + (BT + "$(") * 6667),
    ("bash", "rm -rf /srv/data ; echo " + (BT + "$( ") * 2500 + "x" + (" )" + BT) * 2500),
    ("bash", "rm -rf /srv/data ; echo " + ("$(" + BT + "echo a" + BT) * 2000),
    ("powershell", "Remove-Item -Recurse -Force C:/data ; Write-Host " + "$(" * 10000),
    ("powershell", "Remove-Item -Recurse -Force C:/data ; Write-Host " + "$((" * 6667),
], ids=lambda v: v if v in ("bash", "powershell") else "%s...(%d chars)" % (v[:24], len(v)))
def test_a_substitution_is_read_once_per_level(shell, cmd, monkeypatch):
    # The #910 third check: each substitution was read again under both readings at every level, so 20,000
    # characters of `$(` took seconds. Each distinct text is read once per level now. Counted, not timed (#959):
    # a wall-clock bound failed on a slower CI runner although every text was read once.
    real = DI.classify
    reads = []

    def counted(text, sh="bash", _depth=0, _seen=None):
        reads.append((text, _depth))
        return real(text, sh, _depth, _seen)
    monkeypatch.setattr(DI, "classify", counted)        # the recursion looks classify up by name, so it counts too
    assert DI.classify(cmd, shell)
    assert len(reads) == len(set(reads))                # no text read twice at one level (without it: thousands)


def test_a_read_past_the_time_limit_refuses():
    # Past the hook's own timeout Claude Code lets the call through, so a long command is read in a child process
    # with a limit of its own; one that does not finish in time is refused, never passed.
    big = "echo " + "a" * (DI._IN_PROCESS_MAX + 10)
    assert DI.classify_in_time(big, "bash") == []
    assert DI.classify_in_time("rm -rf /srv/data ; " + big, "bash")[0][0] == "recursive delete"
    assert [h[0] for h in DI.classify_in_time(big, "bash", limit=0.001)] == ["unreadable command"]
    assert DI.classify_in_time("echo short", "bash") == []                    # short: read in this process


def test_a_reading_that_fails_keeps_the_other_readings_labels_and_refuses(monkeypatch):
    real = DI.segments

    def broken(cmd, shell="bash", strict=False):
        if strict:
            raise RecursionError("synthetic")
        return real(cmd, shell, strict)
    monkeypatch.setattr(DI, "segments", broken)
    assert "recursive delete" in [h[0] for h in DI.classify("rm -rf /srv/data", "bash")]
    assert DI.classify("echo harmless", "bash")              # cannot be read: refused, never let through


def _every_rule(text):
    """Every rule searched, no prefilter: what _rule_hits() and raw_hits() must agree with."""
    import re
    return [label for label, pat, _d in DI.DESTRUCTIVE if re.search(pat, text, re.I)]


# Characters re.I matches to an ASCII letter that str.lower() or casefold() do not fold to it (#910 fifth check).
_FOLDS = {"i": ("\u0131", "\u0130"), "s": ("\u017f",), "k": ("\u212a",)}


@pytest.mark.parametrize("text", [
    "gsut\u0131l rm -r gs://b/p", "gsut\u0130l rm -r gs://b/p", "w\u0131pefs -a /dev/sdc", "w\u0130pefs -a /dev/sdc",
    "sgd\u0131sk --zap-all /dev/sdc", "rd C:/x /\u017f",
])
def test_a_letter_re_i_folds_does_not_skip_a_rule(text):
    for shell in ("bash", "powershell"):
        assert [h[0] for h in DI.classify(text, shell)] == _every_rule(text) != [], (shell, text)
    assert [h[0] for h in DI.raw_hits(text)] == _every_rule(text)


def test_a_rule_is_skipped_only_when_its_match_cannot_be_there():
    # Each rule is searched only when its required text is in the segment (_NEEDS). For every corpus command and
    # its variants with each foldable letter swapped for a character re.I folds to it, the prefilter drops no
    # rule that matches.
    texts = _corpus() + ["RM -RF /SRV/DATA", "Git Reset --HARD HEAD~1"]
    for text in texts:
        variants = [text] + [text.replace(a, b) for a, bs in _FOLDS.items() for b in bs if a in text] \
            + [text.replace(a.upper(), b) for a, bs in _FOLDS.items() for b in bs if a.upper() in text]
        for v in variants:
            want = _every_rule(v)
            assert [h[0] for h in DI._rule_hits(v)] == want, v
            assert sorted({h[0] for h in DI.raw_hits(v)}) == sorted(set(want)), v


@pytest.mark.parametrize("word", ["dd ", "rm ", "git push "])
def test_nested_long_words_are_read_no_slower_than_before(word):
    # The #910 fourth check: under the old in-process limit, `dd ` repeated in four nested substitutions took
    # about twice as long as before. Each segment is searched once now, whichever reading split it.
    import time
    pad = word * ((15_850 - 40) // len(word))
    cmd = "cat $(cat $(cat $(cat " + pad + "))) ; rm -rf /srv/data"
    t0 = time.perf_counter()
    assert [h[0] for h in DI.classify_in_time(cmd, "bash")] == ["recursive delete"]
    assert time.perf_counter() - t0 < bound(3.0)


@pytest.mark.parametrize("cmd", [
    "echo " + "git reset " * 10_000 + "&& " + RESET + " HEAD~1",
    "echo " + "git branch " * 10_000 + "&& git branch -D feature",
], ids=["hard reset", "branch delete"])
def test_one_deadline_covers_the_whole_decision(cmd, tmp_path):
    # The #910 fourth check: the pass checks after the reading had no limit, so a padded reset or delete ran past
    # the hook's timeout and went through. One deadline covers the reading and the checks; past it, refused.
    import time
    t0 = time.perf_counter()
    hits, passes = DI.decide(cmd, "bash", str(tmp_path / "none"), deadline=time.monotonic() + 1.0)
    assert hits and passes is False
    # the deadline was 1 s; the bug this catches ran past the hook's 30 s, so 1 s plus a loaded runner's slack
    assert time.perf_counter() - t0 < 1.0 + bound(0.8)
    hits, passes = DI.decide("echo hello", "bash", str(tmp_path), deadline=time.monotonic() - 1)
    assert [h[0] for h in hits] == ["unreadable command"] and passes is False


def test_the_hook_refuses_a_padded_reset_within_its_timeout(repo):
    import time
    t0 = time.perf_counter()
    code, err = _hook("echo " + "git reset " * 25_000 + "&& " + RESET + " HEAD~1", repo.path, repo.environ)
    assert code == 2 and time.perf_counter() - t0 < 25


def test_the_hook_reads_a_long_command_in_time(repo):
    pad = " ; echo " + "a" * (DI._IN_PROCESS_MAX + 10)
    assert _hook("echo hello" + pad, repo.path, repo.environ)[0] == 0
    assert _hook("rm -rf /srv/data" + pad, repo.path, repo.environ)[0] == 2
