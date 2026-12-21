"""Shared test settings.

The owner-queue lookup (`dispatch list`, `board`) asks GitHub through `gh` about every repository the
sessions in view work in. No test may reach the real GitHub, so it is off everywhere; the tests that
exercise it turn it on against a fake `gh` (tests/fake_gh.py) with `monkeypatch.setenv`.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import ci_shard  # noqa: E402


def pytest_collection_modifyitems(config, items):
    """GNOMONKIT_TEST_SHARD=i/N keeps only this shard's tests (scripts/ci_shard.py); CI runs one job per shard."""
    spec = os.environ.get("GNOMONKIT_TEST_SHARD")
    if not spec:
        return
    index, total = ci_shard.parse(spec)
    keep = [i for i in items if ci_shard.shard_of(i.nodeid, total) == index]
    config.hook.pytest_deselected(items=[i for i in items if i not in keep])
    items[:] = keep


@pytest.fixture(autouse=True)
def _owner_queue_off(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_OWNER_QUEUE", "off")


@pytest.fixture(autouse=True)
def _gh_pace_off(monkeypatch):
    """No test spends this machine's shared GitHub pace (gk_ghpace): it is off unless a test turns it on with a
    GNOMONKIT_HOME of its own."""
    monkeypatch.setenv("GNOMONKIT_GH_PACE", "off")


@pytest.fixture(autouse=True)
def _game_probe_off(monkeypatch):
    """No test reads this machine's desktop for game mode (the foreground window, the launcher, the process
    list); child processes inherit it. Game-mode tests pass a fake probe (tests/test_game_mode.py)."""
    monkeypatch.setenv("GNOMONKIT_GAME_PROBE", "off")


@pytest.fixture(autouse=True)
def _local_gate_off(monkeypatch):
    """No test reads this machine's real game-mode state through the local-model gate (gk_localgate); its own tests
    turn it back on with a GNOMONKIT_HOME of their own."""
    monkeypatch.setenv("GNOMONKIT_LOCAL_GATE", "off")


@pytest.fixture(autouse=True)
def _hidden_desktop_off(monkeypatch):
    """No test creates, opens or starts anything on a desktop: the queue's hidden desktop is off (child processes
    inherit it). tests/test_hidden_desktop.py passes a fake Win32 seam instead."""
    monkeypatch.setenv("GNOMONKIT_HIDDEN_DESKTOP", "off")


@pytest.fixture(autouse=True)
def _health_timer_off(monkeypatch):
    """No test registers this machine's health-check timer: `dispatch.py poll` installs it on its first run, and a
    test's poll would point the real scheduled task at the test's temporary folder. A test that checks the
    install turns it back on and fakes the installer."""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_HEALTH_TIMER", "off")


@pytest.fixture(autouse=True)
def _limit_hold_off(monkeypatch):
    """No test reads this machine's limit meter: plan tick's limit-aware hold is off unless a test turns it on."""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_HOLD_MARGIN", "0")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_LIMIT_HOLD_RATE", "0")


@pytest.fixture(autouse=True)
def _start_pace_off(monkeypatch):
    """No test waits between starts or writes this machine's start log (hooks/gk_startpace.py); a test of the pacing
    turns it back on against a temporary home."""
    monkeypatch.setenv("GNOMONKIT_START_PACE", "off")


@pytest.fixture(autouse=True)
def _plan_refresh_off(monkeypatch):
    """No test's health pass writes this machine's plan status file (hooks/gk_planstatus.py): the daily refresh is
    off unless a test turns it back on with a GNOMONKIT_HOME of its own."""
    monkeypatch.setenv("GNOMONKIT_PLAN_REFRESH", "off")


SHIM = str(__import__("pathlib").Path(__file__).resolve().parent / "gkshim")


def pytest_configure(config):
    config.addinivalue_line("markers", "real_caller: uses gk_grants' real process-ancestry caller, not the "
                                       "environment identity the other tests assume (tests/gkshim)")


@pytest.fixture(autouse=True)
def _environment_identity(request, monkeypatch):
    """gk_grants.who() answers from process ancestry, which a test process has no session in. Unless a test is
    marked `real_caller`, who() answers from CLAUDE_CODE_SESSION_ID as the tests always set it (tests/gkshim),
    in this process and, through the sitecustomize shim, in child processes too. The cache is cleared around
    every test."""
    import os
    import sys
    sys.path.insert(0, SHIM)
    try:
        import emulate
    finally:
        sys.path.remove(SHIM)
    for var in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "CLAUDECODE"):     # the machine running the tests may itself be a session
        monkeypatch.delenv(var, raising=False)
    real = request.node.get_closest_marker("real_caller") is not None
    hooks = str(__import__("pathlib").Path(__file__).resolve().parents[1] / "plugins" / "core" / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import gk_grants  # noqa: F401 - loaded now, so the patch below reaches the module a command imports later
    mods = [m for n, m in list(sys.modules.items()) if n == "gk_grants" or n.endswith(".gk_grants")]
    for g in mods:
        if hasattr(g, "forget_caller"):
            g.forget_caller()
        if not real and hasattr(g, "board_proven") and not getattr(g, "_gk_emulated", False):
            monkeypatch.setattr(g, "who", emulate.emulated_who(g), raising=False)
    if not real:
        monkeypatch.setenv("GKTEST_SHIM", "1")
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [SHIM, os.environ.get("PYTHONPATH", "")])))
    yield
    for g in mods:
        if hasattr(g, "forget_caller"):
            g.forget_caller()


@pytest.fixture(autouse=True)
def _block_log_isolated(monkeypatch, tmp_path):
    """No test writes to this machine's guard-block log, whose repeated refusals `dispatch list` reports."""
    monkeypatch.setenv("GNOMONKIT_BLOCK_LOG", str(tmp_path / "guard-blocks.jsonl"))
    monkeypatch.setenv("GNOMONKIT_CI_JUSTIFICATION_LOG", str(tmp_path / "ci-justifications.jsonl"))


# A marker no fixture scrubs (the tests clear every GNOMONKIT_ variable): child processes inherit it, and every
# scheduler installer refuses while it is set (#815).
os.environ["GK_UNDER_TEST"] = "1"


@pytest.fixture(autouse=True)
def _no_real_scheduler(monkeypatch):
    """No test process starts a command that registers, changes or removes a real scheduled task, systemd unit,
    launchd agent or cron entry (#815): the start fails, whatever else the test faked. A test that fakes the
    runner never reaches it."""
    import subprocess
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from scheduler_trap import scheduler_change
    real_init = subprocess.Popen.__init__

    def guarded(self, args, *a, **k):
        why = scheduler_change(args)
        if why:
            raise AssertionError("a test started a real scheduler change (%s); fake the runner (#815)" % why)
        return real_init(self, args, *a, **k)
    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)
