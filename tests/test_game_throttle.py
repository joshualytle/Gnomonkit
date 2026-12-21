"""Game mode throttles the heavy-job queue: one heavy slot, below-normal priority, applied to jobs already running.

A fake game-mode probe (game_fn) and a fake process list and priority setter stand in for the machine: no test
starts a game, a window or a real process priority change. Names are made up.
"""
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _gamemode as G  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402
from interjector import jobq as JQ  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
PLAYING = {"on": True, "source": "manual", "total": 64 * GB}
OFF = {"on": False, "source": ""}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


def cfg(game_slots=1, **kw):
    game = dict(G.defaults(), heavy_slots=game_slots, memory_share=0.0)
    base = {"floor": 0, "heavy_slots": 4, "estimates": {}, "default_est": GB, "poll": 0.0, "settle": 0.0,
            "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 0.0, "max_wait": 0.0, "game": game}
    base.update(kw)
    return base


def job(label, light=False, cmd=("example-test",)):
    return Q.enqueue(Q.new_job(label, GB, "test", light, False, 0, cmd=list(cmd), cwd="/work/example"), now=NOW)


def start(j, game, **kw):
    return Q.try_start(j["id"], cfg(**kw), now=NOW + 1, free_fn=lambda: 60 * GB, plan_fn=dict,
                       watch_fn=lambda: "", game_fn=lambda: game)


def test_during_play_only_one_heavy_job_runs_and_the_next_says_why():
    a, b = job("suite a"), job("suite b")
    assert start(a, PLAYING)[0]
    started, why, _ = start(b, PLAYING)
    assert not started and "game.heavy_slots" in why and "1 heavy slot" in why and "suite a" in why
    assert start(b, OFF)[0]                                   # not playing: the normal four slots apply


def test_a_light_job_takes_no_game_slot_and_zero_leaves_the_normal_slots():
    heavy, light = job("suite"), job("peek", light=True)
    assert start(heavy, PLAYING)[0] and start(light, PLAYING)[0]
    two = job("suite two")
    assert start(two, PLAYING, game_slots=0)[0]               # 0 = the normal slot count even during play


def test_two_already_running_when_play_starts_block_new_heavy_jobs_without_stopping_them():
    a, b, c = job("a"), job("b"), job("c")
    assert start(a, OFF)[0] and start(b, OFF)[0]
    started, why, state = start(c, PLAYING)
    assert not started and "in use" in why
    assert {j["state"] for j in state["jobs"] if j["id"] in (a["id"], b["id"])} == {"running"}


def fake_machine(job_pid):
    procs = [{"pid": job_pid, "ppid": 1, "created": 100}, {"pid": 501, "ppid": job_pid, "created": 200},
             {"pid": 502, "ppid": 501, "created": 300}, {"pid": 900, "ppid": 1, "created": 50}]
    calls = []

    def setter(pid, low):
        calls.append((pid, low))
        return True
    return procs, calls, setter


def test_play_lowers_the_running_jobs_processes_and_the_end_restores_them():
    a = job("suite")
    start(a, OFF)
    procs, calls, setter = fake_machine(os.getpid())
    seen = []
    got = Q.apply_game_priority(True, procs=lambda: seen.append(1) or procs, setter=setter, normal=lambda p: True)
    assert sorted(got["lowered"]) == [501, 502] and sorted(calls) == [(501, True), (502, True)]
    assert 900 not in got["lowered"] and os.getpid() not in got["lowered"]     # an unrelated process, the wrapper
    again = Q.apply_game_priority(True, procs=lambda: seen.append(1) or procs, setter=setter, normal=lambda p: True)
    assert again == {"lowered": [], "restored": []} and len(seen) == 1         # nothing new: no process list read
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, normal=lambda p: True)
    assert sorted(back["restored"]) == [501, 502] and (501, False) in calls
    assert Q.apply_game_priority(False, procs=lambda: procs, setter=setter, normal=lambda p: True) == {"lowered": [], "restored": []}


