"""The plan reading's writer (gk_planmeter): what the interjector's mod and the status-line step record in
plan-meter.json, and that core's reader (gk_usage.read_meter) reads it back.

Synthetic data only: a made-up GNOMONKIT_HOME under pytest's tmp_path, invented percents and times.
"""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
IJ = ROOT / "plugins" / "interjector"
for p in (str(CORE), str(CORE / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_planmeter as P  # noqa: E402
import gk_usage as U  # noqa: E402
import limit_meter as M  # noqa: E402

NOW = 1_800_000_000.0
RESET_7D = NOW + 3 * 86400
RESET_5H = NOW + 2 * 3600


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_"):
            monkeypatch.delenv(k, raising=False)
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    return gk


def iso(t):
    return P.iso(t)


def lim(kind, pct, resets):
    return {"kind": kind, "percentUsed": pct, "resetsAt": iso(resets)}


def stored(home):
    return json.loads((home / "plan-meter.json").read_text(encoding="utf-8"))


def test_interjector_copy_is_byte_identical():
    a = (CORE / "hooks" / "gk_planmeter.py").read_bytes()
    b = (IJ / "hooks" / "gk_planmeter.py").read_bytes()
    assert a == b, "plugins/interjector/hooks/gk_planmeter.py must be a byte-identical copy of core's"


def test_first_reading_is_written_in_the_spec_format_and_core_reads_it(home):
    out = P.record([lim("seven_day", 41.5, RESET_7D), lim("five_hour", 12, RESET_5H)], at_ms=NOW * 1000, now=NOW)
    assert set(out) == {"seven_day", "five_hour"}
    d = stored(home)
    assert d["v"] == 1 and isinstance(d["at"], int)
    assert [r["kind"] for r in d["limits"]] == ["seven_day", "five_hour"]
    m = U.read_meter(now=NOW)
    assert m["seven_day"]["pct"] == 41.5 and m["five_hour"]["pct"] == 12.0
    assert m["seven_day"]["resets"] == round(RESET_7D / 60) * 60


def test_never_lowered_within_one_window(home):
    P.record([lim("seven_day", 50, RESET_7D)], at_ms=NOW * 1000, now=NOW)
    # a later reading from a session whose last response is older reports less: kept at 50
    P.record([lim("seven_day", 47, RESET_7D + 20)], at_ms=NOW * 1000 + 5000, now=NOW + 5)
    assert U.read_meter(now=NOW + 5)["seven_day"]["pct"] == 50.0
    P.record([lim("seven_day", 52.3, RESET_7D)], at_ms=NOW * 1000 + 9000, now=NOW + 9)
    assert U.read_meter(now=NOW + 9)["seven_day"]["pct"] == 52.3


def test_a_newer_window_replaces_the_old_one_and_an_older_reading_does_not(home):
    P.record([lim("five_hour", 90, RESET_5H)], at_ms=NOW * 1000, now=NOW)
    later = RESET_5H + 5 * 3600
    P.record([lim("five_hour", 3, later)], at_ms=(NOW + 60) * 1000, now=NOW + 60)
    assert U.read_meter(now=NOW + 60)["five_hour"]["pct"] == 3.0
    # an older reading of the previous window, arriving late, does not bring it back
    P.record([lim("five_hour", 95, RESET_5H)], at_ms=(NOW + 30) * 1000, now=NOW + 61)
    assert U.read_meter(now=NOW + 61)["five_hour"]["pct"] == 3.0


def test_each_kind_is_merged_on_its_own(home):
    P.record([lim("seven_day", 40, RESET_7D), lim("five_hour", 10, RESET_5H)], at_ms=NOW * 1000, now=NOW)
    P.record([lim("five_hour", 11, RESET_5H)], at_ms=NOW * 1000 + 1, now=NOW)
    m = U.read_meter(now=NOW)
    assert m["seven_day"]["pct"] == 40.0 and m["five_hour"]["pct"] == 11.0


@pytest.mark.parametrize("bad", [
    None, "x", [], [{"kind": "seven_day"}], [{"kind": "seven_day", "percentUsed": -1, "resetsAt": iso(RESET_7D)}],
    [{"kind": "seven_day", "percentUsed": 5, "resetsAt": "not a time"}],
    [{"kind": "seven_day", "percentUsed": 5, "resetsAt": iso(NOW - 10)}],      # its window already reset
    [{"kind": "", "percentUsed": 5, "resetsAt": iso(RESET_7D)}],
])
def test_unusable_readings_write_nothing(home, bad):
    assert P.record(bad, now=NOW) is None
    assert not (home / "plan-meter.json").exists()


def test_a_broken_file_is_replaced_by_a_good_reading(home):
    home.mkdir(parents=True)
    (home / "plan-meter.json").write_text("{not json", encoding="utf-8")
    P.record([lim("seven_day", 7, RESET_7D)], now=NOW)
    assert U.read_meter(now=NOW)["seven_day"]["pct"] == 7.0


def test_a_held_lock_skips_the_write_and_a_stale_one_is_broken(home, monkeypatch):
    home.mkdir(parents=True)
    lock = home / "plan-meter.json.lock"
    lock.write_text("", encoding="utf-8")
    monkeypatch.setattr(P, "LOCK_WAIT_S", 0.1)
    assert P.record([lim("seven_day", 7, RESET_7D)], now=NOW) is None
    old = time.time() - P.LOCK_STALE_S - 5
    os.utime(lock, (old, old))
    assert P.record([lim("seven_day", 7, RESET_7D)], now=NOW) is not None
    assert not lock.exists()


def test_status_line_payload_is_converted():
    payload = {"rate_limits": {"seven_day": {"used_percentage": 33, "resets_at": RESET_7D},
                               "five_hour": {"used_percentage": 4.5, "resets_at": iso(RESET_5H)}}}
    out = {r["kind"]: r for r in P.from_status_line(payload)}
    assert out["seven_day"]["percentUsed"] == 33 and P.epoch(out["seven_day"]["resetsAt"]) == RESET_7D
    assert P.epoch(out["five_hour"]["resetsAt"]) == RESET_5H
    assert P.from_status_line({}) == [] and P.from_status_line(None) == []


def test_meter_step_writes_the_plan_reading_too(home):
    payload = {"session_id": "s-synthetic", "rate_limits": {"seven_day": {"used_percentage": 21,
                                                                          "resets_at": RESET_7D}}}
    M.record(payload, now=NOW)
    assert U.read_meter(now=NOW)["seven_day"]["pct"] == 21.0


def _run_script(path, stdin, home):
    env = dict(os.environ, GNOMONKIT_HOME=str(home))
    return subprocess.run([sys.executable, str(path)], input=stdin, capture_output=True, text=True, env=env,
                          timeout=60)


def test_the_script_the_mod_runs_records_session_measure_input(home):
    reset = time.time() + 86400
    stdin = json.dumps({"rateLimits": [lim("seven_day", 61.2, reset), {"kind": "spend_limit",
                                                                      "percentUsed": 3}], "at": 1})
    r = _run_script(IJ / "hooks" / "gk_planmeter.py", stdin, home)
    assert r.returncode == 0 and r.stdout == ""
    assert U.read_meter()["seven_day"]["pct"] == 61.2


@pytest.mark.parametrize("stdin", ["", "garbage", "[]", json.dumps({"rateLimits": "no"})])
def test_the_script_exits_0_on_bad_input(home, stdin):
    r = _run_script(IJ / "hooks" / "gk_planmeter.py", stdin, home)
    assert r.returncode == 0 and r.stdout == ""
    assert not (home / "plan-meter.json").exists()


def test_the_mod_is_declared_and_runs_the_shared_writer():
    hooks = json.loads((IJ / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["modules"] == ["./plan_meter.ts"]
    src = (IJ / "hooks" / "plan_meter.ts").read_text(encoding="utf-8")
    assert "'session.measure'" in src and "/hooks/gk_planmeter.py" in src and "$.process.run" in src
    core_hooks = json.loads((CORE / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    assert "modules" not in core_hooks          # Claude Code refuses a hooks module from a plugin named core
