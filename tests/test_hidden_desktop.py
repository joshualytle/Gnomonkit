"""The agents' hidden desktop: queued jobs open their windows where the user never sees them.

Covers placement and the route (gnomonkit_cmds/_hiddendesk.py), the queue's use of it (jobqueue.py: game mode,
verify-or-hold, the window-job variable, `queue desktop`), the launch table (_gamemode.py) and the guard.

Every Win32 call goes through a fake seam (FakeApi): no test creates a desktop, a window or a process, and the
suite runs with GNOMONKIT_HIDDEN_DESKTOP=off (conftest). Commands and names are made up.
"""
import json
import os
import sys
import types
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, CORE / "hooks"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _gamemode as G  # noqa: E402
from gnomonkit_cmds import _hiddendesk as H  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402
import game_guard  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
PLAYING = {"on": True, "source": "manual", "total": 64 * GB}
OFF = {"on": False}
DESK_OK = {"mode": "all", "platform": "windows", "route": "desktop", "why": ""}
DESK_WINDOW_ONLY = dict(DESK_OK, mode="window")
DESK_FAILED = {"mode": "all", "platform": "windows", "route": None, "why": "it could not be created (denied)"}
XVFB = {"mode": "all", "platform": "linux", "route": "xvfb", "why": ""}
NO_XVFB = {"mode": "all", "platform": "linux", "route": None, "why": "no virtual display: xvfb-run is not installed"}
MAC = {"mode": "all", "platform": "macos", "route": None, "why": "no hidden display on macos"}
OFF_MODE = {"mode": "off", "platform": "windows", "route": None, "why": "off"}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


def win_error(code, text="example failure"):
    e = OSError(text)
    e.winerror = code
    return e


class FakeApi:
    """The Win32 seam as a test scripts it. `waits`: what wait() returns each call (None = still running).
    `children`: the job object's other members; `gone`: members that have exited (no longer in the job object);
    `foreign`: process IDs the job object lists at one moment but that are not in it when checked through a
    handle (a reused ID); `user_windows`: visible windows on the user's desktop as (from call, pid, title)."""

    def __init__(self, waits=(0,), opens=True, start_error=None, thread_desk=(), escaped_at=None, children=(),
                 windows=(), gone=(), foreign=(), user_windows=(), wait_error=None, switch_fails=0,
                 helper_error=None, probe_error=None, contain=(True, ""), close_kept=None):
        self.waits, self.opens, self.start_error = list(waits), opens, start_error
        self.probe_error, self.contain, self.close_kept, self.probed = probe_error, contain, close_kept, []
        self.thread_desk, self.escaped_at, self.children = list(thread_desk), escaped_at, set(children)
        self.windows, self.gone, self.foreign = list(windows), set(gone), set(foreign)
        self.user_windows, self.wait_error = list(user_windows), wait_error
        self.switch_fails, self.helper_error = switch_fails, helper_error
        self.started, self.ended, self.closed, self.switched, self.posted = [], [], [], [], []
        self.kept, self.opened, self.helpers, self.ended_owners = [], [], [], []
        self.calls = 0

    def open_desktop(self, name, create=False, access=None):
        self.opened.append(name)
        return ("hdesk", "") if self.opens else (None, "error 5: access is denied")

    def close_desktop(self, h):
        self.closed.append(h)

    def station(self):
        return "WinSta0"

    def start(self, line, cwd, low, desktop, env=None, no_window=False):
        if self.start_error:
            raise self.start_error if isinstance(self.start_error, BaseException) else OSError(self.start_error)
        self.started.append({"line": line, "cwd": cwd, "low": low, "desktop": desktop, "env": env,
                             "no_window": no_window})
        return {"pid": 100, "tid": 7, "handle": "hproc", "job": "hjob"}

    def start_probe(self, line, cwd, low, env=None):
        self.probed.append({"line": line, "cwd": cwd, "low": low, "env": env})
        if self.probe_error:
            raise self.probe_error

    def probe_containment(self):
        return self.contain

    def wait(self, proc, seconds):
        self.calls += 1
        if self.wait_error is not None and self.calls >= 2:
            raise self.wait_error
        return self.waits.pop(0) if self.waits else 0

    def members(self, proc):
        return ({100} | self.children) - self.gone

    def owns(self, proc, pid):
        return pid in self.members(proc) and pid not in self.foreign

    def end(self, proc):
        self.ended.append(sorted(self.members(proc)))

    def user_desktop_windows(self, pids):
        out = [{"hwnd": 20 + i, "pid": pid, "title": title, "visible": True}
               for i, (at, pid, title) in enumerate(self.user_windows) if self.calls >= at]
        if self.escaped_at is not None and self.calls >= self.escaped_at:
            out.append({"hwnd": 9, "pid": max(pids), "title": "Example Window", "visible": True})
        return [w for w in out if w["pid"] in pids]

    def thread_desktop(self, proc):
        return self.thread_desk.pop(0) if self.thread_desk else ""

    def input_desktop(self):
        return "Default"

    def desktop_windows(self, name, pids):
        return [w for w in self.windows if pids is None or w["pid"] in pids]

    def desktop_exists(self, name):
        return self.opens

    def process_names(self):
        return {w["pid"]: "example-app.exe" for w in self.windows}

    def end_window_owners(self, name, pids):
        self.ended_owners.append(set(pids))
        return sorted(pids)

    def close_process(self, proc, keep_rest=True):
        self.closed.append(proc["handle"])
        self.kept.append(keep_rest)
        return self.close_kept if keep_rest else True

    def close_windows(self, name, hwnds):
        self.posted.extend(hwnds)

    def capture_windows(self, name):
        return [{"width": 2, "height": 1, "bgra": bytes([10, 20, 30, 0, 0, 0, 0, 0]), "pid": 100, "title": "a"},
                {"width": 1, "height": 1, "bgra": bytes(4), "pid": 101, "title": "gpu"}]

    def switch_back_later(self, back, after, shown):
        if self.helper_error:
            raise OSError(self.helper_error)
        self.helpers.append((back, after, shown))

    def switch_to(self, name):
        if name != H.DESKTOP and self.switch_fails:
            self.switch_fails -= 1
            raise OSError("cannot switch to desktop %s: error 5" % name)
        self.switched.append(name)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


def quiet():
    return open(os.devnull, "w")


# ---- the safety switch -------------------------------------------------------------------------------------------
def test_the_suite_never_touches_a_real_desktop():
    assert os.environ.get("GNOMONKIT_HIDDEN_DESKTOP") == "off" and H.mode() == "off"
    assert H.route()["route"] is None and not H.wanted()
    assert Q.desk_route({"hidden_desktop": "all"})["mode"] == "off"     # the switch wins over the setting


# ---- placement ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("job, desk, where", [
    ({"window": True, "cmd": ["x"]}, DESK_OK, "hidden"),
    ({"window": False, "cmd": ["x"]}, DESK_OK, "hidden"),             # all: console jobs go there too
    ({"window": False, "cmd": ["x"]}, DESK_WINDOW_ONLY, "plain"),
    ({"window": True, "cmd": ["x"]}, DESK_WINDOW_ONLY, "hidden"),
    ({"window": True, "cmd": ["x"]}, DESK_FAILED, "hold"),
    ({"window": False, "cmd": ["x"]}, DESK_FAILED, "console"),         # all: no console window, kept watched
    ({"window": False, "cmd": ["x"]}, dict(DESK_FAILED, mode="window"), "plain"),
    ({"window": True, "cmd": ["x"]}, dict(DESK_FAILED, mode="window"), "hold"),
    ({"window": True, "cmd": ["x"], "screen": True}, DESK_FAILED, "screen"),   # only --screen reaches it
    ({"window": True, "cmd": ["x"], "screen": True}, DESK_OK, "screen"),
    ({"window": True, "cmd": None}, DESK_OK, "screen"),                # acquire: the queue starts nothing
    ({"window": True, "cmd": ["x"]}, OFF_MODE, "screen"),
    ({"window": True, "cmd": ["x"]}, None, "screen"),
    ({"window": True, "cmd": ["x"]}, XVFB, "xvfb"),
    ({"window": False, "cmd": ["x"]}, XVFB, "plain"),
    ({"window": True, "cmd": ["x"]}, NO_XVFB, "screen"),
    ({"window": True, "cmd": ["x"]}, MAC, "screen"),
])
def test_placement_by_route_and_job(job, desk, where):
    assert H.placement(job, desk)[0] == where


