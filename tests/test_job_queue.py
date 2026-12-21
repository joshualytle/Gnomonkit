"""`gnomonkit queue`: heavy jobs take turns. Synthetic numbers only; every test uses its own GNOMONKIT_HOME."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
for p in (CORE, ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402

GB = 1024 ** 3


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    for k in ("QUEUE_FLOOR_GB", "QUEUE_HEAVY_SLOTS", "QUEUE_POLL_SECONDS", "QUEUE_PLAN_CEILING_PCT",
              "RAM_COMMIT_FLOOR_GB"):
        monkeypatch.delenv("GNOMONKIT_" + k, raising=False)
        monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_" + k, raising=False)
    # A test never runs as a real session, nor reads the machine's own session records (#939).
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    return tmp_path / "gk"


def cfg(**kw):
    base = {"floor": 4 * GB, "heavy_slots": 2, "estimates": {"test": 4 * GB}, "default_est": 2 * GB, "poll": 0.01,
            "settle": 120.0, "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 90.0}
    base.update(kw)
    return base


def job(label="job", est=2, **kw):
    return Q.new_job(label, int(est * GB), kw.pop("kind", None), kw.pop("light", False), kw.pop("usage", False),
                     kw.pop("priority", 0), **kw)


def state_with(*jobs):
    return {"v": 1, "seq": len(jobs), "jobs": list(jobs)}


def waiting(id_, seq=None, **kw):
    d = job(**kw)
    d.update({"id": id_, "seq": seq or id_, "state": "waiting", "asked": 1000.0, "pid": 1})
    return d


def runner(id_, started=0.0, **kw):
    d = waiting(id_, **kw)
    d.update({"state": "running", "started": started})
    return d


# ---- settings ----------------------------------------------------------------------------------------------
def test_sizes_parse_in_gb_by_default():
    assert Q.parse_size("5G") == 5 * GB and Q.parse_size("1.5") == int(1.5 * GB)
    assert Q.parse_size("512M") == 512 * 1024 ** 2 and Q.parse_size("2gb") == 2 * GB
    with pytest.raises(ValueError):
        Q.parse_size("lots")


def test_every_number_is_a_setting_and_the_floor_falls_back_to_the_ram_floor(monkeypatch):
    c = Q.settings()
    assert c["floor"] == 4 * GB and c["heavy_slots"] == 2 and c["estimates"]["build"] == 6 * GB
    monkeypatch.setenv("GNOMONKIT_RAM_COMMIT_FLOOR_GB", "7")
    assert Q.settings()["floor"] == 7 * GB
    monkeypatch.setenv("GNOMONKIT_QUEUE_FLOOR_GB", "3")
    monkeypatch.setenv("GNOMONKIT_QUEUE_HEAVY_SLOTS", "1")
    c = Q.settings()
    assert c["floor"] == 3 * GB and c["heavy_slots"] == 1
    for key in ("queue.floor_gb", "queue.heavy_slots", "queue.estimates", "queue.poll_seconds",
                "queue.plan_ceiling_pct", "queue.lease_minutes"):
        assert key in C.SCHEMA_BY_KEY


# ---- the grant rule ------------------------------------------------------------------------------------------
def test_a_job_runs_now_when_memory_less_its_estimate_stays_over_the_floor():
    me = waiting(1, est=5)
    assert Q.decide(state_with(me), me, cfg(), free=10 * GB, plan={}, now=1010.0) is None
    why = Q.decide(state_with(me), me, cfg(), free=8 * GB, plan={}, now=1010.0)
    assert "under the 4.0 GB floor" in why and "5.0 GB" in why


def test_a_just_started_job_keeps_its_estimate_reserved_until_it_settles():
    other, me = runner(1, est=5, started=1000.0), waiting(2, est=2)
    s = state_with(other, me)
    assert "held for jobs just started" in Q.decide(s, me, cfg(), free=10 * GB, plan={}, now=1010.0)
    assert Q.decide(s, me, cfg(), free=10 * GB, plan={}, now=1000.0 + 121) is None


def test_heavy_slots_limit_heavy_jobs_but_not_light_ones():
    s = state_with(runner(1, label="build"), runner(2, label="tests"), waiting(3), waiting(4, light=True))
    assert "heavy slots in use" in Q.decide(s, s["jobs"][2], cfg(settle=0), free=64 * GB, plan={}, now=9e9)
    s = state_with(runner(1), runner(2), waiting(4, light=True))
    assert Q.decide(s, s["jobs"][2], cfg(settle=0), free=64 * GB, plan={}, now=9e9) is None


def test_first_come_first_served_and_priority_goes_first():
    a, b = waiting(1, label="first"), waiting(2, label="second")
    s = state_with(a, b)
    why = Q.decide(s, b, cfg(), free=64 * GB, plan={}, now=1010.0)
    assert why.startswith("2nd in line behind #1 first")
    b["priority"] = 5
    assert Q.decide(s, b, cfg(), free=64 * GB, plan={}, now=1010.0) is None
    assert "behind #2 second" in Q.decide(s, a, cfg(), free=64 * GB, plan={}, now=1010.0)


def test_a_big_job_alone_in_an_idle_queue_starts_at_the_floor_after_its_wait():
    me = waiting(1, est=20)
    s = state_with(me)
    assert Q.decide(s, me, cfg(), free=8 * GB, plan={}, now=1000.0 + 60) is not None
    assert Q.decide(s, me, cfg(), free=8 * GB, plan={}, now=1000.0 + 601) is None
    assert Q.decide(s, me, cfg(), free=3 * GB, plan={}, now=1000.0 + 601) is not None   # under the floor itself


def test_agent_work_waits_while_a_plan_window_is_over_the_ceiling():
    me = waiting(1, usage=True)
    hot = {"five_hour": {"pct": 93.0, "resets": 2e9}}
    assert "plan 5-hour window at 93%" in Q.decide(state_with(me), me, cfg(), 64 * GB, hot, 1010.0)
    assert Q.decide(state_with(me), me, cfg(plan_ceiling=0), 64 * GB, hot, 1010.0) is None
    plain = waiting(1)
    assert Q.decide(state_with(plain), plain, cfg(), 64 * GB, hot, 1010.0) is None
    assert Q.decide(state_with(me), me, cfg(), 64 * GB, {}, 1010.0) is None          # no reading: no gate


def test_no_memory_reading_leaves_the_slot_limit_as_the_only_gate():
    me = waiting(1, est=50)
    assert Q.decide(state_with(me), me, cfg(), free=None, plan={}, now=1010.0) is None


# ---- state, stale turns, the log -----------------------------------------------------------------------------
def test_a_turn_whose_process_is_gone_is_taken_back_and_logged_as_lost():
    j = Q.enqueue(job("tests", cmd=["pytest", "-q"]))
    started, _, _ = Q.try_start(j["id"], cfg(), free_fn=lambda: 64 * GB, plan_fn=dict)
    assert started
    snap = Q.snapshot(alive=lambda pid: False)
    assert snap["running"] == [] and snap["stopped"][0]["outcome"] == "lost"
    assert "rerun: gnomonkit queue rerun %s" % j["id"] in "\n".join(Q.text_lines(snap))


def test_a_lease_holds_a_turn_without_a_process_until_it_runs_out():
    j = Q.enqueue(job("emulator"))
    now = time.time()
    Q.try_start(j["id"], cfg(), now=now, free_fn=lambda: 64 * GB, plan_fn=dict,
                hold={"pid": None, "lease_until": now + 60})
    assert [r["id"] for r in Q.snapshot(now=now + 30, alive=lambda pid: False)["running"]] == [j["id"]]
    assert Q.snapshot(now=now + 61)["running"] == []


def test_waiting_prints_place_and_reason_once_per_change_and_never_kills():
    blocker = Q.enqueue(job("build"))
    Q.try_start(blocker["id"], cfg(), free_fn=lambda: 64 * GB, plan_fn=dict)
    me = Q.enqueue(job("tests"))
    said, calls = [], []

    class Out:
        def write(self, s):
            said.append(s)

        def flush(self):
            pass

    def sleep(_):
        calls.append(1)
        if len(calls) == 3:
            Q.release(blocker["id"], rc=0)

    Q.wait_for_turn(me, cfg(heavy_slots=1), out=Out(), sleep=sleep, free_fn=lambda: 64 * GB, plan_fn=dict)
    text = "".join(said)
    assert text.count("waits: all 1 heavy slot in use: #%s build" % blocker["id"]) == 1
    assert "starts now" in text and len(calls) == 3


def test_no_wait_gives_the_place_back():
    blocker = Q.enqueue(job("build"))
    Q.try_start(blocker["id"], cfg(), free_fn=lambda: 64 * GB, plan_fn=dict)
    me = Q.enqueue(job("tests"))
    with pytest.raises(Q.Waiting):
        Q.wait_for_turn(me, cfg(heavy_slots=1), wait=False, free_fn=lambda: 64 * GB, plan_fn=dict)
    assert [j["id"] for j in Q.load()["jobs"]] == [blocker["id"]]


def test_run_keeps_the_exit_code_and_always_releases():
    rc = Q.run_in_slot(job("tests", cmd=["x"]), cfg(), ["x"], runner=lambda cmd, cwd: 3,
                       free_fn=lambda: 64 * GB, plan_fn=dict)
    assert rc == 3 and Q.load()["jobs"] == []
    assert Q.read_log()[-1]["outcome"] == "failed"

    def boom(cmd, cwd):
        raise RuntimeError("runner broke")
    with pytest.raises(RuntimeError):
        Q.run_in_slot(job("tests", cmd=["x"]), cfg(), ["x"], runner=boom, free_fn=lambda: 64 * GB, plan_fn=dict)
    assert Q.load()["jobs"] == []


def test_log_records_carry_project_priority_and_times_for_a_dashboard(tmp_path):
    tier = {"project": str(tmp_path / "sample-app"), "share": 0.0, "top_share": 0.0}
    Q.run_in_slot(job("tests", cmd=["t"], priority=3, tier=tier), cfg(), ["t"], runner=lambda c, w: 0,
                  free_fn=lambda: 64 * GB, plan_fn=dict)
    rec = Q.read_log()[-1]
    assert rec["project"] == tier["project"] and rec["priority"] == 3 and rec["weight"] == "heavy"
    assert rec["asked"] <= rec["started"] <= rec["ended"]


def test_the_log_keeps_as_many_records_as_the_setting_says(monkeypatch):
    assert Q.settings()["log_keep"] == Q.LOG_KEEP
    for i in range(5):
        Q.log_finished({"id": i, "label": "j%d" % i}, 0, "ok", 1000.0 + i, keep=3)
    assert [e["id"] for e in Q.read_log()] == [2, 3, 4]
    monkeypatch.setattr(C, "setting", lambda key, _orig=C.setting: ("2", "profile") if key == "queue.log_keep"
                        else _orig(key))
    assert Q.settings()["log_keep"] == 2
    Q.log_finished({"id": 5}, 0, "ok", 1010.0)
    assert [e["id"] for e in Q.read_log()] == [4, 5]


def test_list_json_carries_free_memory_the_floor_and_the_slots(monkeypatch, capsys):
    monkeypatch.setattr(Q, "free_memory", lambda: 9 * GB)
    blocker = Q.enqueue(job("build"))
    Q.try_start(blocker["id"], cfg(), free_fn=lambda: 64 * GB, plan_fn=dict)
    assert Q.cmd_list(type("A", (), {"json": True})()) == 0
    m = json.loads(capsys.readouterr().out)["machine"]
    assert m == {"free": 9 * GB, "floor": Q.settings()["floor"], "heavy_slots": Q.settings()["heavy_slots"],
                 "heavy_in_use": 1}
    monkeypatch.setattr(Q, "free_memory", lambda: None)
    assert Q.cmd_list(type("A", (), {"json": False})()) == 0
    assert "free memory unknown" in capsys.readouterr().out


def test_a_rerun_that_succeeds_clears_the_stopped_line():
    Q.run_in_slot(job("tests", cmd=["t"]), cfg(), ["t"], runner=lambda c, w: 137, free_fn=lambda: 64 * GB,
                  plan_fn=dict)
    assert Q.snapshot()["stopped"][0]["outcome"] == "stopped"
    Q.run_in_slot(job("tests", cmd=["t"]), cfg(), ["t"], runner=lambda c, w: 0, free_fn=lambda: 64 * GB,
                  plan_fn=dict)
    assert Q.snapshot()["stopped"] == []


def test_priority_command_reorders_the_line():
    a, b = Q.enqueue(job("a")), Q.enqueue(job("b"))
    with Q.Lock():
        s = Q.load()
        next(j for j in s["jobs"] if j["id"] == b["id"])["priority"] = 3
        Q.save(s)
    assert [j["id"] for j in Q.line(Q.load())] == [b["id"], a["id"]]


# ---- two sessions at once ------------------------------------------------------------------------------------
def test_two_threads_asking_at_once_never_both_take_the_one_slot():
    c = cfg(heavy_slots=1, settle=0)
    held, overlap, lock = [], [], threading.Lock()

    def work(name):
        def run(cmd, cwd):
            with lock:
                held.append(name)
                if len(held) > 1:
                    overlap.append(tuple(held))
            time.sleep(0.2)
            with lock:
                held.remove(name)
            return 0
        Q.run_in_slot(job(name, cmd=[name]), c, [name], runner=run, free_fn=lambda: 64 * GB, plan_fn=dict,
                      sleep=lambda s: time.sleep(0.02), out=open(os.devnull, "w"))

    ts = [threading.Thread(target=work, args=(n,)) for n in ("one", "two", "three")]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not overlap and len(Q.read_log()) == 3


def test_two_processes_through_the_command_take_turns(home, tmp_path):
    """The real command in two processes at once, one heavy slot: their run windows never overlap."""
    stamp = tmp_path / "stamps.txt"
    body = ("import time,sys;f=open(sys.argv[1],'a');f.write('start %f\\n'%time.time());f.flush();"
            "time.sleep(1.0);f.write('end %f\\n'%time.time());f.close()")
    env = dict(os.environ, GNOMONKIT_HOME=str(home), GNOMONKIT_QUEUE_HEAVY_SLOTS="1",
               GNOMONKIT_QUEUE_FLOOR_GB="0", GNOMONKIT_QUEUE_POLL_SECONDS="1")
    argv = [sys.executable, str(CORE / "gnomonkit.py"), "queue", "run", "--est", "0", "--",
            sys.executable, "-c", body, str(stamp)]
    procs = [subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    outs = [p.communicate(timeout=60) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    lines = [ln.split() for ln in stamp.read_text().splitlines()]
    assert [k for k, _ in lines] == ["start", "end", "start", "end"]
    assert float(lines[1][1]) <= float(lines[2][1])
    assert any("waits: all 1 heavy slot in use" in err for _, err in outs)


def test_the_command_passes_the_exit_code_through(home):
    # A tiny estimate, not --kind test (4 GB): the job must start at once on a machine with little free memory
    # too, such as a busy self-hosted CI runner, or it waits past this test's timeout.
    env = dict(os.environ, GNOMONKIT_HOME=str(home), GNOMONKIT_QUEUE_FLOOR_GB="0")
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), "queue", "run", "--est", "1M", "--",
                        sys.executable, "-c", "import sys; sys.exit(5)"], env=env, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 5, r.stderr
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), "queue", "list", "--json"], env=env,
                       capture_output=True, text=True, timeout=60)
    snap = json.loads(r.stdout)
    assert snap["running"] == [] and snap["stopped"][0]["rc"] == 5


# ---- project tiers (shares from the usage allocation) ------------------------------------------------------------
class FakeAlloc:
    def __init__(self, shares):
        self.projects = [{"folder": f, "share": s} for f, s in shares.items()]

    def project_for(self, folder):
        hits = [p for p in self.projects if os.path.normcase(folder).startswith(os.path.normcase(p["folder"]))]
        return max(hits, key=lambda p: len(p["folder"])) if hits else None


def tiered(id_, folder, alloc, **kw):
    d = waiting(id_, **kw)
    d.update(Q.project_tier(folder, alloc))
    return d


def test_the_higher_share_is_served_first_and_no_share_keeps_first_come(tmp_path):
    big, small = str(tmp_path / "proj-a"), str(tmp_path / "proj-b")
    alloc = FakeAlloc({big: 60, small: 20})
    early_small, late_big = tiered(1, small, alloc), tiered(2, os.path.join(big, "wt"), alloc)
    s = state_with(early_small, late_big)
    assert [j["id"] for j in Q.line(s, now=1010.0)] == [2, 1]
    assert "behind #2" in Q.decide(s, early_small, cfg(), 64 * GB, {}, 1010.0)
    assert Q.project_tier(str(tmp_path / "other"), alloc)["share"] == 0.0


def test_a_lower_tier_that_waited_long_enough_ranks_with_the_top(tmp_path):
    big, small = str(tmp_path / "proj-a"), str(tmp_path / "proj-b")
    alloc = FakeAlloc({big: 60, small: 20})
    old_small, new_big = tiered(1, small, alloc), tiered(2, big, alloc)
    old_small["asked"], new_big["asked"] = 0.0, 1000.0
    s = state_with(old_small, new_big)
    assert [j["id"] for j in Q.line(s, now=1010.0, max_wait=1800)] == [2, 1]
    assert [j["id"] for j in Q.line(s, now=1900.0, max_wait=1800)] == [1, 2]


def test_a_smaller_share_gets_fewer_slots_but_always_one_and_steps_aside(tmp_path):
    big, small = str(tmp_path / "proj-a"), str(tmp_path / "proj-b")
    alloc = FakeAlloc({big: 60, small: 15})
    assert Q.project_cap(tiered(9, big, alloc), 4) == 4
    assert Q.project_cap(tiered(9, small, alloc), 4) == 1
    run_small = runner(1, started=0.0)
    run_small.update(Q.project_tier(small, alloc))
    blocked, behind = tiered(2, small, alloc, priority=1), tiered(3, big, alloc)
    s = state_with(run_small, blocked, behind)
    assert "its project's 1 heavy slot in use" in Q.decide(s, blocked, cfg(heavy_slots=4, settle=0), 64 * GB, {}, 1010.0)
    assert Q.decide(s, behind, cfg(heavy_slots=4, settle=0), 64 * GB, {}, 1010.0) is None


def test_dispatch_lists_the_queue_and_briefs_name_the_wrapper():
    from interjector import jobq as J
    a = runner(1, label="tests", started=0.0)
    b = waiting(2, label="build")
    lines = J.text_lines({"running": [a], "waiting": [b]}, now=600.0)
    assert lines[0].startswith("heavy jobs running: #1 tests") and "10m" in lines[0]
    assert lines[1].startswith("heavy jobs waiting, in turn order: #2 build")
    assert J.text_lines({"running": [], "waiting": []}) == []
    note = J.queue_note("/x/core/gnomonkit.py")
    assert "## Heavy jobs" in note and 'gnomonkit.py" queue run --kind test -- <command>' in note
    assert "queue rerun <id>" in note and "never stops a job" in note


def test_dispatch_reads_the_state_core_writes():
    from interjector import jobq as J
    j = Q.enqueue(job("tests"))
    assert [w["id"] for w in J.load()["waiting"]] == [j["id"]]


# ---- rerun: what may go back in line, and the board's detached rerun (issue 454) ------------------------------
def _stopped(rc=137, cmd=("t",), **extra):
    j = job("tests", cmd=list(cmd), kind="test")
    j.update(extra)
    Q.run_in_slot(j, cfg(), list(cmd), runner=lambda c, w: rc, free_fn=lambda: 64 * GB, plan_fn=dict)
    return Q.read_log()[-1]


def _args(id_, detach=False, adopt=None):
    return type("A", (), {"id": id_, "priority": 0, "detach": detach, "adopt": adopt})()


class _Child:
    pid = 4242


def test_rerun_refuses_a_job_that_finished_ok_or_ran_again():
    ok = _stopped(rc=0)
    assert "did not fail or stop" in Q.rerun_block(ok, Q.read_log(), Q.load())
    first = _stopped(rc=1)
    assert Q.rerun_block(first, Q.read_log(), Q.load()) == ""
    _stopped(rc=0)
    assert "run again since" in Q.rerun_block(first, Q.read_log(), Q.load())
    with pytest.raises(C.CommandError):
        Q.cmd_rerun(_args(first["id"]))


def test_rerun_refuses_while_a_copy_waits_in_line():
    e = _stopped(rc=1, cmd=("w",))
    Q.enqueue(job("tests", cmd=["w"]))
    assert "in the queue again" in Q.rerun_block(e, Q.read_log(), Q.load())


def test_rerun_refuses_a_job_whose_folder_is_gone(tmp_path):
    e = _stopped(rc=1, cmd=("g",))
    e["cwd"] = str(tmp_path / "gone")
    assert "no longer exists" in Q.rerun_block(e, Q.read_log(), Q.load())


def test_a_usage_stopped_job_waits_for_the_stop_to_lift():
    e = _stopped(rc=137, stop_reason="usage")
    assert e["stop_reason"] == "usage"
    assert "stop still holds" in Q.rerun_block(e, Q.read_log(), Q.load(), hold=lambda cwd: "plan over the line")
    assert Q.rerun_block(e, Q.read_log(), Q.load(), hold=lambda cwd: "") == ""
    plain = _stopped(rc=137, cmd=("p",))
    assert Q.rerun_block(plain, Q.read_log(), Q.load(), hold=lambda cwd: "plan over the line") == ""


def test_a_usage_hold_that_cannot_be_checked_refuses():
    e = _stopped(rc=137, cmd=("f",), stop_reason="usage")

    def broken(cwd):
        raise ImportError("synthetic")
    assert "could not be checked" in Q.rerun_block(e, Q.read_log(), Q.load(), hold=broken)


def _alloc(all_=None, projects=()):
    return type("Al", (), {"ok": True, "data": {"ceilings": {"all": all_} if all_ is not None else {},
                                                "ceiling": [{"folder": f, "at": a} for f, a in projects]}})()


def test_usage_stop_holds_reads_the_seven_day_line():
    assert "70" in Q.usage_stop_holds("x", alloc=_alloc(70), meter={"seven_day": {"pct": 75.0}})
    assert Q.usage_stop_holds("x", alloc=_alloc(70), meter={"seven_day": {"pct": 60.0}}) == ""
    assert Q.usage_stop_holds("x", alloc=_alloc(70), meter={}) == ""


def test_a_project_line_holds_for_its_worktrees_too(tmp_path):
    proj = tmp_path / "proj"
    wt = proj / ".claude" / "worktrees" / "w1"
    wt.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    a = _alloc(None, [(str(proj), 60)])
    m = {"seven_day": {"pct": 65.0}}
    assert "60" in Q.usage_stop_holds(str(wt), alloc=a, meter=m)
    assert "60" in Q.usage_stop_holds(str(proj), alloc=a, meter=m)
    assert Q.usage_stop_holds(str(other), alloc=a, meter=m) == ""
    # the project's own line is the longest folder that holds it, the lower of it and the all line
    a2 = _alloc(90, [(str(tmp_path), 50), (str(proj), 70)])
    assert "70" in Q.usage_stop_holds(str(wt), alloc=a2, meter={"seven_day": {"pct": 72.0}})


def test_the_board_and_core_read_one_usage_rule(tmp_path, monkeypatch):
    from interjector import jobq as J
    Q._core_hooks()
    import gk_usage
    seen = []
    monkeypatch.setattr(gk_usage, "usage_stop_holds", lambda cwd, **kw: seen.append(cwd) or "held")
    assert J._usage_hold("some-folder") == "held" and Q.usage_stop_holds("some-folder") == "held"
    assert seen == ["some-folder", "some-folder"]


def test_detach_puts_the_job_in_line_before_answering_and_drops_the_board_token(monkeypatch, capsys):
    e = _stopped(rc=1, cmd=("d",))
    seen = []
    monkeypatch.setattr(Q, "_SPAWN", lambda cmd, **kw: seen.append((cmd, kw)) or _Child())
    monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", "proof-" + "x" * 8)
    assert Q.cmd_rerun(_args(e["id"], detach=True)) == 0
    waiting_ = [j for j in Q.load()["jobs"] if j.get("rerun_of") == e["id"]]
    assert len(waiting_) == 1 and waiting_[0]["state"] == "waiting" and waiting_[0]["pid"] == _Child.pid
    cmd, kw = seen[0]
    assert cmd[-5:] == ["queue", "rerun", str(e["id"]), "--adopt", str(waiting_[0]["id"])]
    assert "GNOMONKIT_BOARD_ACTION" not in kw["env"]
    assert kw["stdin"] is subprocess.DEVNULL and kw["stderr"] is subprocess.STDOUT
    if os.name == "nt":
        assert kw["creationflags"] & getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = capsys.readouterr().out
    assert Q.rerun_output(waiting_[0]["id"]) in out and os.path.isfile(Q.rerun_output(waiting_[0]["id"]))


def test_a_double_tap_queues_the_rerun_once(monkeypatch):
    e = _stopped(rc=1, cmd=("twice",))
    monkeypatch.setattr(Q, "_SPAWN", lambda cmd, **kw: _Child())
    results, go = [], threading.Barrier(2)

    def tap():
        go.wait()
        try:
            results.append(Q.cmd_rerun(_args(e["id"], detach=True)))
        except C.CommandError as err:
            results.append(str(err))
    ts = [threading.Thread(target=tap) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(results, key=str)[0] == 0 and "in the queue again" in str(sorted(results, key=str)[1])
    assert len([j for j in Q.load()["jobs"] if j.get("rerun_of") == e["id"]]) == 1


def test_the_child_adopts_its_job_and_runs_it(monkeypatch):
    e = _stopped(rc=1, cmd=("k",))
    monkeypatch.setattr(Q, "_SPAWN", lambda cmd, **kw: _Child())
    Q.cmd_rerun(_args(e["id"], detach=True))
    new = next(j for j in Q.load()["jobs"] if j.get("rerun_of") == e["id"])
    got = {}

    def fake(job_, cfg_, cmd, **kw):
        got.update(job_, follow=kw.get("follow_game"))
        return 0
    monkeypatch.setattr(Q, "run_queued", fake)
    assert Q.cmd_rerun(_args(e["id"], adopt=new["id"])) == 0
    assert got["id"] == new["id"] and got["pid"] == os.getpid()
    assert got["follow"] is True                                  # a rerun follows play like any queue run
    with pytest.raises(C.CommandError):
        Q.cmd_rerun(_args(e["id"], adopt=new["id"] + 50))


def test_a_rerun_keeps_kind_size_and_usage_and_names_its_source(monkeypatch):
    e = _stopped(rc=1, cmd=("k",))
    got = {}

    def fake(job_, cfg_, cmd, **kw):
        got.update(job_)
        assert any(j["id"] == job_["id"] for j in Q.load()["jobs"])   # in line before it waits
        return 0
    monkeypatch.setattr(Q, "run_queued", fake)
    Q.cmd_rerun(_args(e["id"]))
    assert got["kind"] == "test" and got["est"] == e["est"] and got["rerun_of"] == e["id"] and got["cmd"] == ["k"]


def test_the_board_report_lists_what_may_go_back_in_line():
    from interjector import jobq as J
    a = _stopped(rc=1, cmd=("a",))
    _stopped(rc=0, cmd=("b",))
    u = _stopped(rc=137, cmd=("u",), stop_reason="usage")
    rows = J.rerun_report(hold=lambda cwd: "plan 75% at or over the 70% stop line")
    by = {r["id"]: r for r in rows}
    assert set(by) == {a["id"], u["id"]}
    assert by[a["id"]]["rerun"] is True and by[a["id"]]["outcome"] == "failed" and by[a["id"]]["why"] == ""
    assert by[u["id"]]["rerun"] is False and "stop still holds" in by[u["id"]]["why"]
    Q.enqueue(job("tests", cmd=["a"]))
    assert a["id"] not in {r["id"] for r in J.rerun_report(hold=lambda cwd: "")}


# ---- the low-memory notice names whom to message (issue 632) --------------------------------------------------
def _roles(home, store):
    d = home / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "roles.json").write_text(json.dumps(store), encoding="utf-8")


def _primary(name, project, **kw):
    return dict({"role": "primary", "name": name, "project": str(project), "sessionId": "sid-" + name}, **kw)


def test_memory_hold_names_the_orchestrator_from_the_record(home, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sid-demo-app:main")
    proj, hub = tmp_path / "demo-app", tmp_path / "demo-hub"
    _roles(home, {"p1": _primary("demo-app:main", proj, orchestrator="demo-hub:main", orchestrator_id="sid-demo-hub:main"),
                  "h1": _primary("demo-hub:main", hub)})
    j = job("tests", est=3, cwd=str(proj))
    line = Q.orchestrator_line(str(proj), "sid-demo-app:main")
    assert "demo-hub:main" in line and "interjector say --session demo-hub" in line and "SendMessage" in line
    q = Q.enqueue(j)
    started, why, _ = Q.try_start(q["id"], cfg(), free_fn=lambda: 5 * GB, plan_fn=dict)
    assert not started and "floor" in why and "demo-hub:main" in why


def test_memory_watch_hold_carries_the_line_but_a_slot_wait_does_not(home, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sid-demo-app:main")
    proj = tmp_path / "demo-app"
    _roles(home, {"p1": _primary("demo-app:main", proj)})
    j = Q.enqueue(job("tests", cwd=str(proj)))
    started, why, _ = Q.try_start(j["id"], cfg(), free_fn=lambda: 64 * GB, plan_fn=dict,
                                  watch_fn=lambda: "physical memory 95% in use")
    assert not started and why.startswith("the memory watch holds heavy jobs") and "no orchestrator is recorded" in why
    Q.release(j["id"])
    blocker = Q.enqueue(job("a", cwd=str(proj)))
    other = Q.enqueue(job("b", cwd=str(proj)))
    Q.try_start(blocker["id"], cfg(heavy_slots=1), free_fn=lambda: 64 * GB, plan_fn=dict)
    _, slot_why, _ = Q.try_start(other["id"], cfg(heavy_slots=1), free_fn=lambda: 64 * GB, plan_fn=dict)
    assert "heavy slot" in slot_why and "orchestrator" not in slot_why


def test_a_project_without_an_orchestrator_says_so_and_a_pinned_one_is_used(home, tmp_path):
    lone, other, hub = tmp_path / "lone", tmp_path / "other", tmp_path / "hub"
    _roles(home, {"a": _primary("lone:main", lone)})
    assert "no orchestrator is recorded" in Q.orchestrator_line(str(lone), "sid-lone:main")
    assert "no orchestrator is recorded" in Q.orchestrator_line(str(lone / "sub" / "dir"), "unknown-session")
    _roles(home, {"a": _primary("lone:main", lone), "o": _primary("other:main", other, orchestrator="hub:main"),
                  "h": _primary("hub:main", hub)})
    pinned = Q.orchestrator_line(str(lone), "sid-lone:main")
    assert "hub:main" in pinned and "no orchestrator" not in pinned
    assert "hub:main" in Q.orchestrator_line(str(other), "sid-other:main")


def test_orchestrator_line_never_raises_on_a_broken_roles_file(home, tmp_path):
    (home / "dispatch").mkdir(parents=True)
    (home / "dispatch" / "roles.json").write_text("{not json", encoding="utf-8")
    assert "no orchestrator is recorded" in Q.orchestrator_line(str(tmp_path), "x")


def test_brief_note_tells_the_session_to_report_a_memory_stop():
    from interjector import jobq as J
    note = J.queue_note("/x/core/gnomonkit.py")
    assert "reported to your orchestrator" in note and "a project with none says so" in note


# ---- shared resources: --needs TAG (issue 695) ---------------------------------------------------------------------
TAG = "port:" + "9999"          # synthetic tags only
OTHER_TAG = "emulator-" + "a"


def test_needs_tags_are_cleaned_and_kept_on_the_job():
    assert Q.parse_needs([" %s " % TAG, TAG, OTHER_TAG]) == [TAG, OTHER_TAG]
    assert Q.parse_needs(None) == []
    with pytest.raises(C.CommandError):
        Q.parse_needs(["  "])
    assert job("drive", needs=[TAG])["needs"] == [TAG]
    assert job("plain")["needs"] == []
    # one resource, one tag: case and inner spacing do not make a second one
    assert Q.parse_needs(["Port:" + "9999", "port:  9999".replace("  ", " "), TAG.upper()]) == [TAG, "port: 9999"]
    assert Q.parse_needs(["Emulator  A"]) == ["emulator a"]
    for bad in ("bad\nline", "tab\there", "x" * (Q.NEEDS_MAX + 1)):
        with pytest.raises(C.CommandError):
            Q.parse_needs([bad])


def test_a_multi_tag_job_is_not_starved_by_later_jobs_taking_one_of_its_tags():
    """#1 needs X and Y, X is held; a later job wanting Y must not start past it and take Y."""
    x, y = "port:" + "9998", "emulator"
    holder = runner(2, label="drive", needs=[x])
    both = waiting(1, label="both", needs=[x, y])
    later_y, later_none = waiting(3, label="only y", needs=[y]), waiting(4, label="plain")
    c = cfg(heavy_slots=4, settle=0)
    s = state_with(holder, both, later_y, later_none)
    assert x in Q.decide(s, both, c, free=64 * GB, plan={}, now=1010.0)
    why = Q.decide(s, later_y, c, free=64 * GB, plan={}, now=1010.0)
    assert why and "behind #1 both" in why and y in why
    assert Q.decide(s, later_none, c, free=64 * GB, plan={}, now=1010.0) is None   # no common tag: unaffected
    s = state_with(both, later_y, later_none)              # the holder ended: #1 gets both tags first
    assert Q.decide(s, both, c, free=64 * GB, plan={}, now=1011.0) is None


