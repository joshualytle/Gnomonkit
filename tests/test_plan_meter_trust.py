"""The plan meter after a plan change mid-window, and readings it can't trust.

A bigger plan keeps the 7-day window's reset time and lowers its percent for good. The writer used to hold
the highest percent seen in a window, so the meter stayed at the old plan's figure until the reset. It now
takes the lower figure once lower readings keep coming with none agreeing with the old one, and marks a
reading untrusted while readings disagree or while its percent stays frozen across hours of use. An
untrusted reading sends no warning or stop and holds no job; the usage watch asks the orchestrator instead.

Synthetic data only: a made-up GNOMONKIT_HOME and project folders under pytest's tmp_path, invented
percents and times, session entries built here.
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE / "hooks"), str(IJ), str(IJ / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_planmeter as P  # noqa: E402
import gk_usage as U  # noqa: E402
from interjector import limitresume as LR  # noqa: E402
from interjector import startpass as SP  # noqa: E402
from interjector import stopenforce as SE  # noqa: E402
from interjector import usagewatch as UW  # noqa: E402

NOW = 1_800_000_000.0
RESET = NOW + 3 * 86400
MIN = 60.0


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_") or k in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"):
            monkeypatch.delenv(k, raising=False)
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    return gk


def rec(pct, t, reset=RESET, kind="seven_day"):
    """One reading, as a status line or the mod hands it in at time t."""
    P.record([{"kind": kind, "percentUsed": pct, "resetsAt": P.iso(reset)}], at_ms=t * 1000, now=t)


def held(t):
    return P.load(now=t)["seven_day"]


def seven(t):
    return U.read_meter(now=t)["seven_day"]


def frozen(pct=99):
    """The same percent every minute (heavy use) for longer than FROZEN_S; the time after the last one."""
    t = NOW
    while t < NOW + P.FROZEN_S + 10 * MIN:
        rec(pct, t)
        t += MIN
    return t


# ---- the plan change ---------------------------------------------------------------------------
def test_a_plan_change_mid_window_brings_the_meter_down_to_the_new_plans_figure():
    for i in range(10):                                   # the old plan: climbing to 99
        rec(90 + i, NOW + i * 5 * MIN)
    t0 = NOW + 60 * MIN
    assert held(t0)["percentUsed"] == 99.0 and not seven(t0)["untrusted"]
    # The plan is upgraded: same reset time, the percent is now about a fifth of what it was.
    rec(20, t0)
    assert held(t0)["percentUsed"] == 99.0               # one lower reading alone does not lower it ...
    assert "20%" in seven(t0)["untrusted"]               # ... but the reading is no longer trusted
    for m in range(2, 20, 2):
        rec(20 + m / 20, t0 + m * MIN)
        assert held(t0 + m * MIN)["percentUsed"] == 99.0
    rec(21, t0 + P.DROP_CONFIRM_S)                        # lower for DROP_CONFIRM_S with nothing agreeing
    r = seven(t0 + P.DROP_CONFIRM_S)
    assert r["pct"] == 21.0 and r["untrusted"] == ""     # within a point of what the plan's page shows
    assert held(t0 + P.DROP_CONFIRM_S)["dropped"]["from"] == 99.0


def test_a_session_still_showing_the_old_plan_does_not_bring_it_back():
    rec(99, NOW)
    for m in range(0, 25, 5):
        rec(20, NOW + MIN + m * MIN)
    assert held(NOW + 30 * MIN)["percentUsed"] == 20.0
    rec(99, NOW + 31 * MIN)                               # an old response from before the change
    assert seven(NOW + 31 * MIN)["pct"] == 20.0 and seven(NOW + 31 * MIN)["untrusted"]
    rec(96.5, NOW + 32 * MIN)                             # any figure from the old plan's climb, not only 99
    assert seven(NOW + 32 * MIN)["pct"] == 20.0
    rec(22, NOW + 40 * MIN)                               # the new plan's figure climbs as usual
    rec(23.5, NOW + 50 * MIN)
    assert seven(NOW + 50 * MIN)["pct"] == 23.5


def test_old_plan_figures_that_keep_coming_alone_are_taken_after_all():
    rec(99, NOW)
    for m in range(0, 25, 5):
        rec(20, NOW + MIN + m * MIN)
    for m in range(30, 55, 5):                            # use elsewhere really did climb back: taken
        rec(95, NOW + m * MIN)
    assert seven(NOW + 55 * MIN)["pct"] == 95.0


def test_an_old_lower_reading_between_agreeing_ones_changes_nothing():
    rec(60, NOW)
    rec(52, NOW + MIN)                                    # a session reporting an older response
    assert "52%" in seven(NOW + MIN)["untrusted"]
    rec(60.2, NOW + 2 * MIN)                              # a live session agrees with the held figure
    r = held(NOW + 2 * MIN)
    assert r["percentUsed"] == 60.2 and "lower" not in r
    assert "52%" in seven(NOW + 2 * MIN)["untrusted"]     # one agreeing reading does not settle the doubt
    t = NOW + 2 * MIN + P.DROP_CONFIRM_S
    rec(60.4, t)                                          # no lower reading for DROP_CONFIRM_S: trusted again
    assert seven(t)["untrusted"] == ""
    for m in range(3, 40, 3):                             # the lower run starts over after each agreement
        rec(52, t + m * MIN)
        rec(60.4, t + m * MIN + 30)
        assert seven(t + m * MIN + 30)["untrusted"]       # and the meter stays untrusted the whole time
    assert held(t + 40 * MIN)["percentUsed"] == 60.4


def test_two_lower_readings_alone_do_not_drop_it():
    rec(60, NOW)
    rec(40, NOW + MIN)
    rec(40, NOW + MIN + P.DROP_CONFIRM_S)                 # one lagging session, twice, 20 minutes apart
    assert held(NOW + MIN + P.DROP_CONFIRM_S)["percentUsed"] == 60.0
    assert seven(NOW + MIN + P.DROP_CONFIRM_S)["untrusted"]


def test_a_small_disagreement_is_still_trusted():
    rec(60, NOW)
    rec(57, NOW + MIN)                                    # under SUSPECT_GAP points: the usual spread
    assert seven(NOW + MIN)["untrusted"] == "" and seven(NOW + MIN)["pct"] == 60.0


def test_a_reading_older_than_one_that_agreed_is_ignored():
    rec(60, NOW + 10 * MIN)
    P.record([{"kind": "seven_day", "percentUsed": 40, "resetsAt": P.iso(RESET)}], at_ms=(NOW + 5 * MIN) * 1000,
             now=NOW + 11 * MIN)
    assert "lower" not in held(NOW + 11 * MIN)


def test_infinite_or_bad_bookkeeping_does_not_break_the_meter(home):
    home.mkdir(parents=True)
    text = ('{"v": 1, "at": 1, "limits": [{"kind": "seven_day", "percentUsed": 50, "resetsAt": "%s", "at": %d, '
            '"active": Infinity, "since": NaN, "lower": "x", "disputed": {"pct": Infinity}}]}'
            % (P.iso(RESET), int(NOW * 1000)))
    (home / "plan-meter.json").write_text(text, encoding="utf-8")
    assert UW.reading(NOW)["untrusted"] == "" and seven(NOW)["untrusted"] == ""
    rec(51, NOW + MIN)
    assert seven(NOW + MIN)["pct"] == 51.0


def test_an_older_file_without_bookkeeping_still_merges(home):
    home.mkdir(parents=True)
    (home / "plan-meter.json").write_text(json.dumps({"v": 1, "at": int(NOW * 1000), "limits": [
        {"kind": "seven_day", "percentUsed": 99.0, "resetsAt": P.iso(RESET), "at": int(NOW * 1000)}]}),
        encoding="utf-8")
    assert seven(NOW)["untrusted"] == ""
    for m in range(0, 25, 5):
        rec(18, NOW + MIN + m * MIN)
    assert seven(NOW + 30 * MIN)["pct"] == 18.0


# ---- the frozen reading ------------------------------------------------------------------------
def test_a_percent_frozen_across_hours_of_use_is_untrusted():
    t = frozen(99)
    r = seven(t)
    assert r["pct"] == 99.0 and "stayed at 99%" in r["untrusted"]
    rec(99.5, t + MIN)                                    # it moves: trusted again
    assert seven(t + MIN)["untrusted"] == ""


def test_a_quiet_window_is_not_frozen():
    for h in range(0, 12):                                # a reading an hour: little use, nothing should move
        rec(40, NOW + h * 3600)
    assert seven(NOW + 12 * 3600)["untrusted"] == ""


def test_a_full_window_is_not_called_frozen():
    assert seven(frozen(100))["untrusted"] == ""


def test_the_five_hour_window_is_never_called_frozen():
    t = NOW
    while t < NOW + P.FROZEN_S + 10 * MIN:
        rec(30, t, reset=NOW + 9 * 3600, kind="five_hour")
        t += MIN
    assert U.read_meter(now=t)["five_hour"]["untrusted"] == ""


# ---- nothing acts on an untrusted reading ------------------------------------------------------
def _alloc(at):
    return U.Alloc("synthetic.toml", "ok", {"version": 1, "ceilings": {"all": at}})


def test_holds_and_stops_ignore_an_untrusted_reading():
    t = frozen(99)
    m = U.read_meter(now=t)
    c = {"all": 90, "projects": []}
    assert U.usage_stop_holds("x", alloc=_alloc(90), meter=m) == ""
    assert U.usage_stop_holds("x", alloc=_alloc(90), meter={"seven_day": dict(m["seven_day"], untrusted="")})
    assert LR.meter_hot(m, 90) is None
    w = UW.reading(t)
    assert w["untrusted"]
    assert SE.stop_for("some-project", w, c, None) is None
    assert SE.stop_for("some-project", dict(w, untrusted=""), c, None)
    f = SP.usage_facts("some-project", None, w, c, m, t)
    assert f["usage.project_at_ceiling"] is False and f["usage.stop_in_force"] is False
    f = SP.usage_facts("some-project", None, dict(w, untrusted=""), c, m, t)
    assert f["usage.project_at_ceiling"] is True and f["usage.stop_in_force"] is True


def _watch_setup(home, tmp_path, names):
    work = tmp_path / "work"
    for name in names:
        (work / name).mkdir(parents=True)
    home.mkdir(parents=True, exist_ok=True)
    (home / "usage-allocation.toml").write_text("version = 1\n[ceilings]\nall = 90\n", encoding="utf-8")
    (home / "usage-orders.json").write_text(json.dumps({"on": True, "project": str(work / names[0])}),
                                            encoding="utf-8")
    entries = [{"id": "s-" + n[0], "sessionId": "s-" + n[0], "cwd": str(work / n), "kind": "background",
                "status": "idle", "name": "primary-" + n, "startedAt": 1} for n in names]
    store = {"s-" + n[0]: {"role": "primary", "project": str(work / n), "sessionId": "s-" + n[0],
                           "name": "primary-" + n} for n in names}
    return entries, store


def test_the_usage_watch_warns_nobody_and_asks_the_orchestrator_once(home, tmp_path):
    entries, store = _watch_setup(home, tmp_path, ["alpha", "beta"])
    t = frozen(99)
    sent = []
    out = UW.run(entries, store, now=t, send=lambda sid, text: sent.append((sid, text)))
    assert [sid for sid, _ in sent] == ["s-a"]                       # the orchestrator's primary only
    assert "can't be trusted" in sent[0][1] and "STOP ORDER" not in sent[0][1]
    assert "UNTRUSTED" in out["summary"]
    UW.run(entries, store, now=t + 60, send=lambda sid, text: sent.append((sid, text)))
    assert len(sent) == 1                                            # once per window
    assert "UNTRUSTED" in UW.board_line(t + 60)
    # The same reading, trusted, would have stopped both projects.
    sent2 = []
    UW.run(entries, store, now=t + 120, send=lambda sid, text: sent2.append((sid, text)),
           meter=dict(UW.reading(t + 120), untrusted=""))
    assert sorted(sid for sid, _ in sent2) == ["s-a", "s-b"] and all("STOP ORDER" in x for _, x in sent2)


def test_an_untrusted_reading_under_every_ceiling_asks_nobody(home, tmp_path):
    entries, store = _watch_setup(home, tmp_path, ["alpha"])
    t = frozen(20)
    sent = []
    out = UW.run(entries, store, now=t, send=lambda sid, text: sent.append((sid, text)))
    assert sent == [] and "UNTRUSTED" in out["summary"]
