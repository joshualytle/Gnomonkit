"""`gnomonkit ramwatch` (the memory watch), its hold in the heavy-job queue and its line in `dispatch.py list`.

Synthetic data only: made-up processes, paths and numbers. A fake machine stands in for every read and every act,
so nothing here trims memory, stops a process or sends an alert.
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

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import jobqueue as Q  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402
from interjector import jobq as JQ  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
SEP = os.sep


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raising=False)
    for k in ("RAM_TRIM_USED_PCT", "RAM_COMMIT_HOLD_PCT", "RAM_COMMIT_FLOOR_GB"):
        monkeypatch.delenv("GNOMONKIT_" + k, raising=False)
        monkeypatch.delenv("CLAUDE_PLUGIN_OPTION_" + k, raising=False)
    return tmp_path / "gk"


def cfg(**kw):
    base = {"minutes": 5.0, "trim_used_pct": 85.0, "commit_hold_pct": 92.0, "commit_floor": 4 * GB,
            "trim_cooldown": 900.0, "alert_cooldown": 3600.0, "trim_steps": ["working_sets", "modified", "standby"],
            "reap": "dry-run", "reap_names": ["flutter_tester", "dart", "node"], "reap_min_age": 1800.0,
            "worktree_roots": [], "game_processes": [], "log_keep": 50}
    base.update(kw)
    return base


def mem(used_pct=50, commit_pct=50, total=64, limit=128):
    t, lim = total * GB, limit * GB
    return {"total": t, "free": int(t * (100 - used_pct) / 100), "commit_limit": lim,
            "commit_free": int(lim * (100 - commit_pct) / 100)}


def proc(pid, name, ppid=1, created=NOW - 7200, cmd="", session=1, private=1.0):
    return {"pid": pid, "ppid": ppid, "name": name, "bytes": int(0.5 * GB), "private": int(private * GB),
            "created": created, "cmd": cmd, "session": session}


class Fake(W.Machine):
    def __init__(self, mems, procs=(), elevated=True, session=1, dirs=()):
        self.mems, self.procs, self._elev, self._sess, self.dirs = list(mems), list(procs), elevated, session, set(dirs)
        self.trims, self.kills, self.alerts = [], [], []

    def memory(self):
        return self.mems.pop(0) if len(self.mems) > 1 else self.mems[0]

    def processes(self):
        return self.procs

    def elevated(self):
        return self._elev

    def session(self):
        return self._sess

    def trim(self, steps):
        self.trims.append(list(steps))
        return {s: "ok" for s in steps}

    def kill(self, pid):
        self.kills.append(pid)
        return None

    def alert(self, text):
        self.alerts.append(text)
        return "alert sent"

    def isdir(self, p):
        return p in self.dirs

    # the explanation's readers: nothing real is read in these tests
    def pool(self):
        return None

    def pool_tags(self, n=10):
        return None, "pool tags: not available on this platform"

    def uptime(self):
        return None

    def tag_owner(self, tag):
        return []

    def vms(self):
        return []

    # the burst record's readers: nothing real is read in these tests
    def claude_sessions(self):
        return getattr(self, "_sessions", {})

    def queue_jobs(self):
        return getattr(self, "_jobs", {})

    def gpu(self, names):
        return getattr(self, "_gpu", None)

    def scrub(self, text):
        return text


# ---- settings --------------------------------------------------------------------------------------------
def test_every_threshold_is_a_setting_with_a_default():
    c = W.settings()
    assert c["trim_used_pct"] == 85 and c["commit_hold_pct"] == 92 and c["reap"] == "dry-run"
    assert c["trim_steps"] == ["working_sets", "modified", "standby"] and c["game_processes"] == []
    assert "flutter_tester" in c["reap_names"]


def test_a_threshold_can_come_from_the_plugin_option(monkeypatch):
    monkeypatch.setenv("GNOMONKIT_RAM_TRIM_USED_PCT", "70")
    assert W.settings()["trim_used_pct"] == 70


# ---- reading and thresholds --------------------------------------------------------------------------------
def test_the_reading_has_physical_and_commit_percentages():
    r = W.reading(mem(used_pct=80, commit_pct=95))
    assert r["used_pct"] == 80.0 and r["commit_pct"] == 95.0 and r["commit_free"] == int(128 * GB * 0.05)
    assert W.reading({}) == {}


def test_over_names_each_threshold_crossed():
    assert W.over(W.reading(mem(50, 50)), cfg()) == []
    why = W.over(W.reading(mem(90, 95)), cfg())
    assert len(why) == 2 and "physical memory 90%" in why[0] and "commit 95%" in why[1]


def test_the_commit_floor_counts_when_the_percentage_does_not():
    r = W.reading(mem(50, 90, limit=32))          # 3.2 GB free commit, under a 4 GB floor, under 92%
    assert any("under the 4.0 GB floor" in w for w in W.over(r, cfg()))


# ---- one pass: trim, hold, alert -------------------------------------------------------------------------
def test_high_physical_memory_trims_and_a_good_trim_sends_no_alert():
    m = Fake([mem(90, 50), mem(60, 50)])
    rec = W.tick(cfg(), m, now=NOW)
    assert m.trims == [["working_sets", "modified", "standby"]] and m.alerts == []
    assert rec["hold"] is False and rec["trim"]["after"]["used_pct"] == 60.0
    assert json.loads(Path(W.path("pressure.json")).read_text())["last_trim"] == NOW
    assert len(W.read_log("watch.jsonl")) == 1


def test_a_trim_that_does_not_help_alerts_once_per_cooldown():
    m = Fake([mem(90, 50)])
    W.tick(cfg(), m, now=NOW)
    assert len(m.alerts) == 1 and "after a trim" in m.alerts[0]
    W.tick(cfg(), m, now=NOW + 1000)              # trim cooldown over, alert cooldown not
    assert len(m.trims) == 2 and len(m.alerts) == 1
    W.tick(cfg(), m, now=NOW + 3700)
    assert len(m.alerts) == 2


def test_a_trim_in_its_cooldown_is_not_a_failure_yet():
    m = Fake([mem(90, 50)])
    W.tick(cfg(alert_cooldown=0), m, now=NOW)
    W.tick(cfg(alert_cooldown=0), m, now=NOW + 60)
    assert len(m.trims) == 1 and len(m.alerts) == 1


def test_high_commit_holds_heavy_jobs_without_trimming_and_alerts():
    m = Fake([mem(50, 95)])
    rec = W.tick(cfg(), m, now=NOW)
    assert m.trims == [] and rec["hold"] and "commit 95%" in rec["hold_why"]
    assert len(m.alerts) == 1 and "could not be trimmed" in m.alerts[0]


def test_not_elevated_skips_the_trim_and_says_why():
    m = Fake([mem(90, 50)], elevated=False)
    rec = W.tick(cfg(), m, now=NOW)
    assert m.trims == [] and "not elevated" in rec["trim"]["skipped"] and len(m.alerts) == 1


def test_a_dry_run_changes_nothing_and_writes_nothing():
    m = Fake([mem(90, 95)], procs=[proc(9, "dart.exe", ppid=777, cmd="dart language-server")])
    rec = W.tick(cfg(reap="on"), m, now=NOW, dry_run=True)
    assert m.trims == [] and m.kills == [] and m.alerts == []
    assert rec["reaped"][0]["action"] == "would stop" and rec["alert"]["sent"] == "dry run"
    assert not os.path.exists(W.path("pressure.json")) and not os.path.exists(W.path("watch.jsonl"))


def test_the_rolling_log_keeps_its_newest_samples():
    m = Fake([mem(50, 50)])
    for i in range(80):
        W.tick(cfg(log_keep=20), m, now=NOW + i * 300)
    log = W.read_log("watch.jsonl")
    assert 20 <= len(log) <= 25 and log[-1]["time"] == NOW + 79 * 300


# ---- game mode -------------------------------------------------------------------------------------------
def test_game_mode_from_the_switch_trims_once_on_entry_and_holds_nothing_itself():
    """Game mode no longer holds every heavy job through the watch: the queue holds only window jobs."""
    W.write_json("game.json", {"on": True, "since": NOW, "until": None})
    m = Fake([mem(50, 50)], procs=[proc(9, "example-shell")])    # a read process list: no game in it
    rec = W.tick(cfg(), m, now=NOW)
    assert {k: rec["game"][k] for k in ("on", "source")} == {"on": True, "source": "manual"} and len(m.trims) == 1
    assert not rec["hold"] and not rec["hold_why"].startswith("game mode")
    rec = W.tick(cfg(trim_cooldown=0), m, now=NOW + 300)      # still playing: no trim, no alert
    assert len(m.trims) == 1 and m.alerts == [] and rec["game"]["on"]


def test_a_game_noticed_while_it_runs_is_not_trimmed():
    """A game found by its process, minutes after it started, must not have its memory emptied on entry."""
    m = Fake([mem(50, 50)], procs=[proc(5, "SomeGame.exe")])
    rec = W.tick(cfg(game_processes=["somegame"]), m, now=NOW)
    assert rec["game"]["on"] and rec["game"]["source"].startswith("games list") and m.trims == []


def test_game_mode_ends_by_itself_at_its_time():
    W.write_json("game.json", {"on": True, "since": NOW, "until": NOW + 3600})
    assert W.game_state([], cfg(), W.read_json("game.json"), NOW + 60)["on"]
    assert not W.game_state([], cfg(), W.read_json("game.json"), NOW + 3601)["on"]


def test_a_listed_game_process_turns_game_mode_on():
    g = W.game_state([proc(5, "SomeGame.exe")], cfg(game_processes=["somegame"]), None, NOW)
    assert g == {"on": True, "source": "games list: somegame"}
    assert not W.game_state([proc(5, "SomeGame.exe")], cfg(), None, NOW)["on"]


# ---- reaping ---------------------------------------------------------------------------------------------
def wt(*parts):
    return SEP.join(("C:", "work", "proj", ".claude", "worktrees") + parts)


def test_a_helper_whose_worktree_is_gone_is_a_candidate_with_its_proof():
    gone, alive = wt("old-branch"), wt("live-branch")
    procs = [proc(1, "Code.exe", ppid=0, created=NOW - 9e5),
             proc(10, "dart.exe", ppid=1, cmd='dart "%s%slib%smain.dart"' % (gone, SEP, SEP)),
             proc(11, "dart.exe", ppid=1, cmd='dart "%s%slib%smain.dart"' % (alive, SEP, SEP))]
    out = W.reap_candidates(procs, cfg(), NOW, session=1, isdir=lambda p: p == alive)
    assert [c["pid"] for c in out] == [10] and out[0]["proof"] == "worktree gone: %s" % gone


def test_a_configured_worktree_root_counts_too():
    root = SEP.join(("D:", "trees"))
    procs = [proc(1, "Code.exe", ppid=0, created=NOW - 9e5),
             proc(12, "node.exe", ppid=1, cmd="node %s%sfeature-x%sserver.js" % (root, SEP, SEP))]
    out = W.reap_candidates(procs, cfg(worktree_roots=[root]), NOW, 1, isdir=lambda p: False)
    assert [c["pid"] for c in out] == [12] and "feature-x" in out[0]["proof"]


def test_an_orphaned_test_runner_or_server_is_a_candidate_but_a_plain_orphan_is_not():
    procs = [proc(20, "flutter_tester.exe", ppid=999, cmd="flutter_tester --non-interactive"),
             proc(21, "node.exe", ppid=999, cmd="node some-mcp-server.js"),
             proc(22, "node.exe", ppid=999, cmd="node my-dev-server.js")]          # not provably a helper
    out = W.reap_candidates(procs, cfg(), NOW, 1, isdir=lambda p: True)
    assert [c["pid"] for c in out] == [20, 21]


def test_never_a_session_an_unlisted_name_a_young_process_another_session_or_a_shared_copy():
    gone = wt("gone")
    procs = [proc(30, "claude.exe", ppid=999, cmd="claude %s" % gone),
             proc(31, "python.exe", ppid=999, cmd="python -m an_mcp_server"),          # not on reap_names
             proc(32, "dart.exe", ppid=999, created=NOW - 60, cmd="dart language-server"),   # too young
             proc(33, "dart.exe", ppid=999, session=0, cmd="dart language-server"),     # another session
             proc(34, "node.exe", ppid=999, cmd='python "gnomonkit_launch.py" mcp serve docs node')]   # a shared MCP copy
    c = cfg(reap_names=["claude", "dart", "node"])
    assert W.reap_candidates(procs, c, NOW, 1, isdir=lambda p: False) == []


def test_reaping_is_a_logged_dry_run_by_default_and_stops_only_when_on():
    procs = [proc(40, "flutter_tester.exe", ppid=999)]
    m = Fake([mem(50, 50)], procs=procs)
    rec = W.tick(cfg(), m, now=NOW)
    assert m.kills == [] and rec["reaped"][0]["action"] == "would stop"
    assert W.read_log("reap.jsonl")[0]["pid"] == 40
    rec = W.tick(cfg(reap="on"), m, now=NOW + 300)
    assert m.kills == [40] and rec["reaped"][0]["action"] == "stopped"
    m.kills.clear()
    W.tick(cfg(reap="off"), m, now=NOW + 600)
    assert m.kills == []


def test_windows_creation_times_are_read_as_filetime():
    epoch = W._created_epoch(int((NOW + 11644473600) * 1e7))
    assert abs(epoch - NOW) < 1


# ---- the hold signal and the queue -----------------------------------------------------------------------
def test_the_hold_signal_is_read_fresh_and_ignored_stale():
    W.tick(cfg(), Fake([mem(50, 95)]), now=NOW)
    assert "commit 95%" in W.hold(now=NOW + 60)
    assert W.hold(now=NOW + 5 * 60 * W.STALE_FACTOR + 1) == ""
    W.tick(cfg(), Fake([mem(50, 50)]), now=NOW + 300)
    assert W.hold(now=NOW + 360) == ""


def qcfg(**kw):
    base = {"floor": 4 * GB, "heavy_slots": 2, "estimates": {}, "default_est": 2 * GB, "poll": 0.01,
            "settle": 0.0, "alone_after": 600.0, "lease": 7200.0, "plan_ceiling": 0.0, "max_wait": 0.0}
    base.update(kw)
    return base


def qjob(id_, light=False):
    j = Q.new_job("job", 2 * GB, None, light, False, 0)
    j.update({"id": id_, "seq": id_, "state": "waiting", "asked": 1000.0, "pid": 1})
    return j


def test_an_older_watchs_game_hold_no_longer_holds_every_heavy_job():
    heavy, light = qjob(1), qjob(2, light=True)
    s = {"v": 1, "seq": 2, "jobs": [heavy, light]}
    assert Q.decide(s, heavy, qcfg(), 60 * GB, {}, 1000.0 + 9999, watch="game mode (manual)") is None
    assert Q.decide({"v": 1, "seq": 1, "jobs": [light]}, light, qcfg(), 60 * GB, {}, 1010.0,
                    watch="game mode (manual)") is None


def test_a_memory_hold_gives_way_to_the_alone_rule_so_jobs_never_stop_for_ever():
    me = qjob(1)
    s = {"v": 1, "seq": 1, "jobs": [me]}
    assert "memory watch holds" in Q.decide(s, me, qcfg(), 20 * GB, {}, 1010.0, watch="commit 95%")
    assert Q.decide(s, me, qcfg(), 20 * GB, {}, 1000.0 + 601, watch="commit 95%") is None
    assert Q.decide(s, me, qcfg(), 3 * GB, {}, 1000.0 + 601, watch="commit 95%") is not None


def test_try_start_reads_the_watch_signal(home):
    W.tick(cfg(commit_hold_pct=90.0), Fake([mem(50, 95)]), now=NOW)
    j = Q.enqueue(Q.new_job("job", 1 * GB, None, False, False, 0), now=NOW)
    Q.enqueue(Q.new_job("other", 1 * GB, None, False, False, 0), now=NOW)
    started, why, _ = Q.try_start(j["id"], qcfg(), now=NOW + 1, free_fn=lambda: 60 * GB)
    assert not started and "memory watch holds" in why
    started, _, _ = Q.try_start(j["id"], qcfg(), now=NOW + 1, free_fn=lambda: 60 * GB, watch_fn=lambda: "")
    assert started


def test_in_game_mode_a_plain_job_starts_low_and_a_window_job_waits(home):
    W.write_json("game.json", {"on": True, "since": NOW, "until": None})
    W.tick(cfg(), Fake([mem(50, 50)]), now=NOW)
    win = Q.enqueue(Q.new_job("drive", 1 * GB, "drive", False, False, 0, window=True), now=NOW)
    plain = Q.enqueue(Q.new_job("build", 1 * GB, "build", False, False, 0), now=NOW)
    started, why, _ = Q.try_start(win["id"], qcfg(), now=NOW + 1, free_fn=lambda: 60 * GB)
    assert not started and why.startswith("held for game mode (manual)")
    started, _, state = Q.try_start(plain["id"], qcfg(), now=NOW + 1, free_fn=lambda: 60 * GB)
    assert started and next(x for x in state["jobs"] if x["id"] == plain["id"])["game_low"]


# ---- dispatch list -------------------------------------------------------------------------------------------
def test_dispatch_list_prints_one_memory_line_only_over_a_threshold():
    W.tick(cfg(), Fake([mem(50, 50)]), now=NOW)
    assert JQ.memory_lines(now=NOW + 60) == []
    W.tick(cfg(), Fake([mem(50, 95)]), now=NOW + 300)
    lines = JQ.memory_lines(now=NOW + 360)
    assert len(lines) == 1 and lines[0].startswith("memory: physical 50% in use, commit 95%")
    assert "heavy jobs hold: commit 95%" in lines[0]


def test_dispatch_list_says_when_the_watch_has_stopped():
    W.tick(cfg(), Fake([mem(50, 50)]), now=NOW)
    lines = JQ.memory_lines(now=NOW + 3600)
    assert len(lines) == 1 and "not running" in lines[0]
    assert JQ.memory_lines(now=NOW + 30 * 86400) == []


def test_status_lines_read_back_a_pass():
    rec = W.tick(cfg(), Fake([mem(90, 50), mem(60, 50)], procs=[proc(1, "a.exe")]), now=NOW)
    text = "\n".join(W.status_lines(rec, now=NOW + 60, installed=True))
    assert "scheduled task: installed" in text and "trim: done" in text and "heavy jobs: go" in text


# ---- the scheduled task --------------------------------------------------------------------------------------
def test_the_task_runs_elevated_windowless_and_on_the_set_interval():
    xml = W.task_xml(5, SEP.join(("C:", "py", "pythonw.exe")), SEP.join(("C:", "gk", "launch.py")))
    assert "<RunLevel>HighestAvailable</RunLevel>" in xml and "<Interval>PT5M</Interval>" in xml
    assert "pythonw.exe" in xml and "ramwatch tick" in xml and "<LogonType>InteractiveToken</LogonType>" in xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml


def test_install_refuses_off_a_terminal(monkeypatch):
    monkeypatch.setattr(W.os, "name", "nt")
    with pytest.raises(C.CommandError):
        W.install(remove=False, run=lambda *a, **k: pytest.fail("ran schtasks"))


def test_the_diagnostic_ships_with_core_and_only_reads():
    text = Path(W.diagnose_script()).read_text(encoding="utf-8")
    assert "READ ONLY" in text and "Get-VM" in text and "PrivatePageCount" in text and "PeakUsage" in text
    for verb in ("Stop-Process", "Remove-Item", "Set-VM", "taskkill", "Clear-", "Stop-VM", "NtSetSystemInformation"):
        assert verb not in text