def test_a_job_does_not_start_while_a_running_job_holds_its_tag():
    holder, me = runner(1, label="drive", needs=[TAG]), waiting(2, label="probe", needs=[TAG])
    s = state_with(holder, me)
    why = Q.decide(s, me, cfg(heavy_slots=0, settle=0), free=64 * GB, plan={}, now=1010.0)
    assert why and TAG in why and "#1 drive" in why
    holder["needs"] = [OTHER_TAG]
    assert Q.decide(s, me, cfg(heavy_slots=0, settle=0), free=64 * GB, plan={}, now=1010.0) is None


def test_a_job_with_another_tag_or_none_starts_past_a_tag_blocked_one():
    holder = runner(1, label="drive", needs=[TAG])
    blocked = waiting(2, label="probe", needs=[TAG])
    other, plain = waiting(3, label="emu", needs=[OTHER_TAG]), waiting(4, label="unit")
    s = state_with(holder, blocked, other, plain)
    c = cfg(heavy_slots=4, settle=0)
    assert TAG in Q.decide(s, blocked, c, free=64 * GB, plan={}, now=1010.0)
    assert Q.decide(s, other, c, free=64 * GB, plan={}, now=1010.0) is None
    assert "behind #3 emu" in Q.decide(s, plain, c, free=64 * GB, plan={}, now=1010.0)   # #3 is ahead of it
    s = state_with(holder, blocked, plain)
    assert Q.decide(s, plain, c, free=64 * GB, plan={}, now=1010.0) is None
    # ...but only when a slot and memory allow: the usual gates still apply to the job behind
    assert "heavy slot" in Q.decide(s, plain, cfg(heavy_slots=1, settle=0), free=64 * GB, plan={}, now=1010.0)
    assert "floor" in Q.decide(s, plain, c, free=5 * GB, plan={}, now=1010.0)


