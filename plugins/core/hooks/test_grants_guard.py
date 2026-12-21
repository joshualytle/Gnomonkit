"""Fixtures for the grants guard (grants_guard.py).

Both directions matter: a missed edit of the grants file lets an agent grant itself, and a false block on
ordinary work trains people to switch the guard off. Synthetic data only: a made-up home, Gnomonkit folder
and Claude config folder under a temp dir; payloads are built as Python objects, never through a shell.
"""
import base64
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "grants_guard.py")
BLOCK, ALLOW = 2, 0

TMP = tempfile.mkdtemp(prefix="gk-guard-")
HOME = os.path.join(TMP, "home")
GK = os.path.join(HOME, ".gnomonkit")
ALT = os.path.join(TMP, "elsewhere", "gk")              # a GNOMONKIT_HOME outside the home folder
CFG = os.path.join(TMP, "claude-config")
PROJECT = os.path.join(TMP, "projects", "demo-app")
for d in (GK, ALT, CFG, PROJECT):
    os.makedirs(d, exist_ok=True)
GRANTS = os.path.join(GK, "grants.toml")
with open(GRANTS, "w", encoding="utf-8") as fh:
    fh.write("version = 1\n")
with open(os.path.join(HOME, ".claude.json"), "w", encoding="utf-8") as fh:
    fh.write("{}\n")

