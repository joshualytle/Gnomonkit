"""The reply check's keep-working hold: a session asked for unattended or overnight work that ends its reply on a
list of decisions is told to carry on with the approved follow-ups, not to put the list on a report page.

Synthetic data only: made-up prompts, a made-up brief in a temp GNOMONKIT_HOME, made-up session ids.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))

import ij_reply_check as RC  # noqa: E402

HOOK = ROOT / "plugins" / "interjector" / "hooks" / "interject_hook.py"

DECISIONS_REPLY = ("Merged the parser fix and the docs pass.\n\n"
                   + "".join("Line of context %d.\n" % i for i in range(1, 9))
                   + "\n## Decisions for you\n"
                   + "1. Ship the cache change too?\n2. Rename the flag now or later?\n3. Close the old item?\n")
INTERACTIVE_TASK = "Fix the failing parser test in the widgets module."
OVERNIGHT_TASK = "Work through the open items overnight; I'm asleep, merge what goes green."


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")):
            monkeypatch.delenv(k, raising=False)
    h = tmp_path / "home"
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    return h


def hook(home, payload, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_"))}
    env.update(GNOMONKIT_HOME=str(home), GNOMONKIT_ORCHESTRATOR="off", **extra)
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                       env=env)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def prompt(home, sid, pid, text):
    return hook(home, {"hook_event_name": "UserPromptSubmit", "session_id": sid, "prompt_id": pid, "prompt": text})


def stop(home, sid, pid, reply, active=False):
    return hook(home, {"hook_event_name": "Stop", "session_id": sid, "prompt_id": pid, "stop_hook_active": active,
                       "last_assistant_message": reply})


# ---- the rules ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [OVERNIGHT_TASK, "Run this unattended and report in the morning.",
                                  "Keep going while I'm away, don't wait for me.",
                                  "## Limits and how to work (overnight, owner asleep)"])
def test_unattended_wording_is_recognised(text):
    assert RC.asks_unattended(text)


@pytest.mark.parametrize("text", [INTERACTIVE_TASK, "What did we decide about the overnight build schedule?",
                                  "Add an unattended-upgrades section to the server docs."])
def test_ordinary_tasks_are_not_unattended(text):
    assert not RC.asks_unattended(text)


def test_ends_on_decisions_needs_the_list_at_the_end():
    assert RC.ends_on_decisions(DECISIONS_REPLY)
    moved = DECISIONS_REPLY + "\n## What I did next\n" + "".join("More work %d.\n" % i for i in range(6))
    assert not RC.ends_on_decisions(moved)
    assert not RC.ends_on_decisions("All merged. Nothing waits on you.")


# ---- known-positive: overnight task + decision-list reply -> keep-working hold, once ----------------------
def test_overnight_session_ending_on_decisions_is_told_to_keep_working(home):
    assert prompt(home, "s-night", "p1", OVERNIGHT_TASK) is None
    out = stop(home, "s-night", "p1", DECISIONS_REPLY)
    assert out and out["decision"] == "block"
    assert "carry on with the approved follow-ups" in out["reason"]
    assert "exact command" in out["reason"]
    assert "report-pages" not in out["reason"]
    # once, not a loop: the continued stop and a second stop in the same turn pass
    assert stop(home, "s-night", "p1", DECISIONS_REPLY, active=True) is None
    assert stop(home, "s-night", "p1", DECISIONS_REPLY) is None


def test_unattended_holds_for_later_turns_of_the_same_session(home):
    prompt(home, "s-night2", "p1", OVERNIGHT_TASK)
    prompt(home, "s-night2", "p2", "<task-notification>a subagent finished</task-notification>")
    out = stop(home, "s-night2", "p2", DECISIONS_REPLY)
    assert out and "carry on with the approved follow-ups" in out["reason"]


def test_a_dispatch_brief_asking_for_overnight_work_counts(home):
    d = home / "dispatch"
    d.mkdir(parents=True)
    brief = d / "20990101-000000-task-sub-example.md"
    brief.write_text("# Task\nDo the items.\n\n## Limits and how to work (overnight, owner asleep)\n- tests first\n",
                     encoding="utf-8")
    prompt(home, "s-brief", "p1", "Your task brief is in %s. Read it first and work from it." % brief)
    out = stop(home, "s-brief", "p1", DECISIONS_REPLY)
    assert out and "carry on with the approved follow-ups" in out["reason"]


def test_a_brief_outside_the_dispatch_folder_is_not_read(home, tmp_path):
    other = tmp_path / "elsewhere.md"
    other.write_text("overnight, owner asleep", encoding="utf-8")
    prompt(home, "s-out", "p1", "Your task brief is in %s. Read it first and work from it." % other)
    out = stop(home, "s-out", "p1", DECISIONS_REPLY)
    assert out and "carry on with the approved follow-ups" not in out["reason"]


# ---- known-negative: interactive session -> the report-page hold, unchanged ------------------------------
def test_interactive_session_keeps_the_report_page_hold(home):
    assert prompt(home, "s-day", "p1", INTERACTIVE_TASK) is None
    out = stop(home, "s-day", "p1", DECISIONS_REPLY)
    assert out and out["decision"] == "block"
    expected = RC.LABEL + RC.NOTE.format(why=" (a list of decisions for the user)")
    assert out["reason"].startswith(expected)
    assert "Gnomonkit's reply check" in out["reason"][len(expected):]


def test_overnight_session_without_decisions_is_not_held(home):
    prompt(home, "s-quiet", "p1", OVERNIGHT_TASK)
    assert stop(home, "s-quiet", "p1", "All three items merged; nothing waits on you.") is None


def test_the_setting_turns_it_off(home):
    prompt(home, "s-off", "p1", OVERNIGHT_TASK)
    assert stop(home, "s-off", "p1", DECISIONS_REPLY) is not None
    prompt(home, "s-off2", "p1", OVERNIGHT_TASK)
    out = hook(home, {"hook_event_name": "Stop", "session_id": "s-off2", "prompt_id": "p1",
                      "stop_hook_active": False, "last_assistant_message": DECISIONS_REPLY},
               GNOMONKIT_REPLY_CHECK="off")
    assert out is None
