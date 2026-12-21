"""Limit-aware dispatch: plan tick holds queued, non-urgent subs while a limit window runs ahead of its pace,
or while work per 1% runs well below its baseline, and lets them go as the window catches up or resets.

Synthetic data only: made-up limit meter samples under pytest's tmp_path; `plan_spawn` is replaced, so no gh
and no claude run. Every percent and price here is invented.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import limits as LM  # noqa: E402
from interjector import plans as PL  # noqa: E402

DISPATCH = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
H, DAY, WEEK = 3600.0, 86400.0, 7 * 86400.0
NOW = 1_749_999_960.0
OPUS, SONNET = "claude-opus-5-5", "claude-sonnet-5-5"


@pytest.fixture
def home(tmp_path, monkeypatch):
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    for k in ("GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN", "GNOMONKIT_DISPATCH_LIMIT_HOLD_RATE"):
        monkeypatch.delenv(k, raising=False)
    return gk


def put(home, samples):
    p = home / "limit-meter" / "samples.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(s) + "\n" for s in samples) + "half a line", encoding="utf-8")


def s(at, pct, kind="seven_day", resets=None, use=None):
    resets = NOW + 3 * DAY if resets is None else resets
    return {"v": 1, "at": at, "sid": "x", "windows": {kind: {"pct": pct, "resets": resets}}, "use": use or {}}


# ---- the pace rule -------------------------------------------------------------------------------
def test_ahead_of_pace_by_the_margin_holds(home):
    # 7-day window resetting in 3 days: 4 of 7 days gone (57%); 70% used is 13 points ahead.
    put(home, [s(NOW - 60, 70)])
    h = LM.hold(now=NOW, margin=10, rate=0)
    assert h["hold"] and "7-day" in h["reasons"][0] and "70%" in h["reasons"][0] and "57%" in h["reasons"][0]


def test_on_pace_or_under_the_margin_releases(home):
    put(home, [s(NOW - 60, 65)])               # 8 points ahead: under a margin of 10
    assert not LM.hold(now=NOW, margin=10, rate=0)["hold"]


def test_a_reset_window_releases(home):
    put(home, [s(NOW - 2 * H, 95, resets=NOW - H)])        # that window ended an hour ago
    assert LM.hold(now=NOW, margin=10, rate=0) == {"hold": False, "reasons": [], "windows": {}}


def test_a_weekly_only_plan_and_a_short_window_are_each_checked(home):
    put(home, [s(NOW - 60, 10), s(NOW - 30, 90, "five_hour", NOW + 2 * H)])   # 5h: 60% gone, 90% used
    h = LM.hold(now=NOW, margin=10, rate=0)
    assert h["hold"] and len(h["reasons"]) == 1 and "5-hour" in h["reasons"][0]


def test_margin_zero_and_no_samples_never_hold(home):
    put(home, [s(NOW - 60, 99)])
    assert not LM.hold(now=NOW, margin=0, rate=0)["hold"]
    (home / "limit-meter" / "samples.jsonl").unlink()
    assert not LM.hold(now=NOW, margin=10, rate=2)["hold"]


# ---- the rate rule -------------------------------------------------------------------------------
def _stretches(t, pct, rates, model=OPUS, resets=None):
    """Samples making one stretch per rate: 1 point each, with that much weighted use."""
    out = []
    for r in rates:
        t += H
        pct += 1
        out.append(s(t, pct, resets=resets, use={model: float(r)}))
    return out, t, pct


def test_work_per_point_well_below_the_models_baseline_holds(home):
    old_reset = NOW - 4 * DAY
    base, _t, _p = _stretches(old_reset - 6 * DAY, 0, [20, 20, 20, 20], resets=old_reset)
    first = [s(NOW - 10 * H, 30)]
    recent, _t, _p = _stretches(NOW - 10 * H, 30, [8, 8, 8])
    put(home, base + first + recent)
    h = LM.hold(now=NOW, margin=0, rate=2)
    assert h["hold"] and "baseline" in h["reasons"][0] and OPUS in h["reasons"][0]


def test_a_rate_near_the_baseline_or_too_little_history_does_not_hold(home):
    old_reset = NOW - 4 * DAY
    base, _t, _p = _stretches(old_reset - 6 * DAY, 0, [20, 20, 20, 20], resets=old_reset)
    recent, _t, _p = _stretches(NOW - 10 * H, 30, [15, 15, 15])
    put(home, base + [s(NOW - 10 * H, 30)] + recent)
    assert not LM.hold(now=NOW, margin=0, rate=2)["hold"]
    put(home, [s(NOW - 10 * H, 30)] + _stretches(NOW - 10 * H, 30, [1, 1, 1])[0])   # no baseline at all
    assert not LM.hold(now=NOW, margin=0, rate=2)["hold"]


# ---- the scheduler -------------------------------------------------------------------------------
def item(n, ready=True, labels=(), urgent=False):
    return {"number": n, "title": "item %d" % n, "state": "open", "ready": ready, "waiting": [], "touches": [],
            "claimed_by": None, "stale": False, "blockers": [], "urgent": urgent}


def plan(items):
    return {"repo": "o/r", "plan": "demo", "autonomy": "check-ins", "branch": None, "asks": [],
            "milestones": [{"title": "demo: one", "name": "one", "state": "open", "items": items,
                            "rescue_steps": [], "rescue_last": None}]}


def test_decide_holds_non_urgent_ready_items_and_says_why():
    hold = {"hold": True, "reasons": ["7-day window 70% used, 57% of it gone"]}
    d = PL.decide(plan([item(1), item(2, urgent=True)]), cap=3, hold=hold)
    assert [x["number"] for x in d["start"]] == [2]
    held = [w for w in d["waiting"] if w["item"] == 1][0]
    assert "limit" in held["why"][0] and "7-day window 70% used" in held["why"][0]
    lines = "\n".join(PL.board_lines(plan([item(1)]), 3, hold=hold))
    assert "waits: #1" in lines and "7-day window 70% used" in lines


def test_decide_without_a_hold_starts_as_before():
    d = PL.decide(plan([item(1), item(2)]), cap=3, hold={"hold": False, "reasons": []})
    assert [x["number"] for x in d["start"]] == [1, 2]


@pytest.fixture
def D():
    spec = importlib.util.spec_from_file_location("dispatch_limit_hold_under_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_plan_tick_holds_then_releases_and_never_stops_anything(D, home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN", "10")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_HOLD_RATE", "0")
    started, stopped = [], []
    monkeypatch.setattr(D, "plan_spawn", lambda project, p, it, **kw: started.append(it["number"]) or "started")
    monkeypatch.setattr(D, "plan_check", lambda *a, **kw: "checked")
    monkeypatch.setattr(D.subprocess, "run", lambda *a, **kw: stopped.append(a) or None)
    monkeypatch.setattr(D.time, "time", lambda: NOW)
    put(home, [s(NOW - 60, 70)])
    rows = D.plan_tick(Path("."), plan([item(1)]))
    assert started == [] and any("held" in r and "7-day" in r for r in rows)
    put(home, [s(NOW - 60, 70), s(NOW - 30, 60, resets=NOW + 4 * DAY)])     # a new window: 3 days gone, 60%
    put(home, [s(NOW - 30, 50)])                                            # caught up: 50% used, 57% gone
    rows = D.plan_tick(Path("."), plan([item(1)]))
    assert started == [1] and stopped == []


def test_the_settings_have_defaults_and_validate(D, monkeypatch):
    for k in ("GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN", "GNOMONKIT_DISPATCH_LIMIT_HOLD_RATE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(D.R, "_profile_table", lambda: {})
    assert D.R.setting("limit_hold_margin") == 10 and D.R.setting("limit_hold_rate") == 2
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN", "-3")
    assert D.R.setting("limit_hold_margin") == 10
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN", "0")
    assert D.R.setting("limit_hold_margin") == 0
