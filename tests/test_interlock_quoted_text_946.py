"""The destructive interlock reads a quoted argument of a script as text (#946).

A command whose only mention of an irreversible action is a quoted argument of an interpreter running a script
file (`python notes.py add "<sentence naming the command>"`) runs nothing destructive, so it passes. Every way
the same words become a command (plain, after `cd`, compound, `git -C`, a shell given a script, ssh, eval,
xargs, a substitution, a here-document, an env prefix, a pipe into a shell) is still refused.

Synthetic data only: the dangerous phrases are built from fragments at runtime.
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

BT = "`"
RESET = "git reset" + " --hard"
RMRF = "rm -" + "rf /srv/demo-data"
FPUSH = "git push --" + "force origin main"
DROP = "DROP " + "TABLE sessions"
NOTE = "python notes.py add "


def _labels(cmd, shell="bash"):
    return [h[0] for h in DI.classify(cmd, shell)]


# --- text: passes ---------------------------------------------------------------------------------------------

PASSES = [
    # the reported shape: a note naming the reset, then a close with a proof, no git command at all
    "cd ./demo && " + NOTE + '"the guard refused ' + RESET + ' origin/main" --ball me --check 1d; '
    "python notes.py close 12 --proof " + '"no ' + RESET + ' was run"',
    NOTE + '"' + RESET + '"',
    NOTE + "'" + RESET + "'",
    'python3 -u tools/notes.py --note "' + RESET + ' HEAD~2"',
    'py -3 notes.py "' + RESET + '"',
    '"C:/Program Files/Python311/python.exe" notes.py add "' + RESET + '"',
    'node scripts/note.mjs "' + RESET + '"',
    # the other rules' text in a note: the same reading
    NOTE + '"never run ' + RMRF + ' here"',
    NOTE + '"we do not ' + FPUSH + '"',
    NOTE + '"' + "git branch -" + "D feature" + '"',
    NOTE + '"' + "git clean -" + "fdx" + '"',
    NOTE + '"' + "docker volume " + "rm demo" + '"',
    # git -C is read by the git rules, and what they let through stays through
    "git -C /srv/demo clean -" + "nfd",
    "git -C /srv/demo push --force-with-lease origin feature",
    "git -C /srv/demo reset --soft HEAD~1",
]


@pytest.mark.parametrize("cmd", PASSES)
def test_a_quoted_argument_of_a_script_is_text(cmd):
    assert _labels(cmd) == [], cmd


# --- commands: still refused ----------------------------------------------------------------------------------

REFUSED = [
    RESET,
    RESET + " HEAD~2",
    "cd /srv/demo && " + RESET,
    "cd ./demo && " + NOTE + '"x"; ' + RESET,
    NOTE + '"x" && ' + RESET + " HEAD~1",
    NOTE + '"x"\n' + RESET,
    NOTE + '"x" || ' + RESET,
    "git -C /srv/demo reset" + " --hard",
    "git -C /srv/demo reset" + " --hard origin/main",
    "git -C /srv/demo -C sub reset" + " --hard",
    "cd /srv && git -C demo reset" + " --hard HEAD~1",
    # git -C before the other git rules' subcommands (missed before this change)
    "git -C /srv/demo push --" + "force origin main",
    "git -C /srv/demo push -" + "f origin main",
    "git -C /srv/demo clean -" + "fdx",
    'git -C "/srv/demo dir" reset' + " --hard",
    'git -C "/srv/demo dir" push -' + "f origin main",
    "git -c core.pager=cat reset" + " --hard",
    'bash -c "' + RESET + '"',
    "sh -c '" + RESET + "'",
    'powershell -Command "' + RESET + '"',
    'pwsh -c "' + RESET + '"',
    'cmd /c "' + RESET + '"',
    'eval "' + RESET + '"',
    "echo HEAD | xargs -I{} sh -c '" + RESET + " {}'",
    "xargs " + RESET + " < revs.txt",
    'ssh demo-host "' + RESET + '"',
    'ssh demo-host "cd /srv && ' + RESET + '"',
    # a substitution runs even inside double quotes, as the argument of a script
    NOTE + '"$(' + RESET + ')"',
    NOTE + '"before $(' + RESET + ') after"',
    NOTE + '"before ' + BT + RESET + BT + ' after"',
    NOTE + BT + RESET + BT,
    # here-documents fed to a shell, or to the script's stdin
    "bash <<EOF\n" + RESET + "\nEOF",
    "sh <<'EOF'\ncd /srv/demo\n" + RESET + "\nEOF",
    NOTE + '"x" <<EOF\n' + RESET + "\nEOF",
    "cat <<EOF | bash\n" + RESET + "\nEOF",
    # env-var prefixes
    "GIT_DIR=/srv/demo/.git " + RESET,
    "env GIT_DIR=/srv/demo/.git " + RESET,
    "sudo " + RESET,
    # an interpreter given code, not a script file
    "python -c \"import os; os.system('" + RESET + "')\"",
    "node -e \"require('child_process').execSync('" + RESET + "')\"",
    "perl -e 'system(\"" + RESET + "\")'",
    # a script whose output is piped into a shell, or run under a prefix this does not read
    NOTE + '"' + RESET + '" | sh',
    "sudo " + NOTE + '"' + RESET + '"',
    "xargs " + NOTE + '"' + RESET + '"',
    # the other rules as commands
    RMRF,
    "cd /srv && " + RMRF,
    'bash -c "' + RMRF + '"',
    NOTE + '"x"; ' + FPUSH,
    NOTE + '"$(' + FPUSH + ')"',
    # SQL in a quoted argument has no reading but as SQL that runs
    'python db.py "' + DROP + '"',
]


@pytest.mark.parametrize("cmd", REFUSED)
def test_a_real_command_is_still_refused(cmd):
    assert _labels(cmd), cmd


def test_powershell_reads_a_script_argument_as_text_and_a_command_as_a_command():
    assert _labels(NOTE + '"' + RESET + '"', "powershell") == []
    assert _labels(NOTE + '"x"; ' + RESET, "powershell")
    assert _labels(NOTE + '"$(' + RESET + ')"', "powershell")


def test_the_hook_lets_the_reported_shape_through_and_refuses_the_reset():
    env = {**os.environ, "GNOMONKIT_BLOCK_LOG": "off", "GNOMONKIT_MEMORY_GLOB": ""}

    def run(cmd):
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": "", "session_id": "demo"}
        return subprocess.run([sys.executable, str(CORE_HOOKS / "destructive_interlock.py")],
                              input=json.dumps(payload), capture_output=True, text=True, env=env,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode

    assert run(PASSES[0]) == 0
    assert run(NOTE + '"x" && ' + RESET + " HEAD~1") == 2


# --- review of the first version ------------------------------------------------------------------------------

# A group the shell runs, written as an argument after the script file: its quoted text is a command (must-fix 1).
GROUPS = [
    ("bash", "python a.py >(sh -c " + '"' + RESET + '")'),
    ("bash", "python a.py 2> >(sh -c " + '"' + RESET + '")'),
    ("bash", "python a.py <(bash -c " + "'" + RMRF + "')"),
    ("powershell", "python a.py (iex " + '"Remove-Item -Rec' + 'urse -Force C:/data")'),
    ("powershell", "python a.py @(cmd /c " + '"rd /' + 's /q C:/data")'),
    ("powershell", "python a.py {iex " + '"' + RESET + '"}'),
]


@pytest.mark.parametrize("shell,cmd", GROUPS)
def test_a_group_after_the_script_is_still_judged(shell, cmd):
    assert _labels(cmd, shell), (shell, cmd)


# Shapes the shell reads differently from a plain "script then text" (nice-to-haves 3 to 5).
NOT_A_SCRIPT = [
    "python -m.py " + '"' + RESET + '"',              # an attached option value, not a file
    "python -c.py " + '"' + RESET + '"',
    "python a.py" + '"' + RESET + '"',                # glued: one word, another file name
    "./python a.py " + '"' + RESET + '"',             # a relative program path: a local wrapper
    "bin/node a.js " + '"' + RESET + '"',
]


@pytest.mark.parametrize("cmd", NOT_A_SCRIPT)
def test_what_is_not_plainly_a_script_keeps_its_quotes_judged(cmd):
    assert _labels(cmd), cmd


# git global options before the subcommand (nice-to-have 7): still the same command.
GIT_OPTS = [
    "git --no-pager reset" + " --hard",
    "git --git-dir=/srv/demo/.git reset" + " --hard",
    "git --work-tree /srv/demo reset" + " --hard",
    "git -C /srv/demo --no-pager reset" + " --hard",
    "git -P reset" + " --hard",
    "git --no-pager push --" + "force origin main",
    "git --no-pager clean -" + "fdx",
]


@pytest.mark.parametrize("cmd", GIT_OPTS)
def test_git_global_options_do_not_hide_the_subcommand(cmd):
    assert _labels(cmd), cmd


@pytest.mark.parametrize("cmd", ["git -C x status", "git --no-pager log -5", "git -C x push origin main",
                                 "git -c a=b status", "git --no-pager diff --stat"])
def test_git_global_options_alone_are_not_refused(cmd):
    assert _labels(cmd) == [], cmd


# Many `-C` (or other option) words before a subcommand no rule lists: the rules must not backtrack exponentially,
# or the decision runs past the hook's time and the call goes through (must-fix 2). Run in a child with a hard
# timeout so a regression fails instead of hanging the suite.
@pytest.mark.parametrize("word", ["-C", "-C x", '-C "a b"', "--no-pager", "-c", "--git-dir x"])
def test_repeated_git_options_are_read_in_linear_time(word):
    line = "git " + " ".join([word] * 60) + " status; echo done"
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import destructive_interlock as D; "
            "t = time.monotonic(); [D.raw_hits(sys.argv[2]) for _ in range(3)]; D.classify(sys.argv[2]); "
            "print(time.monotonic() - t)")
    r = subprocess.run([sys.executable, "-c", code, str(CORE_HOOKS), line], capture_output=True, text=True,
                       timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert r.returncode == 0, r.stderr
    assert float(r.stdout.strip()) < 2.0, (word, r.stdout)
