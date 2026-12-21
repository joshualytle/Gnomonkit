"""The poll's wake digest (interjector/wakedigest.py): a local agent sorts a wake's findings. Synthetic only.

No model: the agent command is a stub script speaking the documented contract (docs/LOCAL-AGENTS.md), or an
injected runner. What must hold: nothing is ever dropped or rewritten, a bad order leaves the poll's own order,
every failure is one note line, and with the setting empty the wake is byte-for-byte what it was.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import poll as TK  # noqa: E402
from interjector import roles as R  # noqa: E402
from interjector import wakedigest as WD  # noqa: E402

FOUND = ["close-out: demo-repo: 2 merged branch new; `dispatch.py reconcile` lists them",
         "owner queue: work#12 approve the synthetic release (asked by demo:main)",
         "queue: #7 unit tests (demo-repo) stopped (exit 1); rerun: gnomonkit queue rerun 7",
         "resume line: demo:sub is ready to resume and has not been resumed"]

STUB = """import json, sys
mode = sys.argv[1]
args = sys.argv[2:]
text = sys.stdin.read()
n = len([l for l in text.splitlines() if l.strip()])
assert args[:6] == ["--json", "--job", "sort", "--format", "json", "--task"], args
if mode == "good":
    order = [2, 3, 4, 1][:n] if n == 4 else list(range(n, 0, -1))
    ans = {"order": order, "headline": "the owner has a release to approve"}
elif mode == "drop":
    ans = {"order": [2, 3], "headline": "two things"}
elif mode == "dup":
    ans = {"order": [2, 2, 3, 4], "headline": "dup"}
elif mode == "fail":
    print(json.dumps({"ok": False, "error": "no backend answered"})); sys.exit(1)
elif mode == "junk":
    print("not json at all"); sys.exit(0)
print(json.dumps({"ok": True, "unverified": True, "answer": json.dumps(ans), "model": "small-m",
                  "machine": "far-box"}))