def test_a_tag_blocked_job_is_not_starved_by_later_jobs_with_the_same_tag():
    blocked = waiting(2, label="probe", needs=[TAG])
    later = waiting(5, label="late probe", needs=[TAG])
    holder = runner(1, label="drive", needs=[TAG])
    c = cfg(heavy_slots=4, settle=0)
    s = state_with(holder, blocked, later)
    assert TAG in Q.decide(s, later, c, free=64 * GB, plan={}, now=1010.0)
    s = state_with(blocked, later)                      # the holder ended: the earlier job goes first
    assert Q.decide(s, blocked, c, free=64 * GB, plan={}, now=1010.0) is None
    assert "behind #2 probe" in Q.decide(s, later, c, free=64 * GB, plan={}, now=1010.0)
    blocked.update({"state": "running", "started": 1010.0})
    assert TAG in Q.decide(s, later, c, free=64 * GB, plan={}, now=1011.0)


def test_a_job_record_from_before_tags_still_loads_and_holds_nothing():
    old_run, old_wait = runner(1, label="old"), waiting(2, label="older")
    for j in (old_run, old_wait):
        j.pop("needs", None)
    Q.save(state_with(old_run, old_wait, waiting(3, label="probe", needs=[TAG])))
    s = Q.load()
    assert [j["id"] for j in s["jobs"]] == [1, 2, 3]
    c = cfg(heavy_slots=4, settle=0)
    assert Q.decide(s, s["jobs"][1], c, free=64 * GB, plan={}, now=1010.0) is None
    assert Q.decide(s, s["jobs"][2], c, free=64 * GB, plan={}, now=1010.0) == "2nd in line behind #2 older (2.0 GB)"
    assert len(Q.text_lines(Q.snapshot(alive=lambda pid: True))) == 3


