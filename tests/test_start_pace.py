"""Start pacing (hooks/gk_startpace.py): dispatch's gap between starts, the queue's reservation for sessions just
started, the local-model gate's hold during a burst, and a primary's keep-background-commands switch.

Synthetic data only: a temporary home, made-up session names and a fake clock. Nothing waits for real.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "core" / "hooks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import gk_localgate as LG  # noqa: E402
import gk_startpace as SP  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    monkeypatch.setenv("GNOMONKIT_START_PACE", "on")
    monkeypatch.delenv("GNOMONKIT_LOCAL_GATE", raising=False)
    for k in SP.DEFAULTS:
        monkeypatch.delenv("GNOMONKIT_DISPATCH_" + k.upper(), raising=False)
    monkeypatch.setattr(SP, "_profile_value", lambda name: None)
    return str(h)


class Clock:
    def __init__(self, t):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def test_identical_copies():
    a = (ROOT / "plugins" / "core" / "hooks" / "gk_startpace.py").read_bytes()
    b = (ROOT / "plugins" / "interjector" / "hooks" / "gk_startpace.py").read_bytes()
    assert a == b


def test_the_first_start_waits_for_nothing_and_is_logged(home):
    c = Clock(NOW)
    assert SP.pace("proj:main", "primary", home, sleep=c.sleep, clock=c) == 0
    assert [s["name"] for s in SP.starts(home)] == ["proj:main"] and c.slept == []


def test_a_second_start_waits_out_the_gap(home):
    c = Clock(NOW)
    SP.pace("a", "sub", home, sleep=c.sleep, clock=c)
    c.t += 10
    said = []
    assert SP.pace("b", "sub", home, sleep=c.sleep, clock=c, say=said.append) == 35
    assert c.slept == [35] and "waits 35 s" in said[0]
    assert SP.starts(home)[-1]["time"] == NOW + 45


def test_ten_starts_spread_over_the_gap(home):
    c = Clock(NOW)
    for i in range(10):
        SP.pace("s%d" % i, "sub", home, sleep=c.sleep, clock=c)
    assert c.t - NOW == 9 * 45


def test_gap_zero_turns_the_wait_off(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_START_GAP_SECONDS", "0")
    c = Clock(NOW)
    SP.pace("a", "sub", home, sleep=c.sleep, clock=c)
    assert SP.pace("b", "sub", home, sleep=c.sleep, clock=c) == 0


def test_a_bad_or_huge_setting_falls_back_or_is_capped(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_START_GAP_SECONDS", "soon")
    assert SP.setting("start_gap_seconds") == 45
    monkeypatch.setenv("GNOMONKIT_DISPATCH_START_GAP_SECONDS", "-3")
    assert SP.setting("start_gap_seconds") == 45
    monkeypatch.setenv("GNOMONKIT_DISPATCH_START_GAP_SECONDS", "99999")
    assert SP.setting("start_gap_seconds") == 600


def test_the_profile_table_is_read(home, monkeypatch):
    monkeypatch.setattr(SP, "_profile_value", lambda name: 5 if name == "start_burst_count" else None)
    assert SP.setting("start_burst_count") == 5


def test_off_waits_and_records_nothing(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_START_PACE", "off")
    SP.pace("a", "sub", home, sleep=lambda s: None, clock=lambda: NOW)
    assert SP.starts(home) == [] and SP.reserved(home, NOW) == 0 and SP.burst(home, NOW) == ""


def test_the_log_is_cut_back(home):
    for i in range(int(SP.KEEP * 1.25) + 2):
        SP.record("s", "sub", home, NOW + i)
    assert len(SP.starts(home)) <= SP.KEEP + 1


def test_an_unreadable_log_is_no_starts(home):
    os.makedirs(os.path.dirname(SP.log_path(home)), exist_ok=True)
    Path(SP.log_path(home)).write_text("not json\n{\"time\": \"x\"}\n")
    assert SP.starts(home) == [] and SP.wait_needed(home, NOW) == 0


# ---- the reservation and the burst ----------------------------------------------------------------------
def test_recent_starts_reserve_memory_and_old_ones_do_not(home):
    SP.record("old", "sub", home, NOW - 11 * 60)
    for i in range(3):
        SP.record("s%d" % i, "sub", home, NOW - 60 * i)
    assert SP.reserved(home, NOW) == 3 * GB


def test_a_burst_needs_the_count_within_the_window(home):
    SP.record("a", "sub", home, NOW - 60)
    SP.record("b", "sub", home, NOW - 30)
    assert SP.burst(home, NOW) == ""
    SP.record("c", "sub", home, NOW)
    assert SP.burst(home, NOW).startswith("3 sessions started in the last 10 minutes")


def test_the_local_gate_holds_a_model_call_during_a_burst(home):
    for i in range(3):
        SP.record("s%d" % i, "sub", home, NOW - i)
    ok, line = LG.allowed(home, NOW, what="the local judge")
    assert not ok and "the local judge waits until they settle" in line
    assert "waits until they settle" in LG.skipped(home, NOW)


def test_the_local_gate_lets_a_call_through_without_a_burst(home):
    SP.record("a", "sub", home, NOW)
    assert LG.allowed(home, NOW) == (True, "") and LG.skipped(home, NOW) is None


# ---- the queue ------------------------------------------------------------------------------------------
def test_the_queue_counts_sessions_just_started(home, monkeypatch):
    from gnomonkit_cmds import jobqueue as Q
    for i in range(4):
        SP.record("s%d" % i, "sub", home, NOW - i)
    assert Q.start_reserve(NOW) == 4 * GB


# ---- dispatch -------------------------------------------------------------------------------------------
def _dispatch():
    """This worktree's dispatch.py under its own module name: another test may have put a different `dispatch`
    in sys.modules first."""
    import importlib.util
    name = "dispatch_start_pace_under_test"
    if name not in sys.modules:
        script = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
        spec = importlib.util.spec_from_file_location(name, script)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


def test_a_primary_keeps_its_background_commands_and_a_sub_does_not(monkeypatch):
    D = _dispatch()
    monkeypatch.delenv("GNOMONKIT_DISPATCH_PRIMARY_KEEPS_BACKGROUND_COMMANDS", raising=False)
    assert D.keep_bg_env("primary") == {"CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP": "1"}
    assert D.keep_bg_env("sub") == {} and D.keep_bg_env(None) == {}
    monkeypatch.setenv("GNOMONKIT_DISPATCH_PRIMARY_KEEPS_BACKGROUND_COMMANDS", "off")
    assert D.keep_bg_env("primary") == {}


def test_dispatch_pacing_never_fails_a_start(monkeypatch):
    D = _dispatch()

    def boom(*a, **k):
        raise OSError("synthetic")
    monkeypatch.setattr(SP, "pace", boom)
    assert D.pace_start("x", "sub") == 0.0