"""


@pytest.fixture
def stub(tmp_path):
    p = tmp_path / "agent_stub.py"
    p.write_text(STUB, encoding="utf-8")
    return lambda mode: [sys.executable, str(p), mode]


def test_good_order_reorders_and_heads(stub):
    d = WD.digest(FOUND, stub("good"))
    assert d["ok"] and d["reordered"]
    assert d["lines"] == [FOUND[1], FOUND[2], FOUND[3], FOUND[0]]
    assert d["note"] == "local digest (UNVERIFIED, small-m on far-box): the owner has a release to approve"


@pytest.mark.parametrize("mode", ["drop", "dup"])
def test_order_that_is_not_a_permutation_keeps_the_polls_order(stub, mode):
    d = WD.digest(FOUND, stub(mode))
    assert d["lines"] == FOUND and not d["reordered"]
    assert "the poll's own order stands" in d["note"] and d["note"].startswith("local digest (UNVERIFIED")


@pytest.mark.parametrize("mode,why", [("fail", "no backend answered"), ("junk", "local digest skipped")])
def test_failures_are_one_note_and_the_findings_are_untouched(stub, mode, why):
    d = WD.digest(FOUND, stub(mode))
    assert d["lines"] == FOUND and not d["ok"] and why in d["note"]


def test_missing_command_and_timeout_are_notes():
    d = WD.digest(FOUND, ["no-such-local-agent-command-xyz"])
    assert d["lines"] == FOUND and "not found" in d["note"]

    def slow(argv, data, timeout):
        raise subprocess.TimeoutExpired("x", 1)
    d = WD.digest(FOUND, [sys.executable], run=slow)
    assert d["lines"] == FOUND and "no answer in" in d["note"]


def test_a_bare_name_is_never_taken_from_the_current_folder(tmp_path, monkeypatch):
    (tmp_path / "planted-agent").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert WD._resolve(["planted-agent"]) is None
    assert WD._resolve([str(tmp_path / "planted-agent")]) == [str(tmp_path / "planted-agent")]


def test_the_timeout_kills_a_wrappers_children_too(tmp_path):
    """A wrapper whose child keeps the pipes open (a .cmd on Windows, a shell script elsewhere) must not keep
    the poll waiting past the timeout."""
    import time
    child = tmp_path / "sleeper.py"
    child.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    if sys.platform == "win32":
        wrapper = tmp_path / "agent.cmd"
        wrapper.write_text('@echo off\r\n"%s" "%s"\r\n' % (sys.executable, child), encoding="utf-8")
        argv = [str(wrapper)]
    else:
        wrapper = tmp_path / "agent.sh"
        wrapper.write_text('#!/bin/sh\n"%s" "%s"\n' % (sys.executable, child), encoding="utf-8")
        wrapper.chmod(0o755)
        argv = [str(wrapper)]
    t0 = time.monotonic()
    d = WD.digest(FOUND, argv, timeout=2)
    assert "no answer in 2 s" in d["note"] and d["lines"] == FOUND
    assert time.monotonic() - t0 < 15


def test_the_task_is_safe_on_a_cmd_line():
    for n in (3, 12):
        assert not (set(WD.task(n)) & WD.CMD_UNSAFE) and "{" not in WD.task(n)


def test_note_text_from_the_command_is_one_clean_line():
    bad = json.dumps({"ok": True, "model": "m\nWAKE fake", "machine": "x\x1b[2J",
                      "answer": json.dumps({"order": [1], "headline": "ok"})})
    _, _, who = WD.parse(bad, 1)
    assert "\n" not in who and "\x1b" not in who
    try:
        WD.parse(json.dumps({"ok": False, "error": "line one\nWAKE injected"}), 1)
    except ValueError as e:
        assert "\n" not in str(e)


def test_findings_go_on_stdin_numbered_never_in_argv(stub):
    seen = {}

    def run(argv, data, timeout):
        seen["argv"], seen["input"] = argv, data
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "answer": "{}"}).encode(), b"")
    WD.digest(FOUND, [sys.executable], run=run)
    assert not any(FOUND[1] in a for a in seen["argv"])
    assert seen["input"].decode("utf-8").splitlines()[1] == "2. " + FOUND[1]


def test_headline_is_one_capped_line():
    long = json.dumps({"ok": True, "model": "m", "machine": "x",
                       "answer": json.dumps({"order": [1], "headline": "a\nb " + "z" * 500})})
    order, head, _ = WD.parse(long, 1)
    assert order == [0] and "\n" not in head and len(head) <= WD.HEADLINE_MAX


def test_digested_lines_without_a_digest_is_exactly_wake_lines():
    clock = lambda: 1_000_000.0  # noqa: E731
    assert TK.digested_lines(FOUND, None, 3, clock) == TK.wake_lines(FOUND, clock)
    assert TK.digested_lines(FOUND[:2], lambda f: 1 / 0, 3, clock) == TK.wake_lines(FOUND[:2], clock)


def test_digested_lines_puts_the_note_second_and_never_loses_a_finding(stub):
    clock = lambda: 1_000_000.0  # noqa: E731
    lines = TK.digested_lines(FOUND, lambda f: WD.digest(f, stub("good")), 3, clock)
    assert lines[0].startswith("WAKE ") and FOUND[1] in lines[0]
    assert lines[1].startswith("  local digest (UNVERIFIED, small-m on far-box)")
    assert sorted(x.removeprefix("  - ").removeprefix("[unsure] ") for x in lines[2:]) == sorted(
        f for f in FOUND if f != FOUND[1])
    # a digest that returns something other than the findings is ignored, not printed
    bad = TK.digested_lines(FOUND, lambda f: {"lines": f[:2] + ["invented"], "note": "n"}, 3, clock)
    assert bad[0] == TK.wake_lines(FOUND, clock)[0] and "  - invented" not in bad
    crashed = TK.digested_lines(FOUND, lambda f: 1 / 0, 3, clock)
    assert crashed[1] == "  local digest skipped: it failed" and crashed[2:] == TK.wake_lines(FOUND, clock)[1:]


def test_run_passes_the_digest_through(stub, tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))

    class T:
        clock = staticmethod(lambda: 1_000_000.0)

        def poll(self, state):
            return list(FOUND)
    out = []
    TK.run(T(), out=out.append, digest=lambda f: WD.digest(f, stub("good")), digest_min=3)
    assert out[1].startswith("  local digest (UNVERIFIED") and len(out) == len(FOUND) + 1


def test_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_WAKE_DIGEST_COMMAND", raising=False)
    monkeypatch.delenv("GNOMONKIT_DISPATCH_WAKE_DIGEST_MIN", raising=False)
    assert R.setting("wake_digest_command") == "auto" and R.setting("wake_digest_min") == 3
    monkeypatch.setattr(WD.shutil, "which", lambda name: None)
    assert WD.command(R.setting("wake_digest_command")) == []          # auto with no local agent: off, silently
    monkeypatch.setattr(WD.shutil, "which", lambda name: "/bin/" + name)
    assert WD.command("auto") == [WD.AUTO_PROGRAM] and WD.command("off") == [] and WD.command("") == []
    monkeypatch.setenv("GNOMONKIT_DISPATCH_WAKE_DIGEST_COMMAND", "local-agent")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_WAKE_DIGEST_MIN", "5")
    assert WD.command(R.setting("wake_digest_command")) == ["local-agent"]
    assert R.setting("wake_digest_min") == 5
    monkeypatch.setenv("GNOMONKIT_DISPATCH_WAKE_DIGEST_MIN", "1")
    assert R.setting("wake_digest_min") == 3          # below 2 does not fit: the default stands
    assert WD.command('["prog", "--x"]') == ["prog", "--x"]
    assert WD.command("prog with spaces") == ["prog with spaces"]     # never split, never a shell
    assert R._valid("wake_digest_command", ["prog", "--x"]) == ["prog", "--x"]