def test_list_and_the_wait_message_name_the_tag_and_the_holder(capsys):
    holder = Q.enqueue(job("drive", needs=[TAG]))
    Q.try_start(holder["id"], cfg(), free_fn=lambda: 64 * GB, plan_fn=dict)
    me = Q.enqueue(job("probe", needs=[TAG]))
    said, calls = [], []

    class Out:
        def write(self, s):
            said.append(s)

        def flush(self):
            pass

    def sleep(_):
        calls.append(1)
        if len(calls) == 1:
            rows = "\n".join(Q.text_lines(Q.snapshot()))
            assert "needs %s, held by #%s drive" % (TAG, holder["id"]) in rows
            assert "holds %s" % TAG in rows
            assert Q.cmd_list(type("A", (), {"json": True})()) == 0
            snap = json.loads(capsys.readouterr().out)
            assert snap["waiting"][0]["held_by"] == [{"tag": TAG, "id": holder["id"], "label": "drive"}]
            Q.release(holder["id"], rc=0)

    Q.wait_for_turn(me, cfg(heavy_slots=0, settle=0), out=Out(), sleep=sleep, free_fn=lambda: 64 * GB,
                    plan_fn=dict)
    text = "".join(said)
    assert "waits: needs %s, held by #%s drive" % (TAG, holder["id"]) in text and "starts now" in text


