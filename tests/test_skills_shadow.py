"""Overlay skills that shadow core skills: the record, `gnomonkit skills drift`, and the hooks naming the winner.

Synthetic data only: the "core" here is a throwaway plugin folder and the overlay a folder under tmp_path.
"""
import io
import types
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)
sys.path.insert(0, os.path.join(CORE, "hooks"))

import gnomonkit  # noqa: E402
import session_skill_map  # noqa: E402
import skill_router  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _shadow as S  # noqa: E402
from gnomonkit_cmds import overlay as O  # noqa: E402

CORE_TEXT = "---\nname: demo-skill\ndescription: Activates for the demo.\n---\n\n# Demo\nStep one.\n"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake core with one skill, and an overlay folder; hooks and commands both see them."""
    w = types.SimpleNamespace(version="1.0.0")
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    core = tmp_path / "core"
    (core / "skills" / "demo-skill").mkdir(parents=True)
    (core / "skills" / "demo-skill" / "SKILL.md").write_text(CORE_TEXT, encoding="utf-8")
    (core / "skills" / "other-skill").mkdir()
    (core / "skills" / "other-skill" / "SKILL.md").write_text("---\nname: other-skill\n---\nx\n", encoding="utf-8")
    monkeypatch.setattr(C, "core_dir", lambda: str(core))
    monkeypatch.setattr(C, "core_version", lambda: w.version)
    ov = tmp_path / "ov"
    (ov / "plugins" / "overlay" / ".claude-plugin").mkdir(parents=True)
    (ov / "plugins" / "overlay" / ".claude-plugin" / "plugin.json").write_text('{"name": "mine"}', encoding="utf-8")
    monkeypatch.setattr(O, "configured_overlay", lambda: str(ov))
    w.core, w.ov = core, ov
    return w


def run(capsys, *argv):
    rc = gnomonkit.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return rc, out, err


def test_no_shadows_means_nothing_to_report(world, capsys):
    rc, out, _ = run(capsys, "skills", "drift")
    assert rc == 0 and "nothing is shadowed" in out


def test_shadow_copies_with_a_record_and_refuses_to_overwrite(world, capsys):
    rc, out, _ = run(capsys, "skills", "shadow", "demo-skill")
    assert rc == 0 and "mine:demo-skill" in out
    dest = world.ov / "plugins" / "overlay" / "skills" / "demo-skill" / "SKILL.md"
    fm = S.frontmatter(dest.read_text(encoding="utf-8"))
    assert fm["name"] == "demo-skill"
    assert fm["shadows"] == "core" and fm["shadows-core-version"] == "1.0.0"
    assert fm["shadows-hash"] == S.text_hash(CORE_TEXT)
    assert "Step one." in dest.read_text(encoding="utf-8")
    rc, _, err = run(capsys, "skills", "shadow", "demo-skill")
    assert rc == 1 and "already exists" in err


def test_shadow_of_a_missing_core_skill_is_refused(world, capsys):
    rc, _, err = run(capsys, "skills", "shadow", "nope-skill")
    assert rc == 2 and "no skill named" in err
    rc, _, err = run(capsys, "skills", "shadow", "../x")
    assert rc == 2


def test_drift_current_then_changed_then_accepted(world, capsys):
    run(capsys, "skills", "shadow", "demo-skill")
    rc, out, _ = run(capsys, "skills", "drift")
    assert rc == 0 and "demo-skill" in out and "core 1.0.0" in out and "All 1 are current" in out

    (world.core / "skills" / "demo-skill" / "SKILL.md").write_text(CORE_TEXT + "Step two.\n", encoding="utf-8")
    world.version = "1.1.0"
    rc, out, _ = run(capsys, "skills", "drift")
    assert rc == 1 and "taken from core 1.0.0" in out and "CORE CHANGED" in out and "core is now 1.1.0" in out

    rc, out, _ = run(capsys, "skills", "drift", "--accept", "demo-skill")
    assert rc == 0
    rc, out, _ = run(capsys, "skills", "drift")
    assert rc == 0 and "core 1.1.0" in out


def test_line_endings_do_not_count_as_a_change(world):
    assert S.text_hash("a\r\nb\r\n") == S.text_hash("a\nb\n")


def test_unrecorded_and_gone(world, capsys):
    skills = world.ov / "plugins" / "overlay" / "skills"
    (skills / "demo-skill").mkdir(parents=True)
    (skills / "demo-skill" / "SKILL.md").write_text("---\nname: demo-skill\n---\nmine\n", encoding="utf-8")
    rc, out, _ = run(capsys, "skills", "drift")
    assert rc == 1 and "no record" in out
    assert S.classify(str(world.ov), "ghost-skill")["status"] == "gone"


def test_an_overlay_only_skill_is_not_a_shadow(world):
    skills = world.ov / "plugins" / "overlay" / "skills" / "private-thing"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("---\nname: private-thing\n---\n", encoding="utf-8")
    assert S.shadow_names(str(world.ov)) == []


def test_record_replaces_an_older_one_and_keeps_other_keys():
    old = S.with_record(CORE_TEXT, "0.9.0", "aaaa")
    new = S.with_record(old, "1.0.0", "bbbb")
    fm = S.frontmatter(new)
    assert fm["shadows-core-version"] == "1.0.0" and fm["shadows-hash"] == "bbbb"
    assert new.count("shadows-hash") == 1 and fm["description"] == "Activates for the demo."


def test_skill_map_names_the_overlay_version(world):
    run_skill = world.ov / "plugins" / "overlay" / "skills" / "demo-skill"
    run_skill.mkdir(parents=True)
    (run_skill / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
    sh = session_skill_map.shadows()
    assert sh == {"demo-skill": "mine:demo-skill"}
    text = session_skill_map.render({"situation": ["demo-skill", "other-skill"]}, sh)
    assert "mine:demo-skill, other-skill" in text


def test_router_names_the_overlay_version(world, monkeypatch, capsys):
    run_skill = world.ov / "plugins" / "overlay" / "skills" / "demo-skill"
    run_skill.mkdir(parents=True)
    (run_skill / "SKILL.md").write_text("---\nname: demo-skill\n---\n", encoding="utf-8")
    monkeypatch.setattr(skill_router, "_plugin_name", lambda: "core")
    monkeypatch.setattr(skill_router, "load_rules", lambda *a, **k: [
        {"skill": "demo-skill", "say": "Check it.", "when": "always"}])
    monkeypatch.setattr(skill_router, "match", lambda *a, **k: skill_router.load_rules())
    monkeypatch.setattr(skill_router, "_already_fired", lambda *a, **k: False)
    monkeypatch.setattr(skill_router, "_relations", lambda *a, **k: {})
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "tool_name": "Bash", "tool_input": {"command": "x"}, "cwd": str(world.ov), "session_id": "s"})))
    assert skill_router.main() == 0
    ctx = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "skill: mine:demo-skill" in ctx and "core:demo-skill" in ctx and "skill: core:demo-skill" not in ctx


def test_hooks_fail_open_when_no_overlay(world, monkeypatch):
    monkeypatch.setattr(O, "configured_overlay", lambda: None)
    assert session_skill_map.shadows() == {}
    assert skill_router._shadows() == {}
