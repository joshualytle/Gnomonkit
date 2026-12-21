"""Lessons guards: an owner's correction supersedes older copies, owner-only claims need a dated quote, and
every injected lesson shows its evidence date and a corrected-session mark. Synthetic data only."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)
sys.path.insert(0, os.path.join(CORE, "hooks"))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _lessons as L  # noqa: E402
import lessons_inject as H  # noqa: E402


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_")) or k == "CLAUDE_CONFIG_DIR":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "nowhere" / "profile.toml"))
    monkeypatch.setenv("GNOMONKIT_LESSONS", "on")
    monkeypatch.setenv("GNOMONKIT_LESSONS_REGISTER", str(tmp_path / "register.json"))
    C._CACHE.clear()
    yield tmp_path
    C._CACHE.clear()


def item(num, text, **kw):
    base = {"id": num, "text": text, "kind": "lesson", "scope": "everywhere", "n": 2, "sources": ["a", "b"],
            "pinned": False, "retired": False, "by": "user", "created": "2026-01-01T00:00:00Z",
            "updated": "2026-01-01T00:00:00Z"}
    return L.normalise({**base, **kw})


# ---- 585: an owner's correction supersedes -------------------------------------------------------
L10_OLD = "The frob grant command must be typed by the operator at a console."
L11 = "The frob grant command is typed by the operator at a console after the confirm word."
L10_NEW = "The orchestrator files the frob grant step on the board."


def corrected_register():
    l10 = item(10, L10_NEW, evidence="2026-11-01", owner="2026-11-29", was=[L10_OLD])
    return [l10, item(11, L11, evidence="2026-11-20")]


def test_owner_correction_supersedes_older_copy_with_reason():
    why = L.superseded(corrected_register())
    assert list(why) == [11]
    assert why[11] == "superseded by the owner's correction of 2026-11-29 (L10)"


def test_lesson_with_newer_evidence_is_left_alone():
    items = corrected_register()
    items[1]["evidence"] = "2026-12-01"
    assert L.superseded(items) == {}


def test_unrelated_lesson_is_left_alone():
    items = corrected_register() + [item(12, "Keep release notes to one screen and name every changed plugin.",
                                         evidence="2026-10-01")]
    assert 12 not in L.superseded(items)


def test_same_subject_thresholds():
    assert L.same_subject(L10_OLD, L11)
    assert not L.same_subject(L10_NEW, L11)                      # two shared words only
    four = "alpha beta gamma delta"
    assert not L.same_subject(four, four + " epsilon zeta eta theta")   # overlap fine, only 4 shared words
    ten = "alpha beta gamma delta epsilon zulu yankee xray whiskey victor"
    assert not L.same_subject(ten, "alpha beta gamma delta epsilon one two three four five six")   # 5 of 10: 0.5
    assert L.same_subject(ten, "alpha beta gamma delta epsilon zulu yankee xray one two three")     # 8 of 10


def test_owner_reworded_lesson_is_never_superseded_by_another_correction():
    a = item(1, "Deploy only from the release branch after the tests pass cleanly.", owner="2026-11-01",
             evidence="2026-10-01")
    b = item(2, "Deploy only from the release branch after the tests pass cleanly today.", owner="2026-11-29",
             evidence="2026-10-01")
    assert L.superseded([a, b]) == {}


def test_reword_keeps_the_old_text_so_a_later_run_finds_copies(env, capsys):
    import gnomonkit
    path = str(env / "register.json")
    items = [item(10, L10_OLD, evidence="2026-11-01"), item(11, L11, evidence="2026-11-20")]
    L.save(items, path)
    rc = gnomonkit.main(["lessons", "reword", "L10", L10_NEW])
    capsys.readouterr()
    # A test process is not the owner's terminal, so the change may be refused; the register is then untouched.
    saved = {i["id"]: i for i in L.load(path)}
    if rc == 0:
        assert saved[10]["was"] == [L10_OLD] and saved[10]["owner"]
        assert 11 in L.superseded(list(saved.values()))
    else:
        assert saved[10]["text"] == L10_OLD


def test_hook_does_not_inject_superseded_and_lists_it(env):
    L.save(corrected_register(), str(env / "register.json"))
    ev, ctx, ids = H.decide({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": str(env)})
    assert ids == ["L10"] and ctx and "L11 (superseded by the owner's correction of 2026-11-29 (L10))" in ctx
    assert "frob grant command is typed" not in ctx


# ---- 586: owner-only claims need the dated quote ---------------------------------------------------
WITHHELD = ["The frob guard refuses agents, so give the user the frob command to run in their own terminal.",
            "Only the owner may run the deploy script.",
            "The release step is owner-only and must be typed by the owner.",
            "Only the user can approve the frob release.",
            "The guard blocks agents, so tell the owner to run the command."]
INJECTED = ["Only the owner may run the deploy script (owner, 2026-11-01: \"the deploy is mine, never run it\").",
            "The acme token file has an owner-only ACL and must never be printed.",
            "Signing in to the vendor portal needs the owner's own account and passphrase.",
            "Run the linter before every commit.",
            "Keep the user's files private; the folder has owner-only permissions.",
            "Run just the user tests first, then do the integration suite.",
            "When the user only types a path, resolve it against the repo root.",
            "A human only reads the summary line.",
            "The hook blocks sessions that have unsigned commits.",
            "The CLI blocks agents from deleting branches; use the merge button.",
            "The guard refuses agents that edit the grants file."]


@pytest.mark.parametrize("text", WITHHELD)
def test_owner_only_claims_without_quote_are_refused(text):
    assert L.gate(text)
    with pytest.raises(ValueError, match="dated quote"):
        L.add([], text)


@pytest.mark.parametrize("text", INJECTED)
def test_exceptions_and_quoted_claims_pass(text):
    assert L.gate(text) == ""
    L.add([], text)


def test_gate_is_not_a_constant():
    verdicts = {bool(L.gate(t)) for t in WITHHELD + INJECTED}
    assert verdicts == {True, False}


def test_session_start_withholds_by_id_with_reason(env):
    items = [item(1, WITHHELD[1], n=3), item(2, INJECTED[0], n=3), item(3, INJECTED[3], n=3)]
    L.save(items, str(env / "register.json"))
    ev, ctx, ids = H.decide({"hook_event_name": "SessionStart", "session_id": "s2", "cwd": str(env)})
    assert ids == ["L2", "L3"]
    assert "L1 (an owner-only claim or restated refusal without the owner's dated quote)" in ctx
    assert "Only the owner may run the deploy script." not in ctx


def test_prompt_and_file_paths_skip_withheld(env):
    text = "Only the owner may run the widget_store.py rebuild script for the staging database."
    L.save([item(1, text)], str(env / "register.json"))
    base = {"session_id": "s3", "cwd": str(env)}
    _, ctx, ids = H.decide({**base, "hook_event_name": "UserPromptSubmit",
                            "prompt": "run the widget_store rebuild script on the staging database"})
    assert ids == []
    _, ctx, ids = H.decide({**base, "hook_event_name": "PreToolUse", "tool_name": "Edit",
                            "tool_input": {"file_path": str(env / "widget_store.py")}})
    assert ids == []


def test_import_counts_withheld(env, tmp_path):
    f = tmp_path / "in.json"
    f.write_text(json.dumps([{"text": WITHHELD[1]}, {"text": INJECTED[3]}]))
    items = []
    counts = L.import_items(items, str(f))
    assert counts["added"] == 1 and counts["withheld"] == 1


# ---- 587: date and corrected-session mark ------------------------------------------------------------
def test_line_shows_date_and_mark_and_no_empty_field():
    dated_line = L.line_tag(item(42, "x", n=3, evidence="2026-11-05"), "")
    assert dated_line == "[L42 · 3 sessions · everywhere · 2026-11-05]"
    marked = L.line_tag(item(42, "x", n=3, evidence="2026-11-05", corrected=True), "")
    assert marked == "[L42 · 3 sessions · everywhere · 2026-11-05 · from a session the owner corrected]"
    bare = L.line_tag(item(7, "x", created="", updated=""), "")
    assert bare == "[L7 · 2 sessions · everywhere]" and "· ]" not in bare and "· ·" not in bare


def test_owner_reword_dates_itself():
    assert L.dated(item(1, "x", evidence="2026-10-01", owner="2026-11-29")) == "2026-11-29"


def test_add_stores_evidence_and_corrected_and_merge_updates_them():
    items = []
    it, _ = L.add(items, "Check the lockfile before bumping anything.", evidence="2026-11-05", corrected=True)
    assert it["evidence"] == "2026-11-05" and it["corrected"] is True
    L.add(items, "x", same_as=it["id"], source="other")
    assert items[0]["evidence"] >= "2026-11-05"
    with pytest.raises(ValueError):
        L.add([], "Some fine lesson here.", evidence="yesterday")


@pytest.mark.parametrize("event,extra,expect", [
    ("SessionStart", {}, None),
    ("UserPromptSubmit", {"prompt": "how do I bump the lockfile dependency versions safely"}, None),
    ("PreToolUse", {"tool_name": "Edit", "tool_input": {"file_path": "lockfile_tool.py"}}, None)])
def test_every_injection_path_renders_date_and_mark(env, event, extra, expect):
    text = "Check the lockfile before bumping any dependency versions; see lockfile_tool.py."
    L.save([item(42, text, n=3, evidence="2026-11-05", corrected=True)], str(env / "register.json"))
    _, ctx, ids = H.decide({"hook_event_name": event, "session_id": "p-" + event, "cwd": str(env), **extra})
    assert ids == ["L42"]
    assert "[L42 · 3 sessions · everywhere · 2026-11-05 · from a session the owner corrected]" in ctx
    assert "newest evidence" in ctx and "outrank any lesson" in ctx