def test_a_holder_that_dies_releases_its_tag():
    holder, me = runner(1, label="drive", needs=[TAG]), waiting(2, label="probe", needs=[TAG])
    holder["pid"], me["pid"] = 111, 222
    Q.save(state_with(holder, me))
    c = cfg(heavy_slots=0, settle=0)
    started, why, _ = Q.try_start(2, c, free_fn=lambda: 64 * GB, plan_fn=dict, alive=lambda pid: True)
    assert not started and TAG in why
    # the holder's process is gone: the same rule that takes its slot back frees its tag
    started, why, _ = Q.try_start(2, c, free_fn=lambda: 64 * GB, plan_fn=dict, alive=lambda pid: pid != 111)
    assert started, why
    assert Q.read_log()[-1]["outcome"] == "lost" and Q.read_log()[-1]["needs"] == [TAG]


def test_a_lease_that_runs_out_releases_its_tag():
    now = time.time()
    holder = Q.enqueue(job("emulator", needs=[TAG]))
    Q.try_start(holder["id"], cfg(), now=now, free_fn=lambda: 64 * GB, plan_fn=dict,
                hold={"pid": None, "lease_until": now + 60})
    me = Q.enqueue(job("probe", needs=[TAG]))
    c = cfg(heavy_slots=0, settle=0)
    assert not Q.try_start(me["id"], c, now=now + 30, free_fn=lambda: 64 * GB, plan_fn=dict)[0]
    assert Q.try_start(me["id"], c, now=now + 61, free_fn=lambda: 64 * GB, plan_fn=dict)[0]


