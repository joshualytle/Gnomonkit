"""CPU used by virtual machines: the hypervisor-counter reader (_vmcpu), the memory watch's line and history for
it, and the game-time finding and throttle. Synthetic data only: a made-up VM name and counter text; a fake machine
stands in for the counter read and for the throttle commands, so nothing here reads a counter or runs a command.
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _vmcpu as V  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
HOST = "\\\\EXAMPLE-HOST"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raising=False)
    return tmp_path / "gk"


def counters(total, vps):
    """typeperf's CSV for one sample: the host total and each virtual processor's run time."""
    cols = ['"(PDH-CSV 4.0)"', '"%s\\Hyper-V Hypervisor Logical Processor(_Total)\\%% Total Run Time"' % HOST]
    vals = ['"12/14/2026 10:00:00.000"', '"%s"' % total]
    for inst, pct in vps:
        cols.append('"%s\\Hyper-V Hypervisor Virtual Processor(%s)\\%% Total Run Time"' % (HOST, inst))
        vals.append('"%s"' % pct)
    return ",".join(cols) + "\n" + ",".join(vals) + "\n"


SAMPLE = counters("55.0", [("example-vm:Hv VP 0", "90"), ("example-vm:Hv VP 1", "70"), ("example-vm:Hv VP 2", "80"),
                           ("example-vm:Hv VP 3", "100"), ("other-vm:Hv VP 0", "8"), ("Hv", "3"), ("Root VP 0", "1")])


def test_a_vm_is_the_sum_of_its_virtual_processors_over_the_host_cores_and_the_host_is_left_out():
    r = V.parse(SAMPLE, 8)
    assert r["measured"] and r["total_pct"] == 55.0
    assert [(v["name"], v["cpu_pct"], v["vps"]) for v in r["vms"]] == [("example-vm", 42.5, 4), ("other-vm", 1.0, 1)]
    assert V.line(r) == "VM CPU: example-vm 42%, other-vm 1% of the host (host total 55%)"
    assert [v["name"] for v in V.heavy(r, 25)] == ["example-vm"] and V.heavy(r, 0) == []


@pytest.mark.parametrize("text", ["", "\n", "The specified object was not found in the Performance Library.\n",
                                  '"(PDH-CSV 4.0)","x"\n"t"," "\n'])
def test_where_the_counters_are_missing_the_answer_is_not_measured_never_zero(text):
    r = V.parse(text, 8)
    assert r["measured"] is False and r["total_pct"] is None and r["vms"] == [] and r["reason"]
    assert V.line(r).startswith("VM CPU: not measured (") and V.heavy(r, 1) == []


def test_off_windows_and_a_failed_read_say_not_measured():
    assert V.read(windows=False)["measured"] is False and "Windows" in V.read(windows=False)["reason"]

    def boom(args):
        raise OSError("no typeperf")
    r = V.read(run=boom)
    assert r["measured"] is False and "OSError" in r["reason"]


def test_the_read_asks_for_the_two_counters_once_and_nothing_per_thread():
    seen = []

    def run(args):
        seen.append(args)
        return SAMPLE
    r = V.read(run=run, logical=8)
    assert r["measured"] and len(seen) == 1
    assert seen[0] == ["typeperf", V.TOTAL, V.VIRTUAL, "-sc", "1"]
    assert "Thread" not in " ".join(seen[0]) and "Process(" not in " ".join(seen[0])


class FakeVM(W.Machine):
    def __init__(self, vm, procs=(), rc=0):
        self.vm, self.procs, self.rc, self.commands = vm, list(procs), rc, []

    def memory(self):
        t = 64 * GB
        return {"total": t, "free": t // 2, "commit_limit": 128 * GB, "commit_free": 64 * GB}

    def processes(self):
        return self.procs

    def elevated(self):
        return True

    def session(self):
        return 1

    def vm_cpu(self):
        return self.vm

    def run_vm_command(self, args):
        self.commands.append(args)
        return self.rc, ""

    def trim(self, steps):
        return {s: "ok" for s in steps}

    def alert(self, text):
        return "alert sent"

    def isdir(self, p):
        return False


def cfg(**kw):
    base = {"minutes": 5.0, "trim_used_pct": 85.0, "commit_hold_pct": 92.0, "commit_floor": 4 * GB,
            "trim_cooldown": 900.0, "alert_cooldown": 3600.0, "trim_steps": ["working_sets"],
            "reap": "off", "reap_names": [], "reap_min_age": 1800.0, "worktree_roots": [],
            "game_processes": [], "log_keep": 50, "vm_read": True, "vm_share": 25.0,
            "vm_throttle": "cap-vm {vm} --cores 2", "vm_undo": "uncap-vm {vm}"}
    base.update(kw)
    return base


def play():
    W.write_json("game.json", {"on": True, "since": NOW, "until": None})


BUSY = V.parse(SAMPLE, 8)


def test_the_status_and_history_show_vm_cpu_and_not_measured_is_not_zero():
    m = FakeVM(BUSY)
    rec = W.tick(cfg(vm_throttle=""), m, now=NOW)
    assert rec["vm"]["measured"] and any(l.startswith("VM CPU: example-vm 42%") for l in W.status_lines(rec, now=NOW))
    last =[json.loads(l) for l in open(W.path("watch.jsonl"), encoding="utf-8")][-1]
    assert last["vm"] == {"total": 55.0, "vms": [["example-vm", 42.5], ["other-vm", 1.0]]}
    rec = W.tick(cfg(), FakeVM(V.not_measured("no hypervisor counters on this system")), now=NOW + 300)
    lines = W.status_lines(rec, now=NOW + 300)
    assert "VM CPU: not measured (no hypervisor counters on this system)" in lines
    last = [json.loads(l) for l in open(W.path("watch.jsonl"), encoding="utf-8")][-1]
    assert last["vm"] == "not measured"


def test_the_read_is_skipped_when_the_setting_is_off():
    m = FakeVM(BUSY)
    rec = W.tick(cfg(vm_read=False), m, now=NOW)
    assert rec["vm"] is None and "VM CPU: not read this pass" in W.status_lines(rec, now=NOW)


def test_play_with_a_busy_vm_is_a_finding_that_names_it_and_the_cap_is_applied_once():
    m = FakeVM(BUSY)
    play()
    rec = W.tick(cfg(), m, now=NOW)
    assert rec["vm_game"]["findings"] and "example-vm" in rec["vm_game"]["findings"][0]
    assert rec["vm_game"]["applied"] == ["example-vm"] and m.commands == [["cap-vm", "example-vm", "--cores", "2"]]
    assert any(l.startswith("FINDING: play started while VM example-vm") for l in W.status_lines(rec, now=NOW))
    rec = W.tick(cfg(), m, now=NOW + 300)
    assert rec["vm_game"]["findings"] == [] and len(m.commands) == 1 and rec["vm_game"]["pending_release"] == [
        "example-vm"]
    assert any("lifted when play ends" in l for l in W.status_lines(rec, now=NOW + 300))


def test_without_a_command_it_only_reports_and_a_vm_below_the_share_is_left_alone():
    m = FakeVM(BUSY)
    play()
    rec = W.tick(cfg(vm_throttle=""), m, now=NOW)
    assert rec["vm_game"]["findings"] and m.commands == [] and rec["vm_game"]["pending_release"] == []
    m2 = FakeVM(BUSY)
    rec = W.tick(cfg(vm_share=60.0), m2, now=NOW)
    assert rec["vm_game"]["findings"] == [] and m2.commands == []


def test_no_play_means_no_finding_and_no_cap():
    m = FakeVM(BUSY)
    rec = W.tick(cfg(), m, now=NOW)
    assert rec["vm_game"]["findings"] == [] and m.commands == []


def test_the_release_command_lifts_a_cap_at_once_during_play():
    m = FakeVM(BUSY)
    play()
    W.tick(cfg(), m, now=NOW)
    lines = W.vm_release(cfg(), m)
    assert lines == ["example-vm: cap lifted"] and m.commands[-1] == ["uncap-vm", "example-vm"]
    assert W.vm_release(cfg(), m) == ["no VM cap is applied"]


def test_a_failed_cap_is_reported_and_retried_nowhere_a_failed_undo_keeps_the_cap():
    m = FakeVM(BUSY, rc=3)
    play()
    rec = W.tick(cfg(), m, now=NOW)
    assert rec["vm_game"]["applied"] == [] and rec["vm_game"]["failed"] and "exit 3" in rec["vm_game"]["failed"][0]
    ok = FakeVM(BUSY)
    W.write_json(W.VM_FILE, {"found": {}, "applied": {"example-vm": {"time": NOW, "undo": "uncap-vm {vm}"}}})
    ok.rc = 1
    assert "undo failed" in W.vm_release(cfg(), ok)[0]
    assert "example-vm" in W.read_json(W.VM_FILE)["applied"]
    W.write_json(W.VM_FILE, {"found": {}, "applied": {"example-vm": {"time": NOW, "undo": ""}}})
    assert "no undo command is set" in W.vm_release(cfg(vm_undo=""), FakeVM(BUSY))[0]


def test_a_vm_name_with_parentheses_is_read_whole():
    text = counters("60.0", [("build (2):Hv VP 0", "90"), ("ok:Hv VP 0", "50")])
    r = V.parse(text, 4)
    assert [(v["name"], v["cpu_pct"]) for v in r["vms"]] == [("build (2)", 22.5), ("ok", 12.5)]


def test_unreadable_virtual_processor_counters_are_not_measured_not_no_vm():
    text = counters("60.0", [("a:Hv VP 0", " "), ("a:Hv VP 1", "")])
    r = V.parse(text, 4)
    assert r["measured"] is False and "virtual processor" in r["reason"]
    assert V.parse(counters("60.0", []), 4)["measured"] is True       # no VP counters at all: no VM running


def test_a_failed_cap_stays_in_the_status_and_is_not_retried_and_a_cap_is_recorded_at_once():
    m = FakeVM(BUSY, rc=3)
    play()
    W.tick(cfg(), m, now=NOW)
    rec = W.tick(cfg(), m, now=NOW + 300)
    assert len(m.commands) == 1 and rec["vm_game"]["failed"] and "exit 3" in rec["vm_game"]["failed"][0]
    assert W.read_json(W.VM_FILE)["failed"]["example-vm"].startswith("exit 3")
    ok = FakeVM(BUSY)
    W.write_json(W.VM_FILE, {"found": {}, "applied": {}})
    os.remove(W.path("pressure.json"))
    W.tick(cfg(), ok, now=NOW + 600)
    assert W.read_json(W.VM_FILE)["applied"].keys() == {"example-vm"}


def test_release_with_nothing_applied_writes_nothing():
    assert W.vm_release(cfg(), FakeVM(BUSY)) == ["no VM cap is applied"]
    assert not os.path.exists(W.path(W.VM_FILE))


def test_a_vm_name_cannot_add_a_shell_word():
    assert W._vm_args("cap-vm {vm}", "a; rm x") == ["cap-vm", "a; rm x"]
