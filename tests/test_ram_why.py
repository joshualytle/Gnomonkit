"""The memory watch's explanation of a high commit charge (`gnomonkit ramwatch`: breakdown, status, diagnose).

Synthetic data only: process lists, pool figures and tags are built here. A fake machine stands in for every read and
every act, so nothing here reads this machine's pool, trims, stops a process or runs a scheduled task.
"""
import json
import os
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _ramwhy as Y  # noqa: E402
from gnomonkit_cmds import ram as R  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402
from interjector import jobq as JQ  # noqa: E402

GB = 1024 ** 3
NOW = 2_000_000_000.0
HOUR = 3600.0


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raising=False)
    return tmp_path / "gk"


def cfg(**kw):
    base = {"minutes": 5.0, "trim_used_pct": 85.0, "commit_hold_pct": 92.0, "commit_floor": 4 * GB,
            "trim_cooldown": 900.0, "alert_cooldown": 3600.0, "trim_steps": ["working_sets", "modified", "standby"],
            "reap": "dry-run", "reap_names": ["flutter_tester", "dart", "node"], "reap_min_age": 1800.0,
            "worktree_roots": [], "game_processes": [], "log_keep": 50, "explain_margin": 5.0,
            "explain_large_gb": 4.0, "trim_overdue": 24 * HOUR}
    base.update(kw)
    return base


def mem(used_pct=50, commit_pct=50, total=64, limit=128):
    t, lim = total * GB, limit * GB
    return {"total": t, "free": int(t * (100 - used_pct) / 100), "commit_limit": lim,
            "commit_free": int(lim * (100 - commit_pct) / 100)}


def proc(pid, name, ppid=1, age=7200, cmd="", private=1.0, session=1):
    return {"pid": pid, "ppid": ppid, "name": name, "bytes": int(0.5 * GB), "private": int(private * GB),
            "created": NOW - age, "cmd": cmd, "session": session}


class Fake(W.Machine):
    def __init__(self, mems, procs=(), elevated=True, pool=None, tags=(None, ""), vms=()):
        self.mems, self.procs, self._elev = list(mems), list(procs), elevated
        self._pool, self._tags, self._vms = pool, tags, list(vms)
        self.trims, self.kills, self.alerts = [], [], []

    def memory(self):
        return self.mems.pop(0) if len(self.mems) > 1 else self.mems[0]

    def processes(self):
        return self.procs

    def elevated(self):
        return self._elev

    def session(self):
        return 1

    def trim(self, steps):
        self.trims.append(list(steps))
        return {s: "ok" for s in steps}

    def kill(self, pid):
        self.kills.append(pid)

    def alert(self, text):
        self.alerts.append(text)
        return "alert sent"

    def isdir(self, p):
        return False

    def pool(self):
        return self._pool

    def pool_tags(self, n=10):
        return self._tags

    def uptime(self):
        return None

    def tag_owner(self, tag):
        return []

    def vms(self):
        return self._vms

    # the burst record's readers: nothing real is read in these tests
    def claude_sessions(self):
        return getattr(self, "_sessions", {})

    def queue_jobs(self):
        return getattr(self, "_jobs", {})

    def gpu(self, names):
        return getattr(self, "_gpu", None)

    def scrub(self, text):
        return text


def machine_procs():
    return [proc(10, "claude.exe", private=2.0, age=3 * HOUR), proc(11, "claude.exe", private=2.0, age=50 * HOUR),
            proc(20, "node.exe", ppid=10, cmd="node some-mcp-server.js", private=0.5),
            proc(21, "node.exe", ppid=11, cmd="node other-mcp-server.js", private=0.5),
            proc(30, "chrome.exe", private=3.0), proc(31, "chrome.exe", private=1.0),
            proc(40, "ollama.exe", private=6.0), proc(50, "flutter_tester.exe", ppid=999, private=0.7),
            proc(60, "vmmem", private=8.0), proc(70, "sometool.exe", private=0.2)]


