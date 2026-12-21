"""The interjector treats a background session exactly as it treats a VS Code tab.

Agent-view mode runs primaries as background sessions (`claude --bg`), so the watcher's notes, inbox
delivery, predict-then-confirm and the Stop hold have to reach them the same way they reach a tab. The
hook script reads no client from its payload, but a background session's environment differs
(CLAUDE_JOB_DIR, the cli entrypoint, unattended, a Remote Control bridge id), so this runs the same
synthetic payload sequence under each environment, with its own GNOMONKIT_HOME, and asserts the outputs
match and are not empty. Synthetic data only; the live end-to-end check is an owner follow-up.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "plugins" / "interjector" / "hooks"
HOOK = HOOKS / "interject_hook.py"
SID = "33333333-0000-4000-8000-0000000000aa"

HIST_SRC = ("import sys\nq=sys.argv[-1].lower()\n"
            "print('2026-01-02 for the bucket region you said to use eu-west-2 from now on.' if 'region' in q else '')\n")


def base_env(home: Path) -> dict:
    e = {"PATH": os.environ.get("PATH", ""), "GNOMONKIT_HOME": str(home)}
    if os.name == "nt":
        e["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    return e


def client_env(kind: str, home: Path) -> dict:
    e = base_env(home)
    e["CLAUDECODE"] = "1"
    if kind == "background":
        e.update(CLAUDE_JOB_DIR=str(home / "jobs" / "a1b2c3d4"), CLAUDE_CODE_ENTRYPOINT="cli",
                 CLAUDE_CODE_SESSION_ATTENDED="0", CLAUDE_CODE_BRIDGE_SESSION_ID="bridge-0001",
                 GNOMONKIT_DISPATCH_ROLE="primary")
    else:
        e.update(CLAUDE_CODE_ENTRYPOINT="claude-vscode")
    return e


def note(home: Path, kind: str, text: str, source: str, **kw) -> None:
    code = ("import json,sys\nsys.path.insert(0, sys.argv[1])\nimport ij_store\n"
            "a = json.loads(sys.argv[2])\nij_store.write_note(a['sid'], a['kind'], a['text'], a['source'], **a['kw'])\n")
    arg = json.dumps({"sid": SID, "kind": kind, "text": text, "source": source, "kw": kw})
    r = subprocess.run([sys.executable, "-c", code, str(HOOKS), arg], env=base_env(home), capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def hook(env: dict, payload: dict):
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                       env=env, timeout=60)
    return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None)


def pre(tool, inp, pid):
    return {"hook_event_name": "PreToolUse", "session_id": SID, "prompt_id": pid, "tool_name": tool,
            "tool_input": inp}


def post(tool, inp, pid):
    return dict(pre(tool, inp, pid), hook_event_name="PostToolUse", tool_response={})


def stop(pid, msg="Done.", active=False):
    return {"hook_event_name": "Stop", "session_id": SID, "prompt_id": pid, "stop_hook_active": active,
            "last_assistant_message": msg}


def sequence(kind: str, tmp: Path) -> list:
    """Run one session's worth of hook calls; return every (exit code, output)."""
    home = tmp / kind
    home.mkdir()
    hist = home / "hist.py"
    hist.write_text(HIST_SRC, encoding="utf-8")
    env = client_env(kind, home)
    ptc = dict(env, GNOMONKIT_HISTORY_SEARCH=json.dumps([sys.executable, str(hist)]))
    out = [hook(env, pre("Bash", {"command": "ls"}, "p1"))]                        # nothing waiting
    note(home, "comment", "check the migration name", "user")                       # inbox delivery
    out.append(hook(env, pre("Write", {"file_path": "a.py"}, "p1")))
    out.append(hook(env, pre("Write", {"file_path": "a.py"}, "p1")))                # delivered once
    note(home, "comment", "the watcher saw a failing test", "watcher")
    out.append(hook(env, post("Read", {"file_path": "b.py"}, "p1")))
    note(home, "block", "list it before deleting", "user", match=r"\brm\b")          # a block
    out.append(hook(env, pre("Bash", {"command": "ls tmp"}, "p1")))
    out.append(hook(env, pre("Bash", {"command": "rm -r tmp"}, "p1")))
    note(home, "hold", "also update CHANGES.md", "user")                             # the Stop hold
    out.append(hook(env, stop("t1", active=True)))
    out.append(hook(env, stop("t1")))
    ask = pre("AskUserQuestion", {"questions": [{"question": "Which region should the bucket use?",
                                                 "options": [{"label": "us-east-1"}, {"label": "eu-west-2"}]}]},
              "a1")                                                                  # predict-then-confirm
    out.append(hook(ptc, ask))
    out.append(hook(ptc, ask))
    out.append(hook(ptc, stop("b1", "Bucket config drafted.\n\nWhich region should it use?")))
    out.append(hook(ptc, stop("c1", "Done.\n\nShould I rename the tests too?")))
    return out


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("parity")
    return {kind: sequence(kind, tmp) for kind in ("background", "vscode")}


def test_a_background_session_gets_what_a_tab_gets(runs):
    assert runs["background"] == runs["vscode"]


def test_the_sequence_exercises_every_path(runs):
    seq = runs["background"]
    assert all(rc == 0 for rc, _ in seq)
    ctx = lambda o: ((o or {}).get("hookSpecificOutput") or {}).get("additionalContext", "")  # noqa: E731
    deny = lambda o: ((o or {}).get("hookSpecificOutput") or {}).get("permissionDecisionReason", "")  # noqa: E731
    assert seq[0][1] is None
    assert ctx(seq[1][1]).startswith("INTERJECTOR (from the user") and "migration" in ctx(seq[1][1])
    assert seq[2][1] is None
    assert ctx(seq[3][1]).startswith("INTERJECTOR (from the watcher")
    assert seq[4][1] is None and "list it before deleting" in deny(seq[5][1])
    assert seq[6][1] is None
    assert seq[7][1]["decision"] == "block" and "CHANGES.md" in seq[7][1]["reason"]
    assert "eu-west-2" in deny(seq[8][1]) and seq[9][1] is None
    assert seq[10][1]["decision"] == "block" and "eu-west-2" in seq[10][1]["reason"]
    assert seq[11][1] is None
