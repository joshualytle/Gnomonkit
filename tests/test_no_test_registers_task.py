"""No test can register, change or remove a real scheduled task, systemd unit or launchd agent (#815).

Three layers, each proved here with a known positive: the conftest trap that fails any such process start in a test,
the marker that every installer in a child process refuses on (it survives the tests' scrub of GNOMONKIT_
variables), and a scan that every installer file carries a refusal. Synthetic data only."""
from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from scheduler_trap import scheduler_change  # noqa: E402

DISPATCH = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
GNOMONKIT = ROOT / "plugins" / "core" / "gnomonkit.py"


def encoded(script: str) -> list:
    return ["powershell.exe", "-NoProfile", "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode()]


@pytest.mark.parametrize("cmd", [
    ["schtasks", "/Create", "/F", "/TN", "Some Task", "/XML", "x.xml"],
    ["C:\\Windows\\System32\\schtasks.exe", "/Delete", "/F", "/TN", "Some Task"],
    encoded("Register-ScheduledTask -TaskName 'Some Task' -Action $a"),
    encoded("Unregister-ScheduledTask -TaskName 'Some Task' -Confirm:$false"),
    ["systemctl", "--user", "enable", "--now", "some.timer"],
    ["launchctl", "bootstrap", "gui/501", "x.plist"],
    ["crontab", "-r"],
])
def test_the_trap_names_every_kind_of_scheduler_change(cmd):
    assert scheduler_change(cmd)


@pytest.mark.parametrize("cmd", [
    ["schtasks", "/Query", "/TN", "Some Task", "/XML"],
    ["systemctl", "--user", "status", "some.timer"],
    ["crontab", "-l"],
    encoded("Get-ScheduledTask -TaskName 'Some Task'"),
    ["git", "status"],
])
def test_the_trap_lets_reads_through(cmd):
    assert scheduler_change(cmd) == ""


def test_a_test_that_starts_a_scheduler_change_fails():
    with pytest.raises(AssertionError, match="real scheduler change"):
        subprocess.run(["schtasks", "/Create", "/TN", "Some Task", "/XML", "x.xml"], capture_output=True)
    with pytest.raises(AssertionError, match="real scheduler change"):
        subprocess.Popen(encoded("Register-ScheduledTask -TaskName 'Some Task'"))


def child_env(tmp_path, **extra) -> dict:
    """What a fixture that scrubs every test marker leaves: no PYTEST_CURRENT_TEST, no GNOMONKIT_ variable."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GNOMONKIT_", "PYTEST_"))}
    env.update(extra)
    return env


@pytest.mark.parametrize("keep_marker", [True, False])
def test_a_child_with_the_test_markers_scrubbed_still_refuses_to_install_the_health_timer(tmp_path, keep_marker):
    """Known positive: only GK_UNDER_TEST (or the temporary home) stands between this child and the real task."""
    home = tmp_path / "gk"
    env = child_env(tmp_path, GNOMONKIT_HOME=str(home))
    if not keep_marker:
        env.pop("GK_UNDER_TEST", None)           # then the home inside the temporary folder is what refuses
    r = subprocess.run([sys.executable, str(DISPATCH), "health-check", "--install"], capture_output=True, text=True,
                       env=env, stdin=subprocess.DEVNULL, timeout=120)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "was not changed" in r.stderr
    assert not list(home.rglob("*_timer.py")), "a launcher was written"


def test_core_installers_refuse_in_a_child_with_the_markers_scrubbed(tmp_path):
    env = child_env(tmp_path, GNOMONKIT_HOME=str(tmp_path / "gk"))
    r = subprocess.run([sys.executable, str(GNOMONKIT), "agent-jobs", "install"], capture_output=True, text=True,
                       env=env, stdin=subprocess.DEVNULL, timeout=120)
    assert r.returncode != 0, r.stdout + r.stderr
    assert "not changed" in (r.stdout + r.stderr)
    assert not list((tmp_path / "gk").rglob("run_due.py"))


def test_core_elevated_runner_refuses_in_a_test():
    sys.path.insert(0, str(ROOT / "plugins" / "core"))
    from gnomonkit_cmds import _common as C
    rc, text = C.run_elevated(["schtasks", "/Delete", "/F", "/TN", "Some Task"])
    assert rc == 1 and "nothing was changed" in text


# Every file that can start a scheduler change names its refusal; a new installer must be added here or it fails.
GUARDED = {
    "plugins/interjector/skills/session-dispatch/dispatch.py": "_refuse_scheduler(",
    "plugins/core/gnomonkit_cmds/agentjobs.py": "scheduler_refusal()",
    "plugins/core/gnomonkit_cmds/mcp.py": "scheduler_refusal()",
    "plugins/core/gnomonkit_cmds/_common.py": "scheduler_refusal()",
    "plugins/portal/scripts/install_portal.py": "GK_UNDER_TEST",
}
EXEMPT_BUILDERS = {            # build scripts or read-only queries; the running is in a guarded file above
    "plugins/interjector/interjector/limitresume.py", "plugins/interjector/interjector/revive.py",
    "plugins/interjector/interjector/health.py", "plugins/core/gnomonkit_cmds/ramwatch.py",
}
MARKERS = ("Register-ScheduledTask", '"/Create"', '"/Delete"', '"systemctl"', '"launchctl"')


def test_every_file_that_can_change_a_scheduler_carries_a_refusal():
    found = set()
    for path in (ROOT / "plugins").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or path.name.startswith("test_"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(m in text for m in MARKERS):
            found.add(rel)
    unknown = found - set(GUARDED) - EXEMPT_BUILDERS
    assert not unknown, "scheduler-changing code without a refusal (add it to GUARDED or EXEMPT_BUILDERS): %s" % sorted(unknown)
    for rel, needle in GUARDED.items():
        assert needle in (ROOT / rel).read_text(encoding="utf-8"), f"{rel} lost its refusal"
