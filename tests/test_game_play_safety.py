"""Game mode must never make a game stutter (#752 review): a failed reading keeps the throttle and trims nothing,
the hand switch does not empty a running game's memory, lowered processes are always put back, the game and the
foreground app are never lowered, VM caps are lifted when play ends and stay visible until then, and every counter
read and VM command has a hard time limit.

Synthetic data only: made-up process names, pids, VM names and counter text. Fake machines, process lists and
priority setters stand in for the system; the only real processes started are short Python sleeps that test the
time limit.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _gamemode as G  # noqa: E402
from gnomonkit_cmds import _vmcpu as V  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
PLAYING = {"on": True, "source": "manual", "total": 64 * GB}
OFF = {"on": False, "source": ""}


REAL_RESTORE_SOON = Q.restore_orphans_soon


@pytest.fixture(autouse=True)
def no_live_restore(monkeypatch):
    """A release would put processes back on the real machine: the tests check what it is asked to do."""
    asked = []
    monkeypatch.setattr(Q, "restore_orphans_soon", lambda *a, **k: asked.append(1) or "")
    return asked


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_GAME_PROBE", "off")
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raising=False)
    for k in ("RAM_TRIM_USED_PCT", "RAM_COMMIT_HOLD_PCT", "RAM_COMMIT_FLOOR_GB"):
        monkeypatch.delenv("GNOMONKIT_" + k, raising=False)
        monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_" + k, raising=False)
    return tmp_path / "gk"


# ---- the memory watch ----------------------------------------------------------------------------------------
def wcfg(**kw):
    base = {"minutes": 5.0, "trim_used_pct": 85.0, "commit_hold_pct": 92.0, "commit_floor": 4 * GB,
            "trim_cooldown": 900.0, "alert_cooldown": 3600.0, "trim_steps": ["working_sets"],
            "reap": "off", "reap_names": [], "reap_min_age": 1800.0, "worktree_roots": [],
            "game_processes": [], "log_keep": 50, "vm_read": True, "vm_share": 25.0,
            "vm_throttle": "cap-vm {vm} --cores 2", "vm_undo": "uncap-vm {vm}"}
    base.update(kw)
    return base


def mem(used_pct=50):
    t = 64 * GB
    return {"total": t, "free": int(t * (100 - used_pct) / 100), "commit_limit": 128 * GB, "commit_free": 64 * GB}


def proc(pid, name, ppid=1, created=NOW - 7200):
    return {"pid": pid, "ppid": ppid, "name": name, "bytes": GB // 2, "private": GB // 2, "created": created,
            "cmd": "", "session": 1}


def busy(*names, pct=90):
    return {"measured": True, "reason": "", "total_pct": 60.0,
            "vms": [{"name": n, "cpu_pct": float(pct), "vps": 4} for n in names]}


class Fake(W.Machine):
    def __init__(self, used=50, procs=None, vm=None, rc=0, raise_with=None):
        procs = [proc(9, "example-shell")] if procs is None else procs
        self.used, self.procs, self.vm, self.rc, self.raise_with = used, list(procs), vm, rc, raise_with
        self.trims, self.commands = [], []

    def memory(self):
        return mem(self.used)

    def processes(self):
        return self.procs

    def elevated(self):
        return True

    def session(self):
        return 1

    def vm_cpu(self):
        return self.vm or V.not_measured("no hypervisor counters on this system")

    def run_vm_command(self, args):
        self.commands.append(args)
        if self.raise_with:
            raise self.raise_with
        rc = self.rc(args) if callable(self.rc) else self.rc
        return rc, ""

    def trim(self, steps):
        self.trims.append(list(steps))
        return {s: "ok" for s in steps}

    def alert(self, text):
        return "alert sent"

    def isdir(self, p):
        return False


def switch_on(since):
    W.write_json("game.json", {"on": True, "since": since, "until": None})


def vm_log():
    try:
        return [json.loads(x) for x in open(W.path("game-vm.jsonl"), encoding="utf-8")]
    except OSError:
        return []


# M2: switching game mode on by hand while a game already runs must not empty the game's memory.
def test_the_hand_switch_does_not_trim_when_a_listed_game_already_runs():
    switch_on(NOW)
    m = Fake(procs=[proc(5, "SomeGame.exe")])
    rec = W.tick(wcfg(game_processes=["somegame"]), m, now=NOW)
    assert rec["game"]["on"] and rec["game"]["source"] == "manual" and m.trims == []
    assert rec["game"]["others"].startswith("games list")


def test_the_hand_switch_does_not_trim_when_it_was_made_long_ago():
    switch_on(NOW - 3 * 3600)                     # no previous pass (a restart): the switch may be mid-game
    m = Fake()
    W.tick(wcfg(), m, now=NOW)
    assert m.trims == []


def test_the_hand_switch_does_not_trim_after_a_failed_pass_mid_play(monkeypatch):
    switch_on(NOW)
    m = Fake()
    W.tick(wcfg(), m, now=NOW)                    # entry: trimmed once
    assert len(m.trims) == 1
    real = G.evaluate
    monkeypatch.setattr(G, "evaluate", lambda *a, **k: {"on": False, "source": "", "error": "OSError", "time": NOW})
    W.tick(wcfg(), m, now=NOW + 300)
    monkeypatch.setattr(G, "evaluate", real)
    W.tick(wcfg(trim_cooldown=0), m, now=NOW + 600)
    assert len(m.trims) == 1


def test_the_hand_switch_made_just_now_still_trims_once_on_entry():
    switch_on(NOW - 30)
    m = Fake()
    W.tick(wcfg(), m, now=NOW)
    assert len(m.trims) == 1


# M3: a failed game-mode reading is "unknown": the throttle stays, nothing is trimmed, no cap is lifted.
def test_a_failed_reading_keeps_the_throttle_and_trims_nothing(monkeypatch):
    switch_on(NOW - 30)
    calls = []
    monkeypatch.setattr(Q, "apply_game_priority", lambda on, **kw: calls.append(on) or {})
    m = Fake(vm=busy("example-vm"))
    W.tick(wcfg(), m, now=NOW)
    assert calls == [True] and len(m.commands) == 1
    monkeypatch.setattr(G, "evaluate", lambda *a, **k: {"on": False, "source": "", "error": "OSError", "time": NOW})
    m.used = 95                                   # over the trim line, which a "not playing" pass would trim
    rec = W.tick(wcfg(trim_cooldown=0), m, now=NOW + 300)
    assert rec["game"]["on"] and rec["game"]["unknown"] and "unknown" in rec["game"]["source"]
    assert calls == [True] and len(m.trims) == 1 and len(m.commands) == 1      # the entry trim only, no undo
    assert rec["vm_game"]["pending_release"] == ["example-vm"]


def test_the_queue_reads_a_failed_reading_as_the_last_one_and_its_thread_changes_nothing(monkeypatch):
    monkeypatch.setattr(G, "evaluate", lambda *a, **k: {"on": False, "source": "", "error": "OSError"})
    monkeypatch.setattr(G, "read_state", lambda: {"on": True, "source": "manual"})
    g = Q.game_now()
    assert g["on"] and g["unknown"]
    calls = []
    monkeypatch.setattr(Q, "apply_game_priority", lambda on, **kw: calls.append(on))
    stop = threading.Event()

    def unknown():
        stop.set()
        return {"on": False, "source": "unknown", "unknown": True}
    t = threading.Thread(target=Q.watch_game, args=(1, stop, 1.0), kwargs={"game_fn": unknown})
    t.start()
    t.join(10)
    assert calls == []


# M7, M8: VM caps.
def test_a_cap_is_lifted_by_the_pass_when_play_ends_and_logged_both_ways():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"))
    W.tick(wcfg(), m, now=NOW)
    os.remove(W.path("game.json"))
    rec = W.tick(wcfg(), m, now=NOW + 3600)       # play ended (past the linger)
    assert m.commands[-1] == ["uncap-vm", "example-vm"] and rec["vm_game"]["lifted"] == ["example-vm"]
    assert rec["vm_game"]["pending_release"] == [] and W.read_json(W.VM_FILE)["applied"] == {}
    assert any("VM cap lifted" in x for x in W.status_lines(rec, now=NOW + 3600))
    assert [(e["action"], e["ok"]) for e in vm_log() if "action" in e] == [("cap", True), ("undo", True)]


def test_a_failed_undo_stays_visible_and_is_tried_again_each_pass(capsys):
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"), rc=lambda a: 0 if a[0] == "cap-vm" else 4)
    W.tick(wcfg(), m, now=NOW)
    os.remove(W.path("game.json"))
    rec = W.tick(wcfg(), m, now=NOW + 3600)
    lines = W.status_lines(rec, now=NOW + 3600)
    assert rec["vm_game"]["pending_release"] == ["example-vm"]
    assert any(x.startswith("VM cap NOT lifted: example-vm: exit 4") for x in lines)
    m.rc = 0
    rec = W.tick(wcfg(), m, now=NOW + 3900)
    assert rec["vm_game"]["lifted"] == ["example-vm"] and [c[0] for c in m.commands].count("uncap-vm") == 2
    Q.cmd_list(type("A", (), {"json": False})())  # the queue list names no cap once it is lifted
    assert "VM cap" not in capsys.readouterr().out


def test_the_queue_list_names_a_cap_still_applied(capsys):
    W.write_json(W.VM_FILE, {"applied": {"example-vm": {"time": NOW, "undo": "uncap-vm {vm}"}}})
    Q.cmd_list(type("A", (), {"json": False})())
    assert "VM cap applied to example-vm: an ordinary cap is lifted when play ends" in capsys.readouterr().out


def test_no_cap_is_applied_without_an_undo_command_and_the_status_says_why():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"))
    rec = W.tick(wcfg(vm_undo=""), m, now=NOW)
    assert m.commands == [] and rec["vm_game"]["applied"] == []
    assert "game.vm_undo_command" in rec["vm_game"]["failed"][0]


def test_a_cap_program_that_cannot_start_is_not_taken_as_applied():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"), raise_with=FileNotFoundError("no such program"))
    rec = W.tick(wcfg(), m, now=NOW)
    assert rec["vm_game"]["pending_release"] == [] and "could not run" in rec["vm_game"]["failed"][0]


def test_a_failed_cap_is_logged_with_its_result():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"), rc=3)
    W.tick(wcfg(), m, now=NOW)
    caps = [e for e in vm_log() if e.get("action") == "cap"]
    assert len(caps) == 1 and caps[0]["ok"] is False and caps[0]["detail"].startswith("exit 3")


def test_a_command_that_runs_over_its_limit_is_a_failure_not_a_stuck_pass():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"), raise_with=V.TimedOut("cap-vm ran over 30s and was stopped"))
    rec = W.tick(wcfg(), m, now=NOW)
    assert rec["vm_game"]["failed"] and "ran over" in rec["vm_game"]["failed"][0]
    assert rec["vm_game"]["pending_release"] == ["example-vm"]     # stopped part way: the undo still runs
    os.remove(W.path("game.json"))
    m.raise_with = None
    W.tick(wcfg(), m, now=NOW + 3600)
    assert m.commands[-1] == ["uncap-vm", "example-vm"]


def test_the_pass_stops_running_commands_once_its_time_budget_is_spent(monkeypatch):
    monkeypatch.setattr(W, "VM_PASS_BUDGET_S", -1)
    switch_on(NOW - 30)
    m = Fake(vm=busy("vm-a", "vm-b"))
    rec = W.tick(wcfg(), m, now=NOW)
    assert m.commands == [] and rec["vm_game"]["found"] == []          # not found yet: the next pass tries
    monkeypatch.setattr(W, "VM_PASS_BUDGET_S", 90)
    W.tick(wcfg(), m, now=NOW + 300)
    assert sorted(c[1] for c in m.commands) == ["vm-a", "vm-b"]


def test_a_pass_and_a_release_never_run_at_the_same_time(monkeypatch):
    monkeypatch.setattr(W, "VM_TICK_LOCK_WAIT_S", 0.2)
    monkeypatch.setattr(W, "VM_RELEASE_LOCK_WAIT_S", 0.2)
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"))
    with W.VmLock(1):
        rec = W.tick(wcfg(), m, now=NOW)
        assert m.commands == [] and rec["vm_game"]["skipped"]
        assert "try again" in W.vm_release(wcfg(), m)[0]
    W.tick(wcfg(), m, now=NOW + 300)
    assert m.commands == [["cap-vm", "example-vm", "--cores", "2"]]


def test_a_corrupt_cap_file_does_not_break_the_release():
    W.write_json(W.VM_FILE, ["not", "a", "record"])
    assert W.vm_release(wcfg(), Fake()) == ["no VM cap is applied"]


# MF3: a corrected undo setting is the one that runs, and the status names it.
def test_a_corrected_undo_setting_replaces_a_broken_stored_one():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"), rc=lambda a: 0 if a[0] in ("cap-vm", "fixed-uncap") else 2)
    W.tick(wcfg(vm_undo="broken-uncap {vm}"), m, now=NOW)
    os.remove(W.path("game.json"))
    rec = W.tick(wcfg(vm_undo="broken-uncap {vm}"), m, now=NOW + 3600)
    line = next(x for x in W.status_lines(rec, now=NOW + 3600) if x.startswith("VM cap NOT lifted"))
    assert "broken-uncap {vm}" in line and "game.vm_undo_command" in line
    rec = W.tick(wcfg(vm_undo="fixed-uncap {vm}"), m, now=NOW + 3900)
    assert m.commands[-1] == ["fixed-uncap", "example-vm"]
    # a changed undo that exits 0 is not proof the cap is off: the record stays, marked for a check
    assert rec["vm_game"]["lifted"] == [] and rec["vm_game"]["pending_release"] == []
    lines = W.status_lines(rec, now=NOW + 3900)
    assert any(x.startswith("VM cap to CHECK: example-vm") and "fixed-uncap" in x and "broken-uncap" in x
               for x in lines)
    W.tick(wcfg(vm_undo="fixed-uncap {vm}"), m, now=NOW + 4200)
    assert [c[0] for c in m.commands].count("fixed-uncap") == 1          # not run again
    assert W.vm_release(wcfg(), m, lifted=["example-vm"]) == ["example-vm: cap record cleared (checked by the user)"]
    assert W.read_json(W.VM_FILE)["applied"] == {}


def test_the_undo_stored_with_the_cap_still_lifts_it_and_drops_the_record():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"))
    W.tick(wcfg(), m, now=NOW)
    os.remove(W.path("game.json"))
    rec = W.tick(wcfg(), m, now=NOW + 3600)
    assert rec["vm_game"]["lifted"] == ["example-vm"] and rec["vm_game"]["verify"] == []


# N1, N5, N6, N4, N3
def test_a_cap_is_recorded_before_its_command_runs():
    switch_on(NOW - 30)
    seen = []

    class Watching(Fake):
        def run_vm_command(self, args):
            seen.append((W.read_json(W.VM_FILE) or {}).get("applied", {}).get("example-vm"))
            return 0, ""
    W.tick(wcfg(), Watching(vm=busy("example-vm")), now=NOW)
    assert seen and seen[0]["unsure"] is True
    assert "unsure" not in W.read_json(W.VM_FILE)["applied"]["example-vm"]


def test_a_refused_cap_is_logged_and_failures_leave_the_status_when_play_ends():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"))
    W.tick(wcfg(vm_undo=""), m, now=NOW)
    assert [e["ok"] for e in vm_log() if e.get("action") == "cap"] == [False]
    os.remove(W.path("game.json"))
    rec = W.tick(wcfg(vm_undo=""), m, now=NOW + 3600)
    assert rec["vm_game"]["failed"] == []


def test_the_status_says_when_the_reading_fails_or_the_vm_part_fails():
    rec = {"time": NOW, "game": {"on": True, "source": "unknown (the reading failed: OSError)", "unknown": True},
           "vm_game": {"error": "OSError"}, "reading": {}}
    W.write_json(W.VM_FILE, {"applied": {"example-vm": {"time": NOW}}})
    lines = W.status_lines(rec, now=NOW)
    assert any(x.startswith("game mode reading FAILED") for x in lines)
    assert any("VM part failed" in x for x in lines) and any("example-vm" in x for x in lines)


def test_an_unread_process_list_blocks_the_entry_trim():
    switch_on(NOW - 30)
    m = Fake(procs=())
    W.tick(wcfg(), m, now=NOW)
    assert m.trims == []


# ---- time limits and decoding --------------------------------------------------------------------------------
def test_a_hung_command_is_killed_at_its_limit():
    t = time.monotonic()
    with pytest.raises(V.TimedOut):
        V.run_bounded([sys.executable, "-c", "import time; time.sleep(30)"], 1)
    assert time.monotonic() - t < 15


def test_a_child_holding_the_output_open_does_not_hold_the_caller():
    code = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)']); "
            "print('done')")
    t = time.monotonic()
    rc, text = V.run_bounded([sys.executable, "-c", code], 10)
    assert rc == 0 and "done" in text and time.monotonic() - t < 5


def test_a_hung_command_is_killed_with_everything_it_started(tmp_path):
    mark = tmp_path / "grandchild.pid"
    code = ("import subprocess, sys, time; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "open(sys.argv[1], 'w').write(str(p.pid)); time.sleep(60)")
    with pytest.raises(V.TimedOut):
        V.run_bounded([sys.executable, "-c", code, str(mark)], 3)
    pid = int(mark.read_text())
    end = time.monotonic() + 10
    while Q.pid_alive(pid) and time.monotonic() < end:
        time.sleep(0.2)
    assert not Q.pid_alive(pid)


def test_a_counter_read_that_hangs_is_not_measured():
    def hang(args):
        raise V.TimedOut("typeperf ran over")
    r = V.read(run=hang, windows=True)
    assert r["measured"] is False and "stopped" in r["reason"]


def test_the_vm_command_has_a_hard_limit(monkeypatch):
    monkeypatch.setattr(W, "VM_COMMAND_TIMEOUT_S", 1)
    with pytest.raises(V.TimedOut):
        W.Machine().run_vm_command([sys.executable, "-c", "import time; time.sleep(30)"])


def test_tool_output_is_read_in_the_console_code_page():
    raw = "Virtual Processor(café:Hv VP 0)".encode("cp850")
    assert V.decode(raw, "cp850") == "Virtual Processor(café:Hv VP 0)"
    assert V.decode(b"\xff\xfe odd", "utf-8")                          # never raises
    assert V.decode(b"abc", "no-such-codepage") == "abc"


# ---- the queue's processes -----------------------------------------------------------------------------------
def qcfg():
    game = dict(G.defaults(), heavy_slots=1, memory_share=0.0)
    return {"floor": 0, "heavy_slots": 4, "estimates": {}, "default_est": GB, "poll": 0.0, "settle": 0.0,
            "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 0.0, "max_wait": 0.0, "game": game}


def running_job(label="suite"):
    j = Q.enqueue(Q.new_job(label, GB, "test", False, False, 0, cmd=["example-test"], cwd="/work/example"), now=NOW)
    Q.try_start(j["id"], qcfg(), now=NOW + 1, free_fn=lambda: 60 * GB, plan_fn=dict, watch_fn=lambda: "",
                game_fn=lambda: OFF)
    return j


def tree(root):
    return [{"pid": root, "ppid": 1, "created": 100, "name": "python"},
            {"pid": 501, "ppid": root, "created": 200, "name": "example-tool"},
            {"pid": 502, "ppid": 501, "created": 300, "name": "example-child"},
            {"pid": 900, "ppid": 1, "created": 50, "name": "other"}]


def recorder(ok=True):
    calls = []

    def setter(pid, low):
        calls.append((pid, low))
        return ok(pid, low) if callable(ok) else ok
    return calls, setter


KW = {"normal": lambda p: True, "protect": lambda procs: set()}


def test_an_empty_process_list_at_play_end_keeps_the_record_for_the_next_pass():
    running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    assert Q.apply_game_priority(False, procs=lambda: [], setter=setter, **KW)["restored"] == []
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, **KW)
    assert sorted(back["restored"]) == [501, 502]


def test_a_refused_restore_is_tried_again_and_the_rest_is_dropped():
    running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    calls2, refuse_501 = recorder(lambda pid, low: pid != 501)
    assert Q.apply_game_priority(False, procs=lambda: procs, setter=refuse_501, **KW)["restored"] == [502]
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, **KW)
    assert back["restored"] == [501]
    assert not Q.load()["jobs"][0].get("game_lowered")


def test_a_process_that_outlives_its_job_is_restored_when_play_ends():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.release(j["id"], rc=0)                      # the job ended during play; 501 and 502 still run
    assert sorted(p for p, _ in Q.load()["game_orphans"]) == [501, 502]
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, **KW)
    assert sorted(back["restored"]) == [501, 502] and "game_orphans" not in Q.load()


def test_a_job_that_leaves_while_a_pass_runs_hands_what_the_pass_lowered_to_the_orphans():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()

    def listing():
        Q.release(j["id"], rc=0)                  # the job ends while the pass reads the process list
        return procs
    got = Q.apply_game_priority(True, procs=listing, setter=setter, **KW)
    assert sorted(got["lowered"]) == [501, 502]
    assert sorted(p for p, _ in Q.load()["game_orphans"]) == [501, 502]
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, **KW)
    assert sorted(back["restored"]) == [501, 502] and "game_orphans" not in Q.load()


def test_a_start_time_a_second_off_is_the_same_process_and_a_malformed_record_is_skipped():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    moved = [dict(p, created=p["created"] + 1) for p in procs]              # read again a second later
    back = Q.apply_game_priority(False, procs=lambda: moved, setter=setter, **KW)
    assert sorted(back["restored"]) == [501, 502]
    assert Q._entries([[5, 10], "x", ["y"], None, 7]) == {5: 10, 7: None} and Q._entries("junk") == {}


def test_a_reused_pid_is_not_restored_as_if_it_were_the_lowered_process():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.release(j["id"], rc=0)
    reused = [dict(p, created=999) if p["pid"] == 501 else p for p in procs]   # 501 is another program now
    back = Q.apply_game_priority(False, procs=lambda: reused, setter=setter, **KW)
    assert back["restored"] == [502] and (501, False) not in calls


def test_an_older_process_naming_a_reused_parent_pid_is_not_lowered():
    running_job()
    root = os.getpid()
    procs = tree(root) + [{"pid": 777, "ppid": root, "created": 10, "name": "somegame"}]    # older than its "parent"
    calls, setter = recorder()
    got = Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    assert sorted(got["lowered"]) == [501, 502] and (777, True) not in calls


def test_the_game_and_the_foreground_app_are_never_lowered():
    running_job()
    root = os.getpid()
    procs = tree(root) + [{"pid": 601, "ppid": root, "created": 400, "name": "SomeGame.exe"},
                          {"pid": 602, "ppid": 601, "created": 500, "name": "somegame-helper"},
                          {"pid": 603, "ppid": root, "created": 400, "name": "example-viewer"}]
    safe = Q.protected_pids(procs, games=["somegame"], fg=603)
    assert safe == {601, 602, 603}
    assert Q.protected_pids(procs, games=[], fg=root) == {root}   # a foreground shell shelters nothing below it
    calls, setter = recorder()
    got = Q.apply_game_priority(True, procs=lambda: procs, setter=setter, normal=lambda p: True,
                                protect=lambda pl: Q.protected_pids(pl, games=["somegame"], fg=603))
    assert sorted(got["lowered"]) == [501, 502]


# MF1: a job root pid taken over by another process
def test_a_reused_job_root_pid_lowers_nothing_in_the_new_owners_tree():
    running_job()
    procs = [dict(p, created=NOW + 1000) if p["pid"] == os.getpid() else dict(p, created=NOW + 1000 + p["created"])
             for p in tree(os.getpid())]              # the root was created after the job was given its pid
    calls, setter = recorder()
    got = Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    assert got["lowered"] == [] and calls == []


def test_a_filetime_root_created_before_the_job_is_its_own():
    running_job()
    filetime = int((NOW - 60 + 11644473600) * 1e7)    # Windows start times: 100 ns since 1601
    procs = [dict(p, created=filetime + i) for i, p in enumerate(tree(os.getpid()))]
    calls, setter = recorder()
    assert sorted(Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)["lowered"]) == [501, 502]


# MF-A, MF-B: one identity check for every stored pid
def test_identity_tells_the_recorded_process_from_a_reused_pid():
    since = 1000.0
    assert Q.identity(7, since, alive=lambda p: False) == "gone"
    assert Q.identity(7, since, alive=lambda p: True, started_fn=lambda p: 990.0) == "same"
    assert Q.identity(7, since, alive=lambda p: True, started_fn=lambda p: 2000.0) == "other"
    assert Q.identity(7, since, alive=lambda p: True, started_fn=lambda p: None) == "unknown"
    assert Q.identity(7, created=500.0, started=500.5) == "same" and Q.identity(7, created=500.0, started=900) == "other"
    assert Q.identity(7, alive=lambda p: True, started_fn=lambda p: None) == "same"      # an old record: no times
    assert Q.is_same_process(os.getpid(), since=time.time())


def test_reap_takes_back_a_job_whose_pid_another_program_took_over():
    j = running_job()
    state = Q.load()
    gone = Q.reap(state, NOW + 10, alive=lambda p: True, started_fn=lambda p: NOW + 5000)
    assert [g["id"] for g in gone] == [j["id"]] and Q.running(state) == []
    state = Q.load()
    assert Q.reap(state, NOW + 10, alive=lambda p: True, started_fn=lambda p: NOW - 60) == []
    assert Q.reap(state, NOW + 10, alive=lambda p: True, started_fn=lambda p: None) == []   # unreadable: kept


def test_a_reaped_job_with_lowered_processes_asks_for_the_restore(no_live_restore):
    running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.snapshot(now=NOW + 10, alive=lambda p: False)               # the job's process died: reaped
    assert no_live_restore == [1] and sorted(p for p, _ in Q.load()["game_orphans"]) == [501, 502]


def test_a_reused_pid_is_never_ended_by_the_stop_enforcement(monkeypatch):
    running_job()
    state = Q.load()
    state["jobs"][0]["session"] = "example-session"
    killed = []
    monkeypatch.setattr(Q, "identity", lambda *a, **k: "other")       # another program holds the job's pid now
    gone = Q.cancel_stopped(state, NOW + 10, stopped={"example-session": True}, running_too=True,
                            kill=lambda pid: killed.append(pid))
    assert len(gone) == 1 and killed == []
    monkeypatch.setattr(Q, "identity", lambda *a, **k: "other")
    assert Q.may_kill(os.getpid(), since=NOW) is False
    monkeypatch.setattr(Q, "identity", lambda *a, **k: "unknown")
    assert Q.may_kill(os.getpid(), since=NOW) is False
    monkeypatch.setattr(Q, "identity", lambda *a, **k: "gone")
    assert Q.may_kill(os.getpid(), since=NOW) is True


def test_a_root_with_no_readable_start_time_lowers_nothing_and_says_so(capsys):
    j = running_job()
    procs = [dict(p, created=0) if p["pid"] == os.getpid() else p for p in tree(os.getpid())]
    calls, setter = recorder()
    got = Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    assert got["lowered"] == [] and calls == []
    assert "their process could not be identified: job #%s" % j["id"] in Q.lowered_summary()


def test_a_stale_helper_record_does_not_block_a_new_helper():
    st = Q.load()
    st["game_restorer"] = [os.getpid(), 1.0]                  # this pid, recorded before it started: not it
    Q.save(st)
    assert Q._restorer_alive(Q.load()["game_restorer"]) is False
    assert Q._restorer_alive(os.getpid()) is False            # a bare pid from an older record


# MF2: every lowered process is listed, and put back on every path, with no memory-watch task
def test_the_queue_list_and_the_watch_status_list_what_is_still_lowered(capsys):
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.cmd_list(type("A", (), {"json": False})())
    assert "lowered for play (recorded; some may have exited since): 2 processes: job #%s (2)" % j["id"] in (
        capsys.readouterr().out)
    Q.release(j["id"], rc=0)
    assert any("left by ended jobs (2)" in x for x in W.status_lines({"time": NOW, "reading": {}}, now=NOW))


def test_a_jobs_own_follower_also_restores_what_ended_jobs_left():
    a, b = running_job("a"), running_job("b")
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, only=a["id"], **KW)
    Q.release(a["id"], rc=0)
    back = Q.apply_game_priority(False, procs=lambda: procs, setter=setter, only=b["id"], **KW)
    assert sorted(back["restored"]) == [501, 502] and "game_orphans" not in Q.load()


def test_a_release_restores_at_once_after_play_or_starts_the_waiting_helper():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.release(j["id"], rc=0)
    started = []
    assert REAL_RESTORE_SOON(game_fn=lambda: PLAYING, starter=lambda: started.append(1) or "started") == "started"
    assert started == [1] and Q.load()["game_orphans"]
    assert REAL_RESTORE_SOON(game_fn=lambda: {"on": False, "unknown": True}, starter=lambda: "started") == "started"
    assert REAL_RESTORE_SOON(game_fn=lambda: OFF, procs=lambda: procs, setter=setter, **KW) == "restored"
    assert "game_orphans" not in Q.load()


def test_a_release_asks_for_the_restore(no_live_restore):
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.release(j["id"], rc=0)
    assert no_live_restore == [1]


def test_the_waiting_helper_restores_once_play_ends_and_stops():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    Q.release(j["id"], rc=0)
    readings = iter([PLAYING, {"on": False, "unknown": True}, OFF])
    naps = []
    rc = Q.run_restorer(game_fn=lambda: next(readings), sleep=naps.append, poll=1, procs=lambda: procs,
                        setter=setter, **KW)
    assert rc == 0 and len(naps) == 2 and "game_orphans" not in Q.load() and "game_restorer" not in Q.load()


def test_switching_game_mode_off_by_hand_puts_the_jobs_back(monkeypatch):
    calls = []
    monkeypatch.setattr(Q, "apply_game_priority", lambda on, **kw: calls.append(on))
    monkeypatch.setattr(W, "_refresh_now", lambda: "")
    switch_on(NOW)
    W.cmd_game(type("A", (), {"state": "off", "hours": 0})())
    assert calls == [False]


# MF4: a job that uses the GPU waits during play
def test_a_gpu_job_waits_during_play_and_starts_after():
    gpu = Q.enqueue(Q.new_job("model", GB, "build", False, False, 0, cmd=["example-model"], cwd="/work/example",
                              gpu=True), now=NOW)
    ok, why, _ = Q.try_start(gpu["id"], qcfg(), now=NOW + 1, free_fn=lambda: 60 * GB, plan_fn=dict,
                             watch_fn=lambda: "", game_fn=lambda: PLAYING)
    assert not ok and "the owner is playing" in why
    ok, _, _ = Q.try_start(gpu["id"], qcfg(), now=NOW + 2, free_fn=lambda: 60 * GB, plan_fn=dict,
                           watch_fn=lambda: "", game_fn=lambda: OFF)
    assert ok


def test_gpu_words_read_command_words_only_and_refuse_a_pattern_that_matches_everything(capsys):
    cfg = {"gpu_commands": ["ollama run", "llama-server", "*_nvenc", "*"]}
    for cmd in (["git", "commit", "-m", "fix llama-server port"], ["pytest", "tests/test_nvenc.py"],
                ["cargo", "build", "-p", "llama-server"], ["cat", "docs/llama-server.md"],
                ["grep", "-r", "ollama run", "docs"], ["echo", "ollama", "run"]):
        assert G.gpu_words(cmd, cfg) == "", cmd
    assert G.gpu_words(["env", "CUDA_VISIBLE_DEVICES=0", "llama-server", "-m", "x"], cfg) == "llama-server"
    assert G.gpu_words(["cmd", "/c", "ollama run example"], cfg) == "ollama run"
    assert G.gpu_entry_problem("*") and G.gpu_entry_problem("* *") and not G.gpu_entry_problem("*_nvenc")
    monkey = {"game": dict(G.defaults(), gpu_commands=["*"])}
    assert Q.gpu_setting_warnings(monkey) and "refused" in Q.gpu_setting_warnings(monkey)[0]


def test_gpu_words_mark_a_command_and_ordinary_ones_do_not():
    cfg = {"gpu_commands": ["ollama run", "-hwaccel cuda", "llama-server", "*_nvenc"]}
    assert G.gpu_words(["ffmpeg", "-i", "in.mp4", "-c:v", "h264_nvenc", "out.mp4"], cfg) == "*_nvenc"
    assert G.gpu_words(["bash", "-c", "ollama run example-model"], cfg) == "ollama run"
    assert G.gpu_words(["/opt/tools/ollama", "run", "example-model"], cfg) == "ollama run"
    assert G.gpu_words("ffmpeg -hwaccel cuda -i in.mp4 out.mp4", cfg) == "-hwaccel cuda"
    assert G.gpu_words(["C:/tools/llama-server.exe", "--port", "9"], cfg) == "llama-server"
    assert G.gpu_words(["pytest", "-q"], cfg) == "" and G.gpu_words(["echo", "ollama"], cfg) == ""
    assert "ollama run" in G.defaults()["gpu_commands"]


def test_queue_run_marks_gpu_jobs_from_the_flag_the_kind_and_the_words():
    base = dict(kind=None, label=None, light=False, usage=False, priority=0, window=False, screen=False,
                needs=None, est=None, gpu=False)
    A = lambda **kw: type("A", (), dict(base, **kw))()                          # noqa: E731
    c = dict(qcfg(), default_est=GB)
    assert Q._job_from(A(gpu=True), c, ["example-tool"]).get("gpu")
    assert Q._job_from(A(kind="gpu"), c, ["example-tool"]).get("gpu")
    assert Q._job_from(A(), c, ["ollama", "run", "example-model"]).get("gpu")
    assert not Q._job_from(A(), c, ["example-tool", "test"]).get("gpu")


def test_off_windows_a_running_process_is_not_lowered_without_root(monkeypatch):
    if os.name == "nt":
        pytest.skip("the root rule is for Linux and macOS")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    seen = []
    monkeypatch.setattr(os, "setpriority", lambda *a: seen.append(a))
    assert Q.set_priority(12345, True) is False and seen == []


# ---- PR 909 second check: reap of an unreadable reused pid, quoted program words, restores after a cancel --------
@pytest.fixture(autouse=True)
def fresh_listed(monkeypatch):
    monkeypatch.setattr(Q, "_LISTED", {}, raising=False)
    monkeypatch.setattr(Q, "_LIST_WANTED", [], raising=False)


def _unreadable_reap(procs, read=True):
    """reap once (the pid's start time unreadable), read the list after the lock as restore_after_reap does,
    then reap again: what the second reap takes back."""
    running_job()
    unreadable = {"alive": lambda p: True, "started_fn": lambda p: None}
    state = Q.load()
    assert Q.reap(state, NOW + 10, **unreadable) == []          # never decided under the lock: kept, list asked for
    assert Q._LIST_WANTED == [state["jobs"][0]["pid"]]
    if read:
        Q.read_listed(procs)
    return Q.reap(state, NOW + 10, **unreadable), state


def test_reap_takes_back_a_job_whose_reused_pid_is_unreadable_and_not_in_the_list():
    gone, state = _unreadable_reap(lambda: [{"pid": 7, "ppid": 1, "created": 100, "name": "example"}])
    assert len(gone) == 1 and Q.running(state) == []


def test_reap_reads_an_unreadable_start_time_from_the_process_list():
    pid = os.getpid()
    gone, _ = _unreadable_reap(lambda: [{"pid": pid, "ppid": 1, "created": NOW + 500, "name": "example-service"}])
    assert len(gone) == 1


def test_reap_keeps_a_job_the_process_list_shows_is_still_ours():
    pid = os.getpid()
    gone, state = _unreadable_reap(lambda: [{"pid": pid, "ppid": 1, "created": NOW - 500, "name": "python"}])
    assert gone == [] and len(Q.running(state)) == 1


@pytest.mark.parametrize("procs", [lambda: [], "broken"])
def test_reap_keeps_a_job_when_the_list_cannot_be_read(procs):
    def broken():
        raise OSError("example: no process list")
    gone, state = _unreadable_reap(broken if procs == "broken" else procs)
    assert gone == [] and len(Q.running(state)) == 1


def test_reap_never_reads_the_process_list_under_the_queue_lock(monkeypatch):
    read = []
    monkeypatch.setattr(Q, "_processes", lambda: read.append(1) or [])
    running_job()
    state = Q.load()
    Q.reap(state, NOW + 10, alive=lambda p: True, started_fn=lambda p: None)
    assert read == []
    Q.restore_after_reap()                                       # after the lock
    assert read == [1]


def test_a_list_reading_stands_for_a_while_then_is_read_again(monkeypatch):
    pid = os.getpid()
    gone, state = _unreadable_reap(lambda: [{"pid": pid, "ppid": 1, "created": NOW - 500, "name": "python"}])
    assert gone == [] and Q._LIST_WANTED == []
    t = Q._LISTED[pid][1]
    monkeypatch.setattr(Q.time, "monotonic", lambda: t + Q.LISTED_TTL_S + 1)
    Q.reap(state, NOW + 10, alive=lambda p: True, started_fn=lambda p: None)
    assert Q._LIST_WANTED == [pid]


def test_an_unknown_start_time_still_never_kills(monkeypatch):
    monkeypatch.setattr(Q, "pid_alive", lambda p: True)
    monkeypatch.setattr(Q, "process_started", lambda p: None)
    assert Q.may_kill(4242, NOW) is False


@pytest.mark.parametrize("cmd", [['"C:/Program Files/Example/tool.exe"'], '"C:/Program Files/Example/tool.exe"',
                                 ["cmd", "/c", '"C:/Program Files/Example/tool.exe"']])
def test_a_quoted_program_word_with_a_space_is_read_on_windows(monkeypatch, cmd):
    monkeypatch.setattr(G.os, "name", "nt")
    assert G.gpu_words(cmd, {"gpu_commands": ["ollama run"]}) == ""
    assert G.gpu_words(cmd, {"gpu_commands": ["tool"]}) == "tool"


def test_a_classification_error_is_not_a_gpu_job(monkeypatch):
    def boom(cmd):
        raise RecursionError("example")
    monkeypatch.setattr(G, "_command_words", boom)
    assert G.gpu_words(["example-tool"], {"gpu_commands": ["example-tool"]}) == ""


def _lowered_job():
    j = running_job()
    procs = tree(os.getpid())
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    return j


@pytest.mark.parametrize("killed", [True, False])
def test_cancel_job_restores_its_lowered_children(no_live_restore, monkeypatch, killed):
    j = _lowered_job()
    monkeypatch.setattr(Q, "may_cancel", lambda *a, **k: (True, "example"))
    monkeypatch.setattr(Q, "may_kill", lambda *a, **k: killed)     # False: the kill is refused
    Q.cancel_job(j["id"], "", "/work/example", store={}, kill=lambda pid: True)
    assert sorted(p for p, _ in Q.load()["game_orphans"]) == [501, 502]
    assert no_live_restore == [1]


def test_cancel_stopped_asks_for_a_restore_of_lowered_children(no_live_restore):
    _lowered_job()
    st = Q.load()
    st["jobs"][0]["session"] = "example-session"
    gone = Q.cancel_stopped(st, NOW + 10, stopped={"example-session": {"stop": "usage"}}, running_too=True,
                            kill=lambda pid: True)
    Q.save(st)
    Q.restore_after_reap()
    assert len(gone) == 1 and no_live_restore == [1]


def test_a_child_with_no_start_time_is_not_lowered():
    running_job()
    procs = [dict(p, created=0) if p["pid"] == 501 else p for p in tree(os.getpid())]
    calls, setter = recorder()
    Q.apply_game_priority(True, procs=lambda: procs, setter=setter, **KW)
    assert (501, True) not in calls and (502, True) in calls
    assert 501 not in dict((p, c) for p, c in Q.load()["jobs"][0]["game_lowered"])


def test_an_unreadable_root_at_play_end_keeps_its_started_low_mark():
    running_job()
    st = Q.load()
    st["jobs"][0]["game_low"] = True
    Q.save(st)
    procs = [dict(p, created=0) if p["pid"] == os.getpid() else p for p in tree(os.getpid())]
    calls, setter = recorder()
    Q.apply_game_priority(False, procs=lambda: procs, setter=setter, **KW)
    assert Q.load()["jobs"][0].get("game_low") is True


def test_lifted_refuses_an_ordinary_cap_record():
    switch_on(NOW - 30)
    m = Fake(vm=busy("example-vm"))
    W.tick(wcfg(), m, now=NOW)
    out = W.vm_release(wcfg(), m, lifted=["example-vm"])
    assert "not marked to check" in out[0]
    assert "example-vm" in W.read_json(W.VM_FILE)["applied"]


def test_a_cap_to_check_is_not_listed_as_undone_by_a_pass():
    st = {"applied": {"example-vm": {"verify": "example: run the undo by hand"}, "example-vm2": {"undo": "x"}}}
    assert W._undo_pending(st) == ["example-vm2"]
    W.write_json(W.VM_FILE, st)
    assert Q.vm_caps() == ["example-vm (to CHECK: the undo setting changed since the cap; check the VM)", "example-vm2"]


@pytest.mark.parametrize("entry", ["-*", "[a-z]*", "[!x]*", "* -*"])
def test_near_wildcard_gpu_entries_are_refused(entry):
    assert G.gpu_entry_problem(entry)
    assert G.gpu_words(["pytest", "-q"], {"gpu_commands": [entry]}) == ""


@pytest.mark.parametrize("entry", ["*_nvenc", "-hwaccel cuda", "ollama run", "llama-*"])
def test_ordinary_gpu_entries_stay_accepted(entry):
    assert G.gpu_entry_problem(entry) == ""


@pytest.mark.parametrize("cmd", [["uv", "run", "llama-server"], ["poetry", "run", "llama-server"],
                                 ["npx", "--yes", "llama-server"], ["sudo", "-u", "example", "llama-server"],
                                 ["nice", "-n", "10", "llama-server"],
                                 ["sudo", "-n", "llama-server"], ["env", "-C", "/work/example", "llama-server"],
                                 ["uv", "run", "--with", "example", "llama-server"]])
def test_prefix_forms_are_skipped(cmd):
    assert G.gpu_words(cmd, {"gpu_commands": ["llama-server"]}) == "llama-server"


@pytest.mark.parametrize("text,secs", [("05:07", 307), ("01:00:00", 3600), ("2-00:00:01", 172801),
                                       ("", None), ("abc", None), ("x-01:02", None)])
def test_ps_elapsed_time_is_read(text, secs):
    assert Q._elapsed(text) == secs
