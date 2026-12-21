"""No test, and nothing running from a temporary Gnomonkit home, may register, change or remove a real scheduled
task, systemd unit or launchd agent (#815); and the health check names a timer task whose script is missing or
outside the Gnomonkit home. Synthetic data only; nothing here reaches a real scheduler."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

IJ = Path(__file__).resolve().parent.parent / "plugins" / "interjector"
sys.path.insert(0, str(IJ))
sys.path.insert(0, str(IJ / "hooks"))

from interjector import health as HL  # noqa: E402

DISPATCH = IJ / "skills" / "session-dispatch" / "dispatch.py"


@pytest.fixture
def D(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("dispatch_scheduler_guard_test", DISPATCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    calls = []

    def boom(*a, **k):
        calls.append(a)
        raise AssertionError("a scheduler command was run")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(mod, "_run_quiet", lambda cmd: calls.append(cmd) or (0, ""))
    mod.calls = calls
    return mod


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_a_test_run_cannot_register_the_health_timer(D, tmp_path, capsys, platform):
    """Known positive: under pytest the real install is refused, writes nothing and runs nothing."""
    assert D.install_health_timer(dry_run=False, platform=platform) == 1
    assert "a test run may not change the real scheduler" in capsys.readouterr().err
    assert D.calls == [] and not (tmp_path / "gk").exists()


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_test_run_cannot_register_or_remove_revive_or_the_other_timers(D, tmp_path, capsys, platform):
    assert D.install_revive(False, platform=platform) == 1
    assert D.install_revive(False, remove=True, platform=platform) == 1
    assert D.install_limit_resume(False, platform=platform) == 1
    assert D.install_timer(D.UW.TIMER, D.UW.EVERY_MINUTES, False, remove=True, platform=platform) == 1
    assert D.calls == [] and not (tmp_path / "gk").exists()
    assert capsys.readouterr().err.count("was not changed") == 4


def test_a_dry_run_is_still_allowed(D, capsys):
    assert D.install_health_timer(dry_run=True, platform="win32") == 0
    assert "dry run" in capsys.readouterr().out


def test_a_temporary_home_is_refused_even_outside_a_test_run(D, monkeypatch, tmp_path, capsys):
    """A route to the real scheduler: a child process whose home is a temporary folder."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("GK_UNDER_TEST", raising=False)
    assert "inside the temporary folder" in D.scheduler_refusal()
    assert D.install_health_timer(dry_run=False, platform="win32") == 1
    assert D.calls == [] and not (tmp_path / "gk").exists()


def test_a_home_outside_the_temporary_folder_is_allowed(D, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("GK_UNDER_TEST", raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(Path.home() / ".gnomonkit-guard-check"))
    assert D.scheduler_refusal() == ""


def test_the_poll_does_not_register_the_timer_from_a_temporary_home(D, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("GK_UNDER_TEST", raising=False)
    monkeypatch.delenv("GNOMONKIT_DISPATCH_HEALTH_TIMER", raising=False)
    D.ensure_health_timer()
    assert D.calls == []


# ---- the health check names a task that points at the wrong script -----------------------------------------------
def test_a_task_whose_script_is_missing_or_outside_the_home_is_a_finding(tmp_path):
    home = tmp_path / "gk"
    (home / "dispatch").mkdir(parents=True)
    good = home / "dispatch" / "health_check_timer.py"
    good.write_text("", encoding="utf-8")
    stray = tmp_path / "other" / "health_check_timer.py"
    stray.parent.mkdir()
    stray.write_text("", encoding="utf-8")
    gone = home / "dispatch" / "limit_resume_timer.py"
    targets = [("Task A", "health-check", str(good)), ("Task B", "health-check", str(stray)),
               ("Task C", "limit-resume", str(gone)), ("Task D", "usage-watch", "")]
    out = HL.evaluate([], 1000.0, task_targets=targets, home=home)
    found = {f["id"]: f["text"] for f in out["findings"] if f["kind"] == "task-target"}
    assert sorted(found) == ["task-target|Task B", "task-target|Task C", "task-target|Task D"]
    assert "is outside the Gnomonkit home" in found["task-target|Task B"]
    assert "does not exist" in found["task-target|Task C"] and "limit-resume --install" in found["task-target|Task C"]
    assert "no script" in found["task-target|Task D"]


def test_the_script_is_read_from_the_task_definition():
    xml = ("<Task><Actions><Exec><Command>C:\\Py\\pythonw.exe</Command>"
           "<Arguments>\"C:\\gk-demo\\dispatch\\health_check_timer.py\"</Arguments></Exec></Actions></Task>")
    assert HL.task_script(xml) == "C:\\gk-demo\\dispatch\\health_check_timer.py"
    assert HL.task_script("<Task/>") == ""


def test_registered_targets_reads_only_and_skips_unregistered_tasks(monkeypatch):
    monkeypatch.setattr(HL.os, "name", "nt")
    seen = []

    def fake(cmd, **k):
        seen.append(cmd)
        ok = HL.TASK_NAME in cmd
        return subprocess.CompletedProcess(cmd, 0 if ok else 1,
                                           "<Arguments>\"/x/health_check_timer.py\"</Arguments>" if ok else "", "")
    out = HL.registered_targets(run=fake)
    assert out == [(HL.TASK_NAME, "health-check", "/x/health_check_timer.py")]
    assert all(c[:3] == ["schtasks", "/Query", "/TN"] for c in seen) and len(seen) == 4      # health, limit-resume, usage-watch, watcher