# ---- goal 1: grouping by program and kind ---------------------------------------------------------------------
def test_processes_are_classified_by_what_they_are():
    kinds = {p["pid"]: Y.kind_of(p) for p in machine_procs()}
    assert kinds == {10: "session", 11: "session", 20: "mcp", 21: "mcp", 30: "browser", 31: "browser",
                     40: "model", 50: "test", 60: "vm", 70: "other"}
    assert Y.kind_of(proc(1, "python.exe", cmd="python -m pytest tests")) == "test"


def test_groups_sum_private_memory_with_count_and_oldest_age():
    gs = Y.group_by_kind(machine_procs(), NOW)
    by = {(g["name"], g["kind"]): g for g in gs}
    assert [g["name"] for g in gs][:2] == ["vmmem", "ollama"]                     # biggest private first
    assert [g["private"] for g in gs] == sorted((g["private"] for g in gs), reverse=True)
    s = by[("claude", "session")]
    assert s["count"] == 2 and s["private"] == 4 * GB and s["oldest"] == 50 * HOUR
    assert by[("node", "mcp")]["count"] == 2 and by[("chrome", "browser")]["private"] == 4 * GB


def test_the_same_program_in_two_kinds_is_two_groups():
    ps = [proc(1, "node.exe", cmd="node a-mcp-server.js"), proc(2, "node.exe", cmd="node b.js")]
    assert sorted((g["name"], g["kind"]) for g in Y.group_by_kind(ps, NOW)) == [("node", "mcp"), ("node", "other")]


# ---- goal 1: the unaccounted remainder, pool, VMs ---------------------------------------------------------------
def reading(commit_pct):
    return W.reading(mem(commit_pct=commit_pct))


def test_the_remainder_is_commit_used_less_every_process_private_memory():
    r = reading(50)                                   # 64 GB used
    b = Y.breakdown(r, [proc(1, "claude.exe", private=10.0), proc(2, "chrome.exe", private=4.0)],
                    {"paged": 3 * GB, "nonpaged": 2 * GB}, [], None, cfg(), NOW, windows=True)
    assert b["processes_private"] == 14 * GB and b["unaccounted"] == 50 * GB
    assert b["pool"] == {"paged": 3 * GB, "nonpaged": 2 * GB, "total": 5 * GB} and b["large"] is True
    assert b["vm_private"] == 0


def test_vm_memory_is_counted_and_shapes_the_advice():
    b = Y.breakdown(reading(60), machine_procs(), {"paged": GB, "nonpaged": GB},
                    [{"name": "dev", "state": "Running", "assigned": 8 * GB}], None, cfg(), NOW, windows=True)
    assert b["vm_private"] == 8 * GB and b["vms"][0]["name"] == "dev"


def _remainder_of_14_gb(pool, vms, tags=None):
    """64 GB committed, 50 GB of it in processes: a 14 GB remainder with the given pool, machines and tags."""
    return Y.breakdown(reading(50), [proc(1, "claude.exe", private=50.0)], pool, vms, tags, cfg(), NOW, windows=True)