def test_two_threads_with_one_tag_never_run_together_while_an_untagged_one_runs_alongside():
    c = cfg(heavy_slots=0, settle=0)
    held, overlap, free_saw, lock = [], [], [], threading.Lock()

    def work(name, needs):
        def run(cmd, cwd):
            with lock:
                if needs and any(n in held for n in ("one", "two")):
                    overlap.append((name, tuple(held)))
                if name == "free":
                    free_saw.extend(held)
                held.append(name)
            time.sleep(0.4)
            with lock:
                held.remove(name)
            return 0
        Q.run_in_slot(job(name, cmd=[name], needs=needs), c, [name], runner=run, free_fn=lambda: 64 * GB,
                      plan_fn=dict, sleep=lambda s: time.sleep(0.02), out=open(os.devnull, "w"))

    ts = [threading.Thread(target=work, args=a) for a in (("one", [TAG]), ("two", [TAG]), ("free", []))]
    for t in ts:
        t.start()
        time.sleep(0.05)
    for t in ts:
        t.join(30)
    assert not overlap and len(Q.read_log()) == 3
    assert free_saw, "the untagged job should start past the tag-blocked one, alongside the holder"


def test_two_processes_naming_one_tag_take_turns_with_no_slot_limit(home, tmp_path):
    """The real command, two processes at once, unlimited heavy slots: --needs alone keeps them apart."""
    stamp = tmp_path / "stamps.txt"
    body = ("import time,sys;f=open(sys.argv[1],'a');f.write('start %f\\n'%time.time());f.flush();"
            "time.sleep(1.0);f.write('end %f\\n'%time.time());f.close()")
    env = dict(os.environ, GNOMONKIT_HOME=str(home), GNOMONKIT_QUEUE_HEAVY_SLOTS="0",
               GNOMONKIT_QUEUE_FLOOR_GB="0", GNOMONKIT_QUEUE_POLL_SECONDS="1")
    argv = [sys.executable, str(CORE / "gnomonkit.py"), "queue", "run", "--est", "0", "--needs", TAG,
            "--needs", OTHER_TAG, "--", sys.executable, "-c", body, str(stamp)]
    procs = [subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for _ in range(2)]
    outs = [p.communicate(timeout=60) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    lines = [ln.split() for ln in stamp.read_text().splitlines()]
    assert [k for k, _ in lines] == ["start", "end", "start", "end"]
    assert any("waits: needs %s" % TAG in err and "held by #" in err for _, err in outs)


def test_a_rerun_keeps_the_jobs_tags():
    e = _stopped(rc=1, cmd=("n",), needs=[TAG])
    assert e["needs"] == [TAG]
    assert Q._rerun_job(e, _args(e["id"]), cfg())["needs"] == [TAG]


def test_the_brief_teaches_needs_in_one_line():
    from interjector import jobq as J
    note = J.queue_note("/x/core/gnomonkit.py")
    hits = [ln for ln in note.splitlines() if "--needs" in ln]
    assert len(hits) == 1 and "port:" in hits[0]


# ---- a PowerShell job that stops on an error is not recorded as a success (#761) -----------------------------
def _powershell():
    import shutil
    return shutil.which("powershell") or shutil.which("pwsh")


PS_SCRIPTS = {
    "throws": 'throw "boom"\n',
    "strict_stderr": ('$ErrorActionPreference = "Stop"\n'
                      'cmd /c "echo warn 1>&2" 2>&1\n'
                      'Write-Output "never reached"\n'),
    "write_error": '$ErrorActionPreference = "Stop"\nWrite-Error "bad"\nWrite-Output "never reached"\n',
    "succeeds": 'Write-Output "fine"\n',
}


def _queue_rc(tmp_path, home, name, mode):
    ps = _powershell()
    if not ps:
        pytest.skip("no PowerShell on this machine")
    script = tmp_path / (name + ".ps1")
    script.write_text(PS_SCRIPTS[name], encoding="utf-8")
    env = dict(os.environ, GNOMONKIT_HOME=str(home))
    flag = ["-File", str(script)] if mode == "file" else ["-Command", "& '%s'" % script]
    r = subprocess.run([sys.executable, str(CORE / "gnomonkit.py"), "queue", "run", "--est", "1M", "--",
                        ps, "-NoProfile", "-NonInteractive"] + flag, env=env, capture_output=True, text=True,
                       timeout=120)
    log = Q.read_log()
    return r.returncode, log[-1] if log else {}


@pytest.mark.parametrize("mode", ["file", "command"])
@pytest.mark.parametrize("name", ["throws", "strict_stderr", "write_error"])
def test_a_powershell_job_that_stops_on_an_error_is_not_recorded_as_ok(tmp_path, home, name, mode):
    rc, entry = _queue_rc(tmp_path, home, name, mode)
    assert rc != 0
    assert entry.get("outcome") == "failed" and entry.get("rc") != 0


@pytest.mark.parametrize("mode", ["file", "command"])
def test_a_powershell_job_that_succeeds_is_still_recorded_as_ok(tmp_path, home, mode):
    rc, entry = _queue_rc(tmp_path, home, "succeeds", mode)
    assert rc == 0
    assert entry.get("outcome") == "ok" and entry.get("rc") == 0


# ---- queue cancel (#824) -------------------------------------------------------------------------------------
def _recs(**extra):
    d = {"p1": {"role": "primary", "sessionId": "sess-primary", "project": "/proj/alpha"},
         "s1": {"role": "sub", "sessionId": "sess-sub", "project": "/proj/alpha", "parent_id": "sess-primary"},
         "s2": {"role": "sub", "sessionId": "sess-peer", "project": "/proj/alpha", "parent_id": "sess-primary"},
         "q1": {"role": "primary", "sessionId": "sess-other", "project": "/proj/beta"}}
    d.update(extra)
    return d


def _held(home_, sid="sess-sub", cwd="/proj/alpha", pid=4242):
    j = runner(1, started=1000.0)
    j.update(session=sid, cwd=cwd, pid=pid, label="slow tests")
    Q.save(state_with(j))
    return j


def test_cancel_by_the_queuing_session_ends_the_tree_and_logs_it(home):
    _held(home)
    killed = []
    r = Q.cancel_job(1, "sess-sub", "/proj/alpha", store=_recs(), kill=lambda pid: killed.append(pid) or True)
    assert killed == [4242] and r["killed"]
    assert Q.load()["jobs"] == []
    e = Q.read_log()[-1]
    assert e["outcome"].startswith("cancelled (by sess-sub") and e["id"] == 1


def test_cancel_by_the_parent_and_by_the_primary_once_the_session_ended(home):
    _held(home)
    ok = lambda pid: True  # noqa: E731
    j = Q.load()["jobs"][0]
    # the queuing sub's parent (the primary) may cancel while the sub lives
    assert Q.may_cancel(j, "sess-primary", "/proj/alpha", _recs())[0] is True
    # a peer sub is refused while the queuing session lives
    assert Q.may_cancel(j, "sess-peer", "/proj/alpha", _recs())[0] is False
    # a primary that is not the parent may cancel only once the queuing session has ended
    store = _recs(s1={"role": "sub", "sessionId": "sess-sub", "project": "/proj/alpha", "parent_id": "gone"})
    assert Q.may_cancel(j, "sess-primary", "/proj/alpha", store)[0] is False
    store["s1"]["done"] = "2026-12-12T00:00:00"
    assert Q.may_cancel(j, "sess-primary", "/proj/alpha", store)[0] is True
    Q.cancel_job(1, "sess-primary", "/proj/alpha", store=store, kill=ok)
    assert Q.load()["jobs"] == []


def test_cancel_refuses_another_projects_job_and_keeps_it(home):
    _held(home)
    killed = []
    with pytest.raises(C.CommandError, match="another project"):
        Q.cancel_job(1, "sess-other", "/proj/beta", store=_recs(), kill=lambda pid: killed.append(pid) or True)
    assert killed == [] and len(Q.load()["jobs"]) == 1


def test_cancel_names_a_missing_job(home):
    Q.save(state_with())
    with pytest.raises(C.CommandError, match="not in the queue"):
        Q.cancel_job(9, "sess-sub", "/proj/alpha", store=_recs())


def test_list_names_a_job_whose_session_ended_as_orphaned_with_its_age(home):
    j = _held(home)
    store = _recs(s1={"role": "sub", "sessionId": "sess-sub", "project": "/proj/alpha", "stopped": "x"})
    assert Q.orphaned_s(j, store, 1000.0 + 600) == 600
    assert Q.orphaned_s(j, _recs(), 1600.0) is None
    j["orphaned_s"] = 600
    rows = Q.text_lines({"running": [j], "waiting": [], "stopped": []}, now=1600.0)
    assert "ORPHANED 10m" in rows[0] and "queue cancel 1" in rows[0]


# ---- a job its own session stopped is not run again by the tick (#939) ------------------------------------------
# Only positive evidence counts: the session's own stop call (TaskStop) ended the job. An exit code, the session
# still running, or the memory watch holding nothing never does: when in doubt the job is lost and is rerun.
SID = "sess-synthetic-1"


def _live_session(tmp_path, sid=SID):
    """A Claude Code record of a session that runs now (this test process): a live session proves nothing."""
    d = tmp_path / "claude-config" / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / ("%d.json" % os.getpid())).write_text(json.dumps({"pid": os.getpid(), "sessionId": sid,
                                                           "startedAt": int(time.time() * 1000)}), encoding="utf-8")


