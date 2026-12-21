"""Running a command with administrator rights through one UAC prompt (gnomonkit_cmds/_common.run_elevated),
and the two owner commands that use it: `ramwatch install` and `mcp login-task` over an admin-owned task.

The UAC prompt itself can't be tested; everything around it is. The launch line is run for real on Windows
with the elevation verb left out, which is what found the failure: Windows PowerShell 5.1 joined an
-ArgumentList array with bare spaces, so a task name holding spaces reached schtasks as several words."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import mcp as M  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402

SPACED = ["/Create", "/F", "/TN", "Example Task With Spaces", "/XML", os.path.join("C:" + os.sep, "a b", "t.xml")]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


class Result:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_the_launch_passes_one_quoted_string_not_an_array():
    cmd = C.elevated_launch(SPACED, "out.txt")
    assert cmd[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-Command"]
    ps = cmd[4]
    assert "-ArgumentList '" in ps and "@(" not in ps and "-Verb RunAs" in ps
    assert '\\"Example Task With Spaces\\"' not in ps and '"Example Task With Spaces"' in ps


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"), reason="Windows PowerShell only")
def test_every_argument_arrives_whole_through_start_process(tmp_path):
    out = tmp_path / "said.txt"
    echo = [sys.executable, "-I", "-c", "import sys; print(repr(sys.argv[1:]))", *SPACED]
    r = subprocess.run(C.elevated_launch(echo, str(out), verb=""), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert out.read_text(encoding="utf-8").strip() == repr(SPACED)


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"), reason="Windows PowerShell only")
def test_the_child_exit_code_and_output_come_back(tmp_path):
    out = tmp_path / "said.txt"
    fail = [sys.executable, "-I", "-c", "import sys; sys.stderr.write('ERROR: synthetic'); sys.exit(3)"]
    r = subprocess.run(C.elevated_launch(fail, str(out), verb=""), capture_output=True, text=True, timeout=60)
    assert r.returncode == 3 and out.read_text(encoding="utf-8") == "ERROR: synthetic"


def test_a_declined_prompt_is_a_failure_with_a_reason(monkeypatch):
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    rc, text = C.run_elevated(["schtasks", "/Query"], run=lambda *a, **k: Result(1))   # helper never ran
    assert rc == 1 and "declined" in text


def test_already_elevated_runs_directly(monkeypatch):
    monkeypatch.setattr(C, "is_elevated", lambda: True)
    seen = []

    def run(args, **kw):
        seen.append(args)
        return Result(0, "SUCCESS")
    assert C.run_elevated(["schtasks", "/Query"], run=run) == (0, "SUCCESS") and seen == [["schtasks", "/Query"]]


# ---- ramwatch install ------------------------------------------------------------------------------------
def _fake_elevation(said: str, rc: int, calls: list):
    """A `run` that plays powershell: it writes `said` to the helper's output file and exits `rc`."""
    def run(args, **kw):
        calls.append(args)
        if args[0] == "powershell":
            line = args[4].split("-ArgumentList '", 1)[1].rsplit("' -Verb", 1)[0].replace("''", "'")
            out = [a for a in _split(line) if a.endswith(".txt")][0]
            Path(out).write_text(said, encoding="utf-8")
            return Result(rc)
        if args[:2] == ["schtasks", "/Query"]:
            return Result(0 if rc == 0 else 1)
        return Result(0)
    return run


def _split(line: str) -> list:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        f = ctypes.windll.shell32.CommandLineToArgvW
        f.restype = ctypes.POINTER(wintypes.LPWSTR)
        n = ctypes.c_int()
        p = f("x " + line, ctypes.byref(n))
        return [p[i] for i in range(1, n.value)]
    import shlex
    return shlex.split(line)


@pytest.mark.skipif(os.name != "nt", reason="Windows only: faking os.name breaks ctypes elsewhere")
def test_ramwatch_install_shows_what_schtasks_said(monkeypatch, capsys):
    monkeypatch.setattr(W.os, "name", "nt")
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    calls = []
    assert W.install(remove=False, run=_fake_elevation("ERROR: synthetic refusal.", 1, calls)) == 1
    out = capsys.readouterr().out
    assert "schtasks said: ERROR: synthetic refusal." in out and "not registered" in out


@pytest.mark.skipif(os.name != "nt", reason="Windows only: faking os.name breaks ctypes elsewhere")
def test_ramwatch_install_passes_the_task_name_whole(monkeypatch, capsys):
    monkeypatch.setattr(W.os, "name", "nt")
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    calls = []
    assert W.install(remove=False, run=_fake_elevation("SUCCESS", 0, calls)) == 0
    line = calls[0][4].split("-ArgumentList '", 1)[1].rsplit("' -Verb", 1)[0].replace("''", "'")
    argv = _split(line)
    assert argv[argv.index("/TN") + 1] == W.TASK_NAME and " " in W.TASK_NAME
    assert "Registered" in capsys.readouterr().out


# ---- mcp login-task over a task Administrators own ------------------------------------------------------
def test_login_task_replaces_an_admin_owned_task_through_one_prompt(monkeypatch, capsys):
    if os.name != "nt":
        pytest.skip("Windows only")
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    calls, creates = [], []

    def run(args, **kw):
        calls.append(args)
        if args[0] == "powershell":                          # the elevated delete
            line = args[4].split("-ArgumentList '", 1)[1].rsplit("' -Verb", 1)[0].replace("''", "'")
            argv = _split(line)
            assert argv[argv.index("/TN") + 1] == "Gnomonkit MCP fake"
            Path([a for a in argv if a.endswith(".txt")][0]).write_text("SUCCESS: deleted", encoding="utf-8")
            return Result(0)
        if args[:2] == ["schtasks", "/Query"]:
            return Result(0)                                 # the old task exists
        if args[:2] == ["schtasks", "/Create"]:
            creates.append(args)
            return Result(1, "", "ERROR: Access is denied.") if len(creates) == 1 else Result(0, "SUCCESS")
        return Result(0)

    assert M.login_task("fake", False, run=run) == 0
    out = capsys.readouterr().out
    assert len(creates) == 2 and any(c[0] == "powershell" for c in calls)
    assert "Administrator terminal" in out and "no time limit" in out


def test_login_task_declined_prompt_changes_nothing_and_says_how(monkeypatch, capsys):
    if os.name != "nt":
        pytest.skip("Windows only")
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    creates = []

    def run(args, **kw):
        if args[0] == "powershell":
            return Result(1)                                 # prompt declined: the helper never ran
        if args[:2] == ["schtasks", "/Query"]:
            return Result(0)
        if args[:2] == ["schtasks", "/Create"]:
            creates.append(args)
            return Result(1, "", "ERROR: Access is denied.")
        return Result(0)

    assert M.login_task("fake", False, run=run) == 1
    out = capsys.readouterr().out
    assert len(creates) == 1 and "Nothing was changed" in out and "schtasks /Delete" in out


def test_login_task_failure_without_an_existing_task_does_not_prompt(monkeypatch, capsys):
    if os.name != "nt":
        pytest.skip("Windows only")
    monkeypatch.setattr(C, "require_tty", lambda *a, **k: None)
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    calls = []

    def run(args, **kw):
        calls.append(args)
        if args[:2] == ["schtasks", "/Query"]:
            return Result(1)
        return Result(1, "", "ERROR: synthetic.")

    assert M.login_task("fake", False, run=run) == 1
    assert not any(c[0] == "powershell" for c in calls)
