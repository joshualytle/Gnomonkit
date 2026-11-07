"""The dispatch side of plans: the scheduler's decisions, the spawn gate, the rescue ladder.

Synthetic data only. `_work` (the call into core) and `plan_spawn` are replaced, so no gh and no claude run.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import plans as PL  # noqa: E402

DISPATCH = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"


@pytest.fixture
def D():
    spec = importlib.util.spec_from_file_location("dispatch_plans_under_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def item(n, state="open", ready=False, waiting=(), touches=(), claimed_by=None, stale=False):
    return {"number": n, "title": "item %d" % n, "state": state, "ready": ready, "waiting": list(waiting),
            "touches": list(touches), "claimed_by": claimed_by, "stale": stale, "blockers": []}


def ms(title, state, items, steps=(), last=None):
    return {"title": title, "name": title.split(": ")[-1], "state": state, "items": items,
            "rescue_steps": list(steps), "rescue_last": last}


def plan(mode="check-ins", milestones=(), asks=()):
    return {"repo": "o/r", "plan": "demo", "autonomy": mode, "branch": None,
            "milestones": list(milestones), "asks": [{"text": a} for a in asks]}


def test_decide_starts_ready_items_up_to_the_cap():
    p = plan(milestones=[ms("demo: one", "open", [item(1, ready=True), item(2, ready=True), item(3, ready=True)])])
    d = PL.decide(p, cap=2)
    assert [s["number"] for s in d["start"]] == [1, 2]


def test_decide_counts_running_items_against_the_cap():
    p = plan(milestones=[ms("demo: one", "open", [item(1, "active", claimed_by="a"), item(2, ready=True)])])
    assert PL.decide(p, cap=1)["start"] == []


def test_decide_holds_back_overlapping_items_in_one_tick():
    p = plan(milestones=[ms("demo: one", "open", [item(1, ready=True, touches=["src/a"]),
                                                  item(2, ready=True, touches=["src/a/b.py"])])])
    d = PL.decide(p)
    assert [s["number"] for s in d["start"]] == [1]
    assert d["waiting"] and d["waiting"][0]["item"] == 2


def test_step_mode_starts_nothing_and_checks_nothing():
    p = plan("step", [ms("demo: one", "open", [item(1, ready=True)]), ms("demo: two", "ready-to-check", [])],
             asks=["start #1"])
    d = PL.decide(p)
    assert d["start"] == [] and d["check"] == [] and d["asks"] == ["start #1"]


def test_a_finished_milestone_gets_a_checker():
    p = plan(milestones=[ms("demo: one", "ready-to-check", [item(1, "closed")])])
    assert PL.decide(p)["check"] == ["demo: one"]


def test_waiting_items_show_why_on_the_board():
    p = plan(milestones=[ms("demo: one", "open", [item(1, waiting=["blocked by #9 (still open)"])])])
    lines = "\n".join(PL.board_lines(p))
    assert "plan demo" in lines and "blocked by #9" in lines


def test_stalled_dead_session_starts_at_rung_one():
    p = plan(milestones=[ms("demo: one", "open", [item(1, "active", claimed_by="gone")])])
    s = PL.stalled(p, live_names=["other"], now=1000.0)
    assert len(s) == 1 and s[0]["kind"] == "dead-session" and s[0]["rung"] == 1 and s[0]["wait"] == 0


def test_a_live_session_is_not_stalled():
    p = plan(milestones=[ms("demo: one", "open", [item(1, "active", claimed_by="Mine")])])
    assert PL.stalled(p, live_names=["mine"]) == []


def test_rungs_wait_between_each_other_and_run_out():
    steps_one = [ms("demo: one", "ready-to-check", [item(1, "closed")], steps=[1], last=1000.0)]
    s = PL.stalled(plan(milestones=steps_one), [], now=1000.0 + 60)
    assert s[0]["kind"] == "unchecked" and s[0]["rung"] == 2 and 0 < s[0]["wait"] <= PL.RESCUE_GAP_S
    done = [ms("demo: one", "ready-to-check", [item(1, "closed")], steps=[1, 2, 3], last=1000.0)]
    assert PL.stalled(plan(milestones=done), [], now=9999.0)[0]["rung"] is None


def test_step_mode_never_rescues_an_unstarted_item():
    p = plan("step", [ms("demo: one", "open", [item(1, ready=True)])])
    assert PL.stalled(p, []) == []


def test_plan_gate_refuses_with_the_reasons(D, monkeypatch):
    out = json.dumps({"ready": False, "reasons": ["blocked by #4 (still open)"], "plan": "demo"})
    monkeypatch.setattr(D, "_work", lambda project, *a: (1, out, ""))
    with pytest.raises(D.Refused) as e:
        D.plan_gate(Path("."), {"ref": "o/r#5"})
    assert "blocked by #4" in str(e.value) and "--ignore-plan" in str(e.value)


def test_plan_gate_lets_an_item_outside_any_plan_through(D, monkeypatch):
    monkeypatch.setattr(D, "_work", lambda project, *a: (2, "", "unknown command"))
    assert D.plan_gate(Path("."), {"ref": "o/r#5"}) is None
    monkeypatch.setattr(D, "_work", lambda project, *a: (0, json.dumps({"ready": True, "plan": None}), ""))
    assert D.plan_gate(Path("."), {"ref": "o/r#5"}) is None


def test_plan_gate_passes_the_rescue_flag(D, monkeypatch):
    seen = []
    monkeypatch.setattr(D, "_work", lambda project, *a: seen.append(a) or (0, json.dumps({"ready": True, "plan": "demo"}), ""))
    assert D.plan_gate(Path("."), {"ref": "o/r#5"}, rescue=True)["plan"] == "demo"
    assert "--rescue" in seen[0]


def test_plan_brief_covers_branch_and_rescue(D):
    assert D.plan_brief(None, False) == ""
    text = D.plan_brief({"plan": "demo", "autonomy": "autopilot", "branch": "plan/demo"}, True)
    assert "plan/demo" in text and "--take" in text and "autopilot" in text


def test_plan_tick_dry_run_lists_what_it_would_do(D, monkeypatch):
    monkeypatch.setattr(D.R, "setting", lambda k: 3 if k == "plan_cap" else "")
    p = plan(milestones=[ms("demo: one", "open", [item(1, ready=True)]),
                         ms("demo: two", "ready-to-check", [item(2, "closed")])], asks=["pass demo: two"])
    rows = D.plan_tick(Path("."), p, dry_run=True)
    assert any("would start a session on #1" in r for r in rows)
    assert any("would start a checker for demo: two" in r for r in rows)
    assert "needs you: pass demo: two" in rows


def test_rescue_rung_two_starts_a_fresh_session_and_logs_the_step(D, monkeypatch):
    calls, started = [], []
    monkeypatch.setattr(D, "_work", lambda project, *a: calls.append(a) or (0, "", ""))
    monkeypatch.setattr(D, "plan_spawn", lambda project, p, it, rescue=False, dry_run=False:
                        started.append((it["number"], rescue)) or "started")
    p = plan(milestones=[ms("demo: one", "open", [item(1, "active", claimed_by="gone")], steps=[1], last=0.0)])
    rows = D.plan_rescue(Path("."), p, [], now=PL.RESCUE_GAP_S * 3)
    assert started == [(1, True)] and "rung 2" in rows[0]
    assert any(c[:3] == ("plan", "rescue-log", "demo: one") and "--step" in c and "2" in c for c in calls)


def test_rescue_rung_three_marks_the_item_blocked(D, monkeypatch):
    calls = []
    monkeypatch.setattr(D, "_work", lambda project, *a: calls.append(a) or (0, "", ""))
    p = plan(milestones=[ms("demo: one", "open", [item(1, "active", claimed_by="gone")], steps=[1, 2], last=0.0)])
    rows = D.plan_rescue(Path("."), p, [], now=PL.RESCUE_GAP_S * 3)
    assert "rung 3" in rows[0] and "told the owner" in rows[0]
    assert any(c[0] == "state" and "blocked" in c for c in calls)


def test_rescue_waits_between_rungs_and_dry_run_writes_nothing(D, monkeypatch):
    calls = []
    monkeypatch.setattr(D, "_work", lambda project, *a: calls.append(a) or (0, "", ""))
    p = plan(milestones=[ms("demo: one", "ready-to-check", [item(1, "closed")], steps=[1], last=1000.0)])
    assert "rung 2 in" in D.plan_rescue(Path("."), p, [], now=1001.0)[0]
    D.plan_rescue(Path("."), p, [], dry_run=True, now=1000.0 + PL.RESCUE_GAP_S + 1)
    assert calls == []


def test_revive_leaves_plans_alone_without_a_setting_or_flag(D, monkeypatch):
    monkeypatch.setattr(D.R, "setting", lambda k: "")
    monkeypatch.setattr(D, "plans_of", lambda *a, **k: pytest.fail("looked at plans"))
    assert D.plan_revive_rows() == []
    assert D.plan_revive_rows(plans_flag=True, at_logon=True) == []


def test_plan_projects_splits_the_setting(D, monkeypatch):
    monkeypatch.setattr(D.R, "setting", lambda k: "a;b\nc")
    assert [p.name for p in D.plan_projects()] == ["a", "b", "c"]
    assert [p.name for p in D.plan_projects("x")] == ["x"]