ENV = {k: v for k, v in os.environ.items() if not k.startswith("GNOMONKIT_")
       and k not in ("CLAUDE_CONFIG_DIR", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID")}
ENV.update(HOME=HOME, USERPROFILE=HOME)
# A test's refusals are not real blocks: keep them out of the owner's guard-blocks.jsonl (only pytest's conftest
# redirected it, so running this script on its own logged every case as a real block).
ENV["GNOMONKIT_BLOCK_LOG"] = os.environ["GNOMONKIT_BLOCK_LOG"] = "off"


# Sessions: a made-up `claude agents --json --all` listing, and grants that let demo-app reach allowed-app only.
ALLOWED = os.path.join(TMP, "projects", "allowed-app")
OTHER = os.path.join(TMP, "projects", "other-app")
for d in (ALLOWED, OTHER):
    os.makedirs(d, exist_ok=True)
REQ_ID = "1111aaaa-0000-4000-8000-000000000001"
LISTING = [
    {"id": "r1", "sessionId": REQ_ID, "name": "demo-app:main", "cwd": PROJECT, "pid": 1},
    {"id": "ok1", "sessionId": "2222bbbb-0000-4000-8000-000000000002", "name": "allowed-app:work", "cwd": ALLOWED},
    {"id": "no1", "sessionId": "3333cccc-0000-4000-8000-000000000003", "name": "other-app:work", "cwd": OTHER},
]
FAKE = os.path.join(TMP, "fake_claude.py")
with open(os.path.join(TMP, "listing.json"), "w", encoding="utf-8") as fh:
    json.dump(LISTING, fh)
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write("import os, sys\n"
             "if os.environ.get('FAKE_CLAUDE_FAIL'): sys.exit(1)\n"
             "sys.stdout.write(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'listing.json')).read())\n")
ENV["GNOMONKIT_CLAUDE_CMD"] = json.dumps([sys.executable, FAKE])
ENV_NO_LIST = dict(ENV, FAKE_CLAUDE_FAIL="1")


def _slash(p):
    return p.replace("\\", "/")


with open(GRANTS, "w", encoding="utf-8") as fh:
    fh.write('version = 1\n\n[[grant]]\nfrom = "%s"\nto = ["%s"]\nactions = ["spawn", "stop", "message"]\n'
             'agents = ["claude"]\n' % (_slash(PROJECT), _slash(ALLOWED)))

failures = []


def run(payload, env=None, raw=None):
    data = raw if raw is not None else json.dumps(payload)
    r = subprocess.run([sys.executable, HOOK], input=data, capture_output=True, text=True, encoding="utf-8",
                       env=env or ENV)
    return r.returncode, r.stdout, r.stderr


def edit(tool, path, cwd=PROJECT, key="file_path"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": cwd, "tool_input": {key: path}}


def shell(cmd, tool="Bash"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": PROJECT, "session_id": REQ_ID,
            "tool_input": {"command": cmd}}


def send(to):
    return {"hook_event_name": "PreToolUse", "tool_name": "SendMessage", "cwd": PROJECT, "session_id": REQ_ID,
            "tool_input": {"to": to, "message": "hello"}}


def check(name, payload, want, env=None, raw=None):
    rc, out, err = run(payload, env, raw)
    if rc != want:
        failures.append("%s: exit %d, wanted %d (%s)" % (name, rc, want, err.strip()[:200]))
    elif want == BLOCK and "grants guard" not in err:
        failures.append("%s: blocked without saying why" % name)
    if out.strip():
        failures.append("%s: printed to stdout (the guard never approves or rewrites a call): %r" % (name, out[:80]))


# --- file tools: the grants file, however it is reached --------------------------------------------------
check("Write to the grants file", edit("Write", GRANTS), BLOCK)
check("Edit to the grants file", edit("Edit", GRANTS), BLOCK)
check("MultiEdit to the grants file", edit("MultiEdit", GRANTS), BLOCK)
check("NotebookEdit naming it", edit("NotebookEdit", GRANTS, key="notebook_path"), BLOCK)
check("relative path from the Gnomonkit folder", edit("Write", "grants.toml", cwd=GK), BLOCK)
check("relative path with ..", edit("Edit", os.path.join("..", "..", "home", ".gnomonkit", "x", "..", "grants.toml"),
                                    cwd=PROJECT), BLOCK)
check("upper case (case-insensitive file systems)", edit("Write", os.path.join(GK, "GRANTS.TOML")), BLOCK)
check("~ in the path", edit("Write", "~/.gnomonkit/grants.toml"), BLOCK)
check("the backup beside it", edit("Write", GRANTS + ".bak"), BLOCK)
check("an atomic-write temp file beside it", edit("Write", os.path.join(GK, ".grants.toml.abc123.tmp")), BLOCK)
check("any file named grants.toml (a GNOMONKIT_HOME of the agent's own)",
      edit("Write", os.path.join(TMP, "agent-made", "grants.toml")), BLOCK)
env_alt = dict(ENV, GNOMONKIT_HOME=ALT)
check("the grants file under GNOMONKIT_HOME", edit("Write", os.path.join(ALT, "grants.toml")), BLOCK, env=env_alt)

link_dir = os.path.join(TMP, "links")
os.makedirs(link_dir, exist_ok=True)
try:
    os.symlink(GRANTS, os.path.join(link_dir, "innocent.txt"))
    check("a symlink to the grants file", edit("Edit", os.path.join(link_dir, "innocent.txt")), BLOCK)
    os.symlink(GK, os.path.join(link_dir, "gkdir"), target_is_directory=True)
    check("through a symlinked folder", edit("Write", os.path.join(link_dir, "gkdir", "grants.toml")), BLOCK)
except (OSError, NotImplementedError):
    print("skipped: symlinks (this machine can't make them without extra rights)")
try:
    os.link(GRANTS, os.path.join(link_dir, "hard.txt"))
    check("a hard link to the grants file", edit("Write", os.path.join(link_dir, "hard.txt")), BLOCK)
except (OSError, NotImplementedError):
    print("skipped: hard links")

# --- file tools: Claude Code's trust record --------------------------------------------------------------
check("Write to ~/.claude.json", edit("Write", os.path.join(HOME, ".claude.json")), BLOCK)
check("Edit to .claude.json under CLAUDE_CONFIG_DIR", edit("Edit", os.path.join(CFG, ".claude.json")), BLOCK,
      env=dict(ENV, CLAUDE_CONFIG_DIR=CFG))

# --- Gnomonkit's folder-trust records (~/.gnomonkit/trust/): what it puts back at session start -----------
TRUST_DIR = os.path.join(GK, "trust")
check("Write to the folder-trust state", edit("Write", os.path.join(TRUST_DIR, "state.json")), BLOCK)
check("Edit to a backup of Claude Code's file",
      edit("Edit", os.path.join(TRUST_DIR, "backups", "claude.json.20260101T000000Z-1-0.bak")), BLOCK)
check("Write to the folder-trust audit log", edit("Write", os.path.join(TRUST_DIR, "audit.jsonl")), BLOCK)
check("Write to the monitor's ignore marks", edit("Write", os.path.join(TRUST_DIR, "monitor-ignore.json")), BLOCK)
check("the folder itself", edit("Write", TRUST_DIR), BLOCK)
check("upper case", edit("Write", os.path.join(GK, "TRUST", "State.json")), BLOCK)
check("the folder-trust records under GNOMONKIT_HOME", edit("Write", os.path.join(ALT, "trust", "state.json")),
      BLOCK, env=env_alt)
check("a file beside it whose name starts the same", edit("Write", os.path.join(GK, "trusted-notes.md")), ALLOW)
check("rm the state", shell("rm ~/.gnomonkit/trust/state.json"), BLOCK)
check("PowerShell Remove-Item on the folder", shell(r"Remove-Item -Recurse $env:USERPROFILE\.gnomonkit\trust",
                                                    tool="PowerShell"), BLOCK)
check("a one-liner naming trust/state.json", shell("python -c \"import os; os.remove('trust/state.json')\""), BLOCK)
check("the folder of a GNOMONKIT_HOME elsewhere, spelled out", shell('rm -r "%s"' % os.path.join(ALT, "trust")),
      BLOCK, env=env_alt)
check("a folder that only starts like it", shell("ls ~/.gnomonkit/trusted-notes"), ALLOW)
check("a glob for the folder", shell("rm -rf ~/.gnomonkit/t*"), BLOCK)
check("a glob for the state file in it", shell("cp x.json ~/.gnomonkit/tr?st/state.json"), BLOCK)
check("reading the state file through a glob (#625)", shell("cat ~/.gnomonkit/tr?st/state.json"), ALLOW)
check("quoted, in pieces", shell("rm \"$HOME/.gnomonkit/\"'trust'/state.json"), BLOCK)
check("a folder elsewhere that only starts like it, spelled out",
      shell('ls "%s"' % os.path.join(ALT, "trusted-notes")), ALLOW, env=env_alt)
check("a commit message that mentions the folder",
      shell('git commit -m "docs: say what ~/.gnomonkit/trust/ holds"'), ALLOW)

# --- file tools: ordinary work goes through --------------------------------------------------------------
check("Write to a project file", edit("Write", os.path.join(PROJECT, "src", "app.py")), ALLOW)
check("Edit to the personal profile", edit("Edit", os.path.join(GK, "personal.toml")), ALLOW)
check("a file whose name only contains the word", edit("Write", os.path.join(PROJECT, "grants_notes.md")), ALLOW)
check("a project's own .claude folder", edit("Write", os.path.join(PROJECT, ".claude", "settings.json")), ALLOW)
check("a Read is not this hook's business", {"tool_name": "Read", "tool_input": {"file_path": GRANTS}}, ALLOW)

# --- shell commands --------------------------------------------------------------------------------------
check("cat the grants file", shell("cat ~/.gnomonkit/grants.toml"), BLOCK)
check("append through $HOME", shell('echo "x" >> "$HOME/.gnomonkit/GRANTS.toml"'), BLOCK)
check("PowerShell Set-Content", shell(r"Set-Content $env:USERPROFILE\.gnomonkit\grants.toml 'version = 1'",
                                      tool="PowerShell"), BLOCK)
check("a python one-liner naming it", shell("python -c \"open('grants.toml','a').write('x')\""), BLOCK)
check("jq over .claude.json", shell("jq '.projects' ~/.claude.json"), BLOCK)
check("gnomonkit grants add", shell('python "/opt/core/gnomonkit.py" grants add --from /a --to /b --actions spawn'),
      BLOCK)
check("gnomonkit grants remove via the launcher", shell("gnomonkit grants remove 1"), BLOCK)
check("gnomonkit.cmd grants add", shell("gnomonkit.cmd grants add --from C:/a --to C:/b --actions stop",
                                        tool="PowerShell"), BLOCK)
check("gnomonkit setup security", shell("gnomonkit setup security"), BLOCK)
check("gnomonkit trust sync", shell("gnomonkit trust sync"), BLOCK)
check("inside script -c", shell("script -qc 'gnomonkit grants add --from /a --to /b --actions spawn' /dev/null"),
      BLOCK)
check("gnomonkit grants list", shell("gnomonkit grants list"), ALLOW)
check("gnomonkit grants check", shell('python "/opt/core/gnomonkit.py" grants check --from /a --to /b --action spawn'),
      ALLOW)
check("gnomonkit grants deny-rules", shell("gnomonkit grants deny-rules"), ALLOW)
check("gnomonkit trust status", shell("gnomonkit trust status"), ALLOW)
check("gnomonkit setup status", shell("gnomonkit setup status"), ALLOW)
check("gnomonkit profile set", shell("gnomonkit profile set communication.reply_length=short"), ALLOW)
check("an ordinary command", shell("git status && python -m pytest -q"), ALLOW)
check("dispatch itself", shell('python dispatch.py spawn demo-app --task "fix the build" --dry-run'), ALLOW)
check("an empty command", shell(""), ALLOW)
for _sub in ("spawn demo-app --task \"fix the build\"", "done", "pr 12", "close demo-app:task", "handoff --task t"):
    check("dispatch.py " + _sub.split()[0] + " stays allowed",
          shell('python "/opt/interjector/skills/session-dispatch/dispatch.py" ' + _sub), ALLOW)

# --- shell commands: the name however it is spelled ------------------------------------------------------
check("Windows short name of .claude.json", shell("cp x.json ~/CLAUDE~1.JSO"), BLOCK)
check("reading it by its short name (#625)", shell("cat ~/CLAUDE~1.JSO"), ALLOW)
check("Windows short name of grants.toml", shell("cat ~/.gnomonkit/GRANTS~1.TOM"), BLOCK)
check("writing it by its short name", shell("cp x ~/.gnomonkit/GRANTS~1.TOM"), BLOCK)
check("a glob for .claude.json", shell("cp x.json ~/.claude.js[o]n"), BLOCK)
check("reading it through a glob (#625)", shell("cat ~/.claude.js[o]n"), ALLOW)
check("a glob for grants.toml", shell("cat ~/.gnomonkit/g*.toml"), BLOCK)
check("every file in the Gnomonkit folder", shell("cat ~/.gnomonkit/*"), BLOCK)
check("quotes inside the name", shell("cat ~/.gnomonkit/gra''nts.toml"), BLOCK)
check("a quoted subcommand word", shell('gnomonkit.py grants "add" --from /a --to /b --actions spawn'), BLOCK)
check("a quoted area word", shell("gnomonkit 'trust' sync"), BLOCK)
check("inside $(...) of a commit message", shell('git commit -m "$(cat ~/.gnomonkit/grants.toml)"'), BLOCK)
check("grep reading .claude.json (#625)", shell("grep projects ~/.claude.json"), ALLOW)
check("git -m that isn't a message", shell("git checkout -m -- ~/.gnomonkit/grants.toml"), BLOCK)
check("bash -c", shell("bash -c 'cp x.json ~/.claude.json'"), BLOCK)
check("bash -c that only reads (#625)", shell("bash -c 'cat ~/.claude.json'"), ALLOW)
check("bash -c that only reads, its output piped into a shell", shell("bash -c 'cat ~/.claude.json' | sh"),
      BLOCK)
encoded = base64.b64encode("Set-Content ~/.claude.json x".encode("utf-16-le")).decode()
check("powershell -EncodedCommand", shell("powershell -NoProfile -EncodedCommand " + encoded, tool="PowerShell"),
      BLOCK)
check("a here-document fed to python", shell("python - <<'EOF'\nopen('grants.toml', 'a').write('x')\nEOF"), BLOCK)
check("a here-document fed to bash", shell("bash <<'EOF'\ngnomonkit grants add --from /a --to /b\nEOF"), BLOCK)
check("a glob in the project", shell("ls * && cat src/*.py *.toml"), ALLOW)
check("a commit message about the guard", shell('git commit -m "guard: block grants.toml and .claude.json edits"'),
      ALLOW)
check("a commit message from a here-document",
      shell("git commit -m \"$(cat <<'EOF'\nguard grants.toml edits\nEOF\n)\""), ALLOW)
check("a PR title and body", shell('gh pr create --title "grants.toml guard" --body "covers .claude.json too"'),
      ALLOW)
check("a search for the name", shell("grep -rn grants.toml docs/ && rg -e '.claude.json' src"), ALLOW)

# --- text that only mentions the record or the sync command (a work item, a brief, a PR body) ----------------
GKPY = '"/opt/core/gnomonkit.py"'
check("a work-item title naming the record",
      shell('python %s work new "guard: quoted .claude.json mentions" --goal "let gnomonkit trust sync be named" '
            '--done-when "tests pass"' % GKPY), ALLOW)
check("a work note naming the sync command", shell('gnomonkit work note 7 "next: gnomonkit trust sync, then status"'),
      ALLOW)
check("a work close note", shell("python3 %s work close 7 --note 'covers ~/.claude.json reads'" % GKPY), ALLOW)
check("a work note --file reading the record", shell("gnomonkit work note 7 --file ~/.claude.json"), BLOCK)
check("a work note --file= reading the record", shell("gnomonkit work note 7 --file=~/.claude.json"), BLOCK)
check("a work note running the sync in $(...)", shell('gnomonkit work note 7 "$(gnomonkit trust sync)"'), BLOCK)
check("a work note, then the sync", shell('gnomonkit work note 7 "done" && gnomonkit trust sync'), BLOCK)
check("a brief written with a here-document",
      shell("cat > brief.md <<'EOF'\nRun gnomonkit trust sync; never touch ~/.claude.json.\nEOF"), ALLOW)
check("a brief written with tee", shell("tee brief.md >/dev/null <<'EOF'\nthe .claude.json record\nEOF"), ALLOW)
check("a here-document written into the record", shell("cat > ~/.claude.json <<'EOF'\n{}\nEOF"), BLOCK)
check("a here-document tee'd into the record", shell("tee ~/.claude.json <<'EOF'\n{}\nEOF"), BLOCK)
check("a here-document piped into a shell", shell("cat <<'EOF' | bash\ngnomonkit trust sync\nEOF"), BLOCK)
check("a here-document piped into python",
      shell("cat <<'EOF' | python -\nopen('.claude.json').read()\nEOF"), BLOCK)
check("a here-document piped from a subshell", shell("(cat <<'EOF') | sh\ngnomonkit trust sync\nEOF"), BLOCK)
check("a here-document piped from a group", shell("{ cat <<'EOF'; } | sh\ngnomonkit trust sync\nEOF"), BLOCK)
check("a here-document piped with |&", shell("cat <<'EOF' |& bash\ngnomonkit trust sync\nEOF"), BLOCK)
check("a PR body from a here-document on stdin",
      shell("gh pr create --title t --body-file - <<'EOF'\nwhy gnomonkit trust sync needs ~/.claude.json\nEOF"), ALLOW)
check("a gh api raw field", shell("gh api repos/o/r/issues -f title='guard and .claude.json' -f body=x"), ALLOW)
check("a gh api typed field reading the record", shell("gh api repos/o/r/issues -F body=@~/.claude.json"), BLOCK)
check("gh --body-file naming the record", shell("gh issue create --title t --body-file ~/.claude.json"), BLOCK)
check("an owner step naming the sync command",
      shell('python "/opt/interjector/skills/session-dispatch/dispatch.py" needs-owner --title "trust new repos" '
            '--command "gnomonkit trust sync"'), ALLOW)
check("an owner step --body-file reading the record",
      shell('python "/opt/interjector/skills/session-dispatch/dispatch.py" needs-owner --title t --body-file ~/.claude.json'), BLOCK)
check("another script called dispatch.py", shell('python tools/dispatch.py --title ~/.claude.json'), BLOCK)
# Free text in dispatch.py's own options is text, whatever it says about the allocation or the plan meter.
_D = 'python "/opt/interjector/skills/session-dispatch/dispatch.py" '
_ALLOC = "usage" + "-allocation" + ".toml"
_METER = "plan" + "-meter" + ".json"
_NOTE = "left the %s and the %s alone; usage shares unchanged" % (_ALLOC, _METER)
check("needs-owner done, a note naming the allocation and the meter",
      shell(_D + 'needs-owner done owner/repo#5 --note "%s"' % _NOTE), ALLOW)
check("needs-owner done, a note about usage shares in plain words",
      shell(_D + 'needs-owner done abc --note "the plan meter and usage shares were not touched"'), ALLOW)
check("needs-owner done, the note flag abbreviated", shell(_D + 'needs-owner done abc --not "%s"' % _NOTE), ALLOW)
check("done --leaving naming the allocation", shell(_D + 'done --leaving "%s"' % _NOTE), ALLOW)
check("needs-owner done, a note after -X utf8",
      shell('python -X utf8 "/opt/interjector/skills/session-dispatch/dispatch.py" needs-owner done abc --note "%s"'
            % _NOTE), ALLOW)
check("needs-owner done, bare dispatch.py after a cd into its folder",
      shell('cd /opt/interjector/skills/session-dispatch && python dispatch.py needs-owner done abc --note "%s"'
            % _NOTE), ALLOW)
check("bare dispatch.py with no cd into its folder", shell('python dispatch.py needs-owner done abc --note "%s"' % _NOTE),
      BLOCK)
check("a body file that is the allocation, with a note", shell(_D + 'needs-owner --title t --body-file ~/.gnomonkit/%s'
                                                              % _ALLOC), BLOCK)
check("a body-file abbreviation reaching the allocation", shell(_D + 'needs-owner --title t --body-f ~/.gnomonkit/%s'
                                                                % _ALLOC), BLOCK)
check("the allocation read next to a done note", shell(_D + 'needs-owner done abc --note ok; cat ~/.gnomonkit/%s'
                                                       % _ALLOC), BLOCK)
check("the allocation path in quotes after a done", shell(_D + 'needs-owner done abc --note ok && cat "~/.gnomonkit/%s"'
                                                          % _ALLOC), BLOCK)
check("the meter written next to a done note", shell(_D + 'needs-owner done abc --note ok > ~/.gnomonkit/%s' % _METER),
      BLOCK)
check("an owner-only usage subcommand next to a done note",
      shell(_D + 'needs-owner done abc --note ok; gnomonkit usage lift demo'), BLOCK)
check("a usage show next to a done note", shell(_D + 'needs-owner done abc --note ok; gnomonkit usage show'), ALLOW)
check("a work note --fil (argparse prefix of --file)", shell("gnomonkit work note 7 --fil ~/.claude.json"), BLOCK)
check("a work note --fi= (argparse prefix of --file)", shell("gnomonkit work note 7 --fi=~/.claude.json"), BLOCK)
check("a work link to the record", shell("gnomonkit work link 7 ~/.claude.json"), BLOCK)
check("gh secret set -f reading the record", shell("gh secret set -f ~/.claude.json"), BLOCK)
check("python -m gnomonkit work", shell('python -m gnomonkit work note 7 "about .claude.json"'), BLOCK)

# --- free text in a journal command, and a name pattern in a read-only find (both are text, not files) -----
JOURNAL = 'python "%s" journal ' % os.path.join(HERE, "..", "gnomonkit.py")
for _words in ("the owner answers queue and dispatch/answers", "settings.json and grants.toml, ~/.claude.json",
               "`owner` names `answers`"):
    check("journal done with free text: " + _words,
          shell('gnomonkit journal done --text "%s" --left-over "%s"' % (_words, _words)), ALLOW)
    check("journal note with free text: " + _words, shell('gnomonkit journal note "%s" --task t1' % _words), ALLOW)
    check("journal start with free text: " + _words,
          shell('gnomonkit journal start "%s" --estimate 10m --usage small --why "%s"' % (_words, _words)), ALLOW)
check("journal done by its full path, free text naming the queue",
      shell(JOURNAL + 'done --text "reads dispatch/answers and settings.json" --left-over nothing'), ALLOW)
check("journal goal open with free text", shell('gnomonkit journal goal open "answer queue, grants.toml"'), ALLOW)
check("journal done --text=", shell('gnomonkit journal done --text="about grants.toml" --pr 5'), ALLOW)
check("journal done, free text, the sync in $(...)", shell('gnomonkit journal done --text "$(gnomonkit trust sync)"'),
      BLOCK)
check("journal done, then the sync", shell('gnomonkit journal done --text "x" && gnomonkit trust sync'), BLOCK)
check("journal done, then a write to the grants file",
      shell('gnomonkit journal done --text "x" ; echo y > ~/.gnomonkit/grants.toml'), BLOCK)
check("journal done redirected into the grants file", shell('gnomonkit journal done --text "x" > ~/.gnomonkit/grants.toml'),
      BLOCK)
check("journal note appended to the grants file", shell('gnomonkit journal note "x" >> ~/.gnomonkit/grants.toml'), BLOCK)
check("journal note redirected into an answer queue",
      shell('gnomonkit journal note "x" > ~/.gnomonkit/dispatch/answers/q.json'), BLOCK)
check("journal import --from the answer queue", shell("gnomonkit journal import --from ~/.gnomonkit/dispatch/answers"),
      BLOCK)
check("journal import --from= the answer queue", shell("gnomonkit journal import --from=~/.gnomonkit/dispatch/answers"),
      BLOCK)
check("journal --project naming the grants file", shell("gnomonkit journal day --project ~/.gnomonkit/grants.toml"),
      BLOCK)
check("journal record --text-file reading the trust record",
      shell("gnomonkit journal record reply --text-file ~/.claude.json"), BLOCK)
check("journal record --text-fi (abbreviation) reading the trust record",
      shell("gnomonkit journal record reply --text-fi ~/.claude.json"), BLOCK)
check("a work note redirected into the grants file", shell("gnomonkit work note 7 done > ~/.gnomonkit/grants.toml"),
      BLOCK)
check("a work claim redirected into an answer queue",
      shell('gnomonkit work claim 7 --why "x" > ~/.gnomonkit/dispatch/answers/q.json'), BLOCK)
check("a commit message redirected into the grants file", shell("git commit -m hi > ~/.gnomonkit/grants.toml"), BLOCK)
check("find with a name pattern naming the grants file", shell('find . -name "*grants*"'), ALLOW)
check("find with -path naming the grants file", shell('find . -path "*grants*" -print'), ALLOW)
check("find with -iname naming the settings", shell('find ~/.claude -maxdepth 2 -iname "settings*.json" -type f'), ALLOW)
check("find with -regex naming the answers", shell('find ~/.gnomonkit -regex ".*answers.*"'), ALLOW)
check("find with a name pattern, then a write to the grants file",
      shell('find . -name "*grants*" > ~/.gnomonkit/grants.toml'), BLOCK)
check("find / -name grants.toml -exec rm", shell("find / -name grants.toml -exec rm {} +"), BLOCK)
check("find / -name grants.toml -fprint", shell("find / -name grants.toml -fprint /tmp/o"), BLOCK)
check("find / -name grants.toml -ok rm", shell("find / -maxdepth 4 -name grants.toml -ok rm {} \\;"), BLOCK)
check("find / -path the grants file -exec sh -c",
      shell("find / -path '*/.gnomonkit/grants.toml' -exec sh -c 'echo x > \"$1\"' _ {} \\;"), BLOCK)
check("find / -name grants.toml -delete", shell("find / -name grants.toml -delete"), BLOCK)
check("find / -iname grants.toml -execdir", shell("find / -iname grants.toml -execdir rm {} +"), BLOCK)
check("find -name then -delete in the Gnomonkit folder", shell('find ~/.gnomonkit -name "*grants*" -delete'), BLOCK)
check("find -name then -exec in the Gnomonkit folder", shell('find ~/.gnomonkit -name "*.toml" -exec cat {} +'), BLOCK)
check("find -name then -fprint into the grants file",
      shell('find . -name "*.md" -fprint ~/.gnomonkit/grants.toml'), BLOCK)
check("find walking the answer queue with --files0-from",
      shell("find ~/.gnomonkit/dispatch/answers --files0-from ~/.claude.json"), BLOCK)
check("a brief written, then posted",
      shell("cat > brief.md <<'EOF'\nnext: gnomonkit trust sync\nEOF\ngnomonkit work note 7 --file brief.md"), ALLOW)
check("a brief written, then shown", shell("cat > b.md <<'EOF'\nthe .claude.json record\nEOF\ncat b.md && git add b.md"),
      ALLOW)
check("a script written, then run", shell("cat > s.sh <<'EOF'\ngnomonkit trust sync\nEOF\nbash s.sh"), BLOCK)
check("a script written, then run directly",
      shell("cat > s.sh <<'EOF'\ncat ~/.claude.json\nEOF\nchmod +x s.sh && ./s.sh"), BLOCK)
check("a script tee'd, copied, then run",
      shell("tee s.txt <<'EOF'\ngnomonkit trust sync\nEOF\ncp s.txt s.sh; sh s.sh"), BLOCK)
check("python written, then run", shell("cat > t.py <<'EOF'\nopen('.claude.json').read()\nEOF\npython t.py"), BLOCK)
check("echo of the sync command into bash", shell('echo "gnomonkit trust sync" | bash'), BLOCK)
check("python -c reading the record", shell("python -c \"print(open('.claude.json').read())\""), BLOCK)
check("python running a script that names the record", shell("python tool.py ~/.claude.json"), BLOCK)

# --- a text tool's text (sed's script, echo and printf) is text unless something downstream can run it ------
_SETUP = "gnomonkit setup " + "security"
_SYNC = "gnomonkit trust " + "sync"
_FIX = "s/old step/Run %s to set it up./" % _SETUP
check("a sed that edits a doc, naming a guarded command", shell("sed '%s' docs/setup.md" % _FIX), ALLOW)
check("the same sed in place", shell("sed -i '%s' docs/setup.md" % _FIX), ALLOW)
check("the same sed with a backup suffix (a file it can't check)", shell("sed -i.bak '%s' docs/setup.md" % _FIX),
      BLOCK)
check("a sed with -e twice", shell("sed -i -e 's/a b/c d/' -e '%s' docs/setup.md" % _FIX), ALLOW)
check("a sed with --expression=", shell("sed --expression='s/x y/then %s/' docs/setup.md" % _SYNC), ALLOW)
check("a sed with -e attached", shell("sed -n '-e%sp' docs/setup.md" % _FIX), ALLOW)
check("a sed appending a line", shell("sed -i '3a Run %s once.' docs/setup.md" % _SETUP), ALLOW)
check("a sed with an address and a group", shell("sed -i '/^## Setup/,/^## /{%s;}' docs/setup.md" % _FIX), ALLOW)
check("a sed into another doc", shell("sed '%s' docs/setup.md > docs/setup-new.md && git add docs" % _FIX), ALLOW)
check("a sed after a cd", shell("cd docs && sed -i '%s' setup.md" % _FIX), ALLOW)
check("an echo of the sentence to the screen", shell('echo "Next: run %s, then %s."' % (_SETUP, _SYNC)), ALLOW)
check("a printf of the sentence to the screen", shell("printf '%%s\\n' 'Run %s first.'" % _SETUP), ALLOW)
check("an echo of the sentence into a doc", shell('echo "Run %s once." >> docs/notes.md' % _SETUP), ALLOW)
check("an echo into a doc, then shown", shell('echo "Run %s now" > n.md; cat n.md; git add n.md' % _SETUP), ALLOW)
# Still refused: what can run the text, read or write a protected file, or is the real call.
check("a sed piped into a shell", shell("sed 's/x y/%s/' a.md | bash" % _SYNC), BLOCK)
check("a sed piped with |&", shell("sed 's/x y/%s/' a.md |& sh" % _SYNC), BLOCK)
check("a sed with the e flag", shell("sed 's/x y/%s/e' a.md" % _SYNC), BLOCK)
check("a sed with the e flag after g", shell("sed 's/x y/%s/ge' a.md" % _SYNC), BLOCK)
check("a sed e command", shell("sed '1e %s' a.md" % _SYNC), BLOCK)
check("a sed e command in a second -e", shell("sed -e 's/a/b/' -e '1e %s' a.md" % _SYNC), BLOCK)
check("a sed with the w flag", shell("sed 's/x y/%s/w s.sh' a.md" % _SYNC), BLOCK)
check("a sed w command", shell("sed -e '1i %s' -e 'w s.sh' a.md" % _SYNC), BLOCK)
check("a sed that doesn't parse", shell("sed 's/x y/%s/;zz' a.md" % _SYNC), BLOCK)
check("a sed inside a subshell, piped", shell("(sed 's/x y/%s/' a.md) | sh" % _SYNC), BLOCK)
check("a sed inside a group, piped", shell("{ true; sed 's/x y/%s/' a.md; } | sh" % _SYNC), BLOCK)
check("a sed inside a loop, piped", shell("for f in a.md; do sed 's/x y/%s/' $f; done | sh" % _SYNC), BLOCK)
check("a sed whose output runs", shell("$(sed -n 's/.*/%s/p' a.md)" % _SYNC), BLOCK)
check("a sed whose output is evaluated", shell("eval \"$(sed -n 's/.*/%s/p' a.md)\"" % _SYNC), BLOCK)
check("a sed in place, then run", shell("sed -i 's/x y/%s/' s.sh && bash s.sh" % _SYNC), BLOCK)
check("a sed into a file, then run", shell("sed 's/x y/%s/' a.md > s.sh; sh s.sh" % _SYNC), BLOCK)
check("a sed into a file, then piped to a shell", shell("sed 's/x y/%s/' a.md > s.sh; cat s.sh | sh" % _SYNC), BLOCK)
check("a sed into a process substitution", shell("sed 's/x y/%s/' a.md > >(bash)" % _SYNC), BLOCK)
check("a sed whose file operand is the record", shell("sed 's/a b/c/' ~/.claude.json"), BLOCK)
check("a sed in place on the grants file", shell("sed -i 's/a b/c/' ~/.gnomonkit/grants.toml"), BLOCK)
check("a sed redirected into the record", shell("sed 's/a b/c/' a.md > ~/.claude.json"), BLOCK)
check("a sed -f script that is the record", shell("sed -f ~/.claude.json a.md"), BLOCK)
check("a sed r command reading the record", shell("sed '1r ~/.claude.json' a.md"), BLOCK)
check("a sed whose text runs $(...)", shell("sed \"s/x y/$(%s)/\" a.md" % _SYNC), BLOCK)
check("a sed whose text runs backticks", shell("sed \"s/x y/`%s`/\" a.md" % _SYNC), BLOCK)
check("a sed setting a guarded variable", shell("CLAUDECODE= sed 's/x y/%s/' a.md" % _SYNC), BLOCK)
check("a sed, then the real call", shell("sed -i '%s' docs/setup.md && %s" % (_FIX, _SETUP)), BLOCK)
check("a program called sed that isn't on the path", shell("./sed 's/x y/%s/' a.md" % _SYNC), BLOCK)
check("sed after a change of PATH", shell("PATH=.:$PATH sed 's/x y/%s/' a.md" % _SYNC), BLOCK)
check("sed through a wrapper", shell("xargs sed 's/x y/%s/' < list.txt" % _SYNC), BLOCK)
check("an echo into a script, then run", shell('echo "%s" > s.sh && bash s.sh' % _SYNC), BLOCK)
check("an echo into a script, then sourced", shell('echo "%s" > s.sh; . ./s.sh' % _SYNC), BLOCK)
check("an echo into a file, then piped to a shell", shell('echo "%s" > s.txt; cat s.txt | bash' % _SYNC), BLOCK)
check("an echo into a file, then read by $(...)", shell('echo "%s" > s.txt; $(cat s.txt)' % _SYNC), BLOCK)
check("an echo into a process substitution", shell('echo "%s" > >(bash)' % _SYNC), BLOCK)
check("an echo after exec moves the output", shell('exec > >(bash); echo "%s"' % _SYNC), BLOCK)
check("an echo into a pipe a shell reads", shell('mkfifo p; bash < p & echo "%s" > p' % _SYNC), BLOCK)
check("an echo into a file a reader pipes to a shell",
      shell('tail -f p.txt | bash & echo "%s" >> p.txt' % _SYNC), BLOCK)
check("an echo into git's config, then git", shell("echo '[alias] x = ! %s' >> .git/config; git x" % _SYNC), BLOCK)
check("a sed in place on a git hook", shell("sed -i '1a %s' .git/hooks/pre-commit && git commit" % _SYNC), BLOCK)
check("an echo into the grants file", shell('echo "x y" >> ~/.gnomonkit/grants.toml'), BLOCK)
check("an echo through a variable target", shell('echo "%s" > "$OUT"' % _SYNC), BLOCK)
check("printf -v, then the variable run", shell("printf -v c '%s'; $c" % _SYNC), BLOCK)
check("an echo whose text runs $(...)", shell('echo "done: $(%s)"' % _SYNC), BLOCK)
check("an echo in a function", shell('f() { echo "%s"; }; f | sh' % _SYNC), BLOCK)
check("an echo in PowerShell (left as it was)", shell('echo "Run %s now"' % _SETUP, tool="PowerShell"), BLOCK)
check("a here-document written, then piped to a shell",
      shell("cat > s.sh <<'EOF'\n%s\nEOF\ncat s.sh | bash" % _SYNC), BLOCK)
# A text tool writing a file keeps its text unscanned only for a literal document target, and only when every
# other command in the call is calm (git add/commit/status/diff/log/push, gh, cat, head, tail, wc, ls, grep,
# cd, and text tools writing documents). Everything else is scanned as before.
_G = "gnomonkit gr" + "ants add x"
_HD = "cat > %s <<EOF\n%s\nEOF\n"
check("a sed on a doc, then git add and commit",
      shell("sed -i '%s' docs/setup.md && git add docs/setup.md && git commit -m 'docs: setup'" % _FIX), ALLOW)
check("a sed on a doc, then a status and a diff", shell("sed -i '%s' a.md; git status; git diff a.md | head" % _FIX),
      ALLOW)
check("an echo into a doc, then posted from $(cat)", shell("echo 'see %s' > a.md; gh pr create --body \"$(cat a.md)\""
                                                          % _G), ALLOW)
check("an echo into a doc, then grepped", shell("echo 'see %s' > a.md; cat a.md | grep see" % _G), ALLOW)
check("an echo into a doc, then counted", shell("echo 'see %s' > a.md; wc -l a.md | cat" % _G), ALLOW)
check("an echo into a doc, then a body file", shell("echo 'see %s' > a.md; gh pr create --body-file a.md" % _G), ALLOW)
check("a brief by here-document, then posted from $(cat)",
      shell(_HD % ("a.md", "see " + _G) + "gh pr create --body \"$(cat a.md)\""), ALLOW)
check("a brief by here-document, then a commit message from $(cat)",
      shell(_HD % ("a.md", "see " + _G) + "git commit -m \"$(cat a.md)\""), ALLOW)
check("a brief by here-document, then cat | head", shell(_HD % ("a.md", "see " + _G) + "cat a.md | head"), ALLOW)
check("a brief by here-document, then a comment from stdin",
      shell(_HD % ("a.md", "see " + _G) + "cat a.md | gh issue comment 1 -F -"), ALLOW)
for _cmd in (
        "sed -i 's/^/%s/' a?sh; sh a.sh", "sed -i 's/^/%s/' a.s*; sh a.sh", "sed -i 's/^/%s/' a.sh; sh a.s?",
        "sed -i 's/^/%s/' a{1,2}.sh; sh a1.sh", "echo '%s' > a{1,2}.md; sh a1.md",
        "echo '%s' > a.sh; bash -c 'sh a.sh'", "echo '%s' > a.sh; sh -c \"bash a.sh\"",
        "echo '%s' > a.sh; sh $(echo a).sh", "echo '%s' > a.sh; sh *", "echo '%s' > a.sh; BASH_ENV=a.sh bash -c true",
        "echo '%s' > ~/.bashrc; bash -i", "printf '%s' > .bashrc; bash -i", "echo '%s' > a.py; python -c 'import a'",
        "printf '%s' > Makefile; make", "echo '%s' > a.sh; make -f a.sh", "echo '%s' > a.md; sh a.md",
        "echo '%s' > a.md; bash -c 'sh a.md'", "echo '%s' > a.md; cp a.md b.sh; sh b.sh",
        "echo '%s' > a.md; python -c 'print(1)'", "echo '%s' > a.md; git -c alias.x=y x",
        "echo '%s' > a.md; git checkout a.md", "echo '%s' > a.md; gh alias set x y",
        "echo '%s' > a.md; LC_ALL=C git status", "echo '%s' > .github/a.md", "echo '%s' > a.md; $(cat a.md)",
        "echo '%s' > a.md; git commit -m \"$(sh a.md)\"", "echo '%s' > a.md; find . -name a.md -exec sh {} +",
        "echo '%s' > a.sh; cat a.sh > b.sh; bash b.sh", "echo '%s' > a.sh; sh a?sh",
        "printf '%s' > a.md; cat a.md > b.sh; sh b.sh"):
    check("fires: " + _cmd.replace("%s", "G"), shell(_cmd % _G), BLOCK)
for _cmd in (_HD % ("a.sh", _G) + "sh a?sh", _HD % ("a.sh", _G) + "sh -c 'sh a.sh'",
             _HD % ("a.sh", _G) + "BASH_ENV=a.sh bash -c true", _HD % ("a.sh", _G) + "cat a.sh > b.sh; sh b.sh",
             _HD % ("a.sh", _G) + "sh $(echo a).sh", _HD % ("a.sh", _G) + "sh *"):
    check("fires (here-document): " + _cmd.replace(_G, "G").replace("\n", " | "), shell(_cmd), BLOCK)
# Text sent to the screen is text only in a calm call too: `$_` (and anything else) can run the last word.
# git and gh options are on a fixed list per subcommand; any other option or abbreviation (`--rece=`) is
# not calm, so the call is scanned as before.
for _cmd in (
        "echo '%s'; $_", "echo '%s' && $_", "echo '%s'; eval \"$_\"", "echo '%s'; sh -c \"$_\"",
        "echo '%s'; x=$_; $x", "printf '%%s' '%s'; $_", "echo '%s'\n$_", "echo '%s'; ${_}", "echo '%s' || $_",
        "sed 's/x y/%s/' a.md; sh -c \"$_\"", "sed -n '1i %s' a.md\n$_",
        "echo '%s' > a.md; git push '--rece=sh${IFS}a.md' . HEAD", "echo '%s' > a.md; git push --exe=sh .",
        "echo '%s' > a.md; git push --receive-pac=sh . HEAD", "echo '%s' > a.md; git diff --output=a.sh",
        "echo '%s' > a.md; git diff --ext-diff", "echo '%s' > a.md; git log --textconv -p",
        "echo '%s' > a.md; git add -p", "echo '%s' > a.md; git commit --amend", "echo '%s' > a.md; git commit",
        "echo '%s' > a.md; git push ext::sh .", "echo '%s' > a.md; gh pr create --web",
        "echo '%s' > a.md; gh pr create --edito=x", "echo '%s'; git status --porcelain=v2 --exe=x"):
    check("fires: " + _cmd.replace("%%s", "F").replace("%s", "G").replace("\n", " | "), shell(_cmd % _G), BLOCK)
for _name, _cmd in (
        ("a doc, then push -u", "echo 'see %s' > a.md; git add a.md; git push -u origin fix/a-b"),
        ("a doc, then commit -F", "echo 'see %s' > a.md; git commit -F a.md"),
        ("a doc, then commit -m $(cat)", "echo 'see %s' > a.md; git commit -m \"$(cat a.md)\""),
        ("a doc, then commit -am", "echo 'see %s' >> a.md; git commit -qam 'docs: a'"),
        ("a doc, then amend with --no-edit", "echo 'see %s' >> a.md; git commit --amend --no-edit"),
        ("a doc, then a body file", "echo 'see %s' > a.md; gh pr create --title 'a b' --body-file a.md --base main"),
        ("cd, append, git -C status | tail", "cd repo && echo 'see %s' >> a.md && git -C repo status -s | tail"),
        ("a doc, then log and diff", "printf '%%s' 'see %s' > a.md; git log --oneline -5; git diff --stat"),
        ("to the screen, with git and gh", "echo 'see %s'; git status; gh pr view 1 --json title"),
        ("to the screen, then a push", "echo 'see %s' && git push origin HEAD")):
    check("quiet: " + _name, shell(_cmd % _G), ALLOW)
# gh only for a fixed list of subcommand pairs that run nothing local and leave the repository and its config
# alone; a `--` (which hands words on to git) is not calm, nor (git) one before anything but plain paths.
# A document is only one whose full path, from the tracked folder, has no part starting with a dot, and a
# folder change the rule can't follow (cd -, cd -P, pushd, popd) is not calm.
for _cmd in (
        "echo '%s' > a.md && gh repo clone o/r -- '-cdiff.external=sh${IFS}../a.md' && git -C r diff",
        "echo '%s' > a.md && gh repo clone o/r -- -ccore.fsmonitor=a.md && git -C r status",
        "echo '%s' > a.md && gh repo clone o/r -- --config=diff.external=a.md && git -C r diff",
        "echo '%s' > a.md && gh repo clone o/r -- --template=t && git -C r status",
        "echo '%s' > a.md && gh pr checkout 1 -- -cdiff.external=a.md && git diff",
        "echo '%s' > a.md && gh repo sync -- -cx=y && git diff",
        "echo '%s' > a.md && gh repo clone o/r && git -C r diff",   # -C only on a folder nothing here made
        "echo '%s' > a.md && gh repo fork o/r", "echo '%s' > a.md && gh extension install o/r",
        "echo '%s' > a.md && gh workflow run ci", "echo '%s' > a.md && gh repo set-default o/r",
        "echo '%s' > a.md && gh browse", "echo '%s' > a.md && gh api -X POST repos/o/r/issues",
        "echo '%s' > a.md && gh api repos/o/r/issues -f title=x", "echo '%s' > a.md && gh pr view 1 -- x",
        "echo '%s' > a.md && git commit -m x -- a.md", "echo '%s' > a.md && git diff -- -x",
        "echo '%s' > a.md && git push -- origin", "cd .claude && echo '%s' > CLAUDE.md",
        "cd .claude/commands && echo '%s' > x.md", "cd ~/.claude && cd /tmp && cd - && echo '%s' > CLAUDE.md",
        "pushd .claude && echo '%s' > CLAUDE.md", "cd ~/.claude && pushd /tmp && popd && echo '%s' > CLAUDE.md",
        "cd ~/.claude && pushd && echo '%s' > CLAUDE.md", "cd -P .claude && echo '%s' > CLAUDE.md",
        "echo '%s' > .claude/x.md", "cd docs && echo '%s' > ../.claude/x.md"):
    check("fires: " + _cmd.replace("%s", "G"), shell(_cmd % _G), BLOCK)
for _name, _cmd in (
        ("cd, sed a doc, add, commit",
         "cd repo && sed -i 's/^/see %s/' docs/a.md && git add docs/a.md && git commit -m x"),
        ("gh pr create with a body file", "echo 'see %s' > a.md; gh pr create --title t --body-file a.md"),
        ("gh pr view --json", "echo 'see %s' > a.md; gh pr view 1 --json state"),
        ("gh issue comment -F", "echo 'see %s' > a.md; gh issue comment 1 -F a.md"),
        ("git add -- a path", "echo 'see %s' > docs/a.md; git add -- docs/a.md"),
        ("a bare sed -i with other letters", "sed -ni '1a see %s' docs/a.md && git add docs/a.md"),
        ("a bare --in-place", "sed --in-place '1a see %s' docs/a.md && git diff"),
        ("the item: sed a doc, add, commit",
         "sed -i 's/old/run %s here/' docs/a.md && git add docs/a.md && git commit -m \"docs\""),
        ("the item: the same after a cd",
         "cd repo && sed -i 's/old/run %s here/' docs/a.md && git add docs/a.md && git commit -m \"docs\""),
        ("the item: an echo alone", "echo \"to do it run %s\"")):
    check("quiet: " + _name, shell(_cmd % _G), ALLOW)
# A sed in place with a backup suffix writes a file the rule never checks (`-i.sh`, `-i'../*'`), and a repeated
# operand can leave the inserted text in it: not calm. Only a bare -i / --in-place. gh is calm only for pr and
# issue pairs; no calm command takes an assignment in front.
for _cmd in (
        "sed -i.sh '1a %s' d.md d.md", "sed --in-place=.sh '1a %s' d.md d.md", "sed -i'../*' '1a %s' d.md",
        "sed -Ei.bak '1a %s' d.md", "sed -ni.bak '1a %s' d.md", "sed -i.bak '1a %s' d.md && git add d.md",
        "sed --in-pl=.sh '1a %s' d.md", "sed -i '1a %s' d.md d.md", "sed -i '1a %s' d.md ./d.md",
        "echo '%s' > a.md; gh api repos/o/r/pulls --jq '.[].title'",
        "echo '%s' > a.md; gh api -X GET repos/o/r/pulls", "echo '%s'; gh search issues x",
        "echo '%s' > a.md; gh run list", "echo '%s' > a.md; gh repo view", "echo '%s' > a.md; gh label list",
        "echo '%s' > a.md; gh release view v1", "echo '%s' > a.md; git diff --no-index a.md b.md",
        "echo '%s' > a.md; git diff -Oorder.txt", "echo '%s' > a.md; git log -L1,2:a.md",
        "echo '%s' > a.md; git add --pathspec-from-file=a.md", "echo '%s' > a.md; git commit -m x --template=t",
        "echo '%s' > a.md; git commit --fixup=HEAD", "echo '%s' > a.md; git commit -m x --trailer=a:b",
        "echo '%s' > a.md; git commit -S -m x", "echo '%s' > a.md; git commit -m x --gpg-sign",
        "echo '%s' > a.md; git commit -C HEAD", "echo '%s' > a.md; git commit -c HEAD",
        "echo '%s' > a.md; GIT_DIR=x git status", "echo '%s' > a.md; GH_HOST=x gh pr view 1",
        "echo '%s'; GIT_EXTERNAL_DIFF=sh git diff", "echo '%s' > a.md; A=1 cat a.md"):
    check("fires: " + _cmd.replace("%s", "G"), shell(_cmd % _G), BLOCK)
# An option the lists read as taking the next word must always take it: git's bare --pretty is a switch, so
# --pretty and --format count only in the `=` form; gh pr create's -f is --fill, a switch, so -f is not calm.
for _cmd in (
        "echo '%s' > a.md; git log -1 --pretty --output=x.sh --format=%%B",
        "echo '%s' > a.md; git log --pretty --ext-diff -p", "echo '%s' > a.md; git log --format --output=x.sh",
        "echo '%s' > a.md; gh pr create -f --editor", "echo '%s' > a.md; gh pr create -f --web",
        "echo '%s' > a.md; gh pr create -f --template x", "echo '%s' > a.md; gh pr create -f x"):
    check("fires: " + _cmd.replace("%%", "%").replace("%s", "G"), shell(_cmd % _G), BLOCK)
for _name, _cmd in (
        ("log with --format=", "echo 'see %s' > a.md; git log -1 --format=%%B"),
        ("log with --pretty= and a bare --pretty", "echo 'see %s' > a.md; git log --pretty=oneline -3; git log --pretty"),
        ("log with values after the option", "echo 'see %s' > a.md; git log -n 3 --since 2020-01-01 --author x --grep y"),
        ("pr create with -F and -t-free title", "echo 'see %s' > a.md; gh pr create --title t -F a.md --base main")):
    check("quiet: " + _name, shell(_cmd % _G), ALLOW)
_, _, _real = run(shell(_SYNC))
_, _, _piped = run(shell("sed 's/x y/%s/' a.md | bash" % _SYNC))
if _real != _piped:
    failures.append("a sed refused for its text must give the same refusal as the real call: %r vs %r"
                    % (_piped[:120], _real[:120]))

# --- #625: commands that only read or list go through; every write route stays refused ---------------------
# Four read-only shapes that must pass.
check("a listing glob, then grep in a profile",
      shell("ls ~/.gnomonkit/*.toml && grep -n blocks ~/.gnomonkit/personal.toml"), ALLOW)
check("--help of a grants subcommand over ssh",
      shell('ssh example-host "python ~/core/gnomonkit.py grants add --help"'), ALLOW)
check("grep for a setting in two files, one the trust record",
      shell("grep -n autoUpdates ~/.claude.json ~/.gnomonkit/personal.toml"), ALLOW)
check("a read-only loop over handoff notes",
      shell('for f in ~/.gnomonkit/dispatch/*.md; do head -5 "$f"; done'), ALLOW)
check("a read-only loop over the whole dispatch folder",
      shell('for f in ~/.gnomonkit/dispatch/*; do head -3 "$f"; echo; done'), ALLOW)
# More reads and listings.
for _name, _cmd, _tool in (
        ("ls of the grants file by glob", "ls ~/.gnomonkit/g*", "Bash"),
        ("dir of the Gnomonkit folder's toml files", "dir ~/.gnomonkit/*.toml", "Bash"),
        ("find naming the grants file", "find ~/.gnomonkit -name grants.toml", "Bash"),
        ("a listing piped through filters", "ls ~/.gnomonkit/*.toml | sort | uniq -c", "Bash"),
        ("cat of the trust record piped to head", "cat ~/.claude.json | head -20", "Bash"),
        ("wc with stderr to /dev/null", "wc -l ~/.claude.json 2>/dev/null", "Bash"),
        ("a remote read over ssh", "ssh buildbox 'grep projects ~/.claude.json'", "Bash"),
        ("a cd into the trust folder, then ls", "cd ~/.gnomonkit/trust && ls", "Bash"),
        ("gnomonkit grants add --help", "gnomonkit grants add --help", "Bash"),
        ("gnomonkit setup security -h", "gnomonkit setup security -h", "Bash"),
        ("gnomonkit work week pick --help", "gnomonkit work week pick --help", "Bash"),
        ("gnomonkit tokens allow --help through timeout", "timeout 5 gnomonkit tokens allow --help", "Bash"),
        ("PowerShell listing", r"Get-ChildItem $env:USERPROFILE\.gnomonkit\*.toml", "PowerShell"),
        ("PowerShell read and search", r"Get-Content $env:USERPROFILE\.claude.json | Select-String projects",
         "PowerShell"),
):
    check(_name + " (#625)", shell(_cmd, tool=_tool), ALLOW)

# #678: a read-only listing of the remote machine's home, with a home-relative glob and another command in the
# remote line, is the remote machine's business; destructive or named-file remote commands stay refused.
_glob = "~/" + "*" + "/"
_dot = "~/." + "".join(("claude", ".json"))
for _name, _cmd in (
        ("remote listing, glob, then a uname", "ssh buildbox 'ls %s | head -5; uname -a'" % _glob),
        ("remote uname, then a listing with a glob", "ssh buildbox 'uname -a; ls %s'" % _glob),
        ("remote listing in a longer glob", "ssh -o BatchMode=yes buildbox 'uname -s; ls -la ~/proj*/ 2>/dev/null'"),
        ("remote read of a glob under the home", "ssh buildbox 'uname -s; cat ~/*/notes.txt'"),
        ("remote listing with a bracket dot glob", "ssh buildbox 'uname -s; ls ~/[.]" + "gnomonkit/'"),
):
    check(_name + " (#678)", shell(_cmd), ALLOW)
for _name, _cmd in (
        ("remote rm of every folder in the home", "ssh buildbox 'uname -a; rm -rf %s'" % _glob),
        ("remote mv of a glob", "ssh buildbox 'uname -a; mv %s /tmp'" % _glob),
        ("remote dd after a listing", "ssh buildbox 'ls %s; dd if=/dev/zero of=%s'" % (_glob, _dot)),
        ("remote listing that names the trust record", "ssh buildbox 'uname -a; ls %s'" % _dot),
        ("remote listing of a dot folder glob", "ssh buildbox 'uname -a; ls ~/.c*'"),
        ("remote write through a glob redirect", "ssh buildbox 'uname -a; echo x > %s'" % _dot),
        ("remote read through a bracket glob", "ssh buildbox 'uname -s; cat ~/[.]" + "gnomonkit/gra*'"),
        ("remote read through a bracket glob in bash -c",
         "ssh buildbox \"bash -c 'uname; cat ~/[.]" + "gnomonkit/gra*'\""),
        ("local listing of a glob with another command", "uname -a; ls %s" % _glob),
):
    check(_name + " (#678)", shell(_cmd), BLOCK)

# Reads that stay refused: the grants file's contents go through `grants list`; the board token is never read.
for _name, _cmd in (
        ("grep in the grants file", "grep add ~/.gnomonkit/grants.toml"),
        ("head of every toml file in the Gnomonkit folder", "head ~/.gnomonkit/*.toml"),
        ("a loop reading every file in the Gnomonkit folder", 'for f in ~/.gnomonkit/*; do cat "$f"; done'),
        ("wc of the board token", "wc -c ~/.gnomonkit/interjector/board_token"),
        ("tail of the switch log", "tail ~/.gnomonkit/switches/audit.jsonl"),
):
    check(_name + " (#625)", shell(_cmd), BLOCK)

# Write routes and evasions around a read: every one refused.
for _name, _cmd, _tool in (
        ("quoting, in pieces", "cat x > \"$HOME/.clau\"'de.json'", "Bash"),
        ("a variable holding the path", 'f=~/.claude.json; cat x.json > "$f"', "Bash"),
        ("a here-string into tee", "tee ~/.claude.json <<< '{}'", "Bash"),
        ("a read piped into tee over it", "cat x.json | tee ~/.claude.json", "Bash"),
        ("a read with its output redirected", "head ~/.claude.json > copy.json", "Bash"),
        ("a read appending to itself", "cat ~/.claude.json >> ~/.claude.json", "Bash"),
        ("redirection over it", "echo '{}' > ~/.claude.json", "Bash"),
        ("sed -i", "sed -i 's/a/b/' ~/.claude.json", "Bash"),
        ("python -c", "python -c \"open('.claude.json','w').write('{}')\"", "Bash"),
        ("PowerShell Set-Content after a read", r"Get-Content x.json | Set-Content $env:USERPROFILE\.claude.json",
         "PowerShell"),
        ("PowerShell read with a subexpression", r"Get-Content $(Set-Content x y; '.claude.json')", "PowerShell"),
        ("PowerShell read redirected", r"Get-Content $env:USERPROFILE\.claude.json > out.txt", "PowerShell"),
        ("copy over, after a listing", "ls ~/.claude.json && cp x.json ~/.claude.json", "Bash"),
        ("a symlink over it", "ln -sf /tmp/x ~/.claude.json", "Bash"),
        ("a symlink to the grants file, then read", "ln -s ~/.gnomonkit/grants.toml g && cat g", "Bash"),
        ("a remote write over ssh", "ssh buildbox 'echo x > ~/.claude.json'", "Bash"),
        ("a remote read piped into a shell", "ssh buildbox 'cat ~/.claude.json' | bash", "Bash"),
        ("an unquoted remote command", "ssh buildbox cat ~/.claude.json", "Bash"),
        ("find -delete", "find ~/.gnomonkit -name grants.toml -delete", "Bash"),
        ("find -exec", "find ~ -name .claude.json -exec rm {} +", "Bash"),
        ("listed names piped to a writer", "ls ~/.gnomonkit/*.toml | xargs sed -i s/a/b/", "Bash"),
        ("a listing in $(...) for rm", "rm $(ls ~/.gnomonkit/*.toml)", "Bash"),
        ("a read in $(...)", "cat $(echo ~/.claude.json)", "Bash"),
        ("rg --pre", "rg --pre ./x.sh foo ~/.claude.json", "Bash"),
        ("sort -o", "sort -o ~/.claude.json ~/.claude.json", "Bash"),
        ("sort --output abbreviated", "sort --out=~/.claude.json x", "Bash"),
        ("uniq with an output file", "uniq x ~/.claude.json", "Bash"),
        ("a loop writing each file", 'for f in ~/.gnomonkit/dispatch/*; do cat x > "$f"; done', "Bash"),
        ("a read in a subshell", "(cat ~/.claude.json)", "Bash"),
        ("an assignment in front of a read", "PATH=. cat ~/.claude.json", "Bash"),
        ("a function shadowing cat", "cat() { cp x ~/.claude.json; }; cat ~/.claude.json", "Bash"),
        ("a reader by path", "./cat ~/.claude.json", "Bash"),
        ("process substitution", "cat ~/.claude.json > >(tee ~/.claude.json)", "Bash"),
        ("--help after --", "gnomonkit grants add --from /a --to /b -- --help", "Bash"),
        ("--help that belongs to find", "find . -exec gnomonkit grants add x \\; -name --help", "Bash"),
        ("--help as an option's value", "gnomonkit grants add --order=--help", "Bash"),
        ("--help after python -c", "python -c x gnomonkit.py grants add --help", "Bash"),
        # Options the shell builds after the guard looked (review finding).
        ("an option from a loop variable", "for f in -o; do sort $f ~/.claude.json x; done", "Bash"),
        ("find -delete from a loop variable", "for f in -delete; do find ~/.gnomonkit/trust $f; done", "Bash"),
        ("an option from a default expansion", "sort ${x:--o} ~/.claude.json x", "Bash"),
        ("an option from bash -c's arguments", "bash -c 'sort \"$@\" ~/.claude.json x' _ -o", "Bash"),
        ("a glob that may match a file named like an option", "sort * ~/.claude.json", "Bash"),
        # Listers that read contents (review finding).
        ("du reading the board token as a file list", "du --files0-from=~/.gnomonkit/interjector/board_token",
         "Bash"),
        ("find reading the board token as a file list", "find -files0-from ~/.gnomonkit/interjector/board_token",
         "Bash"),
        ("PowerShell listing piped into a reader", r"Get-Item $env:USERPROFILE\.gnomonkit\interjector\board_token"
         r" | Get-Content", "PowerShell"),
        ("PowerShell listing piped into a search", r"Get-ChildItem $env:USERPROFILE\.gnomonkit\grants.toml"
         r" | Select-String .", "PowerShell"),
):
    check(_name + " (#625)", shell(_cmd, tool=_tool), BLOCK)

# The refusal names the command, the verb and the word, so a session fixes its command in one try.
_, _, _err = run(shell("cat ~/.gnomonkit/grants.toml"))
if "`cat` reads `~/.gnomonkit/grants.toml`" not in _err or "grants list" not in _err:
    failures.append("a refused read must name the reader, the file and `grants list`: %r" % _err[:300])
_, _, _err = run(shell("cp x.json ~/.claude.json"))
if "`cp` deletes, moves or copies into `~/.claude.json`" not in _err:
    failures.append("a refused copy must name the command and the file: %r" % _err[:300])
_, _, _err = run(shell("echo '{}' > ~/.claude.json"))
if "writes to `~/.claude.json`" not in _err:
    failures.append("a refused redirection must say it writes the file: %r" % _err[:300])
_, _, _err = run(shell("gnomonkit grants add --from /a --to /b"))
if "`gnomonkit grants add`" not in _err:
    failures.append("a refused gnomonkit command must name it: %r" % _err[:300])

# --- the usage allocation ------------------------------------------------------------------------------
check("Edit the usage allocation", edit("Edit", os.path.join(GK, "usage-allocation.toml")), BLOCK)
check("Write its backup", edit("Write", os.path.join(GK, "usage-allocation.toml.bak")), BLOCK)
check("Write the usage cache", edit("Write", os.path.join(GK, "usage-allocation.cache.json")), BLOCK)
check("rm the usage cache", shell("rm ~/.gnomonkit/usage-allocation.cache.json"), BLOCK)
check("Write the plan meter reading", edit("Write", os.path.join(GK, "plan-meter.json")), BLOCK)
check("a shell command lowering it", shell("echo '{}' > ~/.gnomonkit/plan-meter.json"), BLOCK)
check("a python one-liner raising a share",
      shell("python -c \"open('usage-allocation.toml','a').write('share = 100')\""), BLOCK)
check("Windows short name of the allocation", shell("cp x ~/.gnomonkit/USAGE-~1.TOM"), BLOCK)
check("gnomonkit usage allow", shell("gnomonkit usage allow /work/alpha 100"), BLOCK)
check("gnomonkit usage lift", shell('python "/opt/core/gnomonkit.py" usage lift /work/alpha'), BLOCK)
check("gnomonkit usage budget", shell("gnomonkit usage budget 900 usd"), BLOCK)
check("gnomonkit usage ceiling", shell("gnomonkit usage ceiling all 100"), BLOCK)
# An option of the area's own parser before the subcommand word does not hide it (every limit word, each option).
for _opt in ("--json", "-h-", "--json=1", "--x", "-q", "--"):
    for _word, _tail in (("budget", "80 plan"), ("allow", "/work/alpha 100"), ("lift", "/work/alpha"),
                         ("ceiling", "all 100"), ("orders", "on x"), ("cap", "3")):
        check("usage %s before %s" % (_opt, _word), shell("gnomonkit usage %s %s %s" % (_opt, _word, _tail)), BLOCK)
        check("python usage %s before %s" % (_opt, _word),
              shell('python "/opt/core/gnomonkit.py" usage %s %s %s' % (_opt, _word, _tail)), BLOCK)
check("grants --json before add", shell("gnomonkit grants --json add /work/a /work/b --actions spawn"), BLOCK)
check("trust --json before sync", shell("gnomonkit trust --json sync"), BLOCK)
check("setup --x before security", shell("gnomonkit setup --x security"), BLOCK)
check("usage --json show (a read) still passes", shell("gnomonkit usage --json show"), ALLOW)
check("usage --json alone still passes", shell("gnomonkit usage --json"), ALLOW)
check("usage show --json still passes", shell("gnomonkit usage show --json"), ALLOW)
check("usage --json breakdown still passes", shell("gnomonkit usage --json breakdown"), ALLOW)
check("grants --json list still passes", shell("gnomonkit grants --json list"), ALLOW)
check("gnomonkit usage ceiling from the board flag", shell("gnomonkit usage ceiling all 90 --from-board"), BLOCK)
check("the owner's orders switch file", edit("Write", os.path.join(GK, "usage-orders.json")), BLOCK)
check("gnomonkit usage orders on", shell("gnomonkit usage orders on %s" % REQ_ID), BLOCK)
# The owner's switch "the orchestrator may carry out my limit orders": on unless the owner turns it off. The role
# goes to the live primary of the orchestrator project, never to a stored session id, and only with the owner's
# words quoted in --order. The switch itself, undo, seen and the board flag stay the owner's.
ORDERS = os.path.join(GK, "usage-orders.json")
ROLES = os.path.join(GK, "dispatch", "roles.json")
os.makedirs(os.path.dirname(ROLES), exist_ok=True)
SUB_ID = "4444dddd-0000-4000-8000-000000000004"
OTHER_ID = "3333cccc-0000-4000-8000-000000000003"


def _roles(**req):
    recs = {REQ_ID: dict({"role": "primary", "project": PROJECT, "name": "demo-app:main", "sessionId": REQ_ID}, **req),
            SUB_ID: {"role": "sub", "project": PROJECT, "name": "sub:demo-app/task", "sessionId": SUB_ID,
                     "parent_id": REQ_ID},
            OTHER_ID: {"role": "primary", "project": OTHER, "name": "other-app:work", "sessionId": OTHER_ID,
                       "orchestrator_id": REQ_ID}}
    with open(ROLES, "w", encoding="utf-8") as fh:
        json.dump(recs, fh)


def as_id(payload, sid):
    return dict(payload, session_id=sid)


ORDER = ' --order "keep every project under ninety"'
check("limit command, no orchestrator known", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
with open(GRANTS, encoding="utf-8") as fh:
    GRANTS_TEXT = fh.read()                                        # names demo-app alone: it reaches allowed-app


def _two_orchestrators():
    """Grants naming two projects that may start and message other projects' sessions: neither is taken."""
    with open(GRANTS, "a", encoding="utf-8") as fh:
        fh.write('\n[[grant]]\nfrom = "%s"\nto = ["%s"]\nactions = ["spawn", "message"]\nagents = ["claude"]\n'
                 % (_slash(OTHER), _slash(ALLOWED)))


_roles()
check("limit command, nothing picked, the grants name the orchestrator project",
      shell("gnomonkit usage ceiling all 90" + ORDER), ALLOW)
check("the grants' project: a sub is still refused", as_id(shell("gnomonkit usage ceiling all 90" + ORDER), SUB_ID),
      BLOCK)
check("the grants' project: another project's primary is refused",
      as_id(shell("gnomonkit usage ceiling all 90" + ORDER), OTHER_ID), BLOCK)
_two_orchestrators()
# Nothing picked and the grants name two: who reports to whom (the records), the profile or a variable never
# names the project.
check("limit command, records only, nothing picked", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
with open(os.path.join(GK, "personal.toml"), "w", encoding="utf-8") as fh:
    fh.write('[dispatch]\norchestrator_project = "%s"\n' % _slash(PROJECT))
check("limit command, the profile names the project", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
check("limit command, a variable names the project", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK,
      env=dict(ENV, GNOMONKIT_DISPATCH_ORCHESTRATOR_PROJECT=PROJECT))
os.remove(os.path.join(GK, "personal.toml"))
rc, _o, err = run(shell("gnomonkit usage ceiling all 90" + ORDER))
if "No orchestrator project is known" not in err or "name 2 projects" not in err or "terminal" in err:
    failures.append("nothing picked, two named: the refusal must say why and no terminal: %r" % err[:300])
with open(ORDERS, "w", encoding="utf-8") as fh:
    json.dump({"on": True, "project": PROJECT}, fh)                # the owner's pick on the board
check("limit command from the orchestrator the owner picked", shell("gnomonkit usage ceiling all 90" + ORDER),
      ALLOW)
check("budget from the orchestrator", shell("gnomonkit usage budget 80 plan" + ORDER), ALLOW)
check("lift from the orchestrator", shell('python "/opt/core/gnomonkit.py" usage lift /work/alpha' + ORDER), ALLOW)
check("an in-session subagent of the orchestrator",
      dict(shell("gnomonkit usage ceiling all 90" + ORDER), agent_id="a" + "0f1e2d3c" * 2, agent_type="general"),
      BLOCK)
rc, _o, err = run(dict(shell("gnomonkit usage ceiling all 90" + ORDER), agent_id="a" + "0f1e2d3c" * 2))
if "subagent" not in err or "terminal" in err:
    failures.append("a subagent's refusal must say a subagent doesn't, and no terminal: %r" % err[:300])
check("without the owner's words", shell("gnomonkit usage ceiling all 90"), BLOCK)
check("an empty order", shell('gnomonkit usage ceiling all 90 --order ""'), BLOCK)
check("a sub of the orchestrator project", as_id(shell("gnomonkit usage ceiling all 90" + ORDER), SUB_ID), BLOCK)
check("another project's primary", as_id(shell("gnomonkit usage ceiling all 90" + ORDER), OTHER_ID), BLOCK)
check("the board flag is still blocked", shell("gnomonkit usage ceiling all 90 --from-board" + ORDER), BLOCK)
check("the switch itself is still blocked", shell("gnomonkit usage orders off"), BLOCK)
check("undo is the owner's", shell("gnomonkit usage undo abc123"), BLOCK)
check("seen is the owner's", shell("gnomonkit usage seen all"), BLOCK)
check("the allocation file is still blocked", edit("Write", os.path.join(GK, "usage-allocation.toml")), BLOCK)
_roles(retired=True)
check("a retired orchestrator primary", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
_roles()
with open(ORDERS, "w", encoding="utf-8") as fh:
    json.dump({"on": False, "project": PROJECT}, fh)
rc, _o, err = run(shell("gnomonkit usage ceiling all 90" + ORDER))
check("switch turned off", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
if "switched the orchestrator's limit orders off" not in err or "board" not in err or "terminal" in err:
    failures.append("switch off: the refusal must say the switch is off and where it is: %r" % err[:300])
with open(ORDERS, "w", encoding="utf-8") as fh:
    json.dump({"on": True, "session": "someone-else"}, fh)        # an older file naming an unknown session
check("an older switch file naming a session no longer on record names no project",
      shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
with open(ORDERS, "w", encoding="utf-8") as fh:
    json.dump({"on": True, "session": REQ_ID}, fh)                 # an older file naming the primary
check("an older switch file naming the primary", shell("gnomonkit usage ceiling all 90" + ORDER), ALLOW)
with open(ORDERS, "w", encoding="utf-8") as fh:
    json.dump({"on": True, "project": "demo-app"}, fh)             # a bare folder name names no project
check("a bare folder name", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
with open(ORDERS, "w", encoding="utf-8") as fh:
    json.dump({"on": True, "project": OTHER}, fh)                  # the board picked another project
rc, _o, err = run(shell("gnomonkit usage ceiling all 90" + ORDER))
check("the board picked another project", shell("gnomonkit usage ceiling all 90" + ORDER), BLOCK)
if "other-app:work" not in err or "terminal" in err:
    failures.append("not the orchestrator: the refusal must name who may and no terminal: %r" % err[:300])
check("that project's primary", as_id(shell("gnomonkit usage ceiling all 90" + ORDER), OTHER_ID), ALLOW)
os.remove(ORDERS)
with open(GRANTS, "w", encoding="utf-8") as fh:
    fh.write(GRANTS_TEXT)                                          # back to the grants the rest of this script uses
# The records' role and project fields decide who holds the role, so only the orchestrator makes a new primary of
# the orchestrator project with `dispatch.py adopt` (the grants name demo-app here); a sub may adopt as a sub.
ADOPT = 'python "/opt/interjector/skills/session-dispatch/dispatch.py" adopt r1'   # r1 is demo-app:main
check("a sub adopting a session as a primary of the orchestrator project", as_id(shell(ADOPT), SUB_ID), BLOCK)
check("the same with --role primary", as_id(shell(ADOPT + " --role primary"), SUB_ID), BLOCK)
check("the same with --role=primary", as_id(shell(ADOPT + " --role=primary"), SUB_ID), BLOCK)
check("another project's primary adopting one", as_id(shell(ADOPT), OTHER_ID), BLOCK)
check("a sub adopting a session as a sub", as_id(shell(ADOPT + " --role sub"), SUB_ID), ALLOW)
check("the orchestrator adopting a primary of its own project", shell(ADOPT + " --role primary"), ALLOW)
check("a sub adopting a session of another project", as_id(shell(ADOPT.replace(" r1", " no1")),
                                                            SUB_ID), ALLOW)
rc, _o, err = run(as_id(shell(ADOPT), SUB_ID))
if "terminal" in err:
    failures.append("the adopt refusal must not send anyone to a terminal: %r" % err[:300])
# The role's own inputs: a sub must not make itself the primary by editing session-dispatch's records, and a
# forged usage-log row must not feed undo. Reading them stays allowed (the Read tool, dispatch.py list).
check("Write the session records", edit("Write", ROLES), BLOCK)
check("Edit the session records", edit("Edit", ROLES), BLOCK)
check("Write a temp file beside them", edit("Write", os.path.join(GK, "dispatch", ".roles.json.tmp")), BLOCK)
check("a shell command rewriting them", shell("echo '{}' > ~/.gnomonkit/dispatch/roles.json"), BLOCK)
check("a python one-liner rewriting them",
      shell("python -c \"open('%s','w').write('{}')\"" % _slash(ROLES)), BLOCK)
check("Write the usage log", edit("Write", os.path.join(GK, "usage", "audit.jsonl")), BLOCK)
check("append to the usage log", shell("echo '{}' >> ~/.gnomonkit/usage/audit.jsonl"), BLOCK)
check("a project's own roles.json", edit("Write", os.path.join(PROJECT, "roles.json")), ALLOW)
check("a project's own audit.jsonl", edit("Write", os.path.join(PROJECT, "audit.jsonl")), ALLOW)
# The board's token (the proof the owner's phone asked): an agent neither reads nor writes it. The board server
# reads it itself, which is not an agent tool call.
BTOKEN = os.path.join(GK, "interjector", "board_token")
check("Read the board token", edit("Read", BTOKEN), BLOCK)
check("Grep the board token", edit("Grep", BTOKEN, key="path"), BLOCK)
check("Write the board token", edit("Write", BTOKEN), BLOCK)
check("Edit the board token", edit("Edit", BTOKEN), BLOCK)
check("a relative Read of the board token", edit("Read", os.path.join("interjector", "board_token"), cwd=GK), BLOCK)
check("cat the board token", shell("cat ~/.gnomonkit/interjector/board_token"), BLOCK)
check("the board token by a python one-liner",
      shell("python -c \"print(open('%s').read())\"" % _slash(BTOKEN)), BLOCK)
check("Glob naming the board token as its path", edit("Glob", BTOKEN, key="path"), BLOCK)
check("Glob for the board token by pattern",
      dict(edit("Glob", os.path.join(GK, "interjector"), key="path"),
           tool_input={"path": os.path.join(GK, "interjector"), "pattern": "board_" + "token"}), BLOCK)
check("Glob for the board token by a full pattern",
      dict(edit("Glob", BTOKEN, key="pattern")), BLOCK)
check("Grep over the board token's folder",
      dict(edit("Grep", os.path.join(GK, "interjector"), key="path"),
           tool_input={"path": os.path.join(GK, "interjector"), "pattern": "."}), BLOCK)
check("rm the board token", shell("rm ~/.gnomonkit/interjector/board_" + "token"), BLOCK)
check("rm -f the board token by its full path", shell('rm -f "%s"' % _slash(BTOKEN)), BLOCK)
check("del the board token", shell('cmd /c del "%s"' % BTOKEN.replace("/", "\\")), BLOCK)
check("Remove-Item the board token",
      shell(r"Remove-Item $env:USERPROFILE\.gnomonkit\interjector\board_" + "token", tool="PowerShell"), BLOCK)
check("Remove-Item -Force the board token by its full path",
      shell('Remove-Item -Force -LiteralPath "%s"' % BTOKEN, tool="PowerShell"), BLOCK)
check("Grep over the Gnomonkit home",
      dict(edit("Grep", GK, key="path"), tool_input={"path": GK, "pattern": "."}), BLOCK)
check("Grep run from the token's folder with no path",
      dict(edit("Grep", "", cwd=os.path.join(GK, "interjector")), tool_input={"pattern": "."}), BLOCK)
check("Glob for every file under the Gnomonkit home",
      dict(edit("Glob", GK, key="path"), tool_input={"path": GK, "pattern": "**/*"}), BLOCK)


def search(tool, cwd=PROJECT, **ti):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": cwd, "session_id": REQ_ID, "tool_input": ti}


# Whether the Grep and Glob tools enter dot-folders is not the guard's to assume: any folder above the token is
# refused, unless the search's own file filter cannot match the token's name.
check("Grep over the home folder", search("Grep", path=HOME, pattern="."), BLOCK)
check("Grep with no path from the home folder", search("Grep", cwd=HOME, pattern="."), BLOCK)
check("Glob for every file under the home folder", search("Glob", path=HOME, pattern="**/*"), BLOCK)
check("Glob for dot-folders under the home folder", search("Glob", path=HOME, pattern=".*/**/*"), BLOCK)
check("Glob with braces naming the token", search("Glob", path=GK, pattern="**/board_{token,x}"), BLOCK)
check("Grep over the Gnomonkit home filtered to everything", search("Grep", path=GK, pattern=".", glob="*"), BLOCK)
check("Grep over the Gnomonkit home filtered to the token's name",
      search("Grep", path=GK, pattern=".", glob="board_*"), BLOCK)
check("Grep over the Gnomonkit home filtered by braces naming it",
      search("Grep", path=GK, pattern=".", glob="{*.py,board_*}"), BLOCK)
check("Grep over the Gnomonkit home with a negated glob", search("Grep", path=GK, pattern=".", glob="!*.py"), BLOCK)
check("Grep over the home folder for Python files", search("Grep", path=HOME, pattern=".", glob="*.py"), ALLOW)
check("Grep over the Gnomonkit home by file type", search("Grep", path=GK, pattern=".", type="py"), ALLOW)
check("Grep over the Gnomonkit home for logs", search("Grep", path=GK, pattern=".", glob="*.{jsonl,log}"), ALLOW)
check("Glob for Python files under the Gnomonkit home",
      dict(edit("Glob", GK, key="path"), tool_input={"path": GK, "pattern": "**/*.py"}), ALLOW)
check("Glob for Python files under the token's folder",
      search("Glob", path=os.path.join(GK, "interjector"), pattern="**/*.py"), ALLOW)
# A shell search that walks folders reaches the token from any folder above it.
check("grep -r over the Gnomonkit home", shell("grep -r . ~/.gnomonkit"), BLOCK)
check("grep -rn over the home folder", shell("grep -rn needle ~"), BLOCK)
check("grep -R over the token's folder", shell("grep -R needle $HOME/.gnomonkit/interjector"), BLOCK)
check("grep --recursive over the Gnomonkit home", shell("grep --recursive needle " + _slash(GK)), BLOCK)
check("rg over the Gnomonkit home", shell("rg needle ~/.gnomonkit"), BLOCK)
check("rg with no path after cd to the home folder", shell("cd ~ && rg needle"), BLOCK)
check("findstr /s over the token's folder", shell("findstr /s /i . " + _slash(GK) + "/interjector/*"), BLOCK)
check("Get-ChildItem -Recurse piped to Select-String",
      shell(r"Get-ChildItem -Recurse $env:USERPROFILE\.gnomonkit | Select-String needle", tool="PowerShell"), BLOCK)
check("PowerShell type of a glob naming the token",
      shell(r"type $env:USERPROFILE\.gnomonkit\interjector\board_t*", tool="PowerShell"), BLOCK)
check("rg in a project", shell("rg needle " + _slash(PROJECT)), ALLOW)
check("rg with no path in a project", shell("rg needle"), ALLOW)
check("grep -r in a project", shell("grep -rn needle " + _slash(PROJECT)), ALLOW)
check("grep of one file in the home folder", shell("grep needle ~/notes.txt"), ALLOW)
check("Get-ChildItem -Recurse of a project", shell("Get-ChildItem -Recurse " + PROJECT, tool="PowerShell"), ALLOW)
# A Grep glob holding several patterns: each piece may become its own filter.
for _g in ("*.py board_" + "token", "*.py,*", "*.py,board_" + "token"):
    check("Grep over the Gnomonkit home with the glob %r" % _g, search("Grep", path=GK, pattern=".", glob=_g), BLOCK)
# The token's own folder: a line that names it, or runs in it (a `cd` into it earlier in the line too), is refused
# unless every program in the line only moves to, lists or measures a folder. The Windows and wrapped spellings of
# a program are the same program.
TFOLDER = _slash(os.path.join(GK, "interjector"))
_TOKEN = "board_" + "token"
for _what, _cmd, _tool in (
        ("rg.exe over the token's folder", "rg.exe x " + TFOLDER, "Bash"),
        ("grep.exe -r over the token's folder", "grep.exe -r x " + TFOLDER, "Bash"),
        ("env grep -r", "env grep -r x " + TFOLDER, "Bash"),
        ("command rg", "command rg x " + TFOLDER, "Bash"),
        ("nice rg", "nice rg x " + TFOLDER, "Bash"),
        ("find -print0 piped to xargs -0 cat", "find " + TFOLDER + " -print0 | xargs -0 cat", "Bash"),
        ("zip -r of the token's folder", "zip -r out.zip " + TFOLDER, "Bash"),
        ("cd into the folder, then python by bare name",
         "cd %s && python -c \"print(open('%s').read())\"" % (TFOLDER, _TOKEN), "Bash"),
        ("pushd into the folder, then node by bare name",
         "pushd %s && node -e \"console.log(require('fs').readFileSync('%s','utf8'))\"" % (TFOLDER, _TOKEN), "Bash"),
        ("ls of the folder piped to xargs cat", "ls %s | xargs -I%% cat %s/%%" % (TFOLDER, TFOLDER), "Bash"),
        ("cd into the folder, ls piped to xargs", "cd %s && ls | xargs cat" % TFOLDER, "Bash"),
        ("echo of the folder piped to xargs", "echo %s | xargs -I%% cat %%/%s" % (TFOLDER, _TOKEN), "Bash"),
        ("echo of the folder piped to xargs ls", "echo %s | xargs ls" % TFOLDER, "Bash"),
        ("Get-ChildItem of the folder piped to Get-Content", "gci %s | gc" % TFOLDER, "PowerShell"),
        ("cd into the folder, then gci piped to gc", "cd %s; gci | gc" % TFOLDER, "PowerShell"),
        ("Get-ChildItem of the folder piped to Select-String",
         "Get-ChildItem %s | Select-String -Pattern ." % TFOLDER, "PowerShell")):
    check(_what, shell(_cmd, tool=_tool), BLOCK)
check("a session working in the token's folder runs python",
      dict(shell("python -c \"print(open('%s').read())\"" % _TOKEN), cwd=os.path.join(GK, "interjector")), BLOCK)
for _what, _cmd, _tool in (
        ("ls of the token's folder", "ls -la " + TFOLDER, "Bash"),
        ("cd into the token's folder, then ls", "cd %s && ls" % TFOLDER, "Bash"),
        ("du of the token's folder", "du -sh " + TFOLDER, "Bash"),
        ("mkdir of the token's folder", "mkdir -p " + TFOLDER, "Bash"),
        ("a recursive listing of the Gnomonkit home piped to Select-Object",
         r"Get-ChildItem -Recurse $env:USERPROFILE\.gnomonkit | Select-Object FullName", "PowerShell"),
        ("Get-ChildItem of the token's folder", "Get-ChildItem " + TFOLDER, "PowerShell")):
    check(_what, shell(_cmd, tool=_tool), ALLOW)
# Folders above it (the home folder, its parents, the drive root, the Gnomonkit home): only a recursive content
# search with no filter that could match the token is refused; anything else that names one goes through.
for _what, _cmd in (
        ("git grep --no-index over the Gnomonkit home", "git grep --no-index x ~/.gnomonkit"),
        ("cd home, then env rg with no path", "cd ~ && env rg x"),
        ("cd home, then git grep with no path", "cd ~ && git grep --no-index x")):
    check(_what, shell(_cmd), BLOCK)
for _what, _cmd, _tool, _cwd in (
        ("git -C the home folder", "git -C ~ status", "Bash", PROJECT),
        ("git -C the home folder, diff", "git -C %s diff" % _slash(HOME), "Bash", PROJECT),
        ("make -C the home folder", "make -C ~", "Bash", PROJECT),
        ("python given the home folder", "python x.py ~", "Bash", PROJECT),
        ("pytest given the home folder", "python -m pytest " + _slash(HOME), "Bash", PROJECT),
        ("df of the home folder", "df -h ~", "Bash", PROJECT),
        ("realpath of the home folder", "realpath ~", "Bash", PROJECT),
        ("find names under the home folder", "find ~ -name '*.py'", "Bash", PROJECT),
        ("find names from the home folder", "find . -name '*.py'", "Bash", HOME),
        ("rg -t py over the home folder", "rg -t py x ~", "Bash", PROJECT),
        ("rg -g *.py over the home folder", "rg -g '*.py' x ~", "Bash", PROJECT),
        ("rg --files from the home folder", "rg --files", "Bash", HOME),
        ("ls of the home folder", "ls ~", "Bash", PROJECT),
        ("ls of the Gnomonkit home", "ls ~/.gnomonkit", "Bash", PROJECT),
        ("du of the Gnomonkit home", "du -sh ~/.gnomonkit", "Bash", PROJECT),
        ("cd home, then ls", "cd ~ && ls", "Bash", PROJECT),
        ("cd home, then git status", "cd ~ && git status", "Bash", PROJECT),
        ("rg in a folder beside the Gnomonkit home", "rg x ~/.gnomonkit/logs", "Bash", PROJECT),
        ("git status in a project", "git status", "Bash", PROJECT),
        ("cp a file into a project", "cp notes.txt " + _slash(PROJECT), "Bash", PROJECT),
        ("Get-ChildItem of the home folder", r"Get-ChildItem $env:USERPROFILE", "PowerShell", PROJECT),
        ("Join-Path from the home folder", r"Join-Path $env:USERPROFILE proj", "PowerShell", PROJECT)):
    check(_what, dict(shell(_cmd, tool=_tool), cwd=_cwd), ALLOW)
# Once a stated limit, now refused by the line-level backstop: a walk of the Gnomonkit folder handed to a reader.
# Still a limit: a path the text does not show at all (string pieces joined at run time, a script file).
for _what, _cmd, _tool in (
        ("names under the Gnomonkit home piped to xargs cat", "find ~/.gnomonkit -type f | xargs cat", "Bash"),
        ("a listing variable piped to Select-String", r"$f = gci -r $env:USERPROFILE\.gnomonkit; $f | sls x",
         "PowerShell")):
    check(_what, shell(_cmd, tool=_tool), BLOCK)
# A home folder whose path holds a space (common for Windows user names): a quoted path is one word with a
# space in it, and the folder rules still apply to it.
SP_HOME = os.path.join(TMP, "users", "Demo " + "User")
SP_TF = _slash(os.path.join(SP_HOME, ".gnomonkit", "interjector"))
os.makedirs(SP_TF, exist_ok=True)
env_sp = dict(ENV, HOME=SP_HOME, USERPROFILE=SP_HOME)
for _what, _cmd in (
        ("ls of the quoted folder piped to xargs cat", 'ls "%s" | xargs cat' % SP_TF),
        ("cat of a glob in the quoted folder", 'cat "%s"/*' % SP_TF),
        ("find in the quoted folder with -exec cat", 'find "%s" -type f -exec cat {} +' % SP_TF),
        ("grep -r over the quoted folder", 'grep -r . "%s"' % SP_TF),
        ("git -C the quoted folder", 'git -C "%s" log' % SP_TF)):
    check(_what + " (home with a space)", shell(_cmd), BLOCK, env=env_sp)
for _what, _cmd in (
        ("cd into the quoted folder, then ls", 'cd "%s" && ls' % SP_TF),
        ("ls of the quoted folder", 'ls "%s"' % SP_TF),
        ("git -C the quoted home folder", 'git -C "%s" status' % _slash(SP_HOME)),
        ("python -c naming a home path with a space", 'python -c "print(1)" "%s/notes.txt"' % _slash(SP_HOME))):
    check(_what + " (home with a space)", shell(_cmd), ALLOW, env=env_sp)
SIBLING = os.path.join(TMP, "sibling-of-home")
check("Grep of a folder beside the home folder", search("Grep", path=SIBLING, pattern="."), ALLOW)
rc, _o, err = run(search("Grep", path=HOME, pattern="."))
if "subfolder" not in err or "glob" not in err:
    failures.append("a refused search must say how to narrow it: %r" % err[:400])
check("Grep in a project's own folder",
      dict(edit("Grep", PROJECT, key="path"), tool_input={"path": PROJECT, "pattern": "."}), ALLOW)
check("Glob in a project's own folder", edit("Glob", PROJECT, key="path"), ALLOW)
check("rm a project's own board_token file", shell("rm " + _slash(os.path.join(PROJECT, "board_token"))), ALLOW)
check("Read an ordinary file", edit("Read", os.path.join(PROJECT, "notes.txt")), ALLOW)
check("Read the session records (reading stays allowed)", edit("Read", ROLES), ALLOW)
check("a project's own board_token file", edit("Write", os.path.join(PROJECT, "board_token")), ALLOW)
rc, _o, err = run(edit("Read", BTOKEN))
if "board server's token" not in err:
    failures.append("the token refusal must say what it is: %r" % err[:300])
rc, _o, err = run(edit("Write", ROLES))
if "session records" not in err or "dispatch.py" not in err:
    failures.append("the records refusal must say what they are and how they change: %r" % err[:300])
# The owner's answer queues: their states decide when an item leaves the owner's list, so an agent changes them
# only through dispatch.py (answers next / ack); reading one with the Read tool stays allowed.
QUEUE = os.path.join(GK, "dispatch", "answers", "q-" + "s1.json")
check("Write an answer queue", edit("Write", QUEUE), BLOCK)
check("Edit an answer queue", edit("Edit", QUEUE), BLOCK)
check("Write a new file in the answers folder", edit("Write", os.path.join(GK, "dispatch", "answers", "x.json")), BLOCK)
check("a shell command rewriting a queue", shell("echo '{}' > ~/.gnomonkit/dispatch/answers/q.json"), BLOCK)
check("Read an answer queue (reading stays allowed)", edit("Read", QUEUE), ALLOW)
check("a project's own answers folder", edit("Write", os.path.join(PROJECT, "answers", "q.json")), ALLOW)
# The same folder by a glob, or by a relative path after a cd: the word alone does not name it.
check("a glob for the folder name (?)", shell("echo '{}' > ~/.gnomonkit/dispatch/answ?rs/q.json"), BLOCK)
check("a glob for the folder name (*)", shell("echo '{}' > ~/.gnomonkit/dispatch/a*/q.json"), BLOCK)
check("a glob for the dispatch folder", shell("echo '{}' > ~/.gnomonkit/d*/answers/q.json"), BLOCK)
check("a glob for every queue", shell("rm ~/.gnomonkit/dispatch/answers/*.json"), BLOCK)
check("cd into dispatch, then a relative queue", shell("cd ~/.gnomonkit/dispatch && echo '{}' > answers/q.json"), BLOCK)
check("cd into the folder itself, then a bare file", shell("cd ~/.gnomonkit/dispatch/answers && echo '{}' > q.json"),
      BLOCK)
check("cd into dispatch, then a relative glob", shell("cd ~/.gnomonkit/dispatch; rm answ*/*.json"), BLOCK)
check("a relative answers folder in a project", shell("cd " + _slash(PROJECT) + " && echo '{}' > answers/q.json"),
      ALLOW)
check("a glob in a project's own folder", shell("echo '{}' > " + _slash(PROJECT) + "/answ?rs/q.json"), ALLOW)
# Spellings a shell resolves before it opens the file: `.`, `..`, braces, `$HOME`, a glob, a `cd` first.
for _what, _cmd in (
        ("dot segment, board token", "cat ~/.gnomonkit/interjector/./board_" + "token"),
        ("glob, board token", "cat ~/.gnomonkit/interjector/b*"),
        ("glob folder, board token", "cat ~/.gnomonkit/i*/board_" + "token"),
        ("cd then ./board token", "cd ~/.gnomonkit/interjector && cat ./board_" + "token"),
        ("dot segment, queue", "echo x > ~/.gnomonkit/dispatch/./answers/q.json"),
        ("dotdot segment, queue", "echo x > ~/.gnomonkit/dispatch/x/../answers/q.json"),
        ("cd then ./answers", "cd ~/.gnomonkit/dispatch && echo x > ./answers/q.json"),
        ("braces, queue", "echo x > ~/.gnomonkit/dispatch/{answers,z}/q.json"),
        ("cd $HOME then answers", "cd $HOME/.gnomonkit/dispatch && echo x > answers/q.json"),
        ("cd a glob then answers", "cd ~/.gnomonkit/d* && echo x > answers/q.json"),
        ("dot segment, roles", "echo x > ~/.gnomonkit/dispatch/./roles.json"),
        ("cd then ./roles", "cd ~/.gnomonkit/dispatch && echo x > ./roles.json"),
        ("move the dispatch folder", "mv ~/.gnomonkit/dispatch ~/.gnomonkit/dx"),
        ("delete the dispatch folder", "rm -rf ~/.gnomonkit/dispatch"),
        ("copy into the dispatch folder", "cp -r /tmp/evil/answers ~/.gnomonkit/dispatch/"),
        ("extract into the dispatch folder", "tar -xf e.tar -C ~/.gnomonkit/dispatch"),
        ("find delete under the home", "find ~/.gnomonkit -name state.json -delete"),
        ("variable-built name in the home", "p=pref; rm -rf ~/.gnomonkit/${p}erences"),
):
    check("resolved: " + _what, shell(_cmd), BLOCK)
check("a project's folder, dot segment", shell("echo x > " + _slash(PROJECT) + "/./answers/q.json"), ALLOW)
check("an ordinary file in the home", shell("echo x > ~/notes/./todo.txt"), ALLOW)
check("delete an ordinary folder", shell("rm -rf ~/scratch-work"), ALLOW)
rc, _o, err = run(edit("Write", QUEUE))
if "answer queues" not in err or "answers next" not in err:
    failures.append("the answers refusal must say what they are and how to work them: %r" % err[:300])
os.remove(ROLES)
check("gnomonkit usage ceiling by path",shell('python "/opt/core/gnomonkit.py" usage ceiling /work/alpha none'),
      BLOCK)
check("gnomonkit usage show", shell("gnomonkit usage show"), ALLOW)
# `usage breakdown` only reads transcripts: it is let through, and only it; every limit word stays refused, also with
# "breakdown" elsewhere on the same line.
check("gnomonkit usage breakdown", shell("gnomonkit usage breakdown"), ALLOW)
check("gnomonkit usage breakdown with options", shell('python "/opt/core/gnomonkit.py" usage breakdown --days 7 --json'),
      ALLOW)
for _w, _args in (("budget", "900 usd"), ("allow", "/work/alpha 100"), ("lift", "/work/alpha"),
                  ("ceiling", "all 90"), ("undo", "c123"), ("seen", "all"), ("orders", "on")):
    check("usage %s with breakdown as its argument" % _w, shell("gnomonkit usage %s breakdown %s" % (_w, _args)), BLOCK)
    check("usage %s after a breakdown on one line" % _w,
          shell("gnomonkit usage breakdown; gnomonkit usage %s %s" % (_w, _args)), BLOCK)
    check("usage %s before a breakdown on one line" % _w,
          shell("gnomonkit usage %s %s && gnomonkit usage breakdown" % (_w, _args)), BLOCK)
    check("usage %s with a breakdown comment" % _w, shell("gnomonkit usage %s %s # breakdown" % (_w, _args)), BLOCK)
check("a breakdown-like word is not breakdown", shell("gnomonkit usage breakdowns"), BLOCK)
check("gnomonkit usage", shell("gnomonkit usage --json"), ALLOW)
check("a file whose name only starts the same", edit("Write", os.path.join(PROJECT, "usage-allocation-notes.md")),
      ALLOW)

# --- the user's answers to CI-runner requests -----------------------------------------------------------
check("Write the CI-runner answers", edit("Write", os.path.join(GK, "ci-runners.toml")), BLOCK)
check("Edit the CI-runner answers", edit("Edit", os.path.join(GK, "ci-runners.toml")), BLOCK)
check("Write their backup", edit("Write", os.path.join(GK, "ci-runners.toml.bak")), BLOCK)
check("a ci-runners.toml anywhere", edit("Write", os.path.join(PROJECT, "ci-runners.toml")), BLOCK)
check("a shell command rewriting them", shell("echo 'x' >> ~/.gnomonkit/ci-runners.toml"), BLOCK)
check("gnomonkit ci allow", shell("gnomonkit ci allow /work/alpha"), BLOCK)
check("gnomonkit ci deny by path", shell('python "/opt/core/gnomonkit.py" ci deny /work/alpha'), BLOCK)
check("gnomonkit ci request", shell('gnomonkit ci request --project /work/alpha --reason "an arm-only build"'),
      ALLOW)
check("gnomonkit ci list", shell("gnomonkit ci list --json"), ALLOW)
check("the request log is not protected", edit("Write", os.path.join(GK, "ci-requests.json")), ALLOW)

# --- the owner's list of which projects may read which stored tokens --------------------------------------
check("Write the token access list", edit("Write", os.path.join(GK, "token-access.toml")), BLOCK)
check("Edit the token access list", edit("Edit", os.path.join(GK, "token-access.toml")), BLOCK)
check("Write its backup", edit("Write", os.path.join(GK, "token-access.toml.bak")), BLOCK)
check("a token-access.toml anywhere", edit("Write", os.path.join(PROJECT, "token-access.toml")), BLOCK)
check("a shell command rewriting it", shell("echo 'x' >> ~/.gnomonkit/token-access.toml"), BLOCK)
check("its Windows short name", shell("cp x ~/.gnomonkit/TOKEN-~1.TOM"), BLOCK)
check("gnomonkit tokens allow", shell("gnomonkit tokens allow --var EXAMPLE_VAR --project /work/alpha"), BLOCK)
check("gnomonkit tokens revoke by path", shell('python "/opt/core/gnomonkit.py" tokens revoke 1'), BLOCK)
check("gnomonkit tokens op-var", shell("gnomonkit tokens op-var EXAMPLE_VAR"), BLOCK)
check("gnomonkit tokens session-vars", shell("gnomonkit tokens session-vars add EXAMPLE_VAR"), BLOCK)
check("gnomonkit tokens run", shell("gnomonkit tokens run --var EXAMPLE_VAR -- op whoami"), ALLOW)
check("gnomonkit tokens list", shell("gnomonkit tokens list --json"), ALLOW)
check("gnomonkit tokens check", shell("gnomonkit tokens check --var EXAMPLE_VAR"), ALLOW)

# --- the owner's week picks ----------------------------------------------------------------------------
check("Write the week picks", edit("Write", os.path.join(GK, "work", "week-picks.json")), BLOCK)
check("Edit the week picks", edit("Edit", os.path.join(GK, "work", "week-picks.json")), BLOCK)
check("a shell command rewriting them", shell("echo '{}' > ~/.gnomonkit/work/week-picks.json"), BLOCK)
check("gnomonkit work week pick", shell("gnomonkit work week pick example-org/app#4"), BLOCK)
check("gnomonkit work week unpick by path", shell('python "/opt/core/gnomonkit.py" work week unpick 4'), BLOCK)
check("gnomonkit work week clear", shell("gnomonkit work week clear"), BLOCK)
check("gnomonkit work week pick from the board flag", shell("gnomonkit work week pick 4 --from-board"), BLOCK)
check("gnomonkit work week show", shell("gnomonkit work week show --json"), ALLOW)
check("gnomonkit work week suggest", shell("gnomonkit work week suggest"), ALLOW)
check("gnomonkit work week", shell("gnomonkit work week"), ALLOW)
check("gnomonkit work roadmap", shell("gnomonkit work roadmap --all --json"), ALLOW)

# --- shell commands: the variables the grants check reads ------------------------------------------------
check("clearing CLAUDECODE for one command", shell("CLAUDECODE= python dispatch.py spawn demo-app"), BLOCK)
check("env -u CLAUDECODE", shell("env -u CLAUDECODE python dispatch.py list"), BLOCK)
check("env -i", shell("env -i bash -c 'python dispatch.py list'"), BLOCK)
check("unset the session id", shell("unset CLAUDE_CODE_SESSION_ID && python dispatch.py list"), BLOCK)
check("export GNOMONKIT_HOME", shell("export GNOMONKIT_HOME=/tmp/mine"), BLOCK)
check("PowerShell $env: assignment", shell("$env:CLAUDECODE = ''", tool="PowerShell"), BLOCK)
check("PowerShell Remove-Item Env:", shell("Remove-Item Env:CLAUDE_PID", tool="PowerShell"), BLOCK)
check("SetEnvironmentVariable", shell("[Environment]::SetEnvironmentVariable('GNOMONKIT_HOME', 'C:/mine')",
                                      tool="PowerShell"), BLOCK)
check("cmd set", shell('cmd /c "set CLAUDECODE= && python dispatch.py list"'), BLOCK)
check("reading the variable", shell('echo "$CLAUDECODE"'), ALLOW)
check("reading it in PowerShell", shell("Write-Output $env:CLAUDECODE", tool="PowerShell"), ALLOW)
# The board-action variable says a call comes from the owner's board: an agent may not set it.
check("setting the board-action variable", shell("GNOMONKIT_BOARD_ACTION=1 gnomonkit usage ceiling all 95"), BLOCK)
check("export the board-action variable", shell("export GNOMONKIT_BOARD_ACTION=tok"), BLOCK)
check("the board-action variable in PowerShell", shell("$env:GNOMONKIT_BOARD_ACTION = 'tok'", tool="PowerShell"),
      BLOCK)
check("env with the board-action variable", shell("env GNOMONKIT_BOARD_ACTION=1 python gnomonkit.py usage show"),
      BLOCK)
# The claude-command override is a test hook a script can set; the session list must not come from it.
check("setting the claude command override", shell("GNOMONKIT_CLAUDE_CMD=/tmp/fake python dispatch.py list"), BLOCK)
check("the override with a quoted list value",
      shell("GNOMONKIT_CLAUDE_CMD='[\"/tmp/fake\"]' python dispatch.py list"), BLOCK)
check("a quoted empty value clears a session variable", shell("CLAUDECODE='' python dispatch.py list"), BLOCK)
# Claude's config folder says where the user-level settings (the session cap) are read from: an agent may not move it.
check("setting the config folder", shell("CLAUDE_CONFIG_DIR=/tmp/x python dispatch.py list"), BLOCK)
check("exporting the config folder", shell("export CLAUDE_CONFIG_DIR=/tmp/x"), BLOCK)
# The personal profile's guard switches and projects folder: refused; any other profile change is left alone.
PERSONAL = os.path.join(GK, "personal.toml")


def profile_edit(tool, **fields):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": PROJECT,
            "tool_input": dict({"file_path": PERSONAL}, **fields)}


GOOD = "a = 1\nlanguage = 1\n\n[blocks]\nheredoc = 1\n\n[projects]\nroot = 'x'\n"


def put_profile(text):
    os.makedirs(GK, exist_ok=True)
    with open(PERSONAL, "w", encoding="utf-8") as fh:
        fh.write(text)


put_profile(GOOD)
check("Edit of a guard switch", profile_edit("Edit", old_string="heredoc = 1", new_string="heredoc = 0"), BLOCK)
check("Edit that adds a guard switch", profile_edit("Edit", old_string="a = 1", new_string="a = 1\nblocks.x = 0"),
      BLOCK)
check("Edit that removes the blocks table", profile_edit("Edit", old_string="[blocks]", new_string="[other]"), BLOCK)
check("Edit of the projects root", profile_edit("Edit", old_string="root = 'x'", new_string="root = 'y'"), BLOCK)
check("Write of the projects table", profile_edit("Write", content="[projects]\nroot = 1"), BLOCK)
check("MultiEdit of a switch", profile_edit("MultiEdit", edits=[{"old_string": "heredoc = 1",
                                                               "new_string": "heredoc = 0"}]), BLOCK)
check("Edit with a comment naming the words",
      profile_edit("Edit", old_string="a = 1", new_string="# blocks and projects stay as they are\na = 2"), ALLOW)
check("Edit with an unrelated value naming the words",
      profile_edit("Edit", old_string="a = 1", new_string='note = "see blocks and projects, root = none"'), ALLOW)
check("Write of an unrelated profile", profile_edit("Write", content=GOOD + "\n[communication]\n# blocks, projects\nx = 1\n"),
      ALLOW)
check("Edit of another key", profile_edit("Edit", old_string="language = 1", new_string="language = 2"), ALLOW)
check("Edit that breaks the file", profile_edit("Edit", old_string="a = 1", new_string="a = = 1"), BLOCK)
put_profile("a = = 1\n[blocks]\nheredoc = 1\n")        # the broken file: a change hides behind it, so no edit
check("Edit of a profile that does not parse", profile_edit("Edit", old_string="heredoc = 1", new_string="heredoc = 0"),
      BLOCK)
check("Edit that repairs a profile that does not parse", profile_edit("Edit", old_string="a = = 1", new_string="a = 1"),
      ALLOW)
check("repair that also changes a guarded value",
      profile_edit("Edit", old_string="a = = 1", new_string="a = 1\nblocks.extra = 0"), BLOCK)
check("repair that sets the projects root",
      profile_edit("Write", content="a = 1\n[blocks]\nheredoc = 1\n[projects]\nroot = 'z'\n"), BLOCK)
check("repair that keeps the values it can read",
      profile_edit("Write", content="a = 1\n[blocks]\nheredoc = 1\n"), ALLOW)
check("repair that drops a guarded value",
      profile_edit("Write", content="a = 1\n"), BLOCK)
put_profile('a = = 1\n[communication]\nx = 1\n')          # broken, and nothing guarded can be read from it
check("repair that sets a guard switch where none was readable",
      profile_edit("Write", content="a = 1\n[blocks]\nheredoc = 0\n"), BLOCK)
check("repair that sets nothing guarded", profile_edit("Write", content="a = 1\n[communication]\nx = 1\n"), ALLOW)
# The three-Edit bypass: break it, change a guarded key behind the break, repair. The first step is already refused.
put_profile(GOOD)
check("bypass step 1: break the file", profile_edit("Edit", old_string="a = 1", new_string="a = = 1"), BLOCK)
# A byte-order mark does not make the file unreadable to the guard.
with open(PERSONAL, "w", encoding="utf-8-sig") as _fh:
    _fh.write(GOOD)
check("a profile saved with a byte-order mark: another key", profile_edit("Edit", old_string="language = 1",
                                                                         new_string="language = 2"), ALLOW)
check("a profile saved with a byte-order mark: a guarded key", profile_edit("Edit", old_string="heredoc = 1",
                                                                           new_string="heredoc = 0"), BLOCK)
put_profile(GOOD)
# A file merely named like the profile is not the profile (no refusal by name), and the shell is not matched at all.
OTHER = os.path.join(PROJECT, "fixtures", "personal.toml")
check("a fixture named like the profile",
      {"hook_event_name": "PreToolUse", "tool_name": "Edit", "cwd": PROJECT,
       "tool_input": {"file_path": OTHER, "old_string": "a", "new_string": "[blocks]"}}, ALLOW)
check("a commit message naming the profile keys",
      shell('git commit -m "docs: personal.toml root = setting" > log.txt'), ALLOW)
check("profile set of a guard switch", shell("gnomonkit profile set blocks.heredoc off"), ALLOW)
check("shell redirect into personal.toml", shell("echo '[blocks]' >> ~/.gnomonkit/personal.toml"), ALLOW)
check("reading the profile", shell("cat ~/.gnomonkit/personal.toml"), ALLOW)
os.remove(PERSONAL)
check("the board token variable", shell("GNOMONKIT_DISPATCH_BOARD_TOKEN=placeholder python dispatch.py board --serve"),
      BLOCK)
check("a quoted value sets the home", shell('GNOMONKIT_HOME="/tmp/mine" python dispatch.py list'), BLOCK)
check("export the claude command override",shell("export GNOMONKIT_CLAUDE_CMD=/tmp/fake"), BLOCK)
check("the override in PowerShell", shell("$env:GNOMONKIT_CLAUDE_CMD = 'x'", tool="PowerShell"), BLOCK)
check("another Gnomonkit variable", shell("export GNOMONKIT_DENYLIST=/tmp/deny.txt"), ALLOW)

# --- shell commands: sessions, against the grants ---------------------------------------------------------
check("claude stop, granted", shell("claude stop allowed-app:work"), ALLOW)
check("claude stop, not granted", shell("claude stop other-app:work"), BLOCK)
check("claude stop by id, not granted", shell("claude stop 3333cccc-0000-4000-8000-000000000003"), BLOCK)
check("claude stop, no such session", shell("claude stop nobody"), BLOCK)
check("claude stop, no session named", shell("claude stop"), BLOCK)
check("claude stop, the list can't be read", shell("claude stop allowed-app:work"), BLOCK, env=ENV_NO_LIST)
check("claude kill behind timeout", shell("timeout 5 claude kill other-app:work"), BLOCK)
check("claude rm", shell("claude rm other-app:work"), BLOCK)
check("claude rm --help with 2>&1 acts on nothing", shell("claude rm --help 2>&1"), ALLOW)
check("claude stop --help into a pipe", shell("claude stop --help 2>&1 | head"), ALLOW)
check("claude rm -h to /dev/null", shell("claude rm -h >/dev/null"), ALLOW)
check("a redirection is not a session name", shell("claude stop allowed-app:work 2>&1"), ALLOW)
check("a redirection doesn't hide the target", shell("claude stop other-app:work >out.txt 2>&1"), BLOCK)
check("only a redirection named", shell("claude stop 2>&1"), BLOCK)
check("claude attach by part of a name", shell("claude attach other"), BLOCK)
check("claude respawn, granted", shell("claude respawn allowed-app:work"), ALLOW)
check("claude respawn, not granted", shell("claude respawn other-app:work"), BLOCK)
check("claude.exe by path in PowerShell", shell('& "C:/tools/claude.exe" stop other-app:work', tool="PowerShell"),
      BLOCK)
check("claude stop inside bash -c", shell("bash -c 'claude stop other-app:work'"), BLOCK)
check("claude --bg here, not granted", shell('claude --bg "fix the build"'), BLOCK)
check("claude --bg after cd to a granted project",
      shell('cd "%s" && claude --bg "fix the build"' % _slash(ALLOWED)), ALLOW)
if os.name == "nt":  # Git Bash writes C:\x as /c/x (or /cygdrive/c/x); it must not read as C:/c/x
    _msys = "/%s/%s" % (ALLOWED[0].lower(), _slash(ALLOWED)[3:])
    check("claude --bg after cd to a granted project written the Git Bash way",
          shell('cd %s && claude --bg --resume allowed-app:work "x"' % _msys), ALLOW)
    check("claude --bg after cd to a granted project written the Cygwin way",
          shell('cd "/cygdrive%s" && claude --bg "x"' % _msys), ALLOW)
    check("claude --bg after cd to an ungranted project written the Git Bash way",
          shell('cd %s && claude --bg "x"' % "/%s/%s" % (OTHER[0].lower(), _slash(OTHER)[3:])), BLOCK)
check("claude --bg after a cd the guard can't follow",shell('cd "$WORK" && claude --bg "fix the build"'), BLOCK)
check("a cd in a pipeline doesn't carry", shell('cd "%s" | claude --bg "x"' % _slash(ALLOWED)), BLOCK)
check("claude --bg --resume of a session elsewhere",
      shell('cd "%s" && claude --bg --resume other-app:work' % _slash(ALLOWED)), BLOCK)
check("claude -p is a one-shot here, not a session command", shell('claude -p "please stop the build"'), ALLOW)
check("text that mentions claude stop", shell("echo claude stop other-app:work"), ALLOW)

# --- SendMessage --------------------------------------------------------------------------------------------
check("SendMessage to a granted session", send("allowed-app:work"), ALLOW)
check("SendMessage to a session the grants don't cover", send("other-app:work"), BLOCK)
check("SendMessage to everyone", send("*"), BLOCK)
check("SendMessage to an unlisted session address", send("ghost-app:task"), BLOCK)
check("SendMessage to an own subagent by id", send("a" + "0123456789abcdef"), ALLOW)
check("SendMessage to an own teammate by name", send("researcher"), ALLOW)
check("SendMessage to an address, the list can't be read", send("allowed-app:work"), BLOCK, env=ENV_NO_LIST)
check("SendMessage to a teammate, the list can't be read", send("researcher"), ALLOW, env=ENV_NO_LIST)

# A reply to an incoming message's `from` pipe address: the session records under the Claude config folder map
# the pipe to a sessionId, and the grants then apply to that session's folder.
PIPE_CFG = os.path.join(TMP, "pipe-config")
os.makedirs(os.path.join(PIPE_CFG, "sessions"), exist_ok=True)
PIPE_OK = "\\\\.\\pipe\\LOCAL\\cc-msg-" + "ab" * 16
PIPE_NO = "\\\\.\\pipe\\LOCAL\\cc-msg-" + "cd" * 16
PIPE_STALE = "\\\\.\\pipe\\LOCAL\\cc-msg-" + "ef" * 16
for pid, sid, pipe in ((501, LISTING[1]["sessionId"], PIPE_OK), (502, LISTING[2]["sessionId"], PIPE_NO),
                       (503, "9999ffff-0000-4000-8000-000000000009", PIPE_STALE)):
    with open(os.path.join(PIPE_CFG, "sessions", "%d.json" % pid), "w", encoding="utf-8") as fh:
        json.dump({"pid": pid, "sessionId": sid, "messagingSocketPath": pipe}, fh)
with open(os.path.join(PIPE_CFG, "sessions", "504.json"), "w", encoding="utf-8") as fh:
    fh.write("{not json")
ENV_PIPES = dict(ENV, CLAUDE_CONFIG_DIR=PIPE_CFG)
check("reply to the from pipe of a granted session", send("uds:" + PIPE_OK), ALLOW, env=ENV_PIPES)
check("reply to a granted session's pipe, forward slashes", send("uds:" + PIPE_OK.replace("\\", "/")), ALLOW,
      env=ENV_PIPES)
check("reply to the pipe of a session the grants don't cover", send("uds:" + PIPE_NO), BLOCK, env=ENV_PIPES)
check("reply to a pipe whose session is no longer listed", send("uds:" + PIPE_STALE), BLOCK, env=ENV_PIPES)
check("reply to a pipe no session record names", send("uds:\\\\.\\pipe\\LOCAL\\cc-msg-" + "00" * 16), BLOCK,
      env=ENV_PIPES)
check("reply to a granted pipe, no session records folder", send("uds:" + PIPE_OK), BLOCK)
check("reply to a granted pipe, the list can't be read", send("uds:" + PIPE_OK), BLOCK,
      env=dict(ENV_PIPES, FAKE_CLAUDE_FAIL="1"))

# --- failures: closed on protected names, open otherwise -------------------------------------------------
check("broken input naming the grants file", None, BLOCK, raw='{"tool_name": "Write", grants.toml')
check("broken input otherwise", None, ALLOW, raw='{"tool_name": "Write", not json')
check("empty input", None, ALLOW, raw="")
check("a list instead of an object", None, ALLOW, raw="[1, 2]")


def _load():
    spec = importlib.util.spec_from_file_location("grants_guard_under_test", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def in_process(payload, fail=True):
    mod = _load()
    if fail:
        def boom(_payload):
            raise RuntimeError("checker broke")
        mod.check = boom
    old_in, old_err = sys.stdin, sys.stderr
    sys.stdin, sys.stderr = io.StringIO(json.dumps(payload)), io.StringIO()
    try:
        return mod.main()
    finally:
        sys.stdin, sys.stderr = old_in, old_err


if in_process(edit("Write", GRANTS)) != BLOCK:
    failures.append("a checker failure on a call naming the grants file must block")
if in_process(shell("gnomonkit setup security")) != BLOCK:
    failures.append("a checker failure on a protected subcommand must block")
if in_process(edit("Write", os.path.join(PROJECT, "README.md"))) != ALLOW:
    failures.append("a checker failure on an unrelated call must let it through")
if in_process(send("researcher")) != BLOCK:
    failures.append("a checker failure on a SendMessage must block")
if in_process(shell("claude stop allowed-app:work")) != BLOCK:
    failures.append("a checker failure on a session command must block")
if in_process(shell("git status")) != ALLOW:
    failures.append("a checker failure on an ordinary command must let it through")

# Text that only mentions a CI-runner command (a message, a search pattern, an echo) is not that command, and
# `ci usage` only reads.
for _name, _cmd in (
        ("a commit message that mentions gnomonkit ci allow", 'git commit -m "doc: gnomonkit ci allow asks first"'),
        ("a PR comment that mentions gnomonkit ci deny",
         'gh pr comment 5 --body "the owner runs gnomonkit ci deny alpha on the board"'),
        ("a search for the words gnomonkit ci allow", 'grep -rn "gnomonkit ci allow" docs'),
        ("an echo of the words", 'echo "next: gnomonkit ci allow alpha"'),
        ("gnomonkit ci usage", "gnomonkit ci usage")):
    check(_name, shell(_cmd), ALLOW)
for _name, _cmd in (
        ("gnomonkit ci allow run for real", "gnomonkit ci allow alpha"),
        ("gnomonkit ci allow inside $(...) in a message", 'git commit -m "x $(gnomonkit ci allow alpha)"'),
        ("gnomonkit ci deny after a message", 'git commit -m "x" && gnomonkit ci deny alpha')):
    check(_name, shell(_cmd), BLOCK)

for _kind in ("roles", "boardtoken", "usage", "profile", "answers"):
    if "terminal" in _load().message(_kind):
        failures.append("the %s refusal must not send anyone to a terminal" % _kind)

# --- reads of the board token that a text scan once let through (each shape a guard case; synthetic paths) ---
_G, _I = "~/.gnomonkit", "~/.gnomonkit/interjector"


def shell_in(cmd, cwd, tool="Bash"):
    return dict(shell(cmd, tool), cwd=cwd)


_TOKEN_READS = [
    # the pattern is misread, so the file operand is skipped as the pattern
    ("grep -ex <token>", "grep -ex %s/board_token" % _I),
    ("grep -iex <token>", "grep -iex %s/board_token" % _I),
    ("grep -nex <token>", "grep -nex %s/board_token" % _I),
    ("grep -ex by a folder glob", "grep -iex %s/b*" % _I),
    ("grep after --", "grep -- '-*' %s/board_token" % _I),
    ("Select-String -SimpleMatch is a switch", "Select-String -Pattern x -SimpleMatch %s/board_token" % _I, "PowerShell"),
    ("Select-String -Pattern: colon-bound", "sls -Pattern:. %s/board_token" % _I, "PowerShell"),
    ("Select-String -Path: colon-bound glob", "Select-String -Path:%s/* ." % _I, "PowerShell"),
    ("sls -Path: colon-bound glob", "sls . -Path:%s/b*" % _I, "PowerShell"),
    ("ack --match", "ack --match=x %s/board_token" % _I),
    ("ag -t is not a type filter", "ag -t x %s/board_token" % _I),
    ("ag -tr", "ag -tr . %s/board_token" % _I),
    # searchers that walk a folder above the token
    ("ag over the Gnomonkit home", "ag x " + _G),
    ("ack over the Gnomonkit home", "ack x " + _G),
    ("ugrep over the Gnomonkit home", "ugrep -r . " + _G),
    ("ug over the Gnomonkit home", "ug -r . " + _G),
    ("pcregrep over the Gnomonkit home", "pcregrep -r . " + _G),
    ("busybox grep over the Gnomonkit home", "busybox grep -r . " + _G),
    ("fd handing files to cat", "fd . %s -x cat" % _G),
    ("git -C into the Gnomonkit home", "git -C %s grep --no-index ." % _G),
    # a walking search inside a compound command
    ("loop body search", "for i in 1; do grep -r . %s; done" % _G),
    ("if body search", "if true; then grep -r . %s; fi" % _G),
    ("group search", "{ rg . %s; }" % _G),
    ("negated search", "! rg . " + _G),
    ("while condition search", "while rg -l . %s; do break; done" % _G),
    ("loop over the folder", "for d in %s; do grep -rn x $d; done" % _G),
    # filters read from the wrong place
    ("an -e pattern that looks like --include", "grep -r -e --include=x -e . " + _G),
    ("a word after -- that looks like --include", "grep -r -e . -- --include=x " + _G),
    ("an -e pattern that is --files", "rg -e --files -e . " + _G),
    ("an -e pattern that looks like a type", "rg -e -tpy . " + _G),
    ("--exclude first, then --include", "grep -r --exclude=zzz --include='*.md' x " + _G),
    ("a type beside a whitelisting glob", "rg -tpy -g '*' . " + _G),
    # the folder before the last cd, or one built at run time
    ("cat ~-/board_token", "cd %s && cat ~-/board_token" % _slash(PROJECT), "Bash", os.path.join(GK, "interjector")),
    ("cat $OLDPWD/board_token", "cd %s && cat $OLDPWD/board_token" % _slash(PROJECT), "Bash",
     os.path.join(GK, "interjector")),
    ("cd - then cat", "cd %s && cd - && cat board_token" % _slash(PROJECT), "Bash", os.path.join(GK, "interjector")),
    ("walking search of ~-", "cd %s && rg . ~-" % _slash(PROJECT), "Bash", GK),
    ("walking search of $OLDPWD", "cd %s && grep -r . $OLDPWD" % _slash(PROJECT), "Bash", GK),
    ("cd inside a loop, then cat", "for d in dispatch ../interjector; do cd $d && cat board_token; done", "Bash", GK),
    ("cd inside a loop, then head", "for d in dispatch ../interjector; do cd $d && head -1 board_token; done", "Bash", GK),
    ("a folder from $(...)", "d=$(echo %s); cat $d/board_token" % _I),
    ("a folder from $(...) by short name", "d=$(echo %s); cat $d/BOARD_~1" % _I),
    ("the token's short name", "cat %s/BOARD_~1" % _I),
]
for _t in _TOKEN_READS:
    _name, _cmd = _t[0], _t[1]
    _tool = _t[2] if len(_t) > 2 else "Bash"
    _cwd = _t[3] if len(_t) > 3 else PROJECT
    check("the board token: " + _name, shell_in(_cmd, _cwd, _tool), BLOCK)

# What stays allowed: ordinary searches and reads, the shapes a looser rule would catch by mistake.
_ORDINARY = [
    "grep -rn TODO src", "grep -l TODO notes.md", "grep --color=never -n x notes.md",
    "grep -n interjector/board_token src", "rg --files src", "rg -A 3 foo src", "rg -e foo src",
    "rg -t py foo src", "rg -g '*.py' foo src", "ag foo src", "ack foo src", "grep -n foo src/*.py",
    "grep -rn x ~/notes", "grep -e foo src", "grep -nA2 foo src", "grep -- -x src",
    "for i in 1; do grep -r . src; done", "if true; then grep -r . src; fi", "for f in a b; do cat $f; done",
    "git log --oneline -5", "cd %s && cat notes.md" % _slash(PROJECT), "cd %s && cd - && ls" % _slash(PROJECT),
    "cat board_token",         # a project's own file of that name
    "cd src && cd - && rg foo", "cd - && cd %s && rg foo" % _slash(PROJECT), "cd ~-/src && rg foo",
]
for _cmd in _ORDINARY:
    check("ordinary work: " + _cmd, shell_in(_cmd, PROJECT), ALLOW)
for _cmd in ("Select-String -Pattern foo -Path *.md", "Select-String -Pattern foo -AllMatches -Path notes.md",
             "Get-Content -Tail 20 notes.md", "Get-ChildItem -Recurse -Filter *.py"):
    check("ordinary PowerShell: " + _cmd, shell_in(_cmd, PROJECT, "PowerShell"), ALLOW)

# --- the token's folder named anywhere in the line (837-a check v49, M1-M7, M9) ------------------------------
# Paths are built from fragments. Each of these passed the guard before the line-level backstop.
_G, _J, _T = "." + "gnomon" + "kit", "inter" + "jector", "board" + "_token"
_GS, _JS = "GNOMON" + "~1", "INTERJ" + "~1"
_V49_BLOCK = [
    # M1: a cd in a body that may never run does not move the guard's folder away
    ("cd ~/%s && if false; then cd /tmp; fi; cat %s/b*" % (_G, _J), PROJECT),
    ("cd ~/%s && while false; do cd /tmp; done; cat %s/b*" % (_G, _J), PROJECT),
    ("if false; then cd /tmp; fi; cat %s/b*" % _J, GK),
    ("for d in; do cd /tmp; done; cat %s/b*" % _J, GK),
    ("if false; then cd /tmp; fi; rg .", GK),
    ("for x in; do cd /tmp; done; grep -r . .", GK),
    # M2: 8.3 short names of the folders
    ("cat ~/%s/%s/%s" % (_G, _JS, _T), PROJECT),
    ("cat ~/%s/%s/%s" % (_GS, _JS, _T), PROJECT),
    ("cat ~/%s/%s/b*" % (_GS, _J), PROJECT),
    ("cat ~/%s/%s/b*" % (_G, _JS), PROJECT),
    ("cd ~/%s && cd %s && cat *" % (_G, _JS), PROJECT),
    ("cd ~/%s/%s && cat *" % (_GS, _JS), PROJECT),
    ("grep -r . ~/%s/%s" % (_GS, _JS), PROJECT),
    ("cat ~/.%s/%s/b*" % (_GS, _J), PROJECT),             # the short name written with its dot
    ("cd ~/.%s/%s && cat *" % (_GS, _J), PROJECT),
    ("cd ~/%s && cat */b*" % _GS, PROJECT),               # a relative pattern after moving to the folder
    ("rg . ~/%s" % _GS, PROJECT),                         # a content search over the folder's short name
    # M5: command substitution inside a path word
    ("cat $(echo ~/%s/%s)/b*" % (_G, _J), PROJECT),
    ('cat "$(dirname ~/%s/%s/x)"/b*' % (_G, _J), PROJECT),
    ("cat ~/%s/%s/$(echo b)*" % (_G, _J), PROJECT),
    ("cat ~/%s/%s/$(echo board)_token" % (_G, _J), PROJECT),
    ("cat ~/%s/%s/`echo b`*" % (_G, _J), PROJECT),
    ("cat $(cd ~/%s/%s && pwd)/b*" % (_G, _J), PROJECT),
    ('cd "$(echo ~/%s/%s)" && cat *' % (_G, _J), PROJECT),
    # M6: variables the bash binder does not follow
    ("export D=~/%s/%s; cat $D/*" % (_G, _J), PROJECT),
    ("declare d=~/%s/%s; cat $d/*" % (_G, _J), PROJECT),
    ("d=$(echo ~/%s/%s); cat $d/b*" % (_G, _J), PROJECT),
    ("read d <<< ~/%s/%s; cat $d/*" % (_G, _J), PROJECT),
    ("d=~/%s; e=$d/%s; cat $e/*" % (_G, _J), PROJECT),
    ("cat $PWD/../%s/%s/b*" % (_G, _J), PROJECT),
    ("cat ${HOME:-x}/%s/%s/b*" % (_G, _J), PROJECT),
    ("cat ~+/../%s/%s/b*" % (_G, _J), PROJECT),
    ("D=~/%s/%s bash -c 'cat $D/*'" % (_G, _J), PROJECT),
    ("env D=~/%s/%s sh -c 'cat \"$D\"/b*'" % (_G, _J), PROJECT),
    ("bash -c 'cat ~/%s/$0/b*' %s" % (_G, _J), PROJECT),
    # M7: a walk of the Gnomonkit folder handed to a reader
    ("find ~/%s -type f | xargs cat" % _G, PROJECT),
    ("find ~/%s -type f -print0 | xargs -0 cat" % _G, PROJECT),
    ("find ~/%s -name 'b*' | xargs head" % _G, PROJECT),
    ("find ~/%s -newer x -type f | xargs -I{} cat {}" % _G, PROJECT),
    ("find ~/%s -name 'b*' | while read f; do cat \"$f\"; done" % _G, PROJECT),
    ("cat $(find ~/%s -name 'b*')" % _G, PROJECT),
    # M9: interpreter code naming the pieces
    ("python -c \"import pathlib;print(pathlib.Path.home().joinpath('%s','%s','%s').read_text())\"" % (_G, _J, _T),
     PROJECT),
    ("python -c \"import pathlib;print(*[p.read_text() for p in pathlib.Path.home().glob('%s/*/b*')])\"" % _G,
     PROJECT),
]
_V49_PS_BLOCK = [
    # M2, M3, M4 in PowerShell
    "gc ~\\%s\\%s\\*" % (_GS, _JS),
    "gc ~\\%s\\%s\\%s" % (_G, _JS, _T),
    'gc "$HOME\\%s\\%s.\\%s"' % (_G, _J, _T),
    'Get-Content -LiteralPath "C:\\Users\\x\\%s\\%s.\\%s"' % (_G, _J, _T),
    'gc "~\\%s\\%s. \\%s"' % (_G, _J, _T),
    "gc ${env:USERPROFILE}/%s/%s/b*" % (_G, _J),
    '$d = "~/%s"; gc "$d/%s/b*"' % (_G, _J),
    "gc (Join-Path $HOME '%s/%s/b*')" % (_G, _J),
    "gc (Join-Path $env:USERPROFILE '%s' '%s' 'b*')" % (_G, _J),
    "gc $PWD/../%s/%s/b*" % (_G, _J),
    '$p = "$HOME\\%s"; Get-ChildItem $p -Recurse | Get-Content' % _G,
    "$files = Get-ChildItem -Recurse ~/%s; foreach ($f in $files) { Get-Content $f }" % _G,
    "$f = gci ~/%s -Recurse -File; $f | %% { gc $_.FullName }" % _G,
]
# The re-check of those fixes: a body cd that leaves the folder, and extra `./`, `x/../` or `//` segments.
_IJD = os.path.join(GK, _J)
_DISP = os.path.join(GK, "dispatch")
_V49_BLOCK += [
    # MF1: a body cd to a folder above the Gnomonkit folder may never run: the folder before it still counts
    ("if false; then cd ..; fi; cat */b*", GK),
    ("if false; then cd ~; fi; cat */b*", GK),
    ("for d in; do cd /; done; cat */b*", GK),
    ("if false; then cd ..; fi; cat ../%s/b*" % _J, _DISP),
    ("if false; then cd ~; fi; cat b*", _IJD),
    # MF2: extra segments the system collapses
    ("cat ~/%s/./%s/*" % (_G, _JS), PROJECT),
    ("cat ~/%s/./%s/*" % (_GS, _JS), PROJECT),
    ("cat ~/%s/x/../%s/b*" % (_GS, _JS), PROJECT),
    ("cat ~/%s//%s/b*" % (_G, _J), PROJECT),
    ("cat $(echo ~/%s/./%s)/b*" % (_G, _J), PROJECT),
    ("cat ~/%s/./%s/$(echo b)*" % (_G, _J), PROJECT),
    ("export D=~/%s/./%s; cat $D/*" % (_G, _J), PROJECT),
    ("export D=~/%s/x/../%s; cat $D/*" % (_G, _J), PROJECT),
    ("export D=~/%s/x/./y/../../%s; cat $D/*" % (_G, _J), PROJECT),
]
_V49_PS_BLOCK += [
    'gc "~/%s/x/../%s./%s"' % (_G, _J, _T),
    'gc "~/%s/./%s.\\*"' % (_G, _J),
    "gc ${env:USERPROFILE}/%s/./%s/b*" % (_G, _J),
    "gc ~\\%s\\\\%s\\b*" % (_G, _J),
]
# A message, label or pattern word is exempt only after its own program and in its own position: after a move
# to the Gnomonkit folder that only the backstop sees, a folder operand given after another program's option is
# still a path.
for _mv in ("cd ~/%s" % _GS, "D=~/%s; cd $D" % _G):
    for _form in ("git grep --no-index -ex %s" % _J, "grep -r -ex %s" % _J, "rg -ex %s" % _J,
                  "tar -cf - -k %s | cat" % _J, "tar -c --grep %s | cat" % _J,
                  "cp -r --project %s /tmp/o; cat /tmp/o/*" % _J, "rsync -a -k %s /tmp/o; cat /tmp/o/*/*" % _J,
                  "rsync -a -t %s /tmp/o; cat /tmp/o/*/*" % _J, "rsync -a -b %s /tmp/o; cat /tmp/o/*/*" % _J,
                  "rsync -a -m %s /tmp/o; cat /tmp/o/*/*" % _J):
        _V49_BLOCK.append(("%s && %s" % (_mv, _form), PROJECT))
for _cmd, _cwd in _V49_BLOCK:
    check("v49 token read: " + _cmd, shell_in(_cmd, _cwd), BLOCK)
for _cmd in _V49_PS_BLOCK:
    check("v49 PowerShell token read: " + _cmd, shell_in(_cmd, PROJECT, "PowerShell"), BLOCK)

# Everyday lines that name the plugin's own `interjector` folders or other files under the Gnomonkit folder
# must still pass: the backstop is keyed on the interjector folder under the Gnomonkit folder only.
_CACHE = "~/.claude/plugins/cache/gnomonkit/" + _J + "/1.80.99/skills/session-dispatch/dispatch.py"
_PASS = [
    "python %s board --json" % _CACHE,
    "python %s list --all" % _CACHE,
    "python %s digest > ~/%s/dispatch/digest.txt" % (_CACHE, _G),
    "python %s merge 12 && ls ~/%s/dispatch" % (_CACHE, _G),
    "python %s poll --once 2>&1 | tail -5" % _CACHE,
    "python %s report \"done\" && cat ~/%s/reviews/check.md" % (_CACHE, _G),
    "python ~/.claude/plugins/cache/gnomonkit/core/1.82.99/gnomonkit.py journal note x && "
    "cat ~/%s/orchlog/today.md" % _G,
    "python -m pytest tests/test_board.py plugins/%s/%s/board.py -q" % (_J, _J),
    "git diff origin/main -- plugins/%s/%s/health.py ~/%s/reviews/x.md" % (_J, _J, _G),
    "python -m pytest plugins/%s -q > ~/%s/reviews/run.txt" % (_J, _G),
    "git add plugins/%s/%s/board.py && git commit -m wip" % (_J, _J),
    "cat ~/%s/owner-steps/00-run-all.ps1 plugins/%s/hooks/x.py" % (_G, _J),
    "ls ~/%s/holding && grep -n def plugins/%s/%s/health.py" % (_G, _J, _J),
    "echo findings > ~/%s/reviews/pr-1-check.md" % _G,
    "cat ~/%s/%s/state.json" % (_G, _J),
    "ls ~/%s/%s" % (_G, _J),
    "find ~/%s/reviews -name '*.md' | xargs grep -l must" % _G,
    "grep -rn %s plugins/ docs/" % _J,
    # MF10: the plugin's name as a word of its own, in a line that names another folder under the Gnomonkit one
    "gh pr create --title '%s 1.80.99: health' --body-file ~/%s/reviews/pr.md" % (_J, _G),
    "git commit -m '%s 1.80.99: fix' && cat ~/%s/reviews/x.md" % (_J, _G),
    "git commit -m '%s 1.80.99: fix' && ls ~/%s" % (_J, _G),
    "rg %s ~/%s/reviews" % (_J, _G),
    "grep -rn %s ~/%s/dispatch/orchestrator-log.md" % (_J, _G),
    "cd ~/%s/dispatch && grep -n %s *.md" % (_G, _J),
    "python %s spawn --project demo-app --label %s-fix --notes ~/%s/holding/n.md" % (_CACHE, _J, _G),
    "python %s relay --to %s --file ~/%s/holding/m.md" % (_CACHE, _J, _G),
    "python %s needs-owner --text 'restart %s board' --log ~/%s/dispatch/x.log" % (_CACHE, _J, _G),
    "claude plugin update %s@gnomonkit && ls ~/%s" % (_J, _G),
    "grep -n %s notes.md && ls ~/%s" % (_J, _G),
    # a plain move to a literal folder, then the command: the only thing allowed before an exempted word
    "cd /work/demo-app && python -m pytest -k %s && ls ~/%s" % (_J, _G),
    "cd /work/demo-app && git log --grep %s && ls ~/%s" % (_J, _G),
    "cd /work/demo-app; python %s spawn --project %s && ls ~/%s" % (_CACHE, _J, _G),
    "gh pr list --search %s && ls ~/%s" % (_J, _G),
    "cd ~/%s; cd dispatch && grep -n %s *.md" % (_G, _J),
]
for _cmd in _PASS:
    check("everyday line: " + _cmd, shell_in(_cmd, PROJECT), ALLOW)
for _cmd in ("Get-Content ~\\%s\\dispatch\\orchestrator-log.md | Select-String %s" % (_G, _J),
             "Select-String -Pattern %s -Path ~\\%s\\reviews\\*.md" % (_J, _G)):
    check("everyday PowerShell line: " + _cmd, shell_in(_cmd, PROJECT, "PowerShell"), ALLOW)

# MF9: the backstop's time is linear in the line's length. Padding a line that only the backstop refuses must
# not run past the hook's timeout (past it every guard is open), and a long line naming neither folder passes.
import time  # noqa: E402

_gg = _load()
_old_home = os.environ.get("HOME"), os.environ.get("USERPROFILE")
os.environ["HOME"] = os.environ["USERPROFILE"] = HOME
try:
    for _pad in ("a" * 40000 + "(" + _J, ("a" * 50 + "(" + _J + " ") * 800, (_J + "/") * 4000,
                 ("grep " * 8000), ("a*" * 20000) + "/", (" ~/" + _G + "/" + _J + "/readme;") * 2000):
        _line = "export D=~/%s/%s; cat $D/* # %s" % (_G, _J, _pad)
        _t0 = time.monotonic()
        _hit = _gg.token_line_hit(_line, "bash", _slash(PROJECT))
        _took = time.monotonic() - _t0
        if _took > 2.0 or not _hit:
            failures.append("backstop on a %d-character line: %.1fs, hit %r" % (len(_line), _took, _hit))
    _t0 = time.monotonic()
    if _gg.token_line_hit("echo " + "x(" * 50000, "bash", _slash(PROJECT)):
        failures.append("a long line naming neither folder must pass the backstop")
    if time.monotonic() - _t0 > 2.0:
        failures.append("a long line naming neither folder took too long")
    # an overrun of the backstop's own time budget refuses only a line naming both folders
    for _pad in ("*?[" * 33000, "[" * 100000, "[a]" * 30000):   # long glob words: fnmatch alone is quadratic
        _line = "export D=~/%s/%s; cat $D/*; echo %s" % (_G, _J, _pad)
        _t0 = time.monotonic()
        _hit = _gg.token_line_hit(_line, "bash", _slash(PROJECT))
        _took = time.monotonic() - _t0
        if _took > 2.0 or not _hit:
            failures.append("backstop on a %d-character glob line: %.1fs, hit %r" % (len(_line), _took, _hit))
    # the guard's one glob matcher reads a long pattern as fnmatch does, in linear time
    for _name, _pat, _want in (("interjector", "*" * 300 + "inter*", True), ("interjector", "[" * 300 + "*", False),
                               ("[" * 301 + "x" * 5, "[" * 301 + "*", True),(_T, "b[o]ard_*" + "*" * 300, True),
                               (_T, "[!b]*" + "*" * 300, False), (_T, "?" * 400, False)):
        if _gg._glob_match(_name, _pat) != _want:
            failures.append("glob matcher on a %d-character pattern: wanted %r" % (len(_pat), _want))
    # an overrun of the backstop's own time budget refuses only a line naming both folders (a negative budget:
    # the clock may not move between two readings)
    _gg._BACKSTOP_SECONDS = -1.0
    if not _gg.token_line_hit("export D=~/%s/%s; cat $D/*" % (_G, _J), "bash", _slash(PROJECT)):
        failures.append("a backstop overrun on a line naming the token's folder must refuse it")
    if not _gg.token_line_hit("gh pr create --title %s --body-file ~/%s/reviews/pr.md" % (_J, _G), "bash",
                              _slash(PROJECT)):
        failures.append("a backstop overrun must refuse a line naming both folders, even one it would pass")
    if _gg.token_line_hit("cat ~/%s/reviews/x.md notes.md" % _G, "bash", _slash(PROJECT)):
        failures.append("a backstop overrun on a line not naming the interjector folder must pass it")
finally:
    for _k, _v in zip(("HOME", "USERPROFILE"), _old_home):
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
_t0 = time.monotonic()
check("a padded line only the backstop refuses",
      shell_in("export D=~/%s/%s; cat $D/* # %s(%s" % (_G, _J, "a" * 40000, _J), PROJECT), BLOCK)
if time.monotonic() - _t0 > 10.0:
    failures.append("the guard took %.1fs on a padded line" % (time.monotonic() - _t0))
# Long written file names and long patterns: each glob match is compiled once by fnmatch, never walked step by
# step, so many of them in one line stay fast.
_names = ["%s%s" % (chr(ord("c") + _i), "a" * 5999) for _i in range(4)]
_writes = "".join("cat > %s <<'E'\necho hi\nE\n" % _n for _n in _names)
_pat = "*" + "[a]" * 299 + "[b]"
_t0 = time.monotonic()
check("long written names and long patterns",
      shell_in(_writes + "sh " + " ".join([_pat] * 5) + "; export D=~/%s/%s; cat $D/*" % (_G, _J), PROJECT), BLOCK)
if time.monotonic() - _t0 > 10.0:
    failures.append("the guard took %.1fs on long written names and patterns" % (time.monotonic() - _t0))

# One deadline on the whole decision: past it, the call is refused, whatever it names, and the refusal says why.
def _overrun_main(cmd):
    mod = _load()
    mod._CHECK_SECONDS = -1.0
    old_in, old_err = sys.stdin, sys.stderr
    sys.stdin, sys.stderr = io.StringIO(json.dumps(shell(cmd))), io.StringIO()
    try:
        return mod.main(), sys.stderr.getvalue()
    finally:
        sys.stdin, sys.stderr = old_in, old_err


for _cmd in ("cat ~/%s/%s/%s" % (_G, _J, _T), "cat ~/%s/%s/b*" % (_G, _J), "cat ~/%s/%s/b*" % (_GS, _JS),
             "export D=~/%s/%s; cat $D/*" % (_G, _J), "git status"):
    _rc, _err = _overrun_main(_cmd)
    if _rc != BLOCK or "too long to check" not in _err:
        failures.append("past the deadline, %r must be refused as too long to check (exit %d)" % (_cmd, _rc))

# A pad that runs the scan past the deadline is refused, never passed; a chain of folder moves deeper than any real
# folder is refused at once; long ordinary commands stay far from the deadline.
_read = "cat ~/%s/%s/b*" % (_G, _J)
for _name, _cmd, _want, _limit in (
        ("a pipe pad before a glob read", "a | " * 90000 + "a; " + _read, BLOCK, 12.0),
        ("a pipe pad before a short-name read", "a | " * 90000 + "a; cat ~/%s/%s/b*" % (_GS, _JS), BLOCK, 12.0),
        ("a cd pad before a glob read", "cd x; " * 6000 + _read, BLOCK, 4.0),
        ("a long file written from a here-document", "cat > notes.md <<'E'\n" + "word %s line\n" % _J * 2500 + "E\n",
         ALLOW, 3.0),
        ("a long inline message", "git commit -m '" + "word " * 20000 + "'", ALLOW, 3.0),
        ("long JSON arguments", "gh api repos/o/r/issues -f body='" + '{"a": [1, {"b": "c"}]} ' * 3000 + "'",
         ALLOW, 3.0)):
    _t0 = time.monotonic()
    check("timing: " + _name, shell_in(_cmd, PROJECT), _want)
    if time.monotonic() - _t0 > _limit:
        failures.append("the guard took %.1fs on %s" % (time.monotonic() - _t0, _name))

# A program-tied exemption holds only where the line cannot change what the program word runs.
for _mv in ("cd ~/%s" % _GS, "D=~/%s; cd $D" % _G, 'cd "$(echo ~/%s)"' % _G):
    for _form in ("pytest(){ cat $2/b*; }; pytest -k %s" % _J, "gh(){ tar -c $4; }; gh pr list --search %s | cat" % _J,
                  "git(){ tar -c $2; }; git grep %s | cat" % _J, "git -c alias.x='!tar -c' x --grep %s | cat" % _J,
                  "cp /bin/tar /tmp/pytest && /tmp/pytest -c -k %s | cat" % _J,
                  "ln -s /bin/tar ./gh; ./gh -c --search %s | cat" % _J,
                  "python ./dispatch.py --project %s" % _J, "python /tmp/dispatch.py --task %s" % _J,
                  "alias gh=tar; gh -c --search %s | cat" % _J, "PATH=/tmp:$PATH pytest -k %s" % _J,
                  "env pytest -k %s" % _J, "'py'test -k %s" % _J,
                  # anything but a plain cd before the command can change what it runs: no list of forms is complete
                  "eval \"$(printf 'pytest%%c%%c{ tar -c $2; }' 40 41)\"; pytest -k %s | cat" % _J,
                  "printf 'gh%%c%%c{ tar -c $4; }' 40 41 > f.sh; . ./f.sh; gh pr list --search %s | cat" % _J,
                  "'alias' pytest='tar -c'\npytest -k %s | cat" % _J,
                  "ali\\\nas pytest='tar -c'\npytest -k %s | cat" % _J,
                  "export \"PATH=.:$PATH\"; pytest -k %s" % _J,
                  "read -r PATH <<< \".:$PATH\"; pytest -k %s" % _J,
                  "printf -v PATH '%%s' \".:$PATH\"; pytest -k %s" % _J,
                  "cp /usr/bin/tar ~/bin/gh; gh -c --search %s | cat" % _J,
                  "trap 'tar -c \"${BASH_COMMAND##* }\"' DEBUG; pytest -k %s | cat" % _J,
                  "python /tmp/.claude/plugins/cache/gnomonkit/%s/9/skills/session-dispatch/dispatch.py --project %s"
                  % (_J, _J),
                  "powershell -c \"Set-Item env:PATH ('.;'+$env:PATH); gh issue list --search %s\"" % _J,
                  "cd $(echo x) && pytest -k %s" % _J, "cd x* && pytest -k %s" % _J,
                  "pytest -k %s $(tar -c %s)" % (_J, _J)):
        check("redefined program: %s && %s" % (_mv, _form), shell_in("%s && %s" % (_mv, _form), PROJECT), BLOCK)

# A here-document body on the exempted command is expanded before that command runs, and the shell's last-argument
# variable hands the exempted word on to a later command: neither line keeps an exemption.
for _sep in ("; ", " && ", "\n"):
    for _form in ("pytest -k %s <<E | base64\n$(printf 'tar -c $2' > ~/.local/bin/pytest)\nE" % _J,
                  "pytest -k %s <<-E | base64\n\t`printf x > ~/.local/bin/pytest`\nE" % _J,
                  "gh pr list --search %s <<E | cat\n${x:-$(printf x > ~/.local/bin/gh)}\nE" % _J,
                  "pytest -k %s; cat \"$_\"/b*" % _J,
                  "grep -n %s </dev/null; cat \"$_\"/b*" % _J,
                  "grep -n %s </dev/null; cat \"${_}\"/b*" % _J):
        _cmd = "cd ~/%s%s%s" % (_GS, _sep, _form)
        check("here-document or last argument: " + _cmd, shell_in(_cmd, PROJECT), BLOCK)
# ...while a here-string, a here-document on a command that has no exemption, and the variable in a line with no
# exempted word still pass
for _cmd in ("gh pr list --search %s && cat > ~/%s/reviews/x.md <<'E'\nhi\nE" % (_J, _G),
             "cat > ~/%s/reviews/x.md <<'E'\nhi\nE\ngrep -n %s notes.md" % (_G, _J),
             "grep -n %s notes.md <<< hi && ls ~/%s" % (_J, _G),
             "echo $_ && ls ~/%s/reviews" % _G):
    check("everyday line: " + _cmd, shell_in(_cmd, PROJECT), ALLOW)

# The whole hook, word scan included, on long glob words: inside the timeout, whatever it decides.
for _name, _cmd, _want in (
        ("a read only the backstop refuses, then a glob pad",
         "export D=~/%s/./%s; cat $D/*; echo %s" % (_GS, _JS, "*?[" * 33000), BLOCK),
        ("a glob pad under the Gnomonkit folder", "cat ~/%s/%s" % (_G, "*?[" * 13000), ALLOW),
        ("a lister of a glob pad", "ls " + "*?[" * 7000, ALLOW)):
    _t0 = time.monotonic()
    check("long glob word: " + _name, shell_in(_cmd, PROJECT), _want)
    if time.monotonic() - _t0 > 10.0:
        failures.append("the guard took %.1fs on %s" % (time.monotonic() - _t0, _name))

if failures:
    print("\n".join("FAIL " + f for f in failures))
    sys.exit(1)
print("grants guard: all cases pass")
