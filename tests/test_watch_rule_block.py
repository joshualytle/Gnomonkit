"""The poll rule in a handoff brief and the orchestrator's standing file: one marked block added at the top, nobody's
existing text changed or removed, idempotent by its marker, an older block replaced in place.

Synthetic data only.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import orchwatch as OW  # noqa: E402
from test_scripted_orchestration import home  # noqa: E402,F401  (a fixture)

# The reviewers' cases: unrelated instructions that share the words, and a restart order split across clauses.
UNRELATED = "- Never poll the API directly; restart the build server; check each wake word in the config. Keep the log.\n"
SPLIT = "- When you wake, restart; the poll at each WAKE exit.\n"
FENCED = "```\nrestart the poll at each WAKE exit\n```\n"
QUOTED = "> Restart the poll at each WAKE exit (in someone's own words).\n"


def dispatch_module():
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
    import importlib.util as _ilu
    _name = "dispatch_watch_under_test"
    if _name not in sys.modules:
        _spec = _ilu.spec_from_file_location(_name, ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py")
        _mod = _ilu.module_from_spec(_spec)
        sys.modules[_name] = _mod
        _spec.loader.exec_module(_mod)
    return sys.modules[_name]


def test_existing_text_comes_through_byte_identical_apart_from_the_block():
    for body in (UNRELATED, SPLIT, FENCED, QUOTED, "## Standing\n" + UNRELATED + SPLIT + FENCED + QUOTED, ""):
        out, how = OW.ensure_rule(body)
        assert how == "added"
        assert out == OW.rule_block() + "\n\n" + body                 # the block on top; the rest exactly as it was


def test_three_runs_equal_one():
    body = "## Standing\n" + UNRELATED + SPLIT + FENCED + QUOTED
    once, _ = OW.ensure_rule(body)
    twice, how2 = OW.ensure_rule(once)
    thrice, how3 = OW.ensure_rule(twice)
    assert once == twice == thrice and how2 == how3 == "" and once.count("gnomonkit:poll-rule v") == 1




def test_a_stray_or_older_marker_is_never_taken_as_the_block_and_nothing_is_removed():
    # A lone opening line, user text, then the real current block: nothing between them may be lost.
    stray = "<!-- gnomonkit:poll-rule v0 -->\nUSER RULE A\nUSER RULE B\n"
    body = stray + OW.rule_block() + "\ntail\n"
    assert OW.ensure_rule(body) == (body, "")                         # the current block is present: nothing changes
    # The same stray line before a fenced example quoting the end marker, with no real block: added on top only.
    body = stray + "```\n<!-- /gnomonkit:poll-rule -->\n```\ntail\n"
    out, how = OW.ensure_rule(body)
    assert how == "added" and out == OW.rule_block() + "\n\n" + body
    assert "USER RULE A\nUSER RULE B\n" in out
    # An older-looking or edited block is left exactly as it is, and the current one goes on top.
    old = "- First.\n<!-- gnomonkit:poll-rule v0 -->\n**The poll:** something else.\n<!-- /gnomonkit:poll-rule -->\n"
    out, how = OW.ensure_rule(old)
    assert how == "added" and out.endswith(old) and OW.ensure_rule(out) == (out, "")


def test_the_block_quoted_inside_a_fence_does_not_count_as_present():
    body = "Example:\n```\n" + OW.rule_block() + "\n```\n"
    out, how = OW.ensure_rule(body)
    assert how == "added" and out == OW.rule_block() + "\n\n" + body


def test_the_block_says_what_the_new_primary_needs():
    block = " ".join(OW.rule_block().split())
    assert "runs from its own timer and messages you" in block and "do not start a poll in your session" in block
    assert "replaces any older instruction in this text to run or restart a poll" in block


def _standing(home, data: bytes):
    from interjector import standing as ST
    p = ST.path("hub-repo")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _three_runs(D, p) -> bytes:
    assert D._rule_in_standing_file("hub-repo") == "added"
    data = p.read_bytes()
    for _ in range(2):
        assert D._rule_in_standing_file("hub-repo") == ""
    assert p.read_bytes() == data
    assert not [q for q in p.parent.iterdir() if q.name.endswith(".tmp")]   # the temp file was moved into place
    return data


def test_the_standing_file_gets_the_block_and_keeps_every_byte(home):
    D = dispatch_module()
    original = ("## Standing\n" + UNRELATED + SPLIT + QUOTED + "\n\n").encode("utf-8")
    p = _standing(home, original)
    data = _three_runs(D, p)
    assert data == (OW.rule_block() + "\n\n").encode("utf-8") + original
    assert D._rule_in_standing_file("no-such-project") == ""


def test_a_crlf_standing_file_gets_a_crlf_block(home):
    D = dispatch_module()
    original = b"## Standing\r\nUSER RULE A\r\nUSER RULE B\r\n"
    p = _standing(home, original)
    data = _three_runs(D, p)
    assert data == (OW.rule_block().replace("\n", "\r\n") + "\r\n\r\n").encode("utf-8") + original
    assert b"\n" not in data.replace(b"\r\n", b"")                      # no bare LF: one line ending throughout


def test_a_byte_order_mark_stays_first(home):
    D = dispatch_module()
    original = "\ufeff## Standing\nUSER RULE A\n".encode("utf-8")
    p = _standing(home, original)
    data = _three_runs(D, p)
    assert data == "\ufeff".encode("utf-8") + (OW.rule_block() + "\n\n## Standing\nUSER RULE A\n").encode("utf-8")
    assert data.count("\ufeff".encode("utf-8")) == 1


def test_no_trailing_newline_and_an_empty_file(home):
    D = dispatch_module()
    p = _standing(home, b"USER RULE A")
    assert _three_runs(D, p) == (OW.rule_block() + "\n\nUSER RULE A").encode("utf-8")
    p.write_bytes(b"")
    assert _three_runs(D, p) == (OW.rule_block() + "\n\n").encode("utf-8")


def test_a_file_that_is_not_utf8_is_left_untouched(home, capsys):
    D = dispatch_module()
    original = b"USER RULE A\n\xff\xfe\x80 not text\n"
    p = _standing(home, original)
    assert D._rule_in_standing_file("hub-repo") == ""
    assert p.read_bytes() == original
    assert "not UTF-8" in capsys.readouterr().err


def test_a_lock_dated_in_the_future_is_taken_over(tmp_path):
    import json
    lock = tmp_path / "watch.lock"
    lock.write_text(json.dumps({"at": 5000.0, "pid": 1}), encoding="utf-8")
    assert OW.acquire(lock, now=1000.0) is True                         # a clock set back: not a fresh lock
    assert json.loads(lock.read_text(encoding="utf-8"))["at"] == 1000.0
    assert OW.acquire(lock, now=1001.0) is False                        # now this pass's own lock is fresh
