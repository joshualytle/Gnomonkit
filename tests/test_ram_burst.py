"""The memory watch's burst record (gnomonkit_cmds/_ramburst.py and ramwatch.burst_pass).

Synthetic data only: made-up processes, pids, paths, session ids and numbers. A fake machine stands in for every
read, so nothing here reads this computer's processes, sessions, queue or GPU.
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "plugins" / "core") not in sys.path:
    sys.path.insert(0, str(ROOT / "plugins" / "core"))

from gnomonkit_cmds import _ramburst as B  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raising=False)
    return tmp_path / "gk"


def cfg(**kw):
    base = {"minutes": 5.0, "trim_used_pct": 85.0, "commit_hold_pct": 92.0, "commit_floor": 4 * GB,
            "trim_cooldown": 900.0, "alert_cooldown": 3600.0, "trim_steps": ["working_sets"],
            "reap": "off", "reap_names": [], "reap_min_age": 1800.0, "worktree_roots": [], "game_processes": [],
            "log_keep": 50, "history_minutes": 0, "burst_jump": 8.0, "burst_cooldown": 600.0, "burst_groups": 3,
            "burst_procs": 2, "burst_keep": 50}
    base.update(kw)
    return base


def mem(used_pct=50, commit_pct=50, total=64, limit=128):
    t, lim = total * GB, limit * GB
    return {"total": t, "free": int(t * (100 - used_pct) / 100), "commit_limit": lim,
            "commit_free": int(lim * (100 - commit_pct) / 100)}


def proc(pid, name, ppid=1, created=NOW - 7200, cmd="", private=1.0):
    return {"pid": pid, "ppid": ppid, "name": name, "bytes": int(0.5 * GB), "private": int(private * GB),
            "created": created, "cmd": cmd, "session": 1}


class Fake(W.Machine):
    def __init__(self, mems, procs=(), sessions=None, jobs=None, gpu=None, elevated=True):
        self.mems, self.procs = list(mems), list(procs)
        self._sessions, self._jobs, self._gpu, self._elev = sessions or {}, jobs or {}, gpu, elevated
        self.alerts, self.gpu_asked = [], 0

    def memory(self):
        return self.mems.pop(0) if len(self.mems) > 1 else self.mems[0]

    def processes(self):
        return self.procs

    def elevated(self):
        return self._elev

    def session(self):
        return 1

    def trim(self, steps):
        return {s: "ok" for s in steps}

    def kill(self, pid):
        return None

    def alert(self, text):
        self.alerts.append(text)
        return "alert sent"

    def isdir(self, p):
        return False

    def pool(self):
        return None

    def pool_tags(self, n=10):
        return None, "n/a"

    def uptime(self):
        return None

    def tag_owner(self, tag):
        return []

    def vms(self):
        return []

    def claude_sessions(self):
        return self._sessions

    def queue_jobs(self):
        return self._jobs

    def gpu(self, names):
        self.gpu_asked += 1
        return self._gpu

    def scrub(self, text):
        return text.replace("hunter2-synthetic", "[REDACTED:password]")


def tree():
    """A made-up session (pid 100) that started a queue runner (200) running a test (300), and a model server
    (400) under a service (390) that no session owns."""
    return [proc(100, "claude.exe", ppid=10, created=NOW - 9000, private=0.6),
            proc(200, "python.exe", ppid=100, created=NOW - 600, cmd="python gnomonkit.py queue run", private=0.1),
            proc(300, "python.exe", ppid=200, created=NOW - 590, private=3.0,
                 cmd="python -m pytest -q --password hunter2-synthetic tests"),
            proc(390, "svc.exe", ppid=1, created=NOW - 90000, private=0.1),
            proc(400, "model-server.exe", ppid=390, created=NOW - 300, private=6.0, cmd="model-server --port 1")]


SESSIONS = {100: {"session": "aaaa1111", "cwd": os.path.join("X", "proj-a")}}
JOBS = {200: {"job": 7, "label": "python -m pytest -q", "session": "aaaa1111"}}


# ---- when a record is made -------------------------------------------------------------------------------
def test_a_jump_between_passes_triggers_a_record():
    why = B.trigger({"used_pct": 66.0, "commit_pct": 58.0}, {"used_pct": 50.0, "commit_pct": 55.0}, [], False, cfg())
    assert why.startswith("physical rose 16 points")


def test_a_small_rise_or_no_previous_reading_records_nothing():
    assert B.trigger({"used_pct": 55.0}, {"used_pct": 50.0}, [], False, cfg()) == ""
    assert B.trigger({"used_pct": 90.0}, None, [], False, cfg()) == ""


def test_over_a_line_or_an_alert_always_triggers_even_with_jumps_off():
    assert B.trigger({}, None, ["physical memory 90% in use"], False, cfg(burst_jump=0)).startswith("over a line")
    assert B.trigger({}, None, [], True, cfg(burst_jump=0)) == "alert"


def test_the_cooldown_holds_everything_but_an_alert():
    assert not B.due("physical rose 9 points", NOW - 60, cfg(), NOW)
    assert B.due("physical rose 9 points", NOW - 601, cfg(), NOW)
    assert B.due("alert", NOW - 1, cfg(), NOW)
    assert not B.due("", 0, cfg(), NOW)


# ---- who ---------------------------------------------------------------------------------------------------
def test_the_owner_is_the_queue_job_and_the_session_up_the_parent_chain():
    by_pid = {p["pid"]: p for p in tree()}
    o = B.owner(300, by_pid, SESSIONS, JOBS)
    assert o["job"]["job"] == 7 and o["session"]["session"] == "aaaa1111" and o["session"]["pid"] == 100


def test_a_process_no_session_started_has_no_owner():
    by_pid = {p["pid"]: p for p in tree()}
    assert B.owner(400, by_pid, SESSIONS, JOBS) is None


def test_a_parent_younger_than_its_child_is_a_reused_pid_and_ends_the_walk():
    procs = [proc(100, "claude.exe", ppid=1, created=NOW - 10), proc(300, "python.exe", ppid=100, created=NOW - 500)]
    assert B.owner(300, {p["pid"]: p for p in procs}, SESSIONS, {}) is None


def test_growers_name_the_biggest_programs_with_scrubbed_short_command_lines():
    procs = tree() + [proc(500, "python.exe", ppid=1, private=0.2, cmd="x" * 1000)]
    gs = B.growers(procs, 2, 2, SESSIONS, JOBS, lambda t: t.replace("hunter2-synthetic", "[REDACTED:password]"))
    assert [g["name"] for g in gs] == ["model-server", "python"]
    py = gs[1]
    assert py["count"] == 3 and len(py["procs"]) == 2 and py["procs"][0]["pid"] == 300
    assert "hunter2" not in json.dumps(gs) and "[REDACTED:password]" in py["procs"][0]["cmd"]
    assert all(len(p["cmd"]) <= B.CMD_MAX for g in gs for p in g["procs"])


def test_a_scrubber_failure_stores_no_command_line():
    def boom(text):
        raise ValueError("broken rules")
    gs = B.growers(tree(), 1, 1, {}, {}, boom)
    assert gs[0]["procs"][0]["cmd"].startswith("[not stored")


def test_session_records_are_read_from_the_config_folder(tmp_path):
    d = tmp_path / "cfg" / "sessions"
    d.mkdir(parents=True)
    (d / "4242.json").write_text(json.dumps({"pid": 4242, "sessionId": "bbbb2222-0000", "cwd": "Y"}))
    (d / "junk.json").write_text("not json")
    assert B.claude_sessions(str(tmp_path / "cfg")) == {4242: {"session": "bbbb2222", "cwd": "Y"}}


def test_queue_jobs_are_read_from_the_queue_state(tmp_path):
    q = tmp_path / "queue"
    q.mkdir()
    (q / "state.json").write_text(json.dumps({"jobs": [{"id": 3, "pid": 77, "label": "t", "session": "s" * 12},
                                                       {"id": 4, "pid": None}]}))
    assert B.queue_jobs(str(tmp_path)) == {77: {"job": 3, "label": "t", "session": "s" * 8}}


# ---- GPU memory ----------------------------------------------------------------------------------------------
def test_gpu_counters_are_summed_per_process_and_in_total():
    samples = [
        {"p": "\\\\host\\gpu process memory(pid_400_luid_0x0_0x1_phys_0)\\dedicated usage", "v": 3 * GB},
        {"p": "\\\\host\\gpu process memory(pid_400_luid_0x0_0x1_phys_0)\\shared usage", "v": 5 * GB},
        {"p": "\\\\host\\gpu process memory(pid_9_luid_0x0_0x1_phys_0)\\shared usage", "v": 0},
        {"p": "\\\\host\\gpu adapter memory(luid_0x0_0x1_phys_0)\\dedicated usage", "v": 7 * GB},
        {"p": "\\\\host\\gpu adapter memory(luid_0x0_0x1_phys_0)\\shared usage", "v": 9 * GB},
    ]
    g = B.parse_gpu(samples, {400: "model-server.exe"})
    assert g["dedicated"] == 7 * GB and g["shared"] == 9 * GB
    assert g["top"] == [{"dedicated": 3 * GB, "shared": 5 * GB, "pid": 400, "name": "model-server.exe"}]


def test_no_gpu_reading_off_windows(monkeypatch):
    monkeypatch.setattr(B.os, "name", "posix")
    assert B.gpu_memory({}) is None


def test_an_unreadable_counter_reading_is_none(monkeypatch):
    class R:
        stdout = "not json"
    monkeypatch.setattr(B.os, "name", "nt")
    assert B.gpu_memory({}, run=lambda *a, **k: R()) is None


# ---- through one pass ------------------------------------------------------------------------------------------
def test_a_jump_writes_a_burst_record_with_owners_and_gpu(home):
    W.write_json("pressure.json", {"time": NOW - 300, "reading": W.reading(mem(50, 50))})
    gpu = {"dedicated": 7 * GB, "shared": 9 * GB, "top": []}
    m = Fake([mem(70, 60)], tree(), SESSIONS, JOBS, gpu)
    rec = W.tick(cfg(), m, NOW)
    assert rec["burst"].startswith("physical rose 20 points") and rec["last_burst"] == NOW
    b = W.read_log("bursts.jsonl")
    assert len(b) == 1 and b[0]["gpu"]["shared"] == 9 * GB
    assert b[0]["groups"][0]["name"] == "model-server"
    py = [g for g in b[0]["groups"] if g["name"] == "python"][0]
    assert py["procs"][0]["owner"]["session"]["session"] == "aaaa1111"
    assert W.read_log("watch.jsonl")[-1]["burst"] is True


def test_the_cooldown_stops_a_second_record_from_a_jump(home):
    W.write_json("pressure.json", {"time": NOW - 300, "reading": W.reading(mem(50, 50)), "last_burst": NOW - 60})
    m = Fake([mem(70, 60)], tree())
    rec = W.tick(cfg(), m, NOW)
    assert not rec.get("burst") and W.read_log("bursts.jsonl") == [] and m.gpu_asked == 0


def test_a_trim_keeps_the_reading_before_it(home):
    W.write_json("pressure.json", {"time": NOW - 300, "reading": W.reading(mem(70, 60))})
    m = Fake([mem(90, 60), mem(65, 60)], tree())
    rec = W.tick(cfg(), m, NOW)
    entry = W.read_log("watch.jsonl")[-1]
    assert entry["trim"] is True and entry["before_trim"]["used_pct"] == 90.0 and entry["used_pct"] == 65.0
    assert rec["burst"].startswith("trimmed: physical 90.0%")
    assert W.read_log("bursts.jsonl")[0]["before_trim"]["used_pct"] == 90.0


def test_a_dry_run_writes_no_burst_record(home):
    W.write_json("pressure.json", {"time": NOW - 300, "reading": W.reading(mem(50, 50))})
    rec = W.tick(cfg(), Fake([mem(70, 60)], tree()), NOW, dry_run=True)
    assert rec["burst"] and W.read_log("bursts.jsonl") == []


def test_a_failing_reader_never_stops_the_pass(home):
    class Broken(Fake):
        def claude_sessions(self):
            raise OSError("synthetic")
    W.write_json("pressure.json", {"time": NOW - 300, "reading": W.reading(mem(50, 50))})
    rec = W.tick(cfg(), Broken([mem(70, 60)], tree()), NOW)
    assert rec["burst_error"] == "OSError" and W.read_json("pressure.json")["time"] == NOW


def test_the_bursts_command_prints_records(home, capsys):
    W.write_json("pressure.json", {"time": NOW - 300, "reading": W.reading(mem(50, 50))})
    W.tick(cfg(), Fake([mem(70, 60)], tree(), SESSIONS, JOBS, {"dedicated": GB, "shared": 2 * GB, "top": []}), NOW)
    assert W.cmd_bursts(type("A", (), {"last": 3, "json": False})()) == 0
    out = capsys.readouterr().out
    assert "physical rose 20 points" in out and "session aaaa1111" in out and "queue job 7" in out
    assert "shared (system RAM) 2.0 GB" in out


def test_the_bursts_command_says_when_there_is_none(home, capsys):
    W.cmd_bursts(type("A", (), {"last": 3, "json": False})())
    assert "no burst recorded yet" in capsys.readouterr().out


def test_the_burst_settings_have_defaults():
    c = W.settings()
    assert c["burst_jump"] == 8 and c["burst_cooldown"] == 600 and c["burst_groups"] == 5 and c["burst_procs"] == 3