def _running_job(sid=SID, pid=4242, id_=1):
    j = runner(id_, started=1000.0)
    j.update(session=sid, pid=pid, pid_since=1000.0, label="tests", cmd=["pytest", "-q"], kind="test")
    return j


ALIVE = {"alive": lambda p: True, "started_fn": lambda p: 990.0}
GONE = {"alive": lambda p: False}


@pytest.mark.parametrize("rc", [-11, -6, 137, 143])
def test_a_crash_or_kill_while_its_session_runs_is_still_rerun(tmp_path, monkeypatch, rc):
    _live_session(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    e = _stopped(rc=rc)
    assert e["session"] == SID
    assert e["outcome"] == "stopped" and e.get("stop_reason") is None    # a segfault, an abort, an OOM kill


def test_a_job_lost_while_its_session_runs_and_memory_recovered_is_still_lost(tmp_path, monkeypatch):
    _live_session(tmp_path)
    monkeypatch.setattr(Q, "watch_hold", lambda: "")      # the watch ended it, then the pressure cleared
    Q.save(state_with(_running_job()))
    e = Q.snapshot(alive=lambda p: p != 4242)["stopped"][0]
    assert e["outcome"] == "lost" and e.get("stop_reason") is None


def test_a_job_its_session_stopped_is_recorded_at_once_even_when_the_session_then_ends():
    Q.save(state_with(_running_job()))
    assert Q.note_stop_call(SID, "toolu_synthetic_1", now=5000.0, **ALIVE) == [1]
    ended = Q.settle_stop_call(SID, "toolu_synthetic_1", now=5001.0, wait=0, **GONE)
    assert [j["id"] for j in ended] == [1] and Q.load()["jobs"] == []
    e = Q.read_log()[-1]
    assert e["outcome"] == Q.OWNER_STOPPED and e["stop_reason"] == Q.OWNER_STOP
    assert Q.rerun_block(e, [], {}) == ""                 # the session (or the owner) may still rerun it by hand
    Q.snapshot(alive=lambda p: False)                     # the session is gone now: nothing is relogged
    assert len(Q.read_log()) == 1
    assert not os.listdir(Q.stop_calls_dir())             # the call's note is gone with it


def test_a_job_whose_wrapper_reports_during_the_stop_call_is_stopped_by_its_session():
    Q.save(state_with(_running_job()))
    Q.note_stop_call(SID, "toolu_synthetic_2", now=time.time(), **ALIVE)
    Q.release(1, rc=-15, outcome="stopped")               # the wrapper saw its command end before the call returned
    assert Q.read_log()[-1]["outcome"] == Q.OWNER_STOPPED
    assert Q.settle_stop_call(SID, "toolu_synthetic_2", wait=0, **GONE) == []


def test_a_stop_call_that_left_the_job_running_marks_nothing():
    Q.save(state_with(_running_job()))
    Q.note_stop_call(SID, "toolu_synthetic_3", now=5000.0, **ALIVE)
    assert Q.settle_stop_call(SID, "toolu_synthetic_3", now=5001.0, wait=0, **ALIVE) == []
    assert [j["id"] for j in Q.load()["jobs"]] == [1]     # it stopped another task: the job runs on
    e = Q.snapshot(alive=lambda p: False)["stopped"][0]   # and if it dies later, it is lost
    assert e["outcome"] == "lost"


def test_a_job_already_dead_before_the_stop_call_is_lost():
    Q.save(state_with(_running_job()))
    assert Q.note_stop_call(SID, "toolu_synthetic_4", now=5000.0, **GONE) == []
    Q.settle_stop_call(SID, "toolu_synthetic_4", now=5001.0, wait=0, **GONE)
    e = Q.snapshot(alive=lambda p: False)["stopped"][0]
    assert e["outcome"] == "lost"


def test_another_sessions_or_a_stale_stop_call_marks_nothing():
    Q.save(state_with(_running_job()))
    assert Q.note_stop_call("sess-synthetic-other", "toolu_synthetic_5", now=5000.0, **ALIVE) == []
    Q.note_stop_call(SID, "toolu_synthetic_6", now=time.time() - Q.STOP_CALL_MAX_S - 5, **ALIVE)
    e = Q.snapshot(alive=lambda p: False)["stopped"][0]   # the call never came back (refused, or its hook died)
    assert e["outcome"] == "lost"


def test_stop_call_notes_fail_safe():
    assert Q.note_stop_call("", "toolu_x") == [] and Q.settle_stop_call("", "toolu_x") == []
    assert Q.settle_stop_call(SID, "toolu_never_noted") == []
    assert Q.ended_outcome({"session": SID, "id": 1}, "lost") == "lost"
    assert Q.ended_outcome({"session": SID, "id": 1}, "failed") == "failed"


def test_the_stop_call_hook_notes_and_settles_and_never_blocks(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(CORE / "hooks"))
    import queue_stop_watch as W
    calls = []
    monkeypatch.setattr(Q, "note_stop_call", lambda s, t: calls.append(("pre", s, t)) or [])
    monkeypatch.setattr(Q, "settle_stop_call", lambda s, t: calls.append(("post", s, t)) or [])

    def run(payload):
        monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(
            payload if isinstance(payload, str) else json.dumps(payload)))
        return W.main()
    base = {"session_id": SID, "tool_use_id": "toolu_synthetic_7", "tool_input": {"task_id": "b1"}}
    assert run(dict(base, hook_event_name="PreToolUse", tool_name="TaskStop")) == 0
    assert run(dict(base, hook_event_name="PostToolUse", tool_name="KillShell")) == 0
    assert run(dict(base, hook_event_name="PreToolUse", tool_name="Bash")) == 0
    assert run("not json") == 0
    assert calls == [("pre", SID, "toolu_synthetic_7"), ("post", SID, "toolu_synthetic_7")]
    assert capsys.readouterr().out == ""

    def boom(*a):
        raise RuntimeError("queue unreadable")
    monkeypatch.setattr(Q, "note_stop_call", boom)
    assert run(dict(base, hook_event_name="PreToolUse", tool_name="TaskStop")) == 0


