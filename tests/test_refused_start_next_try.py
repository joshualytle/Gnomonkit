"""A refused start names the next command to try, and the skill lists the diagnosis order (synthetic data only)."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IJ = ROOT / "plugins" / "interjector"
SKILL = IJ / "skills" / "session-dispatch"
for p in (str(IJ), str(IJ / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

_spec = importlib.util.spec_from_file_location("dispatch_next_try", SKILL / "dispatch.py")
D = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_next_try"] = D
_spec.loader.exec_module(D)


def test_next_try_gives_the_diagnosis_order_for_a_project():
    text = D.next_try(Path("demo-repo"))
    assert "list --all" in text and "demo-repo" in text
    assert text.index("list --all") < text.index("--replace")
    assert "ended transcript" in text
    assert "settings.json" in text and "claude --bg" not in text and "only a refusal that survives" in text


def test_next_try_for_a_running_holder_says_to_send_the_work():
    text = D.next_try(Path("demo-repo"), True)
    assert "SendMessage" in text and "--replace" in text


def test_a_failed_bg_start_with_a_deny_rule_is_not_handed_to_the_user():
    hint = D.start_failure_hint("Error: Bash(claude --bg:*) denied by permission rule")
    assert "deny rule" in hint and "on purpose" in hint and "--replace" in hint
    assert "ask the user to remove" not in hint.replace("do not ask the user to remove", "")


def test_any_other_failed_bg_start_still_names_the_next_command():
    hint = D.start_failure_hint("exploded")
    assert "list --all" in hint and "spawn --replace" in hint


def test_the_skill_lists_the_diagnosis_order():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    section = text.split("## A start that is refused", 1)[1].split("\n## ", 1)[0]
    assert section.index("list --all") < section.index("--replace") < section.index("exact refusal text")
    assert "claude --bg" in section and "settings.json" in section
