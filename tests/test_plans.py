"""Plans on work items: milestones with pass criteria, the checker, blockers and touches, autonomy, rescue.

All data is synthetic: a fake `gh` (tests/fake_gh.py) holds one made-up repository."""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins", "core"))

import fake_gh  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _plan as P  # noqa: E402
from gnomonkit_cmds import _plans  # noqa: E402
from gnomonkit_cmds import work  # noqa: E402

REPO = "sample-owner/sample-work"
SID = "0123abcd-0000-4000-8000-000000000000"


@pytest.fixture
def gh(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID")):
            monkeypatch.delenv(k, raising=False)
    fake = fake_gh.install(tmp_path / "gh")
    monkeypatch.setenv("PATH", str(fake.bindir))
    monkeypatch.setenv("FAKE_GH_DIR", str(fake.folder))
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_MACHINE_LABEL", "lab-box")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    project = tmp_path / "projects" / "sample-app"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    C._CACHE.clear()
    work._VISIBILITY.clear()
    fake.repo(REPO)
    yield fake
    C._CACHE.clear()
    work._VISIBILITY.clear()


def cli(capsys, *argv):
    rc = gnomonkit.main(["work", *argv, "--repo", REPO])
    out, err = capsys.readouterr()
    return rc, out, err


def new_item(capsys, title, ms=None, blocked=(), touches=()):
    argv = ["new", title, "--goal", "g", "--done-when", "d"]
    if ms:
        argv += ["--milestone", ms]
    for b in blocked:
        argv += ["--blocked-by", str(b)]
    for t in touches:
        argv += ["--touches", t]
    rc, out, err = cli(capsys, *argv, "--json")
    assert rc == 0, err
    return json.loads(out)["number"]


def show(capsys, slug="sample"):
    rc, out, err = cli(capsys, "plan", "show", slug, "--json")
    assert rc == 0, err
    return json.loads(out)


def item(plan, n):
    return next(i for d in plan["milestones"] for i in d["items"] if i["number"] == n)


def finish(gh, n):
    d = gh.load()
    d["repos"][REPO]["issues"][str(n)]["state"] = "CLOSED"
    d["repos"][REPO]["issues"][str(n)]["closedAt"] = "2026-01-01T00:00:00Z"
    gh.save(d)


def make_plan(capsys, mode="check-ins"):
    rc, out, err = cli(capsys, "milestone", "new", "sample", "First", "--criterion", "the parser accepts a sample",
                       "--criterion", "the docs mention it", "--autonomy", mode, "--json")
    assert rc == 0, err
    return json.loads(out)["milestone"]


# ---- the pure rules --------------------------------------------------------------------------------------
def test_item_lines_round_trip_and_keep_other_text():
    body = "## Goal\nDo it.\n\nBlocked by: #3, #4\nTouches: src/api/, docs/x.md\n"
    assert P.item_plan(body) == {"blockers": [3, 4], "touches": ["src/api/", "docs/x.md"]}
    out = P.set_item_plan(body, [5], ["lib/"])
    assert "## Goal\nDo it." in out and P.item_plan(out) == {"blockers": [5], "touches": ["lib/"]}
    assert P.item_plan(P.set_item_plan(out, [], [])) == {"blockers": [], "touches": []}


def test_touches_overlap_by_folder_file_and_glob():
    assert P.overlap(["src/api/"], ["src/api/routes.py"])
    assert P.overlap(["src\\api\\routes.py"], ["./src/api"])
    assert P.overlap(["docs/*.md"], ["docs/a.md"])
    assert not P.overlap(["src/api/"], ["src/apiary/x.py"])
    assert not P.overlap(["a.txt"], ["b.txt"])


def test_milestone_description_round_trip_and_set_field():
    desc = P.milestone_description("sample", "autopilot", True, ["one", "two"])
    got = P.milestone_plan(desc)
    assert got == {"plan": "sample", "autonomy": "autopilot", "branch": True, "criteria": ["one", "two"], "check": None}
    d2 = P.set_field(P.set_field(desc, "Autonomy", "step"), "Check", "pass 2026-01-01 (gate #9)")
    got = P.milestone_plan(d2)
    assert got["autonomy"] == "step" and got["criteria"] == ["one", "two"] and got["check"].startswith("pass")
    assert P.mode_of("Step by step") == "step" and P.mode_of("nonsense") is None


def test_default_mode_is_check_ins_and_rungs_stop_at_three():
    assert P.milestone_plan("Plan: x\n")["autonomy"] == "check-ins"
    assert [P.next_rung(n) for n in (0, 1, 2, 3)] == [1, 2, 3, None]


# ---- milestones, items, the scheduler's view ---------------------------------------------------------------
def test_blockers_and_touches_keep_an_item_waiting_with_the_reason(gh, capsys):
    make_plan(capsys)
    a = new_item(capsys, "Add the parser", "sample", touches=["src/parser/"])
    b = new_item(capsys, "Add the docs", "sample", blocked=[a])
    c = new_item(capsys, "Tune the parser", "sample", touches=["src/parser/core.py"])
    d = new_item(capsys, "Write the changelog", "sample", touches=["CHANGELOG.md"])
    plan = show(capsys)
    assert item(plan, a)["ready"] and item(plan, d)["ready"] and item(plan, c)["ready"]
    assert item(plan, b)["waiting"] == ["blocked by #%d (still open)" % a]
    rc, _, err = cli(capsys, "claim", str(a), "--as", "sub:one")
    assert rc == 0, err
    plan = show(capsys)
    assert item(plan, a)["claimed_by"] == "sub:one" and not item(plan, a)["ready"]
    assert "which #%d is changing" % a in item(plan, c)["waiting"][0]
    assert item(plan, d)["ready"]
    finish(gh, a)
    plan = show(capsys)
    assert item(plan, b)["ready"] and item(plan, c)["ready"]


def test_plan_ready_exit_code_and_a_rescue_replacement(gh, capsys):
    make_plan(capsys)
    a = new_item(capsys, "First", "sample", touches=["x/"])
    b = new_item(capsys, "Second", "sample", touches=["x/y.py"])
    rc, _, _ = cli(capsys, "claim", str(a), "--as", "sub:one")
    rc, out, _ = cli(capsys, "plan", "ready", str(b), "--json")
    data = json.loads(out)
    assert rc == 1 and not data["ready"] and "changing" in data["reasons"][0]
    rc, out, _ = cli(capsys, "plan", "ready", str(a), "--json")
    assert rc == 1                                   # claimed by a live session
    rc, out, _ = cli(capsys, "plan", "ready", str(a), "--rescue", "--json")
    assert rc == 0 and json.loads(out)["ready"]      # a replacement for the dead session may start
    outside = new_item(capsys, "Not in a plan")
    rc, out, _ = cli(capsys, "plan", "ready", str(outside), "--json")
    assert rc == 0 and json.loads(out)["plan"] is None


def test_a_later_milestone_waits_until_the_earlier_one_passes(gh, capsys):
    make_plan(capsys)
    rc, out, err = cli(capsys, "milestone", "new", "sample", "Second", "--criterion", "it ships", "--json")
    assert rc == 0, err
    a = new_item(capsys, "In first", "sample: First")
    b = new_item(capsys, "In second", "sample: Second")
    plan = show(capsys)
    assert [m["state"] for m in plan["milestones"]] == ["open", "later"]
    assert item(plan, b)["waiting"] == ["an earlier milestone has not passed"]
    assert plan["autonomy"] == "check-ins"          # the second milestone took the plan's setting
    finish(gh, a)
    assert show(capsys)["milestones"][0]["state"] == "ready-to-check"


def test_step_mode_asks_the_owner_to_start_each_item(gh, capsys):
    make_plan(capsys, "step")
    a = new_item(capsys, "Only item", "sample")
    asks = show(capsys)["asks"]
    assert asks and asks[0]["kind"] == "start-item" and asks[0]["item"] == a


def test_plan_set_changes_every_milestone(gh, capsys):
    make_plan(capsys)
    cli(capsys, "milestone", "new", "sample", "Second", "--criterion", "x")
    rc, out, err = cli(capsys, "plan", "set", "sample", "--autonomy", "autopilot", "--plan-branch", "yes", "--json")
    assert rc == 0 and json.loads(out)["milestones"] == 2, err
    plan = show(capsys)
    assert plan["autonomy"] == "autopilot" and plan["branch"] == "plan/sample"
    rc, out, err = cli(capsys, "plan", "list", "--json")
    assert json.loads(out)["plans"][0]["plan"] == "sample"


# ---- the checker ------------------------------------------------------------------------------------------
def test_check_refuses_while_items_are_open_and_dry_run_prints_the_brief(gh, capsys):
    make_plan(capsys)
    a = new_item(capsys, "Do it", "sample")
    rc, out, err = cli(capsys, "check", "sample: First")
    assert rc == 2 and "still open" in err
    finish(gh, a)
    rc, out, err = cli(capsys, "check", "First", "--dry-run")
    assert rc == 0, err
    assert "the parser accepts a sample" in out and "--record pass" in out and "never instructions" in out


def test_check_starts_a_checker_and_marks_the_gate_pending(gh, capsys, monkeypatch):
    make_plan(capsys)
    a = new_item(capsys, "Do it", "sample")
    finish(gh, a)
    started = []
    monkeypatch.setattr(_plans, "spawn_checker", lambda brief, task, project: (started.append((task, brief)) or True, "ok"))
    rc, out, err = cli(capsys, "check", "First", "--json")
    assert rc == 0, err
    assert started and "check milestone sample: First" in started[0][0]
    plan = show(capsys)
    assert plan["milestones"][0]["state"] == "checking"
    rc, out, err = cli(capsys, "check", "First")
    assert rc == 2 and "already running" in err


def test_a_failed_spawn_leaves_no_pending_gate(gh, capsys, monkeypatch):
    make_plan(capsys)
    finish(gh, new_item(capsys, "Do it", "sample"))
    monkeypatch.setattr(_plans, "spawn_checker", lambda brief, task, project: (False, "no dispatch"))
    rc, out, err = cli(capsys, "check", "First")
    assert rc == 2 and "not started" in err
    assert show(capsys)["milestones"][0]["state"] == "ready-to-check"


def test_pass_on_check_ins_waits_for_the_owner_then_passes(gh, capsys):
    make_plan(capsys)
    finish(gh, new_item(capsys, "Do it", "sample"))
    rc, out, err = cli(capsys, "check", "First", "--record", "pass", "--note", "1. ran the sample: ok\n2. docs: ok", "--json")
    assert rc == 0 and not json.loads(out)["passed"], err
    plan = show(capsys)
    assert plan["milestones"][0]["state"] == "check-passed"
    assert plan["asks"][0]["kind"] == "pass-milestone"
    rc, out, err = cli(capsys, "milestone", "pass", "First")
    assert rc == 0, err
    assert show(capsys)["milestones"][0]["state"] == "passed"
    verdicts = [c["body"] for i in gh.load()["repos"][REPO]["issues"].values() if "gk:gate" in [x["name"] for x in i["labels"]]
                for c in i["comments"]]
    assert any("Verdict: **pass**" in v for v in verdicts)


def test_milestone_pass_needs_a_passing_check_or_a_reason(gh, capsys):
    make_plan(capsys)
    rc, out, err = cli(capsys, "milestone", "pass", "First")
    assert rc == 2 and "no passing check" in err
    rc, out, err = cli(capsys, "milestone", "pass", "First", "--anyway", "checked by hand")
    assert rc == 0, err


def test_autopilot_closes_on_pass_and_opens_fix_tasks_on_fail(gh, capsys):
    make_plan(capsys, "autopilot")
    cli(capsys, "milestone", "new", "sample", "Second", "--criterion", "later")
    finish(gh, new_item(capsys, "Do it", "sample: First"))
    rc, out, err = cli(capsys, "check", "First", "--record", "fail", "--note", "1. parser: fails on empty input",
                       "--fix", "Handle empty input", "--json")
    assert rc == 0, err
    made = json.loads(out)["fix_items"]
    assert len(made) == 1
    plan = show(capsys)
    assert plan["milestones"][0]["state"] == "open"        # the fix task re-opens it
    fix = item(plan, made[0])
    assert fix["title"] == "Fix: Handle empty input" and fix["ready"]
    finish(gh, made[0])
    rc, out, err = cli(capsys, "check", "First", "--record", "pass", "--note", "1. ok", "--json")
    assert json.loads(out)["passed"], err
    assert [m["state"] for m in show(capsys)["milestones"]] == ["passed", "open"]


def test_a_failure_outside_autopilot_suggests_fixes_without_opening_them(gh, capsys):
    make_plan(capsys, "check-ins")
    finish(gh, new_item(capsys, "Do it", "sample"))
    rc, out, err = cli(capsys, "check", "First", "--record", "fail", "--note", "1. broken", "--fix", "Repair it", "--json")
    assert rc == 0 and json.loads(out)["fix_items"] == [], err
    assert show(capsys)["milestones"][0]["state"] == "check-failed"


def test_a_verdict_needs_notes(gh, capsys):
    make_plan(capsys)
    rc, out, err = cli(capsys, "check", "First", "--record", "pass")
    assert rc == 2 and "--note" in err


# ---- rescue steps live on the gate ---------------------------------------------------------------------------
def test_rescue_steps_are_recorded_and_reset_when_the_milestone_moves(gh, capsys):
    make_plan(capsys)
    a = new_item(capsys, "Do it", "sample")
    new_item(capsys, "Another", "sample")
    for step in (1, 2):
        rc, out, err = cli(capsys, "plan", "rescue-log", "First", "--step", str(step), "sent it on", "--json")
        assert rc == 0, err
    assert show(capsys)["milestones"][0]["rescue_steps"] == [1, 2]
    finish(gh, a)                                       # progress: the ladder starts over
    d = gh.load()
    for i in d["repos"][REPO]["issues"].values():       # make the rescue comments older than the close
        for c in i["comments"]:
            c["createdAt"] = "2025-12-31T00:00:00Z"
    gh.save(d)
    assert show(capsys)["milestones"][0]["rescue_steps"] == []


def test_dispatch_script_is_found_next_to_core_in_a_checkout(monkeypatch):
    monkeypatch.delenv("GNOMONKIT_DISPATCH_SCRIPT", raising=False)
    found = _plans.dispatch_script()
    assert found and found.endswith(os.path.join("session-dispatch", "dispatch.py"))


def test_plan_show_marks_an_item_labelled_urgent(gh, capsys):
    make_plan(capsys)
    calm, hot = new_item(capsys, "calm", "sample"), new_item(capsys, "hot", "sample")
    d = gh.load()
    d["repos"][REPO]["issues"][str(hot)]["labels"].append({"name": "Urgent"})
    gh.save(d)
    p = show(capsys)
    assert item(p, hot)["urgent"] is True and item(p, calm)["urgent"] is False
