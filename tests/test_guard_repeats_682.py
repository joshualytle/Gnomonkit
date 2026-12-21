"""Item 682: the grants guard's two repeated refusals say what happened and what to do instead.

1. A call whose parent process is gone (wrapped in `timeout`, run in the background, left as a loop script) cannot be
   tied to its session; the refusal names that cause and the way out, and the block log gives it its own rule so a
   health-check line says which refusal repeats.
2. A message to a session that is no longer running is refused as it always was, but the text says it is not a grant
   problem and where the result goes instead.

Synthetic data only: a made-up process table and session ids; no real session or address.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks"), str(IJ), str(IJ / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_grants as G  # noqa: E402

pytestmark = pytest.mark.real_caller

SID = "cccc0000-0000-4000-8000-00000000000c"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _orphan_table():
    """This process under a wrapper whose parent (the shell that started it) is gone from the table."""
    me, wrapper, gone = os.getpid(), 880001, 880002
    return [{"pid": me, "ppid": wrapper, "name": "python.exe", "created": 300, "exe": "x"},
            {"pid": wrapper, "ppid": gone, "name": "timeout.exe", "created": 200, "exe": "x"}]


def test_a_call_that_lost_its_parent_is_told_why_and_what_to_do(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setattr(G, "process_table", _orphan_table)
    monkeypatch.setattr(G, "runtime_sessions", lambda *a: [])
    G.forget_caller()
    c = G.caller()
    assert c["session"] == "" and c["via"] == "agent"          # still refused: nothing ties it to a session
    for word in ("timeout", "run_in_background", "foreground", "poll"):
        assert word in c["problem"], word
    _folder, problem = G.requester_of(c)
    assert problem == c["problem"]
    d = G.Decision(decision="deny", action="spawn", agent="claude", from_dir="", to_dir="C:/p", grant=None,
                   reason=problem, status="requester", path="x")
    assert "foreground command" in G.refusal_text(d)             # the refusal as a session reads it


def test_a_caller_with_no_hint_and_no_terminal_keeps_its_own_problem(monkeypatch):
    for v in G.HINT_VARS:
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(G, "process_table", _orphan_table)
    monkeypatch.setattr(G, "runtime_sessions", lambda *a: [])
    G.forget_caller()
    c = G.caller(terminal=False)
    assert c["anonymous"] and "no one is typing" in c["problem"]


def test_a_refused_unidentified_caller_has_its_own_block_rule(tmp_path, monkeypatch):
    log = tmp_path / "blocks.jsonl"
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(log))
    D = _load("dispatch_under_test_682", IJ / "skills" / "session-dispatch" / "dispatch.py")
    denied = G.Decision(decision="deny", action="spawn", agent="claude", from_dir="", to_dir="C:/p", grant=None,
                        reason="no session started this", status="requester", path="x")
    monkeypatch.setattr(D.GR, "authorize", lambda *a, **k: denied)
    with pytest.raises(D.GrantRefused):
        D.check_grant("spawn", "C:/p", [], None, False)
    other = G.Decision(decision="deny", action="spawn", agent="claude", from_dir="C:/a", to_dir="C:/p", grant=None,
                       reason="no grant", status="no-grant", path="x")
    monkeypatch.setattr(D.GR, "authorize", lambda *a, **k: other)
    with pytest.raises(D.GrantRefused):
        D.check_grant("spawn", "C:/p", [], None, False)
    rules = [json.loads(x)["rule"] for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert rules == ["dispatch-unidentified", "dispatch"]


def test_a_message_to_an_ended_session_says_it_is_not_a_grant_problem():
    GG = _load("grants_guard_682", CORE / "hooks" / "grants_guard.py")
    kind = "session:'proj:main-v1' looks like another session's address, but no listed session matches it"
    text = GG._message(kind)
    assert GG.rule_of(kind) == "unlisted-address"               # the log label is unchanged
    assert "Not a grant problem" in text and "work note" in text
    assert "python -m interjector say --session" in text and "dispatch.py say" not in text
    assert "owner adds the grant" not in text
    stop = GG._message("session:`claude stop proj:old`: no listed session matches 'proj:old', so its project "
                       "isn't known")
    assert "Not a grant problem" not in stop and "owner adds the grant" in stop   # a stop is not a message
    other = GG._message("session:BLOCKED ... no grant allows it")
    assert "owner adds the grant" in other                       # every other session refusal keeps its text
