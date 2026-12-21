#!/usr/bin/env python3
"""checker_guard: a checker subagent writes only its findings file. Synthetic data only: a temp GNOMONKIT_HOME
and made-up paths; nothing outside the temp folder is read or written."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FAILS = []


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


BASE = tempfile.mkdtemp(prefix="gk-checker-guard-")
HOME = os.path.join(BASE, "gk")
CODE = os.path.join(BASE, "demo-project", "app.py")
os.environ["GNOMONKIT_HOME"] = HOME
os.environ["GNOMONKIT_BLOCK_LOG"] = "off"

import checker_guard as G  # noqa: E402

FINDINGS = os.path.join(HOME, "reviews", "20260101-0000-demo.md")


def call(tool, path, agent="core:checker"):
    p = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": tool,
         "tool_input": {"file_path": path, "content": "x"}}
    if agent is not None:
        p["agent_id"], p["agent_type"] = "a1", agent
    return p


check("a checker writing its findings file: allowed", not G.refused(call("Write", FINDINGS)))
check("a checker writing the code under review: refused", G.refused(call("Write", CODE)))
check("a checker editing the code: refused", G.refused(call("Edit", CODE)))
check("a checker editing its findings file: refused (Write only)", G.refused(call("Edit", FINDINGS)))
check("a checker writing the reviews folder itself: refused", G.refused(call("Write", os.path.join(HOME, "reviews"))))
check("a checker escaping the folder with ..: refused",
      G.refused(call("Write", os.path.join(HOME, "reviews", "..", "grants.toml"))))
check("the bare agent name counts too", G.refused(call("Write", CODE, agent="checker")))
check("another agent: untouched", not G.refused(call("Write", CODE, agent="core:collector")))
check("the main session (no agent type): untouched", not G.refused(call("Write", CODE, agent=None)))
check("a checker reading: untouched", not G.refused(call("Read", CODE)))


def run_hook(payload):
    e = dict(os.environ)
    r = subprocess.run([sys.executable, os.path.join(HERE, "checker_guard.py")], input=json.dumps(payload),
                       capture_output=True, text=True, env=e, timeout=60)
    return r.returncode, r.stderr


code, err = run_hook(call("Write", CODE))
check("as a hook: refused with exit 2, naming the findings folder and the guard",
      code == 2 and os.path.join(HOME, "reviews") in err and "checker write guard" in err)
code, err = run_hook(call("Write", FINDINGS))
check("as a hook: the findings file passes", code == 0 and err == "")
code, err = run_hook("not a dict")
check("as a hook: garbage fails open", code == 0)


def run_raw(data: bytes):
    r = subprocess.run([sys.executable, os.path.join(HERE, "checker_guard.py")], input=data,
                       capture_output=True, env=dict(os.environ), timeout=60)
    return r.returncode


trunc = json.dumps(call("Edit", CODE)).encode()[:-2]  # cut inside the agent type's closing quote
check("as a hook: a truncated payload naming a checker is refused", run_raw(trunc) == 2)
check("as a hook: a truncated payload naming no checker passes", run_raw(json.dumps(call("Edit", CODE, agent=None)).encode()[:-3]) == 0)
check("as a hook: undecodable bytes naming a checker are refused", run_raw(b"\xff\xfe" + trunc) == 2)


def run_main(payload, blocks=None):
    """main() in this process, with gk_blocks swapped for `blocks`; returns (code, stderr)."""
    import io
    saved = sys.stdin, sys.stderr, G.B
    sys.stdin, sys.stderr = io.StringIO(json.dumps(payload)), io.StringIO()
    if blocks is not None:
        G.B = blocks
    buf = sys.stderr
    try:
        return G.main(), buf.getvalue()
    finally:
        sys.stdin, sys.stderr, G.B = saved


class BrokenBlocks:
    """A block log that cannot be written (locked or unwritable file)."""
    @staticmethod
    def record(*a, **k):
        raise OSError("synthetic: log locked")

    @staticmethod
    def footer(*a, **k):
        raise OSError("synthetic: log locked")


code, err = run_main(call("Edit", CODE), BrokenBlocks())
check("a refusal stays a refusal when the block log cannot be written", code == 2 and "BLOCKED" in err)
check("an allowed call stays allowed when the block log cannot be written",
      run_main(call("Write", FINDINGS), BrokenBlocks())[0] == 0)
odd = call("Edit", CODE)
odd["tool_input"] = ["not", "a", "dict"]
check("a check that breaks on a checker's call refuses it", run_main(odd)[0] == 2)
odd_main = dict(odd)
odd_main.pop("agent_type")
check("a check that breaks on another caller's call lets it through", run_main(odd_main)[0] == 0)

def sh(command, agent="core:checker", tool="Bash"):
    p = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": tool, "tool_input": {"command": command}}
    if agent is not None:
        p["agent_id"], p["agent_type"] = "a1", agent
    return p


R = os.path.join(HOME, "reviews")
check("shell: a heredoc harness is refused", G.refused(sh("cd /tmp/x && cat > h.py <<EOF\nprint(1)\nEOF")))
check("shell: a redirect to a file outside reviews is refused", G.refused(sh("echo hi > /tmp/x/h.py")))
check("shell: an append outside reviews is refused", G.refused(sh("echo hi >> notes.txt")))
check("shell: a redirect into the reviews folder is allowed", not G.refused(sh("echo hi > " + R + "/scratch/h.txt")))
check("shell: tee is refused", G.refused(sh("ls | tee out.txt")))
check("shell: mkdir, cp, mv, rm are refused",
      all(G.refused(sh(c)) for c in ("mkdir /tmp/x", "cp a b", "mv a b", "rm -f a", "cd d && touch a")))
check("shell: sed -i and git commit are refused", G.refused(sh("sed -i s/a/b/ f.py")) and G.refused(sh("git commit -m x")))
check("shell: PowerShell Set-Content is refused", G.refused(sh("Set-Content -Path h.ps1 -Value x", tool="PowerShell")))
check("shell: reading and searching are allowed",
      not any(G.refused(sh(c)) for c in ("git diff HEAD~1", "git log --oneline -5", "grep -n cp file.py",
                                         "cat a.py | head -20", "python -m pytest -q 2>&1", "ls > /dev/null 2>&1",
                                         "echo 'a > b'" if False else "git show HEAD:f.py")))
check("shell: another agent and the main session are untouched",
      not G.refused(sh("cat > h.py <<EOF\nx\nEOF", agent="core:collector")) and not G.refused(sh("rm a", agent=None)))
code, err = run_hook(sh("cat > h.py <<EOF\nx\nEOF"))
check("shell as a hook: refused with exit 2, saying the refusal is final and where scratch files go",
      code == 2 and "final" in err and os.path.join(HOME, "reviews", "scratch") in err)
code, err = run_hook(sh("git diff"))
check("shell as a hook: a read passes", code == 0 and err == "")
check("the agent's instructions say a refusal is final and name the scratch folder",
      all(w in open(os.path.join(HERE, "..", "agents", "checker.md"), encoding="utf-8").read()
          for w in ("Never route round it", "reviews/scratch/")))

import dispatch as D  # noqa: E402
check("dispatched on PreToolUse for shell calls too",
      any(n == "checker_guard" and "Bash" in (p or "") for n, p in D.HOOKS["PreToolUse"]))
check("dispatched on PreToolUse for file edits",
      any(n == "checker_guard" and "Write" in (p or "") for n, p in D.HOOKS["PreToolUse"]))

print("FAILED: %d" % len(FAILS) if FAILS else "all passed")
if __name__ == "__main__":
    sys.exit(1 if FAILS else 0)