def test_advice_blames_virtual_machines_when_they_dominate_the_remainder():
    b = _remainder_of_14_gb({"paged": GB, "nonpaged": GB // 2}, [{"name": "dev", "state": "Running", "assigned": 9 * GB}])
    assert b["unaccounted"] == 14 * GB and "virtual machine" in b["advice"]


def test_advice_names_the_pool_and_its_top_tag_kind_when_the_pool_dominates():
    b = _remainder_of_14_gb({"paged": 8 * GB, "nonpaged": 2 * GB},
                            [{"name": "idle", "state": "Off", "assigned": 0}, {"name": "tiny", "state": "Running", "assigned": GB // 4}],
                            [tagrow("Ntfx", 6 * GB, 0), tagrow("Abcd", GB, 0)])
    assert "virtual machine" not in b["advice"]
    assert "kernel pool is the larger part" in b["advice"] and "Ntfx" in b["advice"] and "file system" in b["advice"]


def test_advice_names_a_driver_for_a_tag_it_does_not_know():
    b = _remainder_of_14_gb({"paged": 9 * GB, "nonpaged": 0}, [], [tagrow("Zzzz", 6 * GB, 0)])
    assert "Zzzz" in b["advice"] and "a driver" in b["advice"]


def test_advice_says_unexplained_when_neither_machines_nor_pool_account_for_it():
    b = _remainder_of_14_gb({"paged": GB // 2, "nonpaged": GB // 2}, [{"name": "tiny", "state": "Running", "assigned": GB // 4}])
    assert b["large"] is True and "unexplained" in b["advice"] and "virtual machine holds" not in b["advice"]


def test_a_small_remainder_and_pool_records_no_tags_and_no_advice():
    ps = [proc(1, "claude.exe", private=60.0)]
    b = Y.breakdown(reading(50), ps, {"paged": GB, "nonpaged": GB}, [], [{"tag": "Abcd"}], cfg(), NOW, windows=True)
    assert b["unaccounted"] == 4 * GB or b["unaccounted"] < 5 * GB
    ps = [proc(1, "claude.exe", private=63.0)]
    b = Y.breakdown(reading(50), ps, {"paged": GB, "nonpaged": GB}, [], [{"tag": "Abcd"}], cfg(), NOW, windows=True)
    assert b["large"] is False and b["tags"] is None and b["advice"] == ""


# ---- goal 1: a large remainder or pool triggers the tag record ----------------------------------------------------
def tagrow(tag, paged, nonpaged):
    return {"tag": tag, "paged": paged, "nonpaged": nonpaged}


def test_a_large_pool_records_the_top_tags_through_the_watch_pass():
    tags = [tagrow("AAAA", 5 * GB, 0), tagrow("BBBB", 0, GB)]
    m = Fake([mem(60, 95)], procs=[proc(1, "claude.exe", private=100.0)], pool={"paged": 5 * GB, "nonpaged": GB},
             tags=(tags, ""))
    rec = W.tick(cfg(), m, now=NOW)
    assert [t["tag"] for t in rec["why"]["tags"]] == ["AAAA", "BBBB"]
    assert json.loads(Path(W.path("why.json")).read_text(encoding="utf-8"))["time"] == NOW


def test_no_tags_are_read_when_nothing_is_large():
    class Strict(Fake):
        def pool_tags(self):
            pytest.fail("pool tags read although nothing is large")
    m = Strict([mem(60, 95, limit=128)], procs=[proc(1, "claude.exe", private=120.0)], pool={"paged": GB, "nonpaged": GB})
    rec = W.tick(cfg(), m, now=NOW)
    assert rec["why"]["tags"] is None


def test_tags_that_cannot_be_read_say_so():
    m = Fake([mem(60, 95)], procs=[proc(1, "claude.exe", private=10.0)], pool={"paged": GB, "nonpaged": GB},
             tags=(None, "pool tags: need the elevated watch task"), elevated=False)
    rec = W.tick(cfg(), m, now=NOW)
    assert rec["why"]["tags"] is None and "elevated" in rec["why"]["tags_note"] and rec["why"]["elevated"] is False


def test_the_pool_tag_buffer_is_parsed_and_sorted():
    n, rows = 3, [(b"Aaaa", 100, 200), (b"Bbbb", 5000, 0), (b"Cccc", 0, 700)]
    buf = struct.pack("<II", n, 0)
    for tag, paged, non in rows:
        buf += tag + b"\0" * 4 + struct.pack("<II", 1, 1) + struct.pack("<Q", paged) + struct.pack("<II", 1, 1) \
            + struct.pack("<Q", non)
    parsed = Y.parse_pool_tags(buf, 8)
    assert [t["tag"] for t in Y.top_tags(parsed, 2)] == ["Bbbb", "Cccc"]
    assert Y.parse_pool_tags(b"", 8) == []


# ---- the threshold: 5 points under the hold line --------------------------------------------------------------------
def test_the_watch_explains_from_five_points_under_the_hold_line():
    assert Y.should_explain(reading(86), cfg()) is False
    assert Y.should_explain(reading(87.5), cfg()) is True and Y.should_explain(reading(95), cfg()) is True
    assert Y.should_explain({}, cfg()) is False


def test_a_quiet_pass_records_no_breakdown_and_a_busy_one_does():
    quiet = W.tick(cfg(), Fake([mem(50, 50)], procs=machine_procs()), now=NOW)
    assert quiet["why"] is None and not os.path.exists(W.path("why.json"))
    busy = W.tick(cfg(), Fake([mem(50, 90)], procs=machine_procs()), now=NOW + 300)
    assert busy["why"]["groups"] and busy["why"]["reading"]["commit_pct"] == 90.0


def test_a_dry_run_writes_no_breakdown_file():
    rec = W.tick(cfg(), Fake([mem(50, 95)], procs=machine_procs()), now=NOW, dry_run=True)
    assert rec["why"] is not None and not os.path.exists(W.path("why.json"))


# ---- goal 5: leftover helpers -------------------------------------------------------------------------------------------
def test_helpers_whose_parent_session_ended_are_listed_with_their_proof():
    ps = [proc(10, "claude.exe", private=1.0),
          proc(20, "node.exe", ppid=10, cmd="node live-mcp-server.js"),             # parent alive: not left over
          proc(21, "node.exe", ppid=9999, cmd="node dead-mcp-server.js", private=0.4),   # parent gone
          proc(22, "flutter_tester.exe", ppid=9999, private=0.9),
          proc(23, "python.exe", ppid=9999, cmd="python plain-script.py")]          # a plain orphan: not a helper
    out = Y.leftovers(ps, cfg(), NOW)
    assert [c["pid"] for c in out] == [22, 21] and all("parent gone" in c["proof"] for c in out)
    b = Y.breakdown(reading(95), ps, None, [], None, cfg(), NOW, windows=False)
    assert abs(b["leftover_bytes"] - int(1.3 * GB)) <= 1 and len(b["leftovers"]) == 2


def test_a_young_orphan_is_still_listed_but_the_cleanup_keeps_its_own_age_rule():
    young = proc(30, "node.exe", ppid=9999, cmd="node x-mcp-server.js", age=60)
    assert [c["pid"] for c in Y.leftovers([young], cfg(), NOW)] == [30]
    assert W.reap_candidates([young], cfg(), NOW) == []


# ---- goal 2: status shows the cause in two lines -------------------------------------------------------------------------
def test_status_shows_the_biggest_groups_and_what_no_process_holds():
    m = Fake([mem(60, 95)], procs=machine_procs(), pool={"paged": 20 * GB, "nonpaged": 2 * GB})
    rec = W.tick(cfg(), m, now=NOW)
    lines = W.status_lines(rec, now=NOW + 60)
    cause = [ln for ln in lines if ln.startswith("cause:")]
    held = [ln for ln in lines if "is not held by any process" in ln]
    assert len(cause) == 1 and "vmmem (virtual machine) x1 8.0 GB" in cause[0] and "oldest" in cause[0]
    assert len(held) == 1 and "kernel pool 22.0 GB" in held[0] and "usually fixed by" in held[0]


def test_status_names_the_unavailable_pool_off_windows():
    m = Fake([mem(60, 95)], procs=[proc(1, "claude.exe", private=10.0)], pool=None)
    rec = W.tick(cfg(), m, now=NOW)
    held = [ln for ln in W.status_lines(rec, now=NOW + 60) if "is not held by any process" in ln]
    assert held and ("not available on this platform" in held[0] or "could not be read" in held[0])
    b = Y.breakdown(reading(95), [proc(1, "claude.exe")], None, [], None, cfg(), NOW, windows=False)
    assert b["pool_note"] == "kernel pool: not available on this platform" and b["pool"] is None


def test_status_without_a_breakdown_has_no_cause_lines():
    rec = W.tick(cfg(), Fake([mem(50, 50)], procs=machine_procs()), now=NOW)
    assert not [ln for ln in W.status_lines(rec, now=NOW + 60) if ln.startswith("cause:")]


# ---- goal 3: diagnose asks the task, no paste ------------------------------------------------------------------------------
class Result:
    def __init__(self, rc=0):
        self.returncode, self.stdout, self.stderr = rc, "", ""


def test_diagnose_asks_the_task_and_returns_its_fresh_answer(monkeypatch):
    monkeypatch.setattr(W.os, "name", "nt")
    ran = []

    def run(cmd, **k):
        ran.append(cmd)
        if "/Run" in cmd:                              # the task answers: it writes why.json for the request
            req = W.read_json("why-request.json")
            W.write_json("why.json", {"time": req["time"] + 1, "groups": [], "elevated": True})
        return Result(0)
    b, why = W.ask_task_for_breakdown(5, run=run, sleep=lambda s: None)
    assert why == "" and b["elevated"] is True
    assert any("/Run" in c for c in ran) and W.read_json("why-request.json")["time"] > 0


def test_diagnose_with_no_task_says_so_plainly_and_does_not_crash(monkeypatch):
    monkeypatch.setattr(W.os, "name", "nt")
    b, why = W.ask_task_for_breakdown(5, run=lambda *a, **k: Result(1), sleep=lambda s: None)
    assert b is None and "not installed" in why


def test_diagnose_when_the_task_does_not_answer_times_out_with_a_reason(monkeypatch):
    monkeypatch.setattr(W.os, "name", "nt")
    clock = iter(range(1000, 100000, 20))
    b, why = W.ask_task_for_breakdown(30, run=lambda *a, **k: Result(0), sleep=lambda s: None,
                                      clock=lambda: float(next(clock)))
    assert b is None and "did not answer" in why


def test_diagnose_off_windows_says_the_task_is_windows_only():
    if os.name == "nt":
        pytest.skip("this host is Windows")
    assert W.ask_task_for_breakdown(1)[0] is None


def test_a_pending_request_is_answered_by_the_next_pass_whatever_the_reading():
    W.write_json("why-request.json", {"time": NOW - 10})
    rec = W.tick(cfg(), Fake([mem(40, 40)], procs=machine_procs()), now=NOW)
    assert rec["why"] is not None
    again = W.tick(cfg(), Fake([mem(40, 40)], procs=machine_procs()), now=NOW + 300)
    assert again["why"] is None                         # answered once, not on every pass


def test_the_diagnose_command_prints_the_breakdown_without_a_paste(monkeypatch, capsys):
    b = Y.breakdown(reading(95), machine_procs(), {"paged": GB, "nonpaged": GB}, [], None, cfg(), NOW, windows=True,
                    elevated=True)
    monkeypatch.setattr(W, "ask_task_for_breakdown", lambda wait=0: (b, ""))
    monkeypatch.setattr(W, "diagnose_script", lambda: pytest.fail("fell back to the elevated command"))
    args = type("A", (), {"json": False, "wait": 1, "elevated_command": False})()
    assert W.cmd_diagnose(args) == 0
    out = capsys.readouterr().out
    assert "cause:" in out and "Start-Process" not in out


def test_the_diagnose_command_falls_back_to_the_elevated_command(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(W, "ask_task_for_breakdown", lambda wait=0: (None, "the elevated watch task is not installed"))
    monkeypatch.setattr(W.Machine, "memory", lambda self: mem(60, 95))
    monkeypatch.setattr(W.Machine, "processes", lambda self: machine_procs())
    monkeypatch.setattr(W.Machine, "pool", lambda self: None)
    monkeypatch.setattr(W.Machine, "vms", lambda self: [])
    monkeypatch.setattr(W.Machine, "pool_tags", lambda self: (None, ""))
    monkeypatch.setattr(C, "is_elevated", lambda: False)
    args = type("A", (), {"json": False, "wait": 1, "elevated_command": False})()
    assert W.cmd_diagnose(args) == 0
    out = capsys.readouterr().out
    assert "not installed" in out and "Start-Process" in out and "cause:" in out


def test_the_elevated_task_only_reads():
    src = (Path(Y.__file__)).read_text(encoding="utf-8")
    for verb in ("TerminateProcess", "taskkill", "Stop-Process", "NtSetSystemInformation", "os.kill", "Set-VM",
                 "Stop-VM", "unlink(", "os.remove"):
        assert verb not in src


# ---- goal 4 and the cleanup listing: the tick, the dispatch list, `gnomonkit ram` ----------------------------------------------
def test_the_dispatch_list_adds_a_cause_line_next_to_the_memory_line():
    rec = W.tick(cfg(), Fake([mem(50, 95)], procs=machine_procs(), pool={"paged": 30 * GB, "nonpaged": GB}), now=NOW)
    lines = JQ.memory_lines(now=NOW + 60, rec=json.loads(json.dumps(rec, default=str)))
    assert len(lines) == 2 and lines[0].startswith("memory:") and "vmmem (vm)" in lines[1]


def test_the_cleanup_listing_prints_the_watch_cause():
    W.tick(cfg(), Fake([mem(50, 95)], procs=machine_procs(), pool={"paged": 30 * GB, "nonpaged": GB}), now=NOW)
    r = R.build({}, [], [], None, [], [])
    r["watch_cause"] = Y.cause_lines(W.read_json("pressure.json")["why"])
    text = R.render(r, False, False)
    assert "memory watch cause:" in text and "memory watch " in text


def test_the_tick_skill_requires_the_breakdown_and_names_what_an_agent_may_do():
    text = (ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "SKILL.md").read_text(encoding="utf-8")
    assert "ramwatch diagnose" in text and "You may not:" in text and "report the cause, not the number" in text


# ---- goal 6: trim --------------------------------------------------------------------------------------------------------------
def test_commit_only_over_the_line_records_why_no_trim_ran():
    rec = W.tick(cfg(), Fake([mem(50, 95)], procs=machine_procs()), now=NOW)
    assert rec["no_trim"] == "only commit is over its line: a trim frees physical memory, not commit"
    assert any(ln.startswith("no trim this pass:") for ln in W.status_lines(rec, now=NOW + 60))


def test_a_trim_that_ran_clears_the_record():
    rec = W.tick(cfg(), Fake([mem(90, 50), mem(60, 50)], procs=machine_procs()), now=NOW)
    assert rec["no_trim"] == ""


def test_not_elevated_is_the_recorded_reason():
    rec = W.tick(cfg(), Fake([mem(90, 50), mem(90, 50)], procs=[], elevated=False), now=NOW)
    assert "not elevated" in rec["no_trim"]


def test_status_shows_the_age_of_the_last_trim():
    rec = W.tick(cfg(), Fake([mem(90, 50), mem(60, 50)], procs=machine_procs()), now=NOW)
    assert "last trim 2 min ago" in "\n".join(W.status_lines(rec, now=NOW + 150))
    assert "last trim 5 h ago" in "\n".join(W.status_lines(rec, now=NOW + 5 * HOUR))


def test_a_day_over_the_line_with_no_trim_is_reported_and_alerted_once():
    m = Fake([mem(95, 50)], procs=machine_procs(), elevated=False)
    first = W.tick(cfg(), m, now=NOW)
    assert first["trim_overdue"] == "" and first["over_since"] == NOW
    later = W.tick(cfg(), m, now=NOW + 25 * HOUR)
    assert "over a line for 25 h with no trim" in later["trim_overdue"] and "never" in later["trim_overdue"]
    assert any("no trim" in a for a in m.alerts) and later["overdue_alert"]["sent"] == "alert sent"
    n = len(m.alerts)
    W.tick(cfg(), m, now=NOW + 26 * HOUR)
    assert [a for a in m.alerts if "no trim in that time" in a] and len(
        [a for a in m.alerts if "over a line for" in a]) == 1 and len(m.alerts) >= n
    assert any(ln.startswith("OVERDUE:") for ln in W.status_lines(later, now=NOW + 25 * HOUR))


def test_a_day_over_only_the_commit_line_is_not_reported_because_no_trim_could_help():
    m = Fake([mem(50, 95)], procs=machine_procs())
    W.tick(cfg(), m, now=NOW)
    later = W.tick(cfg(), m, now=NOW + 25 * HOUR)
    assert "only commit" in later["no_trim"] and later["trim_overdue"] == ""
    assert not [a for a in m.alerts if "no trim" in a]


def test_a_recent_trim_means_no_overdue_report_and_a_clear_reading_resets_the_clock():
    m = Fake([mem(90, 50)] * 3 + [mem(40, 40)], procs=machine_procs())
    W.tick(cfg(), m, now=NOW)
    quiet = W.tick(cfg(), Fake([mem(40, 40)], procs=machine_procs()), now=NOW + 30 * HOUR)
    assert quiet["trim_overdue"] == "" and quiet["over_since"] == 0


def test_the_new_settings_have_defaults():
    c = W.settings()
    assert c["explain_margin"] == 5 and c["explain_large_gb"] == 4 and c["trim_overdue"] == 24 * HOUR
