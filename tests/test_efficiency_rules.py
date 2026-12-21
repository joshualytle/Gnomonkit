"""The efficiency rules live where a session meets the moment they are for.

Each rule is short text in a skill; this pins each one to its home so a later edit cannot drop it
silently, and checks the new review-rounds skill is routed and every sub brief asks for one report.
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
DISPATCH = os.path.join(ROOT, "plugins", "interjector", "skills", "session-dispatch")


def _skill(name, plugin="core"):
    path = os.path.join(ROOT, "plugins", plugin, "skills", name, "SKILL.md")
    with open(path, encoding="utf-8") as fh:
        return " ".join(fh.read().split())   # one line, so a rewrap never breaks a check


# (skill, plugin, phrases that must stay in it)
RULES = [
    ("review-rounds", "core", ["names the class", "second finding of one class, close the class",
                               "test that fails if a new instance", "at most three review rounds",
                               "attacked on paper first", "Optional points never get their own round",
                               "confirmed by reading its diff, not by a new review agent"]),
    ("diff-review", "core", ["the class it belongs to", "Class: <kind of defect>", "review-rounds"]),
    ("stacked-pr-conflicts", "core", ["Version numbers are assigned, not picked",
                                      "never picks \"the next number\" by itself",
                                      "The orchestrator assigns them", "taken at merge time"]),
    ("ship-through-prs", "core", ["The full suite runs once", "Don't pick the next version number"]),
    ("token-efficiency", "core", ["A helper reports once", "The orchestrator batches",
                                  "One full test run, where the project says",
                                  "A hold is re-checked before it is reported"]),
    ("verify-before-asserting", "core", ["re-read the condition", "A hold has an owner and a re-check"]),
    ("session-dispatch", "interjector", ["Helpers report once", "Assign version numbers and the merge order",
                                         "Review rounds close classes", "One full test run",
                                         "a hold has an owner and a re-check"]),
]


def test_each_efficiency_rule_is_in_its_skill():
    missing = [(name, p) for name, plugin, phrases in RULES for p in phrases if p not in _skill(name, plugin)]
    assert not missing, missing


def test_review_rounds_is_routed_and_listed():
    with open(os.path.join(CORE, "hooks", "skill_map.json"), encoding="utf-8") as fh:
        situations = json.load(fh)["situations"]
    assert "review-rounds" in situations["examining-existing-work"]
    with open(os.path.join(CORE, "README.md"), encoding="utf-8") as fh:
        assert "| `review-rounds` |" in fh.read()


def test_every_sub_brief_asks_for_one_report():
    with open(os.path.join(DISPATCH, "dispatch.py"), encoding="utf-8") as fh:
        src = fh.read()
    footer = re.search(r'SUB_FOOTER = """(.*?)"""', src, re.S)
    assert footer, "SUB_FOOTER not found"
    text = " ".join(footer.group(1).split())
    assert "once: at the end, or once if you are blocked, never step by step" in text
