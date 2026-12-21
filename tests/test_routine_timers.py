"""Routine-check timers (#781): a handoff leaves out the line that re-creates one, the health check names a
primary that holds one, and the reply check flags a waiting list sent twice unchanged.

Synthetic data only: made-up transcripts, prompts, handoff text and session ids.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))

from interjector import routinecron as RC  # noqa: E402
from interjector import health as HL  # noqa: E402
import ij_reply_check as REPLY  # noqa: E402

NOW = 1_800_000_000.0


def use(i, name, **inp):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": i, "name": name, "input": inp}]}})


def result(i, text):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": i, "content": text}]}})


def typed(text):
    return json.dumps({"type": "user", "message": {"role": "user", "content": text}})


# ---- what counts as a routine check -------------------------------------------------------------------------
def test_routine_prompts_are_told_from_one_off_check_ins():
    assert RC.is_routine("primary check: anything new on the page?")
    assert RC.is_routine("Poll the owner page and report the waiting list")
    assert not RC.is_routine("the release build should be done: merge pull request 12")


# ---- the handoff text ---------------------------------------------------------------------------------------
HANDOFF = """# State
Merged two pull requests.
- Re-create the 30-minute cron for the primary check (anything new on the page?).
- Do not re-create any cron for routine checks.
- Schedule a one-off wake-up at noon to merge pull request 12.
Next: finish the parser item.
"""


def test_a_handoff_loses_the_line_that_recreates_a_routine_cron():
    out, dropped = RC.scrub(HANDOFF)
    assert len(dropped) == 1 and "30-minute cron" in dropped[0]
    assert "30-minute cron" not in out
    assert "Do not re-create any cron" in out            # a rule against it stays
    assert "one-off wake-up at noon" in out              # a one-off check-in stays
    assert out.endswith("\n") and "Next: finish the parser item." in out


def test_text_that_only_mentions_cron_is_untouched():
    text = "The poller is installed as a scheduled task, not a cron.\nStart the heavy-job queue run.\n"
    assert RC.scrub(text) == (text, [])


def test_the_primary_brief_carries_the_rule():
    src = (ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py").read_text(encoding="utf-8")
    assert "No recurring cron or self-wake-up for a routine check" in src


# ---- the transcript scan ------------------------------------------------------------------------------------
def test_a_recurring_routine_cron_is_found_and_its_id_read():
    lines = [typed("go"), use("t1", "CronCreate", cron="*/30 * * * *", prompt="primary check: anything new?"),
             result("t1", "Scheduled job id: abc123")]
    got = RC.timers_in(lines)
    assert [(t["kind"], t["id"]) for t in got] == [("cron", "abc123")]
    assert "CronDelete (id abc123)" in RC.finding_text("v3", "demo", got[0])


def test_a_deleted_or_one_off_or_non_routine_cron_is_not_reported():
    deleted = [use("t1", "CronCreate", cron="*/30 * * * *", prompt="poll the page"), result("t1", "id: abc123"),
               use("t2", "CronDelete", id="abc123")]
    assert RC.timers_in(deleted) == []
    once = [use("t1", "CronCreate", cron="0 12 * * *", prompt="poll the page", recurring=False)]
    assert RC.timers_in(once) == []
    other = [use("t1", "CronCreate", cron="0 12 * * *", prompt="merge pull request 12 when green")]
    assert RC.timers_in(other) == []


def test_repeated_routine_wakeups_count_but_another_wakeup_ends_the_run():
    wake = [use(f"w{i}", "ScheduleWakeup", prompt="primary check", delaySeconds=1800) for i in range(3)]
    assert [t["kind"] for t in RC.timers_in(wake)] == ["wakeup"]
    assert RC.timers_in(wake[:2]) == []
    other = use("w9", "ScheduleWakeup", prompt="merge pull request 12", delaySeconds=600)
    assert RC.timers_in(wake + [other]) == []


def test_the_cron_id_is_read_from_the_result_and_a_delete_clears_it():
    lines = [use("t1", "CronCreate", cron="*/30 * * * *", prompt="primary check"),
             result("t1", "Cron job scheduled (id abc123)"), use("t2", "CronDelete", id="abc123")]
    assert RC.timers_in(lines[:2])[0]["id"] == "abc123"
    assert RC.timers_in(lines) == []


def test_lines_that_only_resemble_the_instruction_are_kept():
    keep = ["Start the scripted poll in the background: dispatch.py poll (hourly)",
            "Continue the polling migration; the hourly cron job backs up the db",
            "Release is still waiting on review; run the hourly build",
            "Do not re-create the cron for the primary check"]
    assert RC.scrub("\n".join(keep)) == ("\n".join(keep), [])


# ---- a deleted or listed-away timer is not reported, and each remaining one is reported once ------------------
def create(i, prompt="poll the page", said="Scheduled job id: abc123"):
    return [use(i, "CronCreate", cron="*/30 * * * *", prompt=prompt), result(i, said)]


def test_a_delete_clears_a_cron_whose_id_the_result_did_not_label():
    lines = create("t1", said="Scheduled recurring job k7x9q2 (every 30 minutes)") + [use("t2", "CronDelete", id="k7x9q2")]
    assert RC.timers_in(lines) == []


def test_the_same_cron_created_several_times_is_reported_once():
    lines = create("t1", said="Scheduled job id: abc123") + create("t2", said="Scheduled job id: abc123") \
        + create("t3", said="Scheduled for you.") + create("t4", said="Scheduled for you.")
    got = RC.timers_in(lines)
    assert sorted(t["id"] for t in got) == ["", "abc123"]


def test_two_different_crons_are_two_findings_and_deleting_one_leaves_one():
    lines = create("t1", "poll the page", "id: aaa111") + create("t2", "check the answers queue", "id: bbb222")
    assert len(RC.timers_in(lines)) == 2
    assert [t["id"] for t in RC.timers_in(lines + [use("t3", "CronDelete", id="aaa111")])] == ["bbb222"]


def test_a_cron_still_present_is_reported():
    lines = create("t1") + [use("t2", "CronList"), result("t2", "abc123  */30 * * * *  poll the page")]
    assert [t["id"] for t in RC.timers_in(lines)] == ["abc123"]


def test_an_empty_job_list_after_the_create_clears_every_cron_before_it():
    lines = create("t1", said="Scheduled for you") + create("t2", "check the answers queue", "id: bbb222") \
        + [use("t3", "CronList"), result("t3", "No scheduled jobs.")]
    assert RC.timers_in(lines) == []
    # ... but a cron made after the empty list is still held
    assert len(RC.timers_in(lines + create("t4", "keep checking the board", "id: ccc333"))) == 1


def test_a_job_list_that_names_only_one_drops_the_other():
    lines = create("t1", "poll the page", "id: aaa111") + create("t2", "check the answers queue", "id: bbb222") \
        + [use("t3", "CronList"), result("t3", "bbb222  every 30 min  check the answers queue")]
    assert [t["id"] for t in RC.timers_in(lines)] == ["bbb222"]


def test_a_failed_create_holds_no_timer():
    lines = [use("t1", "CronCreate", cron="*/30 * * * *", prompt="poll the page"),
             json.dumps({"type": "user", "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "invalid cron"}]}})]
    assert RC.timers_in(lines) == []


def test_the_health_check_says_nothing_for_a_cron_deleted_since():
    lines = create("t1") * 3 + [use("t9", "CronDelete", id="abc123")]
    assert RC.timers_in(lines) == []


# ---- the health check ---------------------------------------------------------------------------------------
def test_the_health_check_names_a_primary_that_holds_a_routine_cron(tmp_path):
    t = tmp_path / "p1.jsonl"
    t.write_text("\n".join([typed("go"), use("t1", "CronCreate", cron="*/30 * * * *", prompt="primary check"),
                            result("t1", "id: zz99aa")]) + "\n", encoding="utf-8")
    assert [x["id"] for x in RC.timers_of_file(t)] == ["zz99aa"]
    row = {"key": "p1", "rec": {}, "name": "demo v2", "project": "demo", "kind": HL.PRIMARY, "live": True,
           "entry": {}, "timers": RC.timers_of_file(t)}
    found = HL._session_findings(row, {"budget": 250000, "orchestrator_budget": 250000}, NOW, None, None)
    assert [f["kind"] for f in found] == ["routine-timer"]
    assert "CronDelete" in found[0]["text"]
    row["kind"] = HL.SUB                                  # a sub is not a primary: no finding
    assert HL._session_findings(row, {"budget": 250000, "orchestrator_budget": 250000}, NOW, None, None) == []
    assert RC.timers_of_file(tmp_path / "missing.jsonl") == []


# ---- the reply check ----------------------------------------------------------------------------------------
@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


WAITING = "Still waiting on you:\n1. Pick the flag name\n2. Approve the cache change\n3. Close the old item\n"


def test_a_waiting_list_sent_twice_unchanged_is_flagged_once(home):
    assert REPLY._check("s-one", "p1", WAITING) is None          # the first time is said as usual
    again = REPLY._check("s-one", "p2", WAITING.replace("1.", "1)"))
    assert again and "repeats the previous one" in again
    changed = REPLY._check("s-one", "p3", WAITING + "4. A new question\n")
    assert changed is None or "repeats the previous one" not in changed


def test_a_changed_count_or_an_unrelated_reply_between_is_not_a_repeat(home):
    assert not REPLY.repeats_last("s-three", "Waiting on you:\n1. a thing\n2. b thing\n3 waiting in total\n")
    assert not REPLY.repeats_last("s-three", "Waiting on you:\n1. a thing\n2. b thing\n5 waiting in total\n")
    assert not REPLY.repeats_last("s-three", WAITING)
    assert not REPLY.repeats_last("s-three", "Done.")              # an unrelated reply ends the run
    assert not REPLY.repeats_last("s-three", WAITING)


def test_a_short_or_different_reply_is_never_a_repeat(home):
    assert not REPLY.repeats_last("s-two", "ok")
    assert not REPLY.repeats_last("s-two", "ok")
    assert not REPLY.repeats_last("s-two", WAITING)
    assert REPLY.repeats_last("s-two", WAITING)
