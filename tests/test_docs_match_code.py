"""Doc lines that state what the code does, checked against the code (issue: docs match the code)."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def read(*parts):
    return ROOT.joinpath(*parts).read_text(encoding="utf-8")


def test_security_policy_does_not_promise_a_blocking_hook_every_plugin_lacks():
    """The policy is one text in every plugin; the portal has no hooks, so it may not say each plugin blocks."""
    assert not (ROOT / "plugins" / "portal" / "hooks").exists()
    for p in ("core", "interjector", "portal", "supply-chain"):
        text = read("plugins", p, "SECURITY.md")
        assert "in the plugins that have one" in text and "and what\neach blocking hook" not in text
    assert "never blocks" in read("plugins", "supply-chain", "hooks", "hooks.json")


def test_ci_answers_are_on_the_board_or_in_a_terminal():
    for text in (read("plugins", "core", "hooks", "ci_guard.py"), read("plugins", "core", "README.md")):
        assert "Switches: CI runners" in text
    assert "Only the user answers it, in a terminal" not in read("plugins", "core", "hooks", "ci_guard.py")


def test_owner_switches_names_the_one_command_route_and_the_usage_watch():
    text = read("docs", "OWNER-SWITCHES.md")
    assert "sync overlay clear" in text and "asks for no message grant" in text


@pytest.mark.skipif(not (ROOT / "docs" / "specs").exists(),
                    reason="design records stay in the development repository")
def test_the_old_usage_design_is_marked_as_a_dated_record():
    assert "A dated design record" in read("docs", "specs", "2026-10-29-usage-allocation-design.md")