def test_the_tick_finds_a_lost_job_but_not_one_its_session_stopped():
    from interjector import jobq as J
    from interjector import poll as P
    base = {"label": "tests", "cmd": ["t"], "cwd": str(ROOT), "rc": None, "ended": 2000.0, "session": "s1"}
    snap = {"waiting": [], "running": [], "stopped": [
        dict(base, id=1, outcome="lost"),
        dict(base, id=2, outcome=Q.OWNER_STOPPED, stop_reason=Q.OWNER_STOP)]}
    assert [k for k, _ in P.queue_findings(snap, 2100.0, 999, 999)] == ["queue-lost:1"]
    assert [e["id"] for e in J.ended_jobs(1000.0, 3000.0, log=snap["stopped"])] == [1]


# A stop call that fails or is refused stopped nothing: its note must not turn a later crash into the session's stop.
def _dispatch(monkeypatch, payload):
    """Run the core hook dispatcher on `payload` as Claude Code would (stdin bytes, event from the payload)."""
    import io
    monkeypatch.syspath_prepend(str(CORE / "hooks"))
    import dispatch as HD
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8")),
                                                       encoding="utf-8"))
    return HD.main([])


def test_a_failed_stop_call_drops_its_note_so_a_later_crash_is_still_lost(monkeypatch, capsys):
    Q.save(state_with(_running_job()))
    Q.note_stop_call(SID, "toolu_synthetic_8", now=time.time(), **ALIVE)
    payload = {"hook_event_name": "PostToolUseFailure", "tool_name": "TaskStop", "session_id": SID,
               "tool_use_id": "toolu_synthetic_8", "tool_input": {"task_id": "b2"}, "error": "no such task"}
    assert _dispatch(monkeypatch, payload) == 0 and capsys.readouterr().out == ""
    assert not os.listdir(Q.stop_calls_dir())             # the note went with the failed call
    e = Q.snapshot(alive=lambda p: False)["stopped"][0]   # the job is killed for low memory a moment later
    assert e["outcome"] == "lost" and e.get("stop_reason") is None


def test_a_stop_call_note_counts_only_for_a_few_seconds():
    assert Q.STOP_CALL_MAX_S <= 15                         # a refused call (no after-call hook) opens no long window
    Q.save(state_with(_running_job()))
    Q.note_stop_call(SID, "toolu_synthetic_9", now=time.time() - Q.STOP_CALL_MAX_S - 1, **ALIVE)
    assert Q.settle_stop_call(SID, "toolu_synthetic_9", wait=0, **GONE) == []   # too old: marks nothing
    assert not os.listdir(Q.stop_calls_dir())
    e = Q.snapshot(alive=lambda p: False)["stopped"][0]
    assert e["outcome"] == "lost"


def test_a_new_stop_call_sweeps_old_notes():
    Q.note_stop_call(SID, "toolu_synthetic_10", now=time.time() - Q.STOP_CALL_MAX_S - 1, **ALIVE)
    Q.note_stop_call(SID, "toolu_synthetic_11", now=time.time(), **ALIVE)
    assert os.listdir(Q.stop_calls_dir()) == ["%s--toolu_synthetic_11.json" % SID]


def test_the_stop_call_hook_runs_through_the_dispatcher_end_to_end(monkeypatch, capsys):
    Q.save(state_with(_running_job()))
    monkeypatch.setattr(Q, "identity", lambda pid, since, alive=None, started_fn=None: "same")
    base = {"tool_name": "TaskStop", "session_id": SID, "tool_use_id": "toolu_synthetic_12",
            "tool_input": {"task_id": "b3"}}
    assert _dispatch(monkeypatch, dict(base, hook_event_name="PreToolUse")) == 0
    assert len(os.listdir(Q.stop_calls_dir())) == 1
    monkeypatch.setattr(Q, "identity", lambda pid, since, alive=None, started_fn=None: "gone")
    assert _dispatch(monkeypatch, dict(base, hook_event_name="PostToolUse")) == 0
    assert capsys.readouterr().out == ""
    assert Q.load()["jobs"] == [] and Q.read_log()[-1]["outcome"] == Q.OWNER_STOPPED
