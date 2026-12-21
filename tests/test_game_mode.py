"""Game mode: while the user plays, nothing that opens a window or takes focus starts unless it runs hidden.

Covers detection (gnomonkit_cmds/_gamemode.py), the heavy-job queue's window classes, priority and memory share
(jobqueue.py), the memory watch's status line (ramwatch.py), the guard hook (hooks/game_guard.py), and the lines
`dispatch.py list` and the board show (interjector/jobq.py, board.py).

A fake foreground probe stands in for the desktop: no test starts a game, an emulator or a window, and none reads
this machine's desktop (conftest sets GNOMONKIT_GAME_PROBE=off for everything else). Names are made up.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, CORE / "hooks", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _gamemode as G  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402
from interjector import jobq as JQ  # noqa: E402
import game_guard  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("GNOMONKIT_GAME_GUARD", raising=False)
    return tmp_path / "gk"


class FakeProbe:
    """The desktop as a test sets it: a foreground app, a launcher report, a process list."""

    def __init__(self, fg=None, launcher="", names=()):
        self.fg, self.who, self.names = fg, launcher, list(names)

    def foreground(self):
        return self.fg

    def launcher(self, names):
        return self.who if self.who in names else ""

    def process_names(self):
        return list(self.names)


@pytest.fixture(autouse=True)
def _window_sources_count(monkeypatch):
    """The guard reads the profile's settings; these tests are about the window sources (full screen, launcher),
    which count on their own only with game.window_alone_counts."""
    real = G.settings
    monkeypatch.setattr(G, "settings", lambda: {**real(), "window_alone": True})


class Broken:
    def foreground(self):
        raise RuntimeError("no desktop")

    launcher = process_names = foreground


FULL = {"name": "ExampleGame.exe", "fullscreen": True, "quns": 1}
WINDOWED = {"name": "ExampleEditor.exe", "fullscreen": False, "quns": 5}


def gcfg(**kw):
    c = G.defaults()
    c.update(heavy_slots=0)           # the one-slot rule has its own tests (test_game_throttle.py)
    c.update(window_alone=True)       # most tests here are about the window sources; load has its own tests below
    c.update(kw)
    return c


def qcfg(**kw):
    base = {"floor": 4 * GB, "heavy_slots": 2, "estimates": {"test": 4 * GB}, "default_est": 2 * GB, "poll": 0.0,
            "settle": 0.0, "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 0.0, "max_wait": 0.0,
            "game": gcfg()}
    base.update(kw)
    return base


PLAYING = {"on": True, "source": "full screen: examplegame", "total": 64 * GB}
OFF = {"on": False, "source": ""}


def enqueue(label, kind=None, est=1, cmd=None, window=None, hidden=None, cwd=None, now=NOW):
    w = G.shows_window(cmd or [], kind, gcfg()) if window is None else window
    return Q.enqueue(Q.new_job(label, int(est * GB), kind, False, False, 0, cmd=cmd, cwd=cwd or "/work/example",
                               window=w, hidden=hidden), now=now)


def start(j, game, now=NOW + 1, **kw):
    return Q.try_start(j["id"], qcfg(**kw), now=now, free_fn=lambda: 60 * GB, plan_fn=dict,
                       watch_fn=lambda: "", game_fn=lambda: game)


# ---- detection -----------------------------------------------------------------------------------------------
def test_a_maximized_window_is_not_full_screen_and_a_borderless_one_is():
    monitor = (0, 0, 1920, 1080)
    borderless, popup = (0, 0, 1920, 1080), 0x80000000
    assert G.covers_screen(borderless, monitor, popup)
    assert G.covers_screen(borderless, monitor, 0)
    # a maximized window reaches past every edge of a monitor with no taskbar, and keeps its title bar
    maximized, titled = (-8, -8, 1928, 1088), 0x00C00000 | 0x01000000
    assert not G.covers_screen(maximized, monitor, titled)
    assert not G.covers_screen((0, 0, 1920, 1040), monitor, popup)        # the taskbar still shows


def test_a_hidden_recipe_keeps_an_argument_with_a_space_whole():
    recs = [{"match": "example-tool drive", "hidden": "example-tool drive --headless"}]
    cmd, minimized = G.hidden_run(["example-tool", "drive", "--target", "my file.dart"], recs)
    assert not minimized and len(cmd) == 1
    assert cmd[0].startswith("example-tool drive --headless --target ")
    assert cmd[0].endswith('"my file.dart"' if os.name == "nt" else "'my file.dart'")


def test_a_full_screen_foreground_app_turns_game_mode_on_and_the_shell_does_not():
    assert G.source_now(gcfg(), FakeProbe(FULL)) == "full screen: examplegame"
    assert G.source_now(gcfg(), FakeProbe(WINDOWED)) == ""
    shell = dict(FULL, name="explorer.exe")                   # the desktop shell covers the screen too
    assert G.source_now(gcfg(), FakeProbe(shell)) == ""
    assert G.source_now(gcfg(), FakeProbe(dict(WINDOWED, quns=3))) == "full screen: exampleeditor"  # Direct3D
    assert G.source_now(gcfg(detect_fullscreen=False), FakeProbe(FULL)) == ""


def test_a_launchers_helper_window_is_not_play_but_a_game_still_is():
    # quiet: a launcher's embedded browser or overlay filling the screen (synthetic names)
    for helper in ("steamwebhelper.exe", "EpicWebHelper.exe", "EADesktop.exe", "Overwolf.exe",
                   "someunknownlauncherwebhelper.exe"):
        for q in (1, 3):
            assert G.source_now(gcfg(), FakeProbe({"name": helper, "fullscreen": True, "quns": q})) == "", helper
    # fire: a real game, and an unknown process, still turn it on and are named in the source
    assert G.source_now(gcfg(), FakeProbe(FULL)) == "full screen: examplegame"
    assert G.source_now(gcfg(), FakeProbe({"name": "unknownthing.exe", "fullscreen": True, "quns": 1})) == \
        "full screen: unknownthing"
    # a user's own ignore list that lacks the defaults still gets the generic web-helper rule
    assert G.source_now(gcfg(fullscreen_ignore=[]),
                        FakeProbe({"name": "launcherwebhelper.exe", "fullscreen": True, "quns": 1})) == ""
    # the status line names the process it counted
    rec = {"on": True, "source": "full screen: examplegame", "since": NOW}
    assert "full screen: examplegame" in G.describe(rec, NOW)


def test_the_games_list_a_launcher_and_the_hand_switch_each_turn_it_on():
    assert G.source_now(gcfg(game_processes=["examplegame"]), FakeProbe(names=["examplegame"])) == \
        "games list: examplegame"
    assert G.source_now(gcfg(), FakeProbe(launcher="steam")) == "launcher: steam"
    assert G.source_now(gcfg(launchers=[]), FakeProbe(launcher="steam")) == ""
    assert G.source_now(gcfg(), FakeProbe(), {"on": True, "until": None}, NOW) == "manual"
    assert G.source_now(gcfg(), FakeProbe(), {"on": True, "until": NOW - 1}, NOW) == ""


def test_it_lingers_after_play_then_ends_and_keeps_its_state_for_the_readers():
    c = gcfg(linger=600.0)
    assert G.evaluate(c, FakeProbe(FULL), NOW)["on"]
    g = G.evaluate(c, FakeProbe(), NOW + 300)
    assert g["on"] and g["source"] == "lingering after full screen: examplegame"
    assert "ends in" in G.describe(g, NOW + 300)
    g = G.evaluate(c, FakeProbe(), NOW + 601)
    assert not g["on"] and g["ended"] == NOW + 601
    st = G.read_state()
    assert st["on"] is False and st["ended"] == NOW + 601 and st["report"] == c["report"]
    assert G.describe(st, NOW + 601 + 180) == "off (play ended 3 min ago)"


def test_game_off_ends_it_at_once_with_no_linger():
    c = gcfg(linger=600.0)
    G.evaluate(c, FakeProbe(FULL), NOW)
    G.end_now(NOW + 5)
    assert not G.evaluate(c, FakeProbe(), NOW + 6)["on"]


def test_a_probe_that_cannot_tell_reads_as_not_playing():
    g = G.evaluate(gcfg(game_processes=["examplegame"]), Broken(), NOW)
    assert g["on"] is False and g["error"] == "RuntimeError"
    assert G.Probe().foreground() is None                    # conftest: the live probes are off in tests
    assert G.Probe().process_names() == [] and G.Probe().launcher(["steam"]) == ""


def test_ramwatch_status_shows_game_mode_and_the_jobs_it_holds():
    rec = {"on": True, "source": "full screen: examplegame", "since": NOW - 600}
    held = [{"id": 3, "game_held": NOW}, {"id": 4}]
    line = W.game_line(NOW, rec, held)
    assert line.startswith("game mode: on (full screen: examplegame) for 10 min; 1 window job held until play ends")
    assert "local models: the wake digest agent" in line      # what is held for the local models (#787)
    assert "the GPU is not checked yet" in line               # no /api/ps read this spell: no claim (#855)
    assert "none is loaded" not in line
    assert W.game_line(NOW, {"on": False}, []) == "game mode: off"
    W.write_json("pressure.json", {"time": NOW, "reading": {}, "stale_after": 900})
    lines = W.status_lines(W.read_json("pressure.json"), NOW, game_rec=rec, waiting=held)
    assert any(x.startswith("game mode: on (full screen") for x in lines)


# ---- which jobs show a window --------------------------------------------------------------------------------
def test_jobs_are_classed_by_flag_kind_command_and_recipe():
    c = gcfg()
    assert G.shows_window(["example-cli", "x"], "drive", c) and G.shows_window(["x"], "emulator", c)
    assert G.shows_window(["x"], None, c, flag=True)
    assert G.shows_window("flutter drive --target=t.dart", None, c)
    assert G.shows_window(["npx", "playwright", "test", "--headed"], "test", c)
    assert not G.shows_window(["npx", "playwright", "test"], "test", c)
    assert not G.shows_window(["pytest", "-q"], "test", c) and not G.shows_window(["make"], "build", c)
    assert not G.shows_window("Start-Process example.exe -WindowStyle Hidden", None, c)   # marked hidden
    recs = [{"match": "example-app.exe", "start": "minimized"}]
    assert G.shows_window(["example-app.exe", "--demo"], None, c, recs)


def test_recipes_are_read_from_the_project_and_say_how_to_run_hidden(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "gnomonkit-hidden-runs.json").write_text(json.dumps({"recipes": [
        {"match": "example-tool drive", "hidden": "example-tool drive --headless"},
        {"match": "example-app.exe", "start": "minimized"}, {"bad": 1}]}), encoding="utf-8")
    (proj / "sub").mkdir()
    recs = G.recipes(str(proj / "sub"))
    assert [r["match"] for r in recs] == ["example-tool drive", "example-app.exe"]
    assert G.hidden_run(["example-tool", "drive", "--fast"], recs) == (["example-tool drive --headless --fast"], False)
    assert G.hidden_run(["example-app.exe", "--demo"], recs) == (["example-app.exe", "--demo"], True)
    assert G.hidden_run(["other"], recs) is None
    window, hidden = Q.classify(["example-tool", "drive"], None, qcfg(), str(proj))
    assert window and hidden == (["example-tool drive --headless"], False)
    (proj / ".claude" / "gnomonkit-hidden-runs.json").write_text("{not json", encoding="utf-8")
    assert G.recipes(str(proj)) == []


# ---- the queue during play (the issue's done-when) ------------------------------------------------------------
def test_a_drive_job_queues_and_waits_while_a_build_runs_at_low_priority():
    drive = enqueue("drive", kind="drive", cmd=["example-cli", "drive"])
    build = enqueue("build", kind="build", cmd=["make"])
    started, why, _ = start(drive, PLAYING)
    assert not started and why.startswith("held for game mode (full screen: examplegame)")
    started, _, state = start(build, PLAYING)                  # the held drive steps aside
    assert started
    b = next(j for j in state["jobs"] if j["id"] == build["id"])
    d = next(j for j in state["jobs"] if j["id"] == drive["id"])
    assert b["game_low"] and not b["run_hidden"] and d["game_held"] == NOW + 1 and d["state"] == "waiting"
    assert "held for game mode" in "\n".join(Q.text_lines(Q.snapshot(NOW + 2)))


def test_a_job_started_during_play_runs_below_normal_priority():
    build = Q.new_job("build", GB, "build", False, False, 0, cmd=["make"])   # run_in_slot enqueues it
    seen = {}

    def runner(cmd, cwd, **opts):
        seen.update(opts, cmd=cmd)
        return 0
    rc = Q.run_in_slot(build, qcfg(), ["make"], runner=runner, free_fn=lambda: 60 * GB, plan_fn=dict,
                       watch_fn=lambda: "", game_fn=lambda: PLAYING, out=open(os.devnull, "w"))
    assert rc == 0 and seen == {"low": True, "cmd": ["make"]}
    opts = Q.launch_options(low=True)
    if os.name == "nt":
        assert opts["creationflags"] == Q.BELOW_NORMAL
    else:
        assert "preexec_fn" in opts
    plain = []
    Q.run_in_slot(Q.new_job("b2", GB, "build", False, False, 0, cmd=["make"]), qcfg(), ["make"], runner=lambda c, w: plain.append(c) or 0,
                  free_fn=lambda: 60 * GB, plan_fn=dict, watch_fn=lambda: "", game_fn=lambda: OFF)
    assert plain == [["make"]]                                 # not playing: started as before, no options


def test_during_play_the_queues_jobs_stay_within_the_memory_share():
    first = enqueue("build", kind="build", est=12)
    second = enqueue("tests", kind="test", est=10)
    assert start(first, PLAYING)[0]                            # alone: one job always runs
    started, why, _ = start(second, PLAYING)                   # 12 + 10 GB > 30% of 64 GB
    assert not started and "game.memory_share_pct" in why
    assert start(second, OFF)[0]                               # not playing: the share does not apply


def test_with_the_hidden_setting_a_window_job_with_a_recipe_runs_now_hidden():
    hidden = (["example-tool drive --headless"], False)
    j = enqueue("drive", kind="drive", cmd=["example-tool", "drive"], hidden=hidden)
    assert not start(j, PLAYING)[0]                            # default: wait
    c = gcfg(window_jobs="hidden")
    started, _, state = Q.try_start(j["id"], qcfg(game=c), now=NOW + 2, free_fn=lambda: 60 * GB, plan_fn=dict,
                                    watch_fn=lambda: "", game_fn=lambda: PLAYING)
    assert started
    rec = next(x for x in state["jobs"] if x["id"] == j["id"])
    cmd, opts, note = Q.launch_plan(rec, ["example-tool", "drive"])
    assert cmd == ["example-tool drive --headless"] and opts == {"low": True, "env": {Q.WINDOW_ENV: "1"}}
    assert "runs hidden" in note
    assert rec["game_waited"] == 1.0
    no_recipe = enqueue("emu", kind="emulator", cmd=["emulator", "-avd", "x"])
    assert not Q.try_start(no_recipe["id"], qcfg(game=c), now=NOW + 3, free_fn=lambda: 60 * GB, plan_fn=dict,
                           watch_fn=lambda: "", game_fn=lambda: PLAYING)[0]   # hidden, but no recipe: it waits


def test_a_minimized_recipe_starts_the_window_minimized():
    rec = {"id": 1, "run_hidden": True, "hidden_cmd": ["example-app.exe", "--demo"], "hidden_min": True,
           "game_low": True}
    cmd, opts, note = Q.launch_plan(rec, ["example-app.exe", "--demo"])
    assert opts == {"minimized": True, "low": True} and "minimized" in note
    if os.name == "nt":
        si = Q.launch_options(minimized=True)["startupinfo"]
        assert si.wShowWindow == Q.SW_SHOWMINNOACTIVE


def test_when_play_ends_every_held_job_starts_in_its_turn_and_the_wait_is_reported():
    a = enqueue("drive a", kind="drive")
    b = enqueue("drive b", kind="drive")
    assert not start(a, PLAYING)[0] and not start(b, PLAYING)[0]
    held = Q.snapshot(NOW + 2)["waiting"]
    rep = JQ.game_report(NOW + 2, {"on": True, "source": "full screen: examplegame", "since": NOW}, Q.snapshot(NOW + 2), [])
    assert [j["id"] for j in rep["held"]] == [a["id"], b["id"]] and all(j.get("game_held") for j in held)
    on_lines = JQ.game_lines(NOW + 2, rep)
    assert on_lines[0].startswith("game mode: on (full screen: examplegame)") and "drive a" in on_lines[0]
    later = NOW + 1 + 1800
    started, why, _ = start(b, OFF, now=later)                 # b is behind a: it does not jump the line
    assert not started and "#%s" % a["id"] in why
    assert start(a, OFF, now=later)[0] and start(b, OFF, now=later + 1)[0]
    snap = Q.snapshot(later + 2)
    assert {j["id"]: j["game_waited"] for j in snap["running"]} == {a["id"]: 1800.0, b["id"]: 1801.0}
    Q.release(a["id"], rc=0, now=later + 60)
    log = [json.loads(x) for x in Path(Q.log_path()).read_text(encoding="utf-8").splitlines()]
    assert log[-1]["game_waited"] == 1800.0 and log[-1]["window"] is True
    state = {"on": False, "ended": later, "report": 4 * 3600}
    lines = JQ.game_lines(later + 120, JQ.game_report(later + 120, state, Q.snapshot(later + 120)))
    assert lines == ["game mode ended 2 min ago; held jobs that started: %s after 30 min; %s after 30 min" % (
        JQ._job(log[-1]), JQ._job(next(j for j in Q.snapshot(later + 120)["running"] if j["id"] == b["id"])))]
    assert JQ.game_lines(later + 5 * 3600, JQ.game_report(later + 5 * 3600, state, {"running": [], "waiting": []})) == []


def test_the_board_shows_a_game_mode_section_only_when_there_is_something_to_say():
    from interjector import board as BD
    rep = {"on": True, "source": "manual", "since": NOW, "ended": None,
           "held": [{"id": 7, "label": "drive", "est": GB, "cwd": "/work/example", "game_held": NOW}], "started": []}
    html = BD._game_block(rep, NOW + 60)
    assert "Game mode" in html and "game mode: on (manual) for 1 min" in html and "#7 drive" in html
    assert BD._game_block(None, NOW) == "" and BD._game_block({}, NOW) == ""


def test_the_brief_tells_sessions_how_window_jobs_run_during_play():
    note = JQ.queue_note(None)
    assert "--window" in note and "gnomonkit-hidden-runs.json" in note and "refused" in note


# ---- the guard -----------------------------------------------------------------------------------------------
def test_the_guard_refuses_a_direct_window_command_during_play_and_names_the_route(tmp_path):
    cwd = str(tmp_path)
    playing = FakeProbe(FULL)
    words, source = game_guard.check("cd app && flutter drive --target=t.dart", cwd, probe=playing, now=NOW)
    assert words == "flutter drive" and source == "full screen: examplegame"
    text = game_guard.message(words, source, prog="gnomonkit")
    assert "gnomonkit queue run --window -- <the same command>" in text and "when play ends" in text
    assert "carry on" in text and "terminal" not in text.lower()
    assert "started in the background" in text                # a foreground wait is ended by the shell's time limit
    import gk_blocks as B
    assert text.endswith(B.footer("game_mode")) and "Switches: guard switches" in text


def test_the_guard_lets_through_the_queue_route_hidden_runs_other_work_and_any_doubt(tmp_path):
    cwd, playing = str(tmp_path), FakeProbe(FULL)
    for cmd in ('gnomonkit queue run --kind drive -- flutter drive --target=t.dart',
                '"python" "gnomonkit.py" queue run --window -- flutter run -d windows',
                "flutter drive --headless", "pytest -q", "git status", "flutter build windows"):
        assert game_guard.check(cmd, cwd, probe=playing, now=NOW) is None, cmd
    assert game_guard.check("flutter run && gnomonkit queue run -- x", cwd, probe=playing, now=NOW)
    lingering = game_guard.check("flutter run", cwd, probe=FakeProbe(WINDOWED), now=NOW + 60)
    assert lingering and lingering[1].startswith("lingering after")    # a quick switch away is still play
    G.end_now(NOW + 61)
    assert game_guard.check("flutter run", cwd, probe=FakeProbe(WINDOWED), now=NOW + 62) is None  # not playing
    assert game_guard.check("flutter run", cwd, probe=Broken(), now=NOW + 63) is None            # cannot tell


def test_the_guard_lets_a_help_or_version_only_launch_through_for_every_launch_kind(tmp_path):
    cwd, playing = str(tmp_path), FakeProbe(FULL)
    for cmd in ("flutter drive -h", "flutter drive --help", "flutter run help", "flutter run --version", "emulator -h",
                "playwright codegen --help", "playwright open -h", "electron -h", "godot -h", "chrome --version",
                "flutter drive -h | head", "git status && flutter drive --help", "make -h; cypress open -h"):
        assert game_guard.check(cmd, cwd, probe=playing, now=NOW) is None, cmd
    for cmd in ("flutter drive -h && flutter drive --target=t.dart",       # a chained real launch
                "flutter drive --target -h", "flutter drive --target=t.dart -h",   # help word as a value or later
                "flutter drive help.dart", "flutter run -d windows", "emulator -avd -h",
                "electron . -h", "Start-Process -h", "start help", "explorer -h", "tool --headed -h",
                "echo -h; flutter run",
                "chrome -h https://x.test", "chrome help", "playwright open help", "electron help", "godot help",
                "flutter drive -h --target=t.dart", "flutter drive -h $(flutter run -d windows)",
                "cmd /c flutter drive -h && flutter run"):
        assert game_guard.check(cmd, cwd, probe=playing, now=NOW), cmd


def _hook(payload, env):
    return subprocess.run([sys.executable, str(CORE / "hooks" / "game_guard.py")], input=json.dumps(payload),
                          capture_output=True, text=True, env=env, timeout=60, creationflags=NO_WINDOW)


def test_the_hook_blocks_with_exit_2_and_its_switch_loosens_it(home, tmp_path):
    os.makedirs(home / "ram", exist_ok=True)
    (home / "ram" / "game.json").write_text(json.dumps({"on": True, "since": NOW, "until": None}), encoding="utf-8")
    env = dict(os.environ, GNOMONKIT_HOME=str(home), GNOMONKIT_GAME_PROBE="off")
    payload = {"tool_name": "Bash", "tool_input": {"command": "flutter run -d windows"}, "cwd": str(tmp_path),
               "session_id": "s-example"}
    r = _hook(payload, env)
    assert r.returncode == 2 and "game mode is on (manual)" in r.stderr and "queue run --window" in r.stderr
    assert _hook(dict(payload, tool_input={"command": "pytest -q"}), env).returncode == 0
    assert _hook(dict(payload, tool_name="Read"), env).returncode == 0
    off = _hook(payload, dict(env, GNOMONKIT_GAME_GUARD="off"))
    assert off.returncode == 0 and off.stdout == "" and off.stderr == ""
    (home / "ram" / "game.json").unlink()                       # what `ramwatch game off` does, then end_now
    G.end_now()
    assert _hook(payload, env).returncode == 0                  # not playing
    r = subprocess.run([sys.executable, str(CORE / "hooks" / "game_guard.py")], input="not json",
                       capture_output=True, text=True, env=env, timeout=60, creationflags=NO_WINDOW)
    assert r.returncode == 0                                    # a broken payload fails open


# ---- game libraries: play seen with nothing configured -------------------------------------------------------
class LibProbe(FakeProbe):
    """A desktop with launcher libraries and running programs, nothing on the games list."""

    def __init__(self, roots=(), paths=(), unload=None, **kw):
        super().__init__(**kw)
        self.roots, self.paths, self.unload_calls, self.unload_result = list(roots), list(paths), [], unload

    def library_roots(self, extra=()):
        return list(extra) + self.roots

    def process_paths(self):
        return list(self.paths)

    def unload_models(self, server):
        self.unload_calls.append(server)
        if isinstance(self.unload_result, Exception):
            raise self.unload_result
        return list(self.unload_result or [])


def test_the_launchers_own_files_name_their_game_libraries(tmp_path):
    steam = tmp_path / "launcher-a"
    (steam / "steamapps").mkdir(parents=True)
    other = tmp_path / "library-two"
    vdf = '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % (
        str(steam).replace("\\", "\\\\"), str(other).replace("\\", "\\\\"))
    (steam / "steamapps" / "libraryfolders.vdf").write_text(vdf, encoding="utf-8")
    assert G.steam_roots(str(steam)) == [os.path.join(str(steam), "steamapps", "common"),
                                         os.path.join(str(other), "steamapps", "common")]
    assert G.steam_roots("") == []

    manifests = tmp_path / "manifests"
    manifests.mkdir()
    (manifests / "A1.item").write_text(json.dumps({"InstallLocation": str(tmp_path / "games" / "ExampleQuest")}),
                                       encoding="utf-8")
    (manifests / "B2.item").write_text("not json", encoding="utf-8")
    (manifests / "notes.txt").write_text("{}", encoding="utf-8")
    assert G.epic_roots(str(manifests)) == [str(tmp_path / "games" / "ExampleQuest")]
    assert G.epic_roots(str(tmp_path / "missing")) == []

    drive = tmp_path / "drive"
    drive.mkdir()
    (drive / ".GamingRoot").write_bytes(b"RGBX" + b"\x01\x00\x00\x00" + "ExampleGames\x00".encode("utf-16-le"))
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / ".GamingRoot").write_bytes(b"XXXX1234")
    assert G.xbox_roots([str(drive), str(bad), str(tmp_path / "none")]) == [os.path.join(str(drive), "ExampleGames")]


def test_a_program_from_a_game_library_turns_game_mode_on_with_nothing_configured(tmp_path):
    root = str(tmp_path / "library" / "steamapps" / "common")
    game = os.path.join(root, "Example Quest", "bin", "ExampleQuest.exe")
    tool = str(tmp_path / "tools" / "example-editor.exe")
    cfg = gcfg()
    assert cfg["game_processes"] == [] and cfg["detect_libraries"]          # nothing set by the user
    assert G.source_now(cfg, LibProbe([root], [tool, game])) == "game library: examplequest"
    assert G.source_now(cfg, LibProbe([root], [tool])) == ""                # nothing from a library runs
    assert G.source_now(cfg, LibProbe([], [game])) == ""                    # no library found
    assert G.source_now(gcfg(detect_libraries=False), LibProbe([root], [game])) == ""
    assert G.source_now(gcfg(library_roots=[str(tmp_path / "tools")]), LibProbe([], [tool])) == \
        "game library: example-editor"                                      # a folder the user adds
    sibling = str(tmp_path / "library" / "steamapps" / "common-other" / "x.exe")
    assert G.source_now(cfg, LibProbe([root], [sibling])) == ""             # a prefix is not a folder
    rec = G.evaluate(cfg, LibProbe([root], [game]), now=NOW)
    assert rec["on"] and rec["source"] == "game library: examplequest"
    assert G.read_state()["on"]


def test_the_queue_holds_a_window_job_once_library_play_is_seen(tmp_path):
    root = str(tmp_path / "lib")
    G.evaluate(gcfg(), LibProbe([root], [os.path.join(root, "ExampleQuest", "game.exe")]), now=NOW)
    playing = G.read_state()
    drive = enqueue("drive", kind="drive", cmd=["example-cli", "drive"])
    started, why, _ = start(drive, playing)
    assert not started and why.startswith("held for game mode (game library: game)")


def test_the_live_probes_find_no_library_and_no_process_paths_under_the_test_switch():
    assert os.environ.get("GNOMONKIT_GAME_PROBE") == "off"
    assert G.Probe().library_roots(["/example/extra"]) == ["/example/extra"]
    assert G.Probe().process_paths() == [] and G.Probe().unload_models("http://127.0.0.1:9") == []


# ---- local models: free the GPU on entering game mode --------------------------------------------------------
def test_entering_game_mode_unloads_the_local_models_and_every_reading_checks_again():
    probe = LibProbe(fg=FULL, unload=["example-model:7b"])
    rec = G.evaluate(gcfg(), probe, now=NOW, unload=True)
    assert rec["on"] and rec["unloaded"] == ["example-model:7b"] and probe.unload_calls == ["http://127.0.0.1:11434"]
    assert rec["model_event"]["kind"] == "game start"
    rec = G.evaluate(gcfg(), probe, now=NOW + 60, unload=True)         # the same spell: checked again (#855)
    assert len(probe.unload_calls) == 2 and rec["model_event"]["kind"] == "came back"
    assert rec["unloaded"] == ["example-model:7b"]                     # what play started with stays recorded
    G.evaluate(gcfg(), probe, now=NOW + 120)                           # the queue and guard never unload
    assert len(probe.unload_calls) == 2
    G.end_now(NOW + 200)
    rec = G.evaluate(gcfg(), probe, now=NOW + 300, unload=True)        # a new spell starts over
    assert len(probe.unload_calls) == 3 and rec["model_event"]["kind"] == "game start"


def test_no_unload_when_switched_off_not_playing_or_the_server_fails():
    off = LibProbe(fg=FULL, unload=["m"])
    G.evaluate(gcfg(unload_models=False), off, now=NOW, unload=True)
    assert off.unload_calls == []
    G.end_now(NOW)
    idle = LibProbe(fg=WINDOWED, unload=["m"])
    G.evaluate(gcfg(), idle, now=NOW, unload=True)
    assert idle.unload_calls == []
    G.end_now(NOW + 1)
    broken = LibProbe(fg=FULL, unload=RuntimeError("server gone"))
    rec = G.evaluate(gcfg(), broken, now=NOW + 2, unload=True)
    assert rec["on"] and rec["unloaded"] == []                         # play still seen


def test_unload_models_asks_the_server_and_unloads_each_model():
    import http.server
    import threading
    calls = []

    class Fake(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body):
            data = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append(("GET", self.path, None))
            self._send({"models": [{"name": "example-a:latest", "model": "example-a:latest"},
                                   {"model": "example-b:3b"}, {"size": 1}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))
            calls.append(("POST", self.path, body))
            self._send({"done": True})

    srv = http.server.HTTPServer(("127.0.0.1", 0), Fake)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        url = "http://127.0.0.1:%d" % srv.server_address[1]
        assert G.unload_models(url) == ["example-a:latest", "example-b:3b"]
    finally:
        srv.shutdown()
        srv.server_close()
    assert calls == [("GET", "/api/ps", None),
                     ("POST", "/api/generate", {"model": "example-a:latest", "keep_alive": 0}),
                     ("POST", "/api/generate", {"model": "example-b:3b", "keep_alive": 0})]
    assert G.unload_models(url) == []                                  # no server now: quiet
    assert G.unload_models("") == []


def test_the_memory_watch_pass_and_the_hand_switch_are_the_ones_that_unload():
    src = Path(W.__file__).read_text(encoding="utf-8")
    assert "write=not dry_run, unload=True, sample=\"burst\")" in src and "now=now, unload=True)" in src


# ---- #783: play is what the machine is doing, not a window --------------------------------------------------
class LoadProbe(FakeProbe):
    """A probe that also reads load: `readings` is the list of what each sample sees, in order."""

    def __init__(self, readings, fg=None, **kw):
        super().__init__(fg, **kw)
        self.readings = list(readings)
        self.taken = 0

    def load(self, cfg):
        got = self.readings[min(self.taken, len(self.readings) - 1)]
        self.taken += 1
        return got


def lcfg(**kw):
    c = G.defaults()
    c.update(load_window=60.0, load_gpu=40.0, load_cpu=25.0, window_alone=False)
    c.update(kw)
    return c


def run_samples(cfg, probe, steps=7, every=15.0, start=NOW):
    """Evaluate every `every` seconds `steps` times, as the memory watch does; returns the last record."""
    rec = None
    for i in range(steps):
        rec = G.evaluate(cfg, probe, start + i * every, sample="one")
    return rec


GAME_LOAD = {"name": "examplegame", "cpu": 12.0, "gpu": 78.0}
IDLE = {"name": "examplelauncher", "cpu": 0.5, "gpu": 1.0}


def test_a_launcher_full_screen_and_idle_is_not_play(home):
    probe = LoadProbe([IDLE], fg={"name": "ExampleLauncher.exe", "fullscreen": True, "quns": 1})
    assert run_samples(lcfg(), probe, steps=40)["on"] is False


def test_a_game_under_sustained_load_turns_game_mode_on_within_the_window(home):
    probe = LoadProbe([GAME_LOAD], fg=FULL)
    assert G.evaluate(lcfg(), probe, NOW, sample="one")["on"] is False     # one sample is not sustained
    assert run_samples(lcfg(), probe, steps=3)["on"] is False               # 30 s of 60
    rec = run_samples(lcfg(), probe, steps=6)
    assert rec["on"] and rec["source"] == "load: examplegame (GPU 78% for 75 s)"
    assert G.describe(rec, NOW + 75).startswith("on (load: examplegame (GPU 78% for 75 s))")


def test_cpu_load_counts_and_the_gpu_can_be_ignored(home):
    cpu = {"name": "examplegame", "cpu": 40.0, "gpu": 0.0}
    rec = run_samples(lcfg(), LoadProbe([cpu]))
    assert rec["on"] and "CPU 40%" in rec["source"]
    G.end_now(NOW + 500)
    assert not run_samples(lcfg(load_cpu=0.0), LoadProbe([cpu]), start=NOW + 1000)["on"]   # 0 = ignore the CPU
    assert not run_samples(lcfg(load_gpu=0.0), LoadProbe([GAME_LOAD]), start=NOW + 2000)["on"]


def test_load_from_another_process_each_sample_is_not_one_process_held(home):
    a, b = dict(GAME_LOAD, name="one"), dict(GAME_LOAD, name="two")
    probe = LoadProbe([a, b, a, b, a, b, a])
    assert not run_samples(lcfg(), probe)["on"]


def test_a_dip_in_a_loading_screen_stays_on_through_the_linger(home):
    probe = LoadProbe([GAME_LOAD])
    assert run_samples(lcfg(), probe, steps=6)["on"]
    probe.readings = [IDLE]
    rec = G.evaluate(lcfg(), probe, NOW + 6 * 15 + 30, sample="one")
    assert rec["on"] and rec["source"].startswith("lingering after load: examplegame")
    assert not G.evaluate(lcfg(), probe, NOW + 6 * 15 + 11 * 60, sample="one")["on"]       # the linger runs out


def test_no_reading_means_not_playing(home):
    class NoLoad(FakeProbe):
        def load(self, cfg):
            return None

    assert not run_samples(lcfg(), NoLoad(FULL), steps=10)["on"]
    assert not run_samples(lcfg(), FakeProbe(FULL), steps=10)["on"]          # a probe with no load reading at all


def test_a_window_counts_on_its_own_only_with_the_setting(home):
    assert G.source_now(lcfg(window_alone=True), FakeProbe(FULL)) == "full screen: examplegame"
    assert G.source_now(lcfg(), FakeProbe(FULL, launcher="steam")) == ""
    assert G.source_now(lcfg(window_alone=True), FakeProbe(WINDOWED, launcher="steam")) == "launcher: steam"


def test_which_processes_may_count_the_foreground_and_library_ones_never_the_ignored():
    table = {10: "C:/g/examplegame.exe", 11: "C:/Program Files/Browser/chrome.exe", 12: "C:/tools/ollama.exe",
             13: "C:/lib/steamapps/common/other/other.exe", 14: "C:/x/unknown.exe", 15: "C:/s/steamwebhelper.exe",
             16: "C:/py/python.exe"}
    cfg = lcfg(load_ignore=["chrome", "ollama", "python"], fullscreen_ignore=["steamwebhelper"])
    got = G.eligible(table, 10, ["C:/lib/steamapps"], cfg)
    assert got == {10: "examplegame", 13: "other"}
    assert G.eligible(table, 11, [], cfg) == {}                              # a foreground browser is ignored
    assert G.eligible(table, 12, [], cfg) == {}                              # a local model runtime too
    assert G.eligible(table, 16, [], cfg) == {}                              # and the agents' own tools


def test_the_one_busiest_process_is_picked_and_local_model_load_never_wins():
    elig = {1: "examplegame", 2: "other"}
    gpu = {1: 55.0, 2: 10.0, 99: 95.0}                                       # pid 99 (a model runtime) is not eligible
    got = G.best_load(elig, {1: 0, 2: 0}, {1: 10_000_000, 2: 0}, gpu, 8, 1.0, lcfg())
    assert got["name"] == "examplegame" and got["gpu"] == 55.0 and got["cpu"] == 12.5


def test_the_gpu_counters_are_read_per_process_highest_engine():
    head = ('"(PDH-CSV 4.0)","\\\\H\\GPU Engine(pid_10_luid_0x0_0x1_phys_0_eng_0_engtype_3D)\\Utilization Percentage",'
            '"\\\\H\\GPU Engine(pid_10_luid_0x0_0x1_phys_0_eng_1_engtype_Copy)\\Utilization Percentage",'
            '"\\\\H\\GPU Engine(pid_22_luid_0x0_0x1_phys_0_eng_0_engtype_3D)\\Utilization Percentage"\n')
    text = head + '"12/08/2026 10:00:00.000","61.5","3.0","0.0"\nThe command completed successfully.\n'
    assert G.gpu_by_pid(text) == {10: 61.5, 22: 0.0}
    assert G.gpu_by_pid("") == {} and G.gpu_by_pid("garbage") == {}


def test_the_watch_pass_alone_tells_sustained_load_from_a_spike(home, monkeypatch):
    slept = []
    monkeypatch.setattr(G, "_sleep", lambda s: slept.append(s))
    busy = LoadProbe([GAME_LOAD])
    rec = G.evaluate(lcfg(), busy, NOW, sample="burst")                     # one pass, as the watch runs it
    assert rec["on"] and rec["source"].startswith("load: examplegame (GPU 78%")
    assert len(slept) == 4 and busy.taken == 5                              # samples 15 s apart across the 60 s window
    spike = LoadProbe([GAME_LOAD, IDLE])
    slept.clear()
    assert not G.evaluate(lcfg(), spike, NOW + 5000, sample="burst")["on"]  # a spike ends the burst after two samples
    assert len(slept) == 1
    idle = LoadProbe([IDLE])
    slept.clear()
    G.evaluate(lcfg(), idle, NOW + 9000, sample="burst")
    assert idle.taken == 1 and slept == []                                  # an idle machine costs one sample


def test_the_guard_and_the_queue_never_take_a_sample(home):
    probe = LoadProbe([GAME_LOAD])
    G.evaluate(lcfg(), probe, NOW)
    G.evaluate(lcfg(), probe, NOW + 20, sample="none")
    assert probe.taken == 0
    G.evaluate(lcfg(), probe, NOW + 40, sample="one")
    assert probe.taken == 1 and len(G.read_state()["load_samples"]) == 1


def test_samples_are_capped_and_survive_the_state_file(home):
    probe = LoadProbe([GAME_LOAD])
    run_samples(lcfg(load_window=3600.0), probe, steps=60)
    assert len(G.read_state()["load_samples"]) == G.SAMPLES_MAX
