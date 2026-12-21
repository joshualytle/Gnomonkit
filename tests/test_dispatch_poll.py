"""dispatch.py poll: the orchestrator's routine checks, with injected readings (no sessions, queue or GitHub)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import poll as TK  # noqa: E402

NOW = 1_000_000.0


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def tick(resume=None, queue=None, owner=None, clock=None, **kw):
    return TK.Tick(resume=lambda: resume() if callable(resume) else resume,
                   queue=lambda: queue() if callable(queue) else queue,
                   owner=lambda: owner() if callable(owner) else owner, clock=clock or Clock(), **kw)


def job(i, **kw):
    j = {"id": i, "label": "unit tests", "cwd": "/work/demo-repo", "asked": NOW, "started": NOW}
    j.update(kw)
    return j


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


def test_a_job_waiting_past_the_limit_is_a_finding_once(home):
    snap = {"running": [], "waiting": [job(4, asked=NOW - 61 * 60)], "stopped": []}
    t = tick(queue=snap)
    state = {}
    assert t.poll(state) == ["queue: #4 unit tests (demo-repo) has waited 61 min for a turn"]
    assert t.poll(state) == []                                   # reported: not news again


def test_a_finding_that_clears_and_returns_within_the_forget_window_is_not_news_but_later_it_is(home):
    clock = Clock()
    snaps = [{"waiting": [job(4, asked=NOW - 90 * 60)]}, {"waiting": []}, {"waiting": [job(4, asked=NOW - 90 * 60)]},
             {"waiting": []}, {"waiting": [job(4, asked=NOW - 90 * 60)]}]
    t = tick(queue=lambda: snaps.pop(0), clock=clock)
    state = {}
    assert len(t.poll(state)) == 1 and t.poll(state) == []
    clock.t += 600
    assert t.poll(state) == []                                    # a flap: the same finding
    clock.t += 600
    t.poll(state)                                                 # it clears ...
    clock.t += TK.FORGET_S + 60                                   # ... and stays gone past the window
    assert len(t.poll(state)) == 1


def test_a_slot_held_long_is_a_finding_only_while_others_wait(home):
    run = job(1, started=NOW - 3 * 3600)
    assert tick(queue={"running": [run], "waiting": []}).poll({}) == []
    found = tick(queue={"running": [run], "waiting": [job(2)]}).poll({})
    assert found == ["queue: #1 unit tests (demo-repo) has held a slot 180 min while 1 wait"]
    light = dict(run, weight="light")
    assert tick(queue={"running": [light], "waiting": [job(2)]}).poll({}) == []


def test_a_job_ended_from_outside_is_reported_with_its_rerun_line_and_a_failed_one_is_not(home):
    snap = {"stopped": [{"id": 9, "label": "build", "outcome": "stopped", "rc": 137, "cmd": ["make"]},
                        {"id": 10, "label": "tests", "outcome": "lost", "rc": None},
                        {"id": 11, "label": "tests", "outcome": "failed", "rc": 1, "cmd": ["make", "test"]}]}
    assert tick(queue=snap).poll({}) == ["queue: #9 build stopped (exit 137); rerun: gnomonkit queue rerun 9",
                                         "queue: #10 tests lost (exit None)"]


def test_an_ended_job_counts_only_if_it_ended_after_the_first_run_in_a_folder_that_exists(home, tmp_path):
    here, gone = tmp_path / "repo", tmp_path / "removed-worktree"
    here.mkdir()
    old = {"id": 1, "label": "tests", "outcome": "lost", "rc": None, "ended": NOW - 3600, "cwd": str(here)}
    snap = {"stopped": [old]}
    state = {}
    assert tick(queue=snap).poll(state) == []                     # ended before the watch began
    assert state["since"] == NOW
    clock = Clock(NOW + 600)
    new_gone = {"id": 2, "label": "tests", "outcome": "lost", "rc": None, "ended": NOW + 300, "cwd": str(gone)}
    new_here = {"id": 3, "label": "build", "outcome": "stopped", "rc": 137, "ended": NOW + 300, "cwd": str(here)}
    snap = {"stopped": [old, new_gone, new_here]}
    assert tick(queue=snap, clock=clock).poll(state) == ["queue: #3 build (repo) stopped (exit 137)"]
    assert tick(queue=snap, clock=clock).poll(state) == []        # and only once


def test_a_session_ready_to_resume_needs_two_polls_but_a_refusal_wakes_at_once(home):
    ready = {"rows": [{"id": "bg05", "name": "demo-repo:main-v3", "action": "would resume"}]}
    t = tick(resume=ready)
    state = {}
    assert t.poll(state) == []                                   # the scheduled resume may take it first
    assert t.poll(state) == ["resume line: demo-repo:main-v3 is ready to resume and has not been resumed"]
    refused = {"rows": [{"id": "bg06", "name": "other-repo:main", "action": "refused", "reason": "no grant"}]}
    assert tick(resume=refused).poll({}) == ["resume line: resuming other-repo:main was refused: no grant"]


def test_skipped_sessions_are_not_findings(home):
    out = {"rows": [{"id": "bg07", "name": "paused-repo:main", "action": "skip", "reason": "its project is paused"}]}
    assert tick(resume=out).poll({}) == []


def _ready(stop_at=500.0, project="/work/demo-repo"):
    return {"rows": [{"id": "bg08", "name": "demo-repo:main-v2", "action": "would resume", "project": project,
                      "folder": project + ".worktrees/fix", "stop": {"at": stop_at}}]}


def test_a_resume_finding_wakes_once_per_limit_window_across_restarts_and_names_the_pause_command(home):
    state = {}
    first = tick(resume=_ready(), paused=["other-repo"])
    assert first.poll(state) == []
    found = first.poll(state)
    assert found == ["resume line: demo-repo:main-v2 is ready to resume and has not been resumed; to never resume "
                     "demo-repo, the owner runs: gnomonkit profile set dispatch.paused_projects=other-repo,demo-repo"]
    restarted = tick(resume=_ready())                             # a new poll process, the same state file
    assert restarted.poll(state) == [] and restarted.poll(state) == []
    later = tick(resume=_ready(stop_at=900.0))                    # stopped again in a later limit window
    assert len(later.poll(state)) == 1


def test_skip_leaves_a_project_out_of_the_resume_line_and_never_adds_one(home):
    state = {}
    t = tick(resume=_ready(), skip=["demo-repo"])
    assert t.poll(state) == [] and t.poll(state) == [] and state["ready"] == []
    refused = {"rows": [{"id": "bg09", "name": "demo-repo:main", "action": "refused", "project": "/work/demo-repo"}]}
    assert tick(resume=refused, skip=["demo-repo"]).poll({}) == []
    skipped = {"rows": [{"id": "bg10", "name": "x:main", "action": "skip", "project": "/work/x"}]}
    assert tick(resume=skipped, skip=["demo-repo"]).poll({}) == []


def test_the_project_name_comes_from_the_folder_or_its_worktree():
    assert TK._project({"project": "/work/demo-repo/"}) == "demo-repo"
    assert TK._project({"folder": "C:/work/demo-repo.worktrees/fix-1"}) == "demo-repo"
    assert TK._project({}) == ""
    assert TK.pause_command("demo-repo", ["demo-repo"]).endswith("=demo-repo")


def test_the_first_run_learns_the_owner_queue_and_reports_only_new_asks(home):
    rows = [{"ref": "o/r#1", "title": "Sign in again", "sessions": ["demo-repo:main"], "last_asked": NOW - 500}]
    clock = Clock()
    t = tick(owner=lambda: list(rows), owner_every_s=0, clock=clock)
    state = {}
    assert t.poll(state) == [] and state["owner_baseline"] is True
    clock.t += 300
    rows.append({"ref": "o/r#2", "title": "Approve the release", "sessions": ["other-repo:main"],
                 "last_asked": NOW + 100})
    assert t.poll(state) == ["owner queue: o/r#2 Approve the release (asked by other-repo:main)"]
    rows[0] = dict(rows[0], last_asked=9)                        # asked again: the same standing step
    assert t.poll(state) == []


def test_the_owner_queue_is_read_only_every_so_often(home):
    calls = []
    clock = Clock()
    t = tick(owner=lambda: calls.append(1) or [], owner_every_s=1800, clock=clock)
    t.poll({})
    clock.t += 600
    t.poll({})
    clock.t += 1300
    t.poll({})
    assert len(calls) == 2


def test_a_failing_check_is_not_a_finding(home):
    def boom():
        raise RuntimeError("offline")
    assert tick(resume=boom, queue=boom, owner=boom).poll({}) == []


def test_run_prints_one_wake_line_per_finding_and_exits(home):
    snap = {"waiting": [job(4, asked=NOW - 70 * 60), job(5, asked=NOW - 65 * 60)]}
    lines, sleeps = [], []
    rc = TK.run(tick(queue=snap), out=lines.append, sleep=sleeps.append)
    assert rc == 0 and sleeps == []
    assert lines[0].startswith("WAKE ") and "2 findings: [decide] queue: #4" in lines[0]
    assert lines[1] == "  - [decide] queue: #5 unit tests (demo-repo) has waited 65 min for a turn"
    assert (home / "dispatch" / "poll.json").is_file()


def test_run_sleeps_until_the_heartbeat_when_nothing_is_found(home):
    clock = Clock()
    lines = []

    def sleep(s):
        clock.t += s
    rc = TK.run(tick(clock=clock), every_s=300, heartbeat_s=3600, out=lines.append, sleep=sleep)
    assert rc == 0 and clock.t - NOW == 3600
    assert len(lines) == 1 and "heartbeat" in lines[0] and "dispatch.py digest" in lines[0]


def test_run_once_says_nothing_to_act_on(home):
    lines = []
    assert TK.run(tick(), once=True, out=lines.append) == 0
    assert lines == ["nothing new to act on (holding back 0 known findings already reported)"]


# ---- what was reported stays reported (restarts, partial reads, flaps) ------------------------------------------
def _ask(n, asked, who="demo-repo:main"):
    return {"ref": f"o/r#{n}", "title": f"Synthetic step {n}", "sessions": [who], "last_asked": asked}


def test_a_restarted_poll_does_not_report_the_standing_owner_queue_again(home):
    rows = [_ask(1, NOW - 9000), _ask(2, NOW - 8000)]
    lines = []
    TK.run(tick(owner=lambda: list(rows)), once=True, out=lines.append)       # learns the queue
    for _ in range(3):                                                         # restarts, each a new process
        lines = []
        TK.run(tick(owner=lambda: list(rows)), once=True, out=lines.append)
        assert lines == ["nothing new to act on (holding back 2 known findings already reported)"]


def test_a_restart_whose_owner_read_fails_keeps_what_was_reported(home):
    rows = [_ask(1, NOW - 9000), _ask(2, NOW - 8000)]
    TK.run(tick(owner=lambda: list(rows)), once=True, out=lambda s: None)
    TK.run(tick(owner=lambda: None), once=True, out=lambda s: None)            # GitHub refused the read
    lines = []
    TK.run(tick(owner=lambda: list(rows)), once=True, out=lines.append)
    assert lines[0].startswith("nothing new")


def test_a_partial_read_is_retried_next_poll_and_what_it_missed_is_not_news(home):
    clock = Clock()
    whole = [_ask(1, NOW - 9000), _ask(2, NOW - 8000), _ask(3, NOW - 7000)]
    reads = [{"items": whole[:1], "complete": False},                          # two repositories refused
             {"items": whole, "complete": True},
             {"items": whole[:2], "complete": False},                          # refused again, later
             {"items": whole, "complete": True}]
    calls = []

    def owner():
        calls.append(1)
        return reads.pop(0)
    t = tick(owner=owner, owner_every_s=1800, clock=clock)
    state = {}
    assert t.poll(state) == [] and state.get("owner_baseline") is None         # not whole: no baseline yet
    clock.t += 300
    assert t.poll(state) == [] and state["owner_baseline"] is True             # read again at once, learned
    clock.t += 1800
    assert t.poll(state) == []
    clock.t += 300
    assert t.poll(state) == [] and len(calls) == 4


def test_after_a_failed_read_a_step_asked_before_the_last_whole_read_is_standing_and_a_new_one_wakes(home):
    clock = Clock()
    reads = [[_ask(1, NOW - 9000)], {"items": [], "complete": False},
             [_ask(1, NOW - 9000), _ask(2, NOW - 5000), _ask(3, NOW + 100)]]
    t = tick(owner=lambda: reads.pop(0), owner_every_s=0, clock=clock)
    state = {}
    assert t.poll(state) == []
    clock.t += 300
    assert t.poll(state) == []
    clock.t += 300
    # #2 was asked before the last whole read (it lives in a repository that could not be read then): standing.
    assert t.poll(state) == ["owner queue: o/r#3 Synthetic step 3 (asked by demo-repo:main)"]


def test_a_read_that_stays_partial_is_taken_as_whole_after_a_few_polls(home):
    clock = Clock()
    calls = []

    def owner():
        calls.append(1)
        return {"items": [_ask(1, NOW - 9000)], "complete": False}
    t = tick(owner=owner, owner_every_s=1800, clock=clock)
    state = {}
    for _ in range(TK.OWNER_PARTIAL_MAX + 2):
        assert t.poll(state) == []
        clock.t += 300
    assert state["owner_baseline"] is True and len(calls) == TK.OWNER_PARTIAL_MAX


def test_an_older_poll_file_learns_what_stands_once_instead_of_reporting_it(home):
    state = {"reported": {"owner:o/r#1:5": NOW - 600, "closeout:stuck:abcdef": NOW - 600}, "owner_baseline": True}
    rows = [_ask(1, NOW - 9000), _ask(2, NOW - 8000)]
    stuck = [("closeout:stuck:123456", "close-out pass: 0 removed while 2 ended session(s) stay listed")]
    assert tick(owner=lambda: list(rows), closeout=lambda: list(stuck)).poll(state) == []
    rows.append(_ask(3, NOW + 50))
    assert tick(owner=lambda: list(rows), closeout=lambda: list(stuck), clock=Clock(NOW + 100)).poll(state) == [
        "owner queue: o/r#3 Synthetic step 3 (asked by demo-repo:main)"]


def test_a_queue_that_cannot_be_read_keeps_its_findings_past_the_forget_window(home):
    clock = Clock()
    snaps = [{"waiting": [job(4, asked=NOW - 90 * 60)]}] + [None] * 3 + [{"waiting": [job(4, asked=NOW - 90 * 60)]}]
    t = tick(queue=lambda: snaps.pop(0), clock=clock)
    state = {}
    assert len(t.poll(state)) == 1
    for _ in range(3):
        clock.t += TK.FORGET_S / 2
        assert t.poll(state) == []
    clock.t += 300
    assert t.poll(state) == []


def test_the_wake_lines_say_how_many_known_findings_are_held_back(home):
    clock = Clock()
    snaps = [{"waiting": [job(4, asked=NOW - 90 * 60)]},
             {"waiting": [job(4, asked=NOW - 90 * 60), job(5, asked=NOW - 70 * 60)]}]
    t = tick(queue=lambda: snaps.pop(0), clock=clock)
    lines = []
    TK.run(t, out=lines.append)
    lines = []
    TK.run(t, out=lines.append)
    assert lines[0].startswith("WAKE") and "#5" in lines[0]
    assert lines[-1] == "  (holding back 1 known finding already reported)"


def test_held_rows_never_wake_and_add_their_count_to_the_held_back_line(home):
    t = tick(closeout=lambda: [(TK.HELD + "app:7", "7 Claude app entries to archive by hand")])
    lines = []
    TK.run(t, once=True, out=lines.append)
    assert lines == ["nothing new to act on (holding back 7 known findings already reported)"]


def test_the_owner_stale_count_is_in_the_held_back_line_not_a_wake(home):
    t = tick(owner=lambda: [_ask(1, NOW - 9000), _ask(2, NOW - 9000)],
             owner_stale=lambda rows: {"open": 1, "stale": 1})
    lines = []
    TK.run(t, once=True, out=lines.append)
    assert len(lines) == 1 and "1 marked stale" in lines[0] and lines[0].startswith("nothing new")


def test_an_older_poll_file_with_plain_times_is_read(home):
    state = {"reported": {"queue-wait:4": NOW - 60}, "owner_baseline": True}
    assert tick(queue={"waiting": [job(4, asked=NOW - 90 * 60)]}).poll(state) == []
    assert state["reported"]["queue-wait:4"] == {"at": NOW - 60, "seen": NOW}


def test_keep_working_findings_wake_once_and_an_unreadable_pass_keeps_them(home):
    found = [("keep:sub-idle:s1", "keep working: sub demo-repo:sub stays idle after its nudge; its parent was told")]
    state = {}
    assert tick(keep=lambda: list(found)).poll(state) == [found[0][1]]
    assert tick(keep=lambda: None).poll(state) == [] and "keep:sub-idle:s1" in state["reported"]
    assert tick(keep=lambda: list(found)).poll(state) == []


def test_a_work_log_line_past_its_check_is_a_finding_once_and_again_after_its_check_moves(home):
    line = {"project": "demo-orchestrator", "id": "O-4", "what": "Relay the review result", "ball": "me",
            "check": "2030-03-05T09:00:00+00:00"}
    state = {}
    got = tick(orchlog=lambda: [dict(line)]).poll(state)
    assert len(got) == 1 and got[0].startswith("work log: demo-orchestrator O-4 is past its check") and "ball: me" in got[0]
    assert tick(orchlog=lambda: [dict(line)]).poll(state) == []                  # reported: not news again
    assert tick(orchlog=lambda: None).poll(state) == []                          # core unreadable: nothing changes
    moved = dict(line, check="2030-03-06T09:00:00+00:00")                        # `orch note --check` moved it on
    assert len(tick(orchlog=lambda: [moved]).poll(state)) == 1
    assert tick(orchlog=lambda: []).poll(state) == []                             # closed: nothing to say


def test_a_lapsed_login_holds_work_log_lines_until_it_is_back(home):
    """The work log's rows wait like every other finding while the sign-in has lapsed (nobody could act on them),
    and are news once the login is back."""
    line = {"project": "demo-orchestrator", "id": "O-9", "what": "Relay", "check": "2030-03-05T09:00:00+00:00"}
    lapsed = lambda: [(TK.HELD + TK.LOGIN + "lapsed", "the Claude login has lapsed")]   # noqa: E731
    state = {}
    assert tick(orchlog=lambda: [dict(line)], login=lapsed).poll(state) == []
    got = tick(orchlog=lambda: [dict(line)], login=lambda: []).poll(state)
    assert len(got) == 1 and "demo-orchestrator O-9" in got[0]


def test_a_paused_projects_work_log_wakes_nobody(home):
    due = [{"project": "demo-paused", "id": "O-1", "what": "Old thread", "check": "2030-03-05T09:00:00+00:00"},
           {"project": "demo-live", "id": "O-2", "what": "Live thread", "check": "2030-03-05T09:00:00+00:00"}]
    got = tick(orchlog=lambda: list(due), paused=["demo-paused"]).poll({})
    assert len(got) == 1 and "demo-live O-2" in got[0]


def test_a_work_log_line_left_overdue_is_news_again_the_next_day(home):
    line = {"project": "demo-orchestrator", "id": "O-4", "what": "Relay", "check": "2030-03-05T09:00:00+00:00"}
    clock, state = Clock(), {}
    assert len(tick(orchlog=lambda: [dict(line)], clock=clock).poll(state)) == 1
    clock.t += 3600
    assert tick(orchlog=lambda: [dict(line)], clock=clock).poll(state) == []      # same day: held back
    clock.t += 86400
    assert len(tick(orchlog=lambda: [dict(line)], clock=clock).poll(state)) == 1   # a day on: a reminder