def test_a_refresh_lowers_a_child_that_appeared_after_play_started():
    a = job("suite")
    start(a, OFF)
    procs, calls, setter = fake_machine(os.getpid())
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, normal=lambda p: True)
    procs.append({"pid": 503, "ppid": 502, "created": 400})
    got = Q.apply_game_priority(True, procs=lambda: procs, setter=setter, refresh=True, normal=lambda p: True)
    assert got["lowered"] == [503]


def test_a_lease_handed_to_a_session_is_never_lowered():
    lease = Q.enqueue(Q.new_job("lease", GB, "test", False, False, 0, cmd=None, cwd="/work/example"), now=NOW)
    start(lease, OFF)
    procs, calls, setter = fake_machine(os.getpid())
    assert Q.apply_game_priority(True, procs=lambda: procs, setter=setter, normal=lambda p: True) == {"lowered": [], "restored": []}
    assert calls == []


def test_a_job_started_during_play_is_restored_when_play_ends():
    a = job("suite")
    start(a, PLAYING)                                         # started below normal by its launch options
    procs, calls, setter = fake_machine(os.getpid())
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, normal=lambda p: True)
    assert sorted(back["restored"]) == [501, 502]
    assert not Q.load()["jobs"][0].get("game_low")


def test_a_failed_process_list_leaves_everything_as_it_was():
    a = job("suite")
    start(a, OFF)

    def broken():
        raise OSError("no list")
    assert Q.apply_game_priority(True, procs=broken, setter=lambda p, low: True) == {"lowered": [], "restored": []}


def test_the_running_jobs_thread_lowers_when_play_starts():
    a = job("suite")
    start(a, OFF)
    procs, calls, setter = fake_machine(os.getpid())
    stop = threading.Event()

    def game():
        stop.set()                                            # one pass is enough
        return PLAYING
    t = threading.Thread(target=Q.watch_game, args=(a["id"], stop, 1.0),
                         kwargs={"game_fn": game, "procs": lambda: procs, "setter": setter,
                                 "normal": lambda p: True})
    t.start()
    t.join(10)
    assert not t.is_alive() and sorted(calls) == [(501, True), (502, True)]


def test_the_list_and_the_board_say_one_slot_low_priority(capsys, monkeypatch):
    c = cfg()
    assert Q.game_note(c) == "game mode: 1 slot, low priority"
    assert Q.game_note(cfg(game_slots=2)) == "game mode: 2 slots, low priority"
    rep = {"on": True, "source": "manual", "since": NOW, "ended": None, "held": [], "started": [], "heavy_slots": 1}
    assert "heavy jobs: 1 slot, low priority" in JQ.game_lines(NOW + 60, rep)[0]
    old = dict(rep, heavy_slots=None)
    assert "slot" not in JQ.game_lines(NOW + 60, old)[0]


def test_the_setting_ships_with_one_slot():
    assert G.defaults()["heavy_slots"] == 1 and G.settings()["heavy_slots"] == 1


def test_the_process_list_is_read_with_the_queue_lock_free():
    a = job("suite")
    start(a, OFF)
    procs, calls, setter = fake_machine(os.getpid())

    def listing():
        with Q.Lock(timeout=0.5):                             # raises when apply_game_priority still holds it
            pass
        return procs
    got = Q.apply_game_priority(True, procs=listing, setter=setter, normal=lambda p: True)
    assert sorted(got["lowered"]) == [501, 502]


def test_a_process_already_below_normal_is_left_alone_both_ways():
    a = job("suite")
    start(a, OFF)
    procs, calls, setter = fake_machine(os.getpid())
    got = Q.apply_game_priority(True, procs=lambda: procs, setter=setter, normal=lambda p: p != 501)
    assert got["lowered"] == [502] and calls == [(502, True)]
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter)
    assert back["restored"] == [502] and (501, False) not in calls


def test_a_lowered_pid_that_left_the_tree_is_not_restored():
    a = job("suite")
    start(a, OFF)
    procs, calls, setter = fake_machine(os.getpid())
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, normal=lambda p: True)
    gone = [p for p in procs if p["pid"] != 502]             # 502 exited; its pid may belong to another program now
    back = Q.apply_game_priority(False, procs=lambda: gone, setter=setter)
    assert back["restored"] == [501] and (502, False) not in calls