def test_a_platform_with_no_hidden_display_says_so():
    assert "xvfb-run is not installed" in H.placement({"window": True, "cmd": ["x"]}, NO_XVFB)[1]
    assert "no hidden display on macos" in H.placement({"window": True, "cmd": ["x"]}, MAC)[1]
    why = H.placement({"window": True, "cmd": ["x"]}, DESK_FAILED)[1]
    assert "does not start on your screen" in why and "queue desktop reset" in why and "denied" in why


def test_the_route_on_each_platform(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HIDDEN_DESKTOP", "")
    ok = types.SimpleNamespace(probe=lambda name: (True, ""))
    bad = types.SimpleNamespace(probe=lambda name: (False, "error 5"))
    assert H.route("all", api_fn=lambda: ok, osname="nt")["route"] == "desktop"
    r = H.route("all", api_fn=lambda: bad, osname="nt")
    assert r["route"] is None and r["platform"] == "windows" and "error 5" in r["why"]

    def boom():
        raise OSError("no user32")
    assert H.route("window", api_fn=boom, osname="nt")["route"] is None          # a broken probe holds
    assert H.route("all", which=lambda n: "/usr/bin/xvfb-run", osname="posix", plat="linux")["route"] == "xvfb"
    assert H.route("all", which=lambda n: None, osname="posix", plat="linux")["route"] is None
    assert H.route("all", osname="posix", plat="darwin")["platform"] == "macos"
    assert H.route("off", osname="nt")["why"].startswith("the hidden desktop is off")
    H.mark_broken("its main thread opened on desktop 'Default'", now=NOW)
    r = H.route("all", api_fn=lambda: ok, osname="nt")                           # a recorded failure holds
    assert r["route"] is None and "Default" in r["why"]
    assert H.reset_broken() and H.route("all", api_fn=lambda: ok, osname="nt")["route"] == "desktop"


# ---- starting and verifying --------------------------------------------------------------------------------------
def test_a_job_starts_on_the_hidden_desktop_and_is_confirmed_there(tmp_path):
    api = FakeApi(waits=[None, None, 0], thread_desk=["", "GnomonkitAgents"])
    out = types.SimpleNamespace(lines=[], write=lambda s: out.lines.append(s), flush=lambda: None)
    rc = H.run(["example-tool", "--demo"], str(tmp_path), low=True, api=api, out=out, clock=Clock(),
               env={"GNOMONKIT_QUEUE_WINDOW": "1"})
    assert rc == 0
    s = api.started[0]
    assert s["desktop"] == "WinSta0\\GnomonkitAgents" and s["low"] and s["cwd"] == str(tmp_path)
    assert s["env"] == {"GNOMONKIT_QUEUE_WINDOW": "1"} and "example-tool" in s["line"] and not s["no_window"]
    assert any("confirmed" in x for x in out.lines) and api.ended == []
    assert "hdesk" in api.closed and "hproc" in api.closed
    assert api.kept == [True]                    # a daemon it left behind keeps running, as with subprocess


def test_a_shell_line_runs_through_cmd_and_an_argv_keeps_its_arguments_whole():
    assert H.command_line(["echo one && echo two"]).endswith('/c "echo one && echo two"')
    line = H.command_line(["example-tool", "a b", "c"])
    assert line.endswith('"a b" c')


def test_no_desktop_means_no_start():
    api = FakeApi(opens=False)
    with pytest.raises(H.DesktopFailed) as e:
        H.run(["example-tool"], api=api, out=quiet())
    assert api.started == [] and not e.value.ran and "access is denied" in str(e.value)


def test_a_start_failure_that_does_not_happen_off_the_desktop_is_the_desktops_and_nothing_runs_on_screen():
    api = FakeApi(start_error=win_error(5, "access is denied"))
    with pytest.raises(H.DesktopFailed) as e:
        H.run(["example-tool"], api=api, out=quiet(), low=True, env={"GK_EXAMPLE": "1"})
    assert not e.value.ran and e.value.contain and "could not be started" in str(e.value)
    assert "desktop is at fault" in str(e.value) and api.started == []
    # the second try was the suspended probe (it runs nothing), with the job's own command, folder and variables
    assert len(api.probed) == 1 and "example-tool" in api.probed[0]["line"] and api.probed[0]["low"]
    assert api.probed[0]["env"] == {"GK_EXAMPLE": "1"}


@pytest.mark.parametrize("code", [2, 3, 193, 267])
def test_a_missing_program_is_the_jobs_own_failure_and_marks_nothing(code, capsys):
    api = FakeApi(start_error=win_error(code, "the system cannot find the file specified"))
    assert H.run(["no-such-example-program"], api=api, out=sys.stderr) == 127
    assert "could not start no-such-example-program" in capsys.readouterr().err and H.read_broken() is None
    assert api.probed == []                     # a known job error needs no second try


@pytest.mark.parametrize("code, text", [
    (5, "access is denied"),                    # a folder given as the program, a policy or antivirus block
    (87, "the parameter is incorrect"),         # a bad argument, a command line Windows refuses
    (1260, "blocked by group policy"),
    (225, "the file contains a virus"),
    (1455, "the paging file is too small"),
    (8, "not enough memory"),
    (1450, "insufficient system resources"),     # any other code: decided by the second try, not by a list
])
def test_a_start_failure_that_happens_off_the_desktop_too_is_the_jobs_own_and_marks_nothing(code, text, capsys):
    api = FakeApi(start_error=win_error(code, text), probe_error=win_error(code, text))
    assert H.run(["example-tool", "a"], api=api, out=sys.stderr) == 127
    err = capsys.readouterr().err
    assert "could not start example-tool" in err and "without the hidden desktop either" in err
    assert H.read_broken() is None and api.started == [] and len(api.probed) == 1


def test_a_start_failure_on_the_users_desktop_is_the_jobs_own():
    api = FakeApi(start_error=win_error(5, "access is denied"))
    assert H.run(["example-tool"], api=api, out=quiet(), on_screen=True) == 127
    assert H.read_broken() is None and api.probed == []      # no desktop was involved: nothing to compare


def test_a_probe_that_breaks_counts_as_the_jobs_own_failure():
    class Broken(FakeApi):
        def start_probe(self, line, cwd, low, env=None):
            raise RuntimeError("example bug")
    api = Broken(start_error=win_error(5, "access is denied"))
    assert H.run(["example-tool"], api=api, out=quiet()) == 127 and H.read_broken() is None


def test_a_daemon_that_cannot_be_kept_is_said(capsys):
    api = FakeApi(waits=[0], close_kept=False)
    assert H.run(["example-tool"], api=api, out=sys.stderr, clock=Clock()) == 0
    assert "could not be told to keep" in capsys.readouterr().err


def test_a_missing_folder_is_the_jobs_own_failure_and_nothing_starts(tmp_path, capsys):
    api = FakeApi()
    assert H.run(["example-tool"], str(tmp_path / "no-such-folder"), api=api, out=sys.stderr) == 127
    assert api.started == [] and api.opened == [] and "no such folder" in capsys.readouterr().err


def test_a_job_that_cannot_be_contained_says_so():
    api = FakeApi(start_error=H.Uncontained("error 5: access is denied"))
    with pytest.raises(H.DesktopFailed) as e:
        H.run(["example-tool"], api=api, out=quiet())
    assert "job object" in str(e.value) and e.value.contain is False and api.probed == []


def test_the_route_is_not_healthy_when_jobs_cannot_be_contained(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HIDDEN_DESKTOP", "")
    api = FakeApi(contain=(False, "error 5: access is denied"))
    r = H.route("all", api_fn=lambda: api, osname="nt")
    assert r["route"] is None and r["contain"] is False and "job object" in r["why"]
    assert H.route("all", api_fn=lambda: FakeApi(), osname="nt")["contain"] is True
    H.mark_broken("the job could not be put in a job object", now=NOW, contain=False)
    r = H.route("all", api_fn=lambda: FakeApi(), osname="nt")             # the recorded failure says so too
    assert r["route"] is None and r["contain"] is False
    H.mark_broken("denied", now=NOW)
    assert H.route("all", api_fn=lambda: FakeApi(), osname="nt")["contain"] is True


class _FakeK32:
    """kernel32 as _discard uses it: TerminateProcess fails `fails` times; WaitForSingleObject reports the process
    gone only once a terminate succeeded (or `gone` says it already is)."""

    def __init__(self, fails=0, gone=False):
        self.fails, self.gone, self.terminates, self.closed = fails, gone, 0, []

    def TerminateProcess(self, h, code):  # noqa: N802 - the Win32 name
        self.terminates += 1
        if self.terminates <= self.fails:
            return 0
        self.gone = True
        return 1

    def WaitForSingleObject(self, h, ms):  # noqa: N802
        return 0x0 if self.gone else 0x102

    def CloseHandle(self, h):  # noqa: N802
        self.closed.append(h)
        return 1


def _win32_with(k32):
    api = object.__new__(H.Win32)
    api.k32 = k32
    api.ct = types.SimpleNamespace(get_last_error=lambda: 5, FormatError=lambda n: "Access is denied.")
    return api


def test_discard_ends_a_suspended_process_and_closes_its_handles():
    k = _FakeK32()
    assert _win32_with(k)._discard("hp", "ht", out=quiet()) is True
    assert k.terminates == 1 and sorted(k.closed) == ["hp", "ht"]


def test_discard_tries_again_when_terminate_fails_once():
    k = _FakeK32(fails=1)
    assert _win32_with(k)._discard("hp", "ht", out=quiet(), pause=0) is True
    assert k.terminates == 2 and sorted(k.closed) == ["hp", "ht"]


def test_discard_says_so_when_a_suspended_process_cannot_be_ended(capsys):
    k = _FakeK32(fails=99)
    assert _win32_with(k)._discard("hp", "ht", out=sys.stderr, pause=0) is False
    err = capsys.readouterr().err
    assert k.terminates == H.Win32.DISCARD_TRIES and "could not be ended" in err and "error 5" in err
    assert sorted(k.closed) == ["hp", "ht"]                     # the handles are closed on every path


def test_discard_counts_a_process_already_gone_as_ended(capsys):
    k = _FakeK32(fails=99, gone=True)
    assert _win32_with(k)._discard("hp", "ht", out=sys.stderr, pause=0) is True
    assert capsys.readouterr().err == ""


class _FlakyContainment(FakeApi):
    """start() raises Uncontained for the first `fails` calls; probe_containment answers `contain`."""

    def __init__(self, fails=1, **kw):
        super().__init__(**kw)
        self.fails, self.tries = fails, 0

    def start(self, line, cwd, low, desktop, env=None, no_window=False):
        self.tries += 1
        if self.tries <= self.fails:
            raise H.Uncontained("error 5: access is denied")
        return super().start(line, cwd, low, desktop, env, no_window)


def test_one_transient_containment_failure_is_probed_again_and_the_job_runs(capsys):
    api = _FlakyContainment(fails=1, waits=[0])
    assert H.run(["example-tool"], api=api, out=sys.stderr, clock=Clock()) == 0
    assert api.tries == 2 and len(api.started) == 1 and H.read_broken() is None
    assert "once more" in capsys.readouterr().err


def test_a_containment_failure_that_the_re_probe_confirms_is_recorded():
    api = _FlakyContainment(fails=1, contain=(False, "error 5: access is denied"))
    with pytest.raises(H.DesktopFailed) as e:
        H.run(["example-tool"], api=api, out=quiet())
    assert e.value.contain is False and api.tries == 1 and "probed again" in str(e.value)


def test_a_containment_failure_twice_in_a_row_is_recorded():
    api = _FlakyContainment(fails=2)
    with pytest.raises(H.DesktopFailed) as e:
        H.run(["example-tool"], api=api, out=quiet())
    assert e.value.contain is False and api.tries == 2 and api.started == []


def test_a_transient_containment_failure_marks_nothing_in_the_queue(monkeypatch):
    j = enqueue("tests")
    api = _FlakyContainment(fails=1, waits=[0])
    monkeypatch.setattr(H, "shared_api", lambda: api)
    runner = lambda cmd, cwd, **opts: Q.run_command(cmd, cwd, **opts)  # noqa: E731
    assert _run(j, qcfg(), runner, _desk_now) == 0 and H.read_broken() is None and api.tries == 2


def test_with_no_containment_a_console_job_runs_plain_and_says_so_and_a_window_job_waits():
    desk = dict(DESK_FAILED, why="jobs cannot be put in a job object here (denied)", contain=False)
    where, why = H.placement({"window": False, "cmd": ["x"]}, desk)
    assert where == "plain" and "not contained" in why and "job object" in why
    assert H.placement({"window": True, "cmd": ["x"]}, desk)[0] == "hold"
    assert H.placement({"window": False, "cmd": ["x"]}, dict(desk, mode="window"))[0] == "plain"


def test_one_reading_of_another_desktop_ends_nothing():
    api = FakeApi(waits=[None, None, None, 0], thread_desk=["Default", "GnomonkitAgents"])
    assert H.run(["example-tool"], api=api, out=quiet(), clock=Clock(), window=True) == 0
    assert api.ended == [] and H.read_broken() is None


def test_a_window_found_on_the_hidden_desktop_outweighs_a_wrong_reading():
    api = FakeApi(waits=[None] * 5 + [0], thread_desk=["Default"] * 5,
                  windows=[{"hwnd": 5, "pid": 100, "title": "Example", "visible": True}])
    assert H.run(["example-tool"], api=api, out=quiet(), clock=Clock(), window=True) == 0
    assert api.ended == [] and H.read_broken() is None


def test_a_window_job_read_on_another_desktop_again_and_again_is_stopped_before_it_shows_and_held():
    api = FakeApi(waits=[None] * 5, thread_desk=["Default"] * 5, children=[101])
    with pytest.raises(H.DesktopFailed) as e:
        H.run(["example-tool"], api=api, out=quiet(), clock=Clock(), window=True)
    assert e.value.ran and "could not verify" in str(e.value) and api.ended == [[100, 101]]
    assert api.calls == H.MISMATCH_READS and api.kept == [False]


def test_a_console_job_read_on_another_desktop_keeps_running_and_the_desktop_is_marked_unverified():
    api = FakeApi(waits=[None] * 5 + [4], thread_desk=["Default"] * 6)
    out = types.SimpleNamespace(lines=[], write=lambda s: out.lines.append(s), flush=lambda: None)
    assert H.run(["example-tool"], api=api, out=out, clock=Clock()) == 4
    assert api.ended == [] and "could not verify" in H.read_broken()["reason"]
    assert any("keeps running, watched" in x for x in out.lines)


def test_a_window_on_the_users_screen_ends_the_whole_tree():
    api = FakeApi(waits=[None, None, None], escaped_at=2, children=[101, 102])
    with pytest.raises(H.WindowEscaped) as e:
        H.run(["example-tool"], api=api, out=quiet(), clock=Clock())
    assert api.ended == [[100, 101, 102]] and "Example Window" in str(e.value) and api.kept == [False]


def test_a_reused_process_id_never_counts_as_the_jobs():
    # 555 was a child that exited; the user's own program got its ID and shows a window: the job object no
    # longer lists it, so the watch never sees it as the job's
    api = FakeApi(waits=[None, None, 0], children=[555], gone=[555], user_windows=[(1, 555, "users app")])
    assert H.run(["example-tool"], api=api, out=quiet(), clock=Clock()) == 0 and api.ended == []
    # listed at one moment, but not in the job object when checked through a handle: not the job's either
    api = FakeApi(waits=[None, None, 0], children=[556], foreign=[556], user_windows=[(1, 556, "users app")])
    assert H.run(["example-tool"], api=api, out=quiet(), clock=Clock()) == 0 and api.ended == []


@pytest.mark.parametrize("error", [RuntimeError("example bug"), KeyboardInterrupt()])
def test_an_interrupted_or_failed_run_ends_the_job_before_giving_its_turn_back(error):
    api = FakeApi(waits=[None] * 5, wait_error=error, children=[101])
    with pytest.raises(type(error)):
        H.run(["example-tool"], api=api, out=quiet(), clock=Clock())
    assert api.ended == [[100, 101]] and api.kept == [False] and "hdesk" in api.closed


def test_a_console_job_with_no_window_runs_unconfirmed_but_watched():
    api = FakeApi(waits=[None] * 8 + [3])
    out = types.SimpleNamespace(lines=[], write=lambda s: out.lines.append(s), flush=lambda: None)
    assert H.run(["example-tool"], api=api, out=out, clock=Clock(), confirm_s=2.0) == 3
    assert api.calls == 9 and api.ended == [] and any("could not be read" in x for x in out.lines)


def test_on_the_users_desktop_a_job_starts_with_no_console_window_and_is_watched():
    api = FakeApi(waits=[None, 0])
    assert H.run(["example-tool"], api=api, out=quiet(), clock=Clock(), on_screen=True) == 0
    s = api.started[0]
    assert s["desktop"] is None and s["no_window"] and api.opened == [] and api.kept == [False]
    api = FakeApi(waits=[None, None], escaped_at=1)
    with pytest.raises(H.WindowEscaped):
        H.run(["example-tool"], api=api, out=quiet(), clock=Clock(), on_screen=True)


# ---- the queue -------------------------------------------------------------------------------------------------
def qcfg(**kw):
    base = {"floor": 4 * GB, "heavy_slots": 2, "estimates": {}, "default_est": 2 * GB, "poll": 0.0, "settle": 0.0,
            "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 0.0, "max_wait": 0.0, "game": dict(G.defaults(), heavy_slots=0),
            "hidden_desktop": "all"}
    base.update(kw)
    return base


def enqueue(label, window=False, cmd=("example-tool",), screen=False, hidden=None):
    j = Q.new_job(label, 2 * GB, None, False, False, 0, cmd=list(cmd) if cmd else None, cwd=os.getcwd(),
                  tier={"project": "p", "share": 0.0, "top_share": 0.0}, window=window, hidden=hidden,
                  screen=screen)
    return Q.enqueue(j, now=NOW)


def start(job, game, desk, now=NOW + 1, cfg=None):
    return Q.try_start(job["id"], cfg or qcfg(), now=now, free_fn=lambda: 60 * GB, plan_fn=dict,
                       watch_fn=lambda: "", game_fn=lambda: game, desk_fn=lambda c: desk)


def test_during_play_a_window_job_waits_even_for_the_hidden_desktop_and_starts_there_after():
    """A drive or an emulator renders on the GPU the game uses, so the hidden desktop does not let it start
    during play (#752)."""
    j = enqueue("drive", window=True)
    started, why, state = start(j, PLAYING, DESK_OK)
    assert not started and why.startswith("held for game mode") and "the owner is playing" in why
    started, why, state = start(j, OFF, DESK_OK)
    rec = next(x for x in state["jobs"] if x["id"] == j["id"])
    assert started and rec["desktop"] == "hidden" and not rec.get("game_low")
    cmd, opts, note = Q.launch_plan(rec, ["example-tool"])
    assert opts["desktop"] == H.DESKTOP and opts["env"] == {Q.WINDOW_ENV: "1"}
    assert "hidden desktop" in note and cmd == ["example-tool"]


def test_the_memory_share_still_applies_on_the_hidden_desktop():
    a, b = enqueue("a", window=True), enqueue("b", window=True)
    cfg = qcfg()
    for j in (a, b):
        Q.release(j["id"], quiet=True)
    a = Q.enqueue(Q.new_job("a", 12 * GB, None, False, False, 0, cmd=["x"], cwd=os.getcwd(),
                            tier={"project": "p", "share": 0.0, "top_share": 0.0}), now=NOW)
    b = Q.enqueue(Q.new_job("b", 10 * GB, None, False, False, 0, cmd=["y"], cwd=os.getcwd(),
                            tier={"project": "p", "share": 0.0, "top_share": 0.0}), now=NOW)
    assert start(a, PLAYING, DESK_OK, cfg=cfg)[0]
    started, why, _ = start(b, PLAYING, DESK_OK, cfg=cfg)
    assert not started and "game.memory_share_pct" in why


def test_with_no_hidden_desktop_a_window_job_waits_and_steps_aside():
    held = enqueue("drive", window=True)
    console = enqueue("tests")
    started, why, _ = start(held, OFF, DESK_FAILED)
    assert not started and "does not start on your screen" in why
    started, _, state = start(console, OFF, DESK_FAILED)                 # the held job steps aside
    rec = next(x for x in state["jobs"] if x["id"] == console["id"])
    assert started and rec["desktop"] == "console" and "CREATE_NO_WINDOW" in rec["desktop_note"]
    cmd, opts, note = Q.launch_plan(rec, ["example-tool"])
    assert opts == {"console": True} and "no console window" in note


def test_under_window_mode_a_console_job_runs_as_before_when_the_desktop_is_broken():
    j = enqueue("tests")
    started, _, state = start(j, OFF, dict(DESK_FAILED, mode="window"))
    rec = next(x for x in state["jobs"] if x["id"] == j["id"])
    assert started and rec["desktop"] == "plain" and Q.launch_plan(rec, ["example-tool"])[1] == {}


def test_with_the_setting_off_game_mode_holds_window_jobs_as_before():
    j = enqueue("drive", window=True)
    started, why, _ = start(j, PLAYING, OFF_MODE)
    assert not started and why.startswith("held for game mode")
    assert start(j, OFF, OFF_MODE)[0]


def test_a_screen_job_runs_on_the_screen_and_waits_during_play():
    j = enqueue("needs the screen", screen=True)
    assert j["window"] and j["screen"]
    assert start(j, PLAYING, DESK_OK)[1].startswith("held for game mode")
    started, _, state = start(j, OFF, DESK_OK)
    rec = next(x for x in state["jobs"] if x["id"] == j["id"])
    assert started and rec["desktop"] == "screen"
    assert Q.launch_plan(rec, ["example-tool"])[1] == {"env": {Q.WINDOW_ENV: "1"}}


def test_linux_runs_window_jobs_under_a_virtual_display():
    j = enqueue("drive", window=True, cmd=("example-tool", "drive"))
    assert not start(j, PLAYING, XVFB)[0]                                # it renders: it waits during play
    started, _, state = start(j, OFF, XVFB)
    rec = next(x for x in state["jobs"] if x["id"] == j["id"])
    cmd, opts, note = Q.launch_plan(rec, ["example-tool", "drive"])
    assert started and cmd == ["xvfb-run", "-a", "example-tool", "drive"] and "virtual display" in note
    assert H.xvfb_command(["make && ./app"]) == ["xvfb-run", "-a", "sh", "-c", "make && ./app"]


def test_macos_says_window_jobs_wait_during_play():
    j = enqueue("drive", window=True)
    assert start(j, PLAYING, MAC)[1].startswith("held for game mode")
    started, _, state = start(j, OFF, MAC)
    rec = next(x for x in state["jobs"] if x["id"] == j["id"])
    assert started and "no hidden display on macos" in Q.launch_plan(rec, ["example-tool"])[2]


def test_a_window_job_tells_its_command_so_and_a_console_job_does_not(monkeypatch):
    seen = []
    monkeypatch.setattr(Q.subprocess, "call", lambda argv, **kw: seen.append(kw) or 0)
    assert Q.run_command(["example-tool", "a"], env={Q.WINDOW_ENV: "1"}) == 0
    assert seen[-1]["env"][Q.WINDOW_ENV] == "1"
    assert Q.run_command(["example-tool", "a"]) == 0 and "env" not in seen[-1]
    assert Q.WINDOW_ENV == "GNOMONKIT_QUEUE_WINDOW"
    assert "env" not in Q.launch_plan({"id": 1, "window": False, "desktop": "hidden"}, ["x"])[1]


def test_run_command_hands_a_hidden_job_to_the_desktop(monkeypatch):
    seen = {}
    monkeypatch.setattr(H, "run", lambda cmd, cwd, **kw: seen.update(cmd=cmd, **kw) or 5)
    assert Q.run_command(["example-tool"], "C:/w", low=True, desktop=H.DESKTOP, env={Q.WINDOW_ENV: "1"},
                         window=True) == 5
    assert seen == {"cmd": ["example-tool"], "name": H.DESKTOP, "env": {Q.WINDOW_ENV: "1"}, "low": True,
                    "window": True, "on_screen": False}
    assert Q.run_command(["example-tool"], "C:/w", console=True) == 5 and seen["on_screen"] is True


def test_a_window_job_on_the_hidden_desktop_is_run_as_one():
    rec = {"id": 1, "window": True, "desktop": "hidden"}
    assert Q.launch_plan(rec, ["x"])[1] == {"desktop": H.DESKTOP, "window": True, "env": {Q.WINDOW_ENV: "1"}}


def _run(job, cfg, runner, desk_fn, **kw):
    return Q.run_queued(job, cfg, list(job["cmd"]), runner=runner, out=quiet(), free_fn=lambda: 60 * GB,
                        plan_fn=dict, watch_fn=lambda: "", game_fn=lambda: OFF, desk_fn=desk_fn, **kw)


def test_a_window_job_whose_desktop_fails_goes_back_in_line_and_never_runs_on_screen():
    j = enqueue("drive", window=True)
    calls = []

    def runner(cmd, cwd, **opts):
        calls.append(opts)
        raise H.DesktopFailed("the hidden desktop could not be created: denied")

    # the route reads the recorded failure, as the real one does
    desk_fn = lambda c: DESK_FAILED if H.read_broken() else DESK_OK  # noqa: E731
    with pytest.raises(Q.Waiting) as e:
        _run(j, qcfg(), runner, desk_fn, wait=False)
    assert len(calls) == 1 and calls[0]["desktop"] == H.DESKTOP
    assert "does not start on your screen" in str(e.value) and H.read_broken()["reason"].endswith("denied")
    assert Q.load()["jobs"] == []                                       # wait=False gives the turn back


def test_a_console_job_whose_desktop_fails_before_starting_runs_with_no_console_window():
    j = enqueue("tests")
    calls = []

    def runner(cmd, cwd, **opts):
        calls.append(opts)
        if opts.get("desktop"):
            raise H.DesktopFailed("the job could not be started on the hidden desktop: error 5")
        return 0

    desk_fn = lambda c: DESK_FAILED if H.read_broken() else DESK_OK  # noqa: E731
    assert _run(j, qcfg(), runner, desk_fn) == 0
    assert calls[0].get("desktop") == H.DESKTOP
    assert calls[1].get("console") is True and "desktop" not in calls[1]      # never plain on the screen
    log = [json.loads(x) for x in Path(Q.log_path()).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["desktop"] == "console" and "CREATE_NO_WINDOW" in log[-1]["desktop_note"]


def test_a_job_whose_start_on_the_users_desktop_fails_too_is_failed_not_looped():
    j = enqueue("tests")
    calls = []

    def runner(cmd, cwd, **opts):
        calls.append(opts)
        raise H.DesktopFailed("the job could not be watched: example")

    desk_fn = lambda c: DESK_FAILED if H.read_broken() else DESK_OK  # noqa: E731
    assert _run(j, qcfg(), runner, desk_fn) == 1 and len(calls) == 2 and calls[1].get("console")


def test_a_failure_that_cannot_be_recorded_fails_the_job_instead_of_looping(monkeypatch):
    j = enqueue("drive", window=True)
    calls = []

    def runner(cmd, cwd, **opts):
        calls.append(opts)
        raise H.DesktopFailed("the hidden desktop could not be created: denied")

    monkeypatch.setattr(H, "mark_broken", lambda reason, now=None, contain=True: None)   # an unwritable home
    assert _run(j, qcfg(), runner, lambda c: DESK_OK) == 1 and len(calls) == 1


def _desk_now(c):
    """The route as the real one reads it: a recorded failure (with its containment flag) holds."""
    b = H.read_broken()
    if not b:
        return DESK_OK
    return dict(DESK_FAILED, why=b["reason"], contain=b.get("contain") is not False)


@pytest.mark.parametrize("first", ["hidden", "console"])
def test_a_console_job_that_cannot_be_contained_runs_plain_next_and_the_queue_keeps_working(first, monkeypatch):
    if first == "console":
        H.mark_broken("the hidden desktop could not be created: denied", now=NOW)
    j = enqueue("tests")
    api = FakeApi(start_error=H.Uncontained("error 5: access is denied"))
    monkeypatch.setattr(H, "shared_api", lambda: api)
    plain = []
    monkeypatch.setattr(Q.subprocess, "call", lambda argv, **kw: plain.append(argv) or 0)
    runner = lambda cmd, cwd, **opts: Q.run_command(cmd, cwd, **opts)  # noqa: E731
    assert _run(j, qcfg(), runner, _desk_now) == 0 and len(plain) == 1
    assert H.read_broken()["contain"] is False and "job object" in H.read_broken()["reason"]
    log = [json.loads(x) for x in Path(Q.log_path()).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["desktop"] == "plain" and "not contained" in log[-1]["desktop_note"] and log[-1]["rc"] == 0
    # the next console job runs plain at once; a window job waits
    k = enqueue("more tests")
    assert _run(k, qcfg(), runner, _desk_now) == 0 and len(plain) == 2
    w = enqueue("drive", window=True)
    with pytest.raises(Q.Waiting) as e:
        _run(w, qcfg(), runner, _desk_now, wait=False)
    assert "does not start on your screen" in str(e.value) and len(plain) == 2


def test_a_failed_wait_fails_the_job_without_a_traceback():
    j = enqueue("tests")

    def runner(cmd, cwd, **opts):
        raise OSError("WaitForSingleObject: example failure")

    assert _run(j, qcfg(), runner, lambda c: DESK_OK) == 1
    log = [json.loads(x) for x in Path(Q.log_path()).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["outcome"] == "failed"


@pytest.mark.parametrize("code", [5, 87])
def test_a_job_whose_own_start_fails_leaves_the_desktop_working_for_the_next_window_job(code, monkeypatch):
    j = enqueue("tests", cmd=("example-folder-not-a-program", "a"))
    api = FakeApi(start_error=win_error(code), probe_error=win_error(code))
    monkeypatch.setattr(H, "shared_api", lambda: api)
    runner = lambda cmd, cwd, **opts: Q.run_command(cmd, cwd, **opts)  # noqa: E731
    assert _run(j, qcfg(), runner, _desk_now) == 127 and H.read_broken() is None
    w = enqueue("drive", window=True)                   # the next window job is not held
    api.start_error = None
    assert _run(w, qcfg(), runner, _desk_now) == 0 and api.started[-1]["desktop"].endswith(H.DESKTOP)


def test_a_missing_program_fails_with_127_and_leaves_the_desktop_working(monkeypatch):
    j = enqueue("tests", cmd=("no-such-example-program",))
    api = FakeApi(start_error=win_error(2, "the system cannot find the file specified"))
    monkeypatch.setattr(H, "shared_api", lambda: api)
    runner = lambda cmd, cwd, **opts: Q.run_command(cmd, cwd, **opts)  # noqa: E731
    assert _run(j, qcfg(), runner, lambda c: DESK_FAILED if H.read_broken() else DESK_OK) == 127
    assert H.read_broken() is None
    log = [json.loads(x) for x in Path(Q.log_path()).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["rc"] == 127 and log[-1]["desktop"] == "hidden"


def test_a_console_job_found_on_another_desktop_is_held_as_a_window_job():
    j = enqueue("tests")

    def runner(cmd, cwd, **opts):
        raise H.DesktopFailed("its main thread opened on desktop 'Default'", ran=True)

    desk_fn = lambda c: DESK_FAILED if H.read_broken() else DESK_OK  # noqa: E731
    with pytest.raises(Q.Waiting) as e:
        _run(j, qcfg(), runner, desk_fn, wait=False)
    assert "shows a window" in str(e.value)


def test_a_window_that_escaped_ends_the_job_as_failed_and_it_is_not_rerun():
    j = enqueue("drive", window=True)
    calls = []

    def runner(cmd, cwd, **opts):
        calls.append(1)
        raise H.WindowEscaped("a window of its (process 100, 'x') showed on your screen")

    assert _run(j, qcfg(), runner, lambda c: DESK_OK) == 1 and calls == [1]
    log = [json.loads(x) for x in Path(Q.log_path()).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["outcome"] == "failed" and log[-1]["desktop"] == "hidden" and H.read_broken() is None


# ---- detection ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd, window", [
    ("godot --path example-project", True),
    ("godot --headless --path example-project --script run.gd", False),
    ("C:/tools/Godot_v4.3-stable_win64.exe --path p", True),
    ("Unity.exe -projectPath example", True),
    ("Unity.exe -batchmode -nographics -projectPath example -runTests", False),
    ("UnrealEditor.exe Example.uproject -game", True),
    ("UnrealEditor-Cmd.exe Example.uproject -nullrhi -ExecCmds=Automation", False),
    ("flutter run -d windows", True),
    ("flutter drive -d linux --target=t.dart", True),
    ("flutter run -d web-server", False),
    ("flutter test", False),
    ("npx cypress open", True),
    ("npx cypress run", False),
    ("npx playwright test --headed", True),
    ("npx playwright test", False),
    ("emulator -avd Example_API_34", True),
    ("emulator -avd Example_API_34 -no-window", False),
    ("chrome --headless --dump-dom https://example.invalid", False),
    ("msedge https://example.invalid", True),
    ("npm run tauri dev", True),
    ("FOO=1 npx electron .", True),
    ("grep -r godot notes.txt", False),
    ("python tools/check_unity.py", False),
    ("pytest -q tests", False),
    ("make && godot --path p", True),
    # misses the first table had (review 1, S5)
    ('"C:\\Program Files\\Example Engine\\godot.exe" --path p', True),          # a quoted path in one shell line
    (['"C:/Program Files/Example Engine/godot.exe" --path p'], True),          # the same, queued as one string
    ('& "C:\\Program Files\\Example Engine\\godot.exe" --path p', True),        # PowerShell's call operator
    ("timeout 5 chrome", True),
    ("sudo nohup firefox", True),
    ("Start-Process chrome", True),
    ("start https://example.invalid", True),
    ("python -m webbrowser https://example.invalid", True),
    ("xdg-open https://example.invalid", True),
    ("playwright test --headed", True),
    ('cmd /c "start chrome"', True),
    ('bash -c "godot --path p"', True),
    ("start /b godot --path p", True),
    # information and headless forms are not window launches (review 1, S4)
    ("emulator -list-avds", False),
    ("godot --version", False),
    ("chrome --version", False),
    ("firefox -headless https://example.invalid", False),
    ("npm run electron", False),                                                 # a package script, not the app
])
def test_the_launch_table_and_word_list_class_synthetic_commands(cmd, window):
    assert G.shows_window(cmd, None, G.defaults()) is window


def test_a_hand_off_to_a_running_program_needs_the_screen():
    cfg = G.defaults()
    assert G.hands_off("start https://example.invalid", cfg) and G.hands_off(["xdg-open", "notes.html"], cfg)
    assert not G.hands_off("godot --path p", cfg) and not G.hands_off("pytest -q", cfg)
    args = types.SimpleNamespace(kind=None, label=None, est=None, light=False, usage=False, priority=0,
                                 window=False, needs=None, screen=False)
    job = Q._job_from(args, qcfg(), ["start", "https://example.invalid"])
    assert job["screen"] and job["window"]
    assert H.placement(dict(job, cmd=["x"]), DESK_OK)[0] == "screen"     # never the hidden desktop: it cannot help


def test_an_argv_program_in_a_folder_with_a_space_is_read_by_its_name():
    cmd = ["C:/Program Files/Example Engine/godot.exe", "--path", "p"]
    assert G.shows_window(cmd, None, G.defaults())
    assert not G.shows_window(cmd + ["--headless"], None, G.defaults())


def test_a_project_adds_its_own_launches_with_a_match_only_recipe(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "gnomonkit-hidden-runs.json").write_text(
        json.dumps({"recipes": [{"match": "example-viewer"}]}), encoding="utf-8")
    recs = G.recipes(str(tmp_path))
    assert recs == [{"match": "example-viewer"}]
    assert G.shows_window(["example-viewer", "scene.bin"], None, G.defaults(), recs)
    window, hidden = Q.classify(["example-viewer", "scene.bin"], None, qcfg(), cwd=str(tmp_path))
    assert window and hidden is None                     # no hidden recipe: the hidden desktop is its route


# ---- the guard ---------------------------------------------------------------------------------------------------
def test_the_guard_refuses_a_direct_window_command_outside_play_when_the_desktop_is_in_use(tmp_path):
    hit = game_guard.check("godot --path example-project", str(tmp_path), probe=_NotPlaying(), now=NOW,
                           hidden=True)
    assert hit == ("godot", game_guard.HIDDEN)
    text = game_guard.message(*hit, prog="gnomonkit")
    assert "hidden desktop" in text and "gnomonkit queue run --window -- <the same command>" in text
    assert game_guard.check("godot --path example-project", str(tmp_path), probe=_NotPlaying(), now=NOW,
                            hidden=False) is None
    assert game_guard.check("gnomonkit queue run --window -- godot --path p", str(tmp_path),
                            probe=_NotPlaying(), now=NOW, hidden=True) is None
    assert game_guard.check("godot --headless --path p", str(tmp_path), probe=_NotPlaying(), now=NOW,
                            hidden=True) is None
    assert game_guard._hidden_wanted() is False          # the suite's switch: off


@pytest.mark.parametrize("cmd", [
    'git commit -m "fix; chrome handling"',
    'git commit -m "use --headed in the drive"',
    "git commit -F - <<EOF\nfix the thing\n\nElectron apps now run hidden\nFirefox too\nEOF",
    "git commit -F - <<'EOF'\nChrome; godot --path p\nEOF",
    'gh pr create --title "x" --body "line one\nFirefox users see it\nChrome too\n"',
    "gh pr create --body 'Chrome; firefox'",
    '$body = @"\nGodot runs hidden now\n"@\ngh pr create --body $body',
    "emulator -list-avds",
    "godot --version",
    "chrome --version",
    "firefox -headless https://example.invalid",
    "npm run electron",
    "git -C C:/example/electron status",
    "grep godot notes.txt",
    "cat electron.md | head",
    "gnomonkit queue run --window -- godot --path p",
    'python "C:/example/gnomonkit.py" queue run --window -- godot --path p',
    # a word-list term that is only searched for, documented or printed (review 2, SF1)
    "grep -rn Start-Process plugins/",
    "git log -S Start-Process",
    "git log --grep=Start-Process",
    "Get-Help Start-Process",
    "Get-Command Start-Process",
    "man Start-Process",
    "echo Start-Process",
    "grep -rn --headed src",
    "python run.py --headed=false",
    "rg -n electron . docs",
    "Select-String -Pattern Start-Process -Path example.ps1",
    "git log -S --headed",
    "echo $((1 << 2))\necho done",                       # a shift, not a here-document
])
def test_the_guard_never_refuses_text_or_information_forms(cmd, tmp_path):
    assert game_guard.check(cmd, str(tmp_path), probe=_NotPlaying(), now=NOW, hidden=True) is None


@pytest.mark.parametrize("cmd, words", [
    ("python run.py --headed", "--headed"),
    ("python run.py --headed=true", "--headed"),
    ("npx electron .", "electron"),
    ("emulator -avd Example_API_34", "emulator"),
    ("flutter emulators --launch Example_API_34", "flutter emulators --launch"),
    ("if true; then chrome; fi", "chrome"),
    ("for i in 1 2; do chrome; done", "chrome"),
    ("(chrome)", "chrome"),
    ("echo $((1 << 2))\nchrome", "chrome"),               # the rest of the script is not swallowed
])
def test_the_word_list_still_counts_a_real_launch(cmd, words):
    assert G.window_words(cmd, G.defaults()) == words


def test_a_program_word_counts_only_as_the_program_and_a_reader_never_matches_a_recipe():
    cfg = dict(G.defaults(), window_commands=["example-viewer --gui", "--show-ui"])
    assert G.window_words("example-viewer --gui scene.bin", cfg) == "example-viewer --gui"
    assert G.window_words("npx example-viewer --gui", cfg) == "example-viewer --gui"
    assert G.window_words("python tool.py example-viewer --gui", cfg) == ""
    assert G.window_words("example-tool --show-ui", cfg) == "--show-ui"
    assert G.window_words("example-tool --show-ui=no", cfg) == ""
    recs = [{"match": "example-viewer"}]
    assert G.window_words("example-viewer scene.bin", cfg, recs) == "example-viewer"
    assert G.window_words("grep -rn example-viewer src", cfg, recs) == ""


@pytest.mark.parametrize("entry, cmd", [
    # a configured entry of several words counts when its words lead the program and its arguments, the runner
    # included or not (review 3, SF1)
    ("npm run dev", "npm run dev"),
    ("npm run dev", "cd app && npm run dev"),
    ("npm run dev", "FOO=1 npm run dev -- --port 3000"),
    ("npx playwright test", "npx playwright test"),
    ("npx playwright test", "cd app && npx playwright test"),
    ("playwright test", "npx playwright test"),
    ("playwright codegen", "python -m playwright codegen example.invalid"),
    ("playwright codegen", "py -u -m playwright codegen"),
    ("playwright codegen", "npx playwright codegen example.invalid"),
    ("electron .", "env DEBUG=1 electron ."),
    ("electron .", "sudo electron ."),
    ("electron .", "timeout 30 electron ."),
    ("electron .", 'cmd /c "electron ."'),
    ("electron .", "bash -c 'electron .'"),
    ("electron .", 'powershell -Command "electron ."'),
    ("electron .", "xargs electron ."),
    ("electron .", "echo x | xargs -n 1 electron ."),
    ("Start-Process", "Get-ChildItem | ForEach-Object { Start-Process $_ }"),
    ("Start-Process", "gci *.lnk | % { Start-Process $_.FullName }"),
    ("example-viewer --gui", "Get-ChildItem | ForEach-Object -Process { example-viewer --gui $_ }"),
])
def test_a_configured_entry_of_several_words_counts_behind_runners_and_in_a_script_block(entry, cmd, tmp_path,
                                                                                         monkeypatch):
    cfg = dict(G.defaults(), window_commands=[entry])
    assert G.window_words(cmd, cfg) != ""
    monkeypatch.setattr(G, "settings", lambda: cfg)
    assert game_guard.check(cmd, str(tmp_path), probe=_NotPlaying(), now=NOW, hidden=True) is not None


@pytest.mark.parametrize("entry, cmd", [
    ("npm run dev", "echo npm run dev"),
    ("npm run dev", 'grep -rn "npm run dev" docs'),
    ("npm run dev", "git log -S npm run dev"),
    ("npm run dev", "npm run devtools"),
    ("npx playwright test", "Get-Help npx playwright test"),
    ("playwright codegen", "python -m pydoc playwright codegen"),
    ("playwright codegen", "python tool.py playwright codegen"),
    ("playwright codegen", 'python -m pytest -k "playwright codegen"'),
    ("electron .", "grep -r electron . | xargs ls"),
    ("electron .", "find . -name x | xargs grep electron ."),
    ("Start-Process", "Get-ChildItem | ForEach-Object { Write-Host Start-Process }"),
    ("Start-Process", 'Get-ChildItem | Where-Object { $_.Name -match "Start-Process" }'),
    ("Start-Process", "Get-ChildItem | ForEach-Object { Get-Help Start-Process }"),
])
def test_a_configured_entry_of_several_words_is_never_read_in_text(entry, cmd):
    assert G.window_words(cmd, dict(G.defaults(), window_commands=[entry])) == ""


@pytest.mark.parametrize("cmd", ["xargs electron .", "echo x | xargs electron .",
                                 "Get-ChildItem | ForEach-Object { Start-Process $_ }"])
def test_the_guard_refuses_a_launch_behind_xargs_or_in_a_script_block(cmd, tmp_path):
    assert game_guard.check(cmd, str(tmp_path), probe=_NotPlaying(), now=NOW, hidden=True) is not None


@pytest.mark.parametrize("cmd, words", [
    ('python -c "print(1)" ; firefox', "firefox"),
    ('git commit -F - <<EOF\nnotes\nEOF\ngodot --path p', "godot"),
    ('"C:\\Program Files\\Example Engine\\godot.exe" --path p', "godot"),
    ("timeout 5 chrome", "chrome"),
    ("echo done 2>&1 && godot --path p", "godot"),
])
def test_the_guard_refuses_the_program_a_command_really_starts(cmd, words, tmp_path):
    assert game_guard.check(cmd, str(tmp_path), probe=_NotPlaying(), now=NOW, hidden=True) == (words,
                                                                                               game_guard.HIDDEN)


class _NotPlaying:
    def foreground(self):
        return None

    def launcher(self, names):
        return ""

    def process_names(self):
        return []


# ---- inspecting ----------------------------------------------------------------------------------------------------
def test_status_lists_windows_and_jobs_and_the_recorded_failure():
    api = FakeApi(windows=[{"hwnd": 5, "pid": 100, "title": "Example", "visible": True},
                           {"hwnd": 6, "pid": 100, "title": "", "visible": False}])
    H.mark_broken("denied", now=NOW)
    st = H.status(api, jobs=[{"id": 3, "label": "drive", "pid": 100, "desktop": "hidden"},
                             {"id": 4, "label": "tests", "pid": 200, "desktop": "plain"}])
    lines = H.status_lines(st)
    assert st["exists"] and [j["id"] for j in st["jobs"]] == [3]
    assert any("job #3 drive" in x for x in lines) and any("example-app.exe" in x for x in lines)
    assert any("denied" in x for x in lines) and not any("window 6" in x for x in lines)


def test_dismiss_asks_windows_to_close_and_force_ends_the_stubborn():
    api = FakeApi(windows=[{"hwnd": 5, "pid": 100, "title": "Example", "visible": True}])
    assert H.dismiss(api) == {"asked": 1, "ended": []} and api.posted == [5] and api.ended_owners == []
    assert H.dismiss(api, force=True, sleep=lambda s: None) == {"asked": 1, "ended": [100]}
    assert api.ended_owners == [{100}]           # through handles, re-checked: never a bare process ID


def test_capture_writes_a_png_per_window_and_flags_a_black_one(tmp_path):
    shots = H.capture(str(tmp_path), FakeApi(), stamp="t")
    assert [os.path.basename(s["path"]) for s in shots] == ["hidden-t-1.png", "hidden-t-2.png"]
    assert [s["blank"] for s in shots] == [False, True]
    data = Path(shots[0]["path"]).read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and data[16:24] == (2).to_bytes(4, "big") + (1).to_bytes(4, "big")
    idat = data[data.index(b"IDAT") + 4:data.index(b"IEND") - 8]
    assert zlib.decompress(idat) == bytes([0, 30, 20, 10, 255, 0, 0, 0, 255])   # BGRA became RGBA


def test_show_switches_only_with_the_flag_and_always_switches_back():
    api = FakeApi()
    args = types.SimpleNamespace(action="show", switch=False, seconds=20.0, force=False, out=None, json=False)
    assert Q.cmd_desktop(args, api=api, game_fn=lambda: OFF) == 2 and api.switched == []
    slept = []
    assert "switched back" in H.show(1, api, sleep=slept.append) and slept == [3.0]
    assert api.switched == [H.DESKTOP, "Default"] and api.helpers == [("Default", 6.0, H.DESKTOP)]
    api = FakeApi()
    H.show(900, api, sleep=slept.append)
    assert slept[-1] == H.SHOW_MAX_S == 30.0            # a short maximum

    f = FakeApi()

    def boom(s):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        H.show(30, f, sleep=boom)
    assert f.switched == [H.DESKTOP, "Default"]


def test_show_is_refused_during_play():
    api = FakeApi()
    args = types.SimpleNamespace(action="show", switch=True, seconds=10.0, force=False, out=None, json=False)
    assert Q.cmd_desktop(args, api=api, game_fn=lambda: PLAYING) == 2 and api.switched == []
    with pytest.raises(OSError, match="playing"):
        H.show(10, api, sleep=lambda s: None, playing=True)
    assert api.switched == []


def test_show_retries_the_switch_back_and_says_so_when_it_cannot():
    api = FakeApi(switch_fails=2)
    paused = []
    assert "switched back" in H.show(5, api, sleep=lambda s: None, pause=paused.append)
    assert api.switched == [H.DESKTOP, "Default"] and len(paused) == 2
    api = FakeApi(switch_fails=99)
    with pytest.raises(OSError, match="could not switch back"):
        H.show(5, api, sleep=lambda s: None, pause=lambda s: None)


def test_show_switches_nothing_when_its_switch_back_helper_cannot_start():
    api = FakeApi(helper_error="example failure")
    with pytest.raises(OSError, match="helper"):
        H.show(5, api, sleep=lambda s: None)
    assert api.switched == []


class _Popen:
    """subprocess.Popen as a test scripts it: records each start; `refuse_breakaway` raises on a start that
    asks to leave the job; the starter prints `out` and exits with `rc`."""

    def __init__(self, refuse_breakaway=False, out=b"4242\n", rc=0):
        self.refuse, self.out, self.rc, self.calls = refuse_breakaway, out, rc, []

    def __call__(self, argv, creationflags=0, **kw):
        self.calls.append((list(argv), creationflags, kw))
        if self.refuse and creationflags & H.CREATE_BREAKAWAY_FROM_JOB:
            raise OSError("[WinError 5] access is denied")
        parent = self

        class P:
            returncode = parent.rc

            def communicate(self, timeout=None):
                return parent.out, b""

            def kill(self):
                pass
        return P()


def test_the_switch_back_helper_starts_through_a_starter_that_leaves_the_job():
    pop = _Popen()
    assert H.start_switch_back("Default", 13.0, H.DESKTOP, in_job=True, popen=pop, python="py") == 4242
    (argv, flags, kw), = pop.calls                           # one start: the starter, which exits at once
    assert flags & H.CREATE_BREAKAWAY_FROM_JOB and flags & H.CREATE_NO_WINDOW
    assert argv[:3] == ["py", "-I", "-c"] and argv[3] == H.SWITCH_BACK_STARTER
    helper = argv[5:]
    assert helper[:3] == ["py", "-I", "-c"] and helper[3] == H.SWITCH_BACK_HELPER    # isolated: no cwd imports
    assert helper[-3:] == ["Default", "13.0", H.DESKTOP] and int(argv[4]) & H.CREATE_NO_WINDOW
    pop = _Popen()
    H.start_switch_back("Default", 13.0, H.DESKTOP, in_job=False, popen=pop, python="py")
    assert not pop.calls[0][1] & H.CREATE_BREAKAWAY_FROM_JOB


def test_a_helper_that_could_only_start_inside_the_job_is_not_safe_and_nothing_is_switched():
    pop = _Popen(refuse_breakaway=True)
    with pytest.raises(OSError, match="does not let the helper leave"):
        H.start_switch_back("Default", 13.0, H.DESKTOP, in_job=True, popen=pop, python="py")
    assert len(pop.calls) == 1                               # never retried without the breakaway
    for bad in (_Popen(rc=1), _Popen(out=b"")):
        with pytest.raises(OSError, match="starter failed"):
            H.start_switch_back("Default", 13.0, H.DESKTOP, in_job=False, popen=bad, python="py")


def test_show_passes_the_play_state_to_its_refusal(monkeypatch):
    args = types.SimpleNamespace(action="show", switch=True, seconds=5.0, force=False, out=None, json=False)
    seen = {}
    monkeypatch.setattr(H, "show", lambda seconds, a, **kw: seen.update(kw) or "ok")
    assert Q.cmd_desktop(args, api=FakeApi(), game_fn=lambda: OFF) == 0 and seen == {"playing": False}


def test_reset_clears_a_recorded_failure(capsys):
    H.mark_broken("denied", now=NOW)
    args = types.SimpleNamespace(action="reset", switch=False, seconds=20.0, force=False, out=None, json=False)
    assert Q.cmd_desktop(args) == 0 and H.read_broken() is None and "cleared" in capsys.readouterr().out


@pytest.mark.skipif(not (ROOT / "scripts" / "prove_hidden_desktop.py").exists(),
                    reason="the live proof script is not part of the public export")
def test_the_live_proof_script_compiles_and_does_nothing_on_import():
    script = ROOT / "scripts" / "prove_hidden_desktop.py"
    text = script.read_text(encoding="utf-8")
    compile(text, str(script), "exec")
    assert 'if __name__ == "__main__":' in text and "SwitchDesktop" not in text   # it never switches desktops
    for check in ("thread desktop", "not the caller's own", "job object", "handles"):
        assert check in text                    # the live checks the fake cannot make (review 1, M4, M1, S3)


# ---- the real Win32 calls that show nothing and switch nothing (Windows only) ----------------------------------
# A desktop of a test's own is created, read and closed (a desktop that is never switched to shows nothing), a
# job object is created and read, and one console program (Python, started with CREATE_NO_WINDOW, so it has no
# window and no console window) runs on that desktop inside a job object. Nothing here can show a window, take
# focus or switch the screen. The live proof covers the rest.
windows_only = pytest.mark.skipif(os.name != "nt", reason="the hidden desktop is a Windows feature")


def _test_desktop_name():
    return "GnomonkitTest%d" % os.getpid()


@windows_only
def test_the_win32_structures_have_the_sizes_windows_expects():
    import ctypes
    api = H.Win32()
    wide = ctypes.sizeof(ctypes.c_void_p) == 8
    assert ctypes.sizeof(api.STARTUPINFOW) == (104 if wide else 68)
    assert ctypes.sizeof(api.STARTUPINFOEXW) == (112 if wide else 72)
    assert ctypes.sizeof(api.PROCESS_INFORMATION) == (24 if wide else 16)
    assert ctypes.sizeof(api.PROCESSENTRY32W) == (568 if wide else 556)
    assert ctypes.sizeof(api.BITMAPINFOHEADER) == 40
    assert ctypes.sizeof(api.JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == (144 if wide else 112)
    assert api.STARTUPINFOW.lpDesktop.offset == (16 if wide else 8)
    assert api.STARTUPINFOW.hStdInput.offset == (80 if wide else 56)


@windows_only
def test_a_desktop_is_created_read_and_closed_without_being_shown():
    api, name = H.Win32(), _test_desktop_name()
    before = api.input_desktop()
    h, why = api.open_desktop(name, create=True)
    assert h, why
    try:
        assert api.desktop_exists(name) and api._name(h) == name
        assert api.desktop_windows(name, None) == []                # nothing was ever started there
        assert api.station()
    finally:
        api.close_desktop(h)
    assert api.input_desktop() == before                            # the screen never changed


@windows_only
def test_a_job_object_is_created_listed_and_ended():
    api = H.Win32()
    job = api.new_job()
    assert job
    try:
        assert api.members({"job": job}) == set()
        api.end({"job": job})                                       # an empty job: nothing to end
    finally:
        api.k32.CloseHandle(job)


@windows_only
def test_a_console_program_runs_in_its_job_object_on_a_desktop_of_its_own(tmp_path):
    api, name = H.Win32(), _test_desktop_name()
    h, why = api.open_desktop(name, create=True)
    assert h, why
    marker = tmp_path / "ran.txt"
    code = "import os, sys, time; open(sys.argv[1], 'w').write(os.environ.get('GK_EXAMPLE', '')); time.sleep(30)"
    line = H.command_line([sys.executable, "-c", code, str(marker)])
    proc = api.start(line, str(tmp_path), False, "%s\\%s" % (api.station(), name), {"GK_EXAMPLE": "seen"},
                     no_window=True)
    try:
        for _ in range(100):
            if marker.exists() and marker.read_text() == "seen":
                break
            api.wait(proc, 0.1)
        assert marker.read_text() == "seen"                         # it ran, with the variable added
        assert proc["pid"] in api.members(proc) and api.owns(proc, proc["pid"])
        assert not api.owns(proc, os.getpid())                      # this process is not in the job
        reading = api.thread_desktop(proc)
        assert reading in ("", name), reading                       # never the caller's own desktop
        assert api.wait(proc, 0) is None
        api.end(proc)
        assert api.wait(proc, 5) == 1                               # ended through the job object
        for _ in range(50):
            if not api.members(proc):
                break
            api.wait(proc, 0.02)
        assert api.members(proc) == set()
    finally:
        api.end(proc)
        api.close_process(proc, keep_rest=False)
        api.close_desktop(h)


@windows_only
def test_the_second_try_creates_the_program_suspended_and_runs_none_of_it(tmp_path):
    api = H.Win32()
    marker = tmp_path / "ran.txt"
    api.start_probe(H.command_line([sys.executable, "-c", "open(r'%s', 'w')" % marker]), str(tmp_path), False)
    import time
    time.sleep(0.5)
    assert not marker.exists()                                  # created, never resumed, ended
    ok, why = api.probe_containment()
    assert isinstance(ok, bool) and (why == "" or not ok or why.startswith("not tested"))


@windows_only
@pytest.mark.parametrize("make", ["folder", "too long"])
def test_a_job_whose_own_start_fails_on_the_desktop_returns_127_and_marks_nothing(make, tmp_path):
    cmd = [str(tmp_path), "a"] if make == "folder" else [sys.executable, "x" * 40000]
    assert H.run(cmd, None, api=H.Win32(), name=_test_desktop_name(), out=quiet()) == 127
    assert H.read_broken() is None


@windows_only
def test_the_switch_back_helper_outlives_a_tree_kill_of_its_parent_and_switches_nothing(tmp_path):
    import subprocess
    import time
    api = H.Win32()
    if api.in_job():
        try:
            subprocess.run([sys.executable, "-c", "pass"], check=True, timeout=30,
                           creationflags=H.CREATE_NO_WINDOW | H.CREATE_BREAKAWAY_FROM_JOB)
        except OSError:
            pytest.skip("this run is in a job object that refuses breakaway: show --switch refuses here")
    before = api.input_desktop()
    shown = "GnomonkitTestNotShown%d" % os.getpid()            # never on the screen: the helper switches nothing
    code = ("import sys, time; sys.path.insert(0, sys.argv[1]); from gnomonkit_cmds import _hiddendesk as H; "
            "print(H.start_switch_back('Default', 3.0, sys.argv[2], H.Win32().in_job()), flush=True); "
            "time.sleep(60)")
    parent = subprocess.Popen([sys.executable, "-I", "-c", code, str(CORE), shown], stdout=subprocess.PIPE,
                              creationflags=H.CREATE_NO_WINDOW)
    try:
        helper = int(parent.stdout.readline().strip())
        assert api.alive(helper)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(parent.pid)], capture_output=True, timeout=30,
                       creationflags=H.CREATE_NO_WINDOW)
        parent.wait(10)
        assert api.alive(helper)                                # the tree kill did not reach it
        for _ in range(100):
            if not api.alive(helper):
                break
            time.sleep(0.1)
        assert not api.alive(helper)                            # it ended by itself after its time
        assert api.input_desktop() == before                    # and never switched the screen
    finally:
        if parent.poll() is None:
            parent.kill()


@windows_only
def test_a_missing_program_is_reported_as_the_jobs_own_failure(tmp_path):
    api = H.Win32()
    with pytest.raises(OSError) as e:
        api.start(H.command_line(["no-such-example-program-" + "x" * 3, "a"]), str(tmp_path), False, None,
                  no_window=True)
    assert e.value.winerror in H.JOB_START_ERRORS
