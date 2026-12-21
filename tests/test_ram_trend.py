"""The memory watch's active monitor: rolling history, growth rates, the named climber, the alert, restarts.

Synthetic series only: every sample is built here. A fake machine stands in for every read and act, so nothing
here reads this machine's memory, scans its drivers, trims, stops a process or runs a scheduled task.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _ramtrend as T  # noqa: E402
from gnomonkit_cmds import ramwatch as W  # noqa: E402
from interjector import jobq as JQ  # noqa: E402

GB = 1024 ** 3
MB = 1024 ** 2
NOW = 2_000_000_000.0
HOUR = 3600.0
STEP = 300.0                      # one sample every five minutes
BOOT = 1_999_000_000


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ALERT_COMMAND", raising=False)
    return tmp_path / "gk"


def sample(t, groups=None, tags=None, remainder=None, boot=BOOT, commit=60 * GB, limit=128 * GB, pool=None):
    return {"t": t, "commit": commit, "limit": limit, "groups": groups or {}, "remainder": remainder, "pool": pool,
            "tags": tags, "uptime": t - boot, "boot": boot}


def run(n, make, start=None):
    start = NOW - (n - 1) * STEP if start is None else start
    return [make(start + i * STEP, i) for i in range(n)]


def wobble(i, size=8 * MB):
    return size if i % 2 else -size


def cfg(**kw):
    base = {"minutes": 5.0, "trim_used_pct": 85.0, "commit_hold_pct": 92.0, "commit_floor": 4 * GB,
            "trim_cooldown": 900.0, "alert_cooldown": 3600.0, "trim_steps": ["working_sets"], "reap": "off",
            "reap_names": [], "reap_min_age": 1800.0, "worktree_roots": [], "game_processes": [], "log_keep": 200,
            "history_minutes": 5.0, "history_keep_hours": 168.0, "growth_gb_per_hour": 1.0, "growth_share_pct": 5.0}
    base.update(kw)
    return base


# ---- the series: a leaking tag, a leaking program, flat use, a restart ----------------------------------------
def test_a_leaking_pool_tag_is_named_with_its_rate_start_and_driver():
    # 3 hours, a tag growing 1.2 GB an hour from 0.5 GB, another tag and a program holding steady
    s = run(36, lambda t, i: sample(t, groups={"editor": 2 * GB + wobble(i)},
                                    tags={"Leak": int(0.5 * GB + 1.2 * GB * i * STEP / 3600), "Calm": GB + wobble(i)}))
    a = T.analyse(s, NOW, {"Leak": ["fakedrv.sys"]})
    sus = a["suspect"]
    assert (sus["kind"], sus["name"]) == ("tag", "Leak")
    assert sus["rate"] == pytest.approx(1.2 * GB, rel=0.03)
    assert sus["since"] == s[0]["t"] and sus["steady"]
    line = T.fastest_line(a, NOW)
    assert line.startswith("growing fastest: pool tag Leak, 1.2 GB/h, since 2 h ago")
    assert "driver fakedrv.sys" in line


def test_a_tag_whose_driver_is_unknown_says_so_instead_of_guessing():
    s = run(20, lambda t, i: sample(t, tags={"Leak": GB + i * 200 * MB}))
    a = T.analyse(s, NOW)
    assert a["suspect"]["name"] == "Leak" and "owner not resolved" in a["suspect"]["owner"]


def test_a_leaking_program_is_named_with_the_program_as_its_owner():
    s = run(36, lambda t, i: sample(t, groups={"leaky": GB + int(0.6 * GB * i * STEP / 3600), "steady": 3 * GB},
                                    remainder=2 * GB + wobble(i)))
    a = T.analyse(s, NOW)
    sus = a["suspect"]
    assert (sus["kind"], sus["name"], sus["owner"]) == ("group", "leaky", "program leaky")
    assert 0.55 * GB < sus["rate"] < 0.65 * GB
    assert "program leaky, 0.6 GB/h" in T.fastest_line(a, NOW)


def test_the_remainder_no_process_holds_can_be_the_climber():
    s = run(30, lambda t, i: sample(t, groups={"app": GB}, remainder=GB + i * 150 * MB))
    a = T.analyse(s, NOW)
    assert a["suspect"]["kind"] == "remainder" and "no process" in a["suspect"]["owner"]
    assert "memory no process holds" in T.fastest_line(a, NOW)


def test_flat_use_names_no_climber_at_any_window():
    s = run(40, lambda t, i: sample(t, groups={"app": 4 * GB + wobble(i), "tool": GB + wobble(i, 16 * MB)},
                                    tags={"Calm": GB + wobble(i)}, remainder=2 * GB + wobble(i)))
    a = T.analyse(s, NOW)
    assert a["suspect"] is None and T.fastest_line(a, NOW) == "" and T.summary(a, NOW) is None
    assert all(not w["growers"] for w in a["windows"].values())
    text = "\n".join(T.history_lines(a, NOW))
    assert "nothing is climbing steadily" in text and "nothing grew by more than" in text


def test_a_burst_that_fell_back_is_not_a_climb():
    # up 3 GB in the first hour, then back down and flat: the current climb is nothing
    def make(t, i):
        v = GB + (3 * GB * i / 12 if i < 12 else max(3 * GB * (24 - i) / 12, 0) if i < 24 else 0)
        return sample(t, groups={"burst": int(v)})
    assert T.analyse(run(40, make), NOW)["suspect"] is None


def test_too_few_samples_say_so_and_name_nothing():
    a = T.analyse([sample(NOW - 600, groups={"x": GB}), sample(NOW - 300, groups={"x": 2 * GB})], NOW)
    assert a["suspect"] is None
    assert "not enough samples" not in "\n".join(T.history_lines(T.analyse([], NOW), NOW))
    assert "no history yet" in T.history_lines(T.analyse([], NOW), NOW)[0]


def test_rates_are_given_for_the_hour_the_day_and_since_start_up():
    # 30 hours, a program growing 200 MB an hour all the way
    n = 30 * 12
    s = [sample(NOW - (n - 1 - i) * STEP, groups={"slow": GB + int(200 * MB * i * STEP / 3600)}) for i in range(n)]
    a = T.analyse(s, NOW)
    for key in ("hour", "day", "start"):
        g = a["windows"][key]["growers"][0]
        assert g["name"] == "slow" and g["rate"] == pytest.approx(200 * MB, rel=0.05)
    assert a["windows"]["start"]["growers"][0]["span"] > 29 * 3600


def test_a_restart_in_the_middle_makes_the_next_samples_the_baseline():
    before = run(24, lambda t, i: sample(t, groups={"old": GB + i * 400 * MB}, boot=BOOT), start=NOW - 6 * 3600)
    after = run(24, lambda t, i: sample(t, groups={"old": GB, "new": GB + i * 100 * MB}, boot=BOOT + 4 * 3600 + 60),
                start=NOW - 2 * 3600)
    a = T.analyse(before + after, NOW)
    assert a["restarts"] == 1 and a["samples"] == 24 and a["baseline"] == after[0]["t"]
    assert a["suspect"]["name"] == "new"                 # the leak before the restart is not blamed
    assert a["suspect"]["since"] == after[0]["t"]
    assert "1 restart" in "\n".join(T.history_lines(a, NOW))


def test_a_restart_is_found_by_the_up_time_counter_going_back_too():
    a, b = sample(NOW, boot=BOOT), sample(NOW + 300, boot=BOOT)
    b["uptime"] = 100.0
    assert T.restarted(a, b) and not T.restarted(a, sample(NOW + 300, boot=BOOT + 30))
    assert not T.restarted(None, a) and not T.restarted(dict(a, boot=None), b)


def test_without_up_times_nothing_counts_as_a_restart():
    s = run(20, lambda t, i: dict(sample(t, groups={"x": GB + i * 300 * MB}), boot=None, uptime=None))
    a = T.analyse(s, NOW)
    assert a["restarts"] == 0 and a["suspect"]["name"] == "x"


# ---- samples ---------------------------------------------------------------------------------------------------
def test_a_sample_keeps_groups_tags_pool_and_the_remainder_and_drops_crumbs():
    procs = [{"name": "Big.exe", "private": 3 * GB, "bytes": GB}, {"name": "big.exe", "private": GB, "bytes": GB},
             {"name": "tiny.exe", "private": MB, "bytes": MB}]
    r = {"commit_used": 10 * GB, "commit_limit": 100 * GB}
    tags = [{"tag": "Aaaa", "paged": GB, "nonpaged": GB}, {"tag": "Bbbb", "paged": 0, "nonpaged": MB}]
    s = T.make_sample(NOW, r, procs, {"paged": GB, "nonpaged": 2 * GB}, tags, 5000.0)
    assert s["groups"] == {"big": 4 * GB} and s["remainder"] == 6 * GB - MB
    assert s["tags"] == {"Aaaa": 2 * GB, "Bbbb": MB} and s["pool"] == {"paged": GB, "nonpaged": 2 * GB}
    assert s["boot"] == int(NOW - 5000.0) and s["commit"] == 10 * GB
    nothing = T.make_sample(NOW, r, procs, None, None, None)
    assert nothing["pool"] is None and nothing["tags"] is None and nothing["boot"] is None


def test_the_driver_scan_finds_files_holding_the_tag_and_survives_unreadable_ones():
    files = {"a.sys": b"xxLeakyy", "b.sys": b"nothing", "c.txt": b"Leak", "d.sys": None, "e.sys": b"..Leak.."}

    def read(path):
        v = files[Path(path).name]
        if v is None:
            raise OSError("locked")
        return v
    assert T.tag_owner_scan("Leak", "drivers", listdir=lambda d: list(files), read=read) == ["a.sys", "e.sys"]
    assert T.tag_owner_scan("Leak", "drivers", limit=1, listdir=lambda d: list(files), read=read) == ["a.sys"]

    def missing(_d):
        raise OSError("no folder")
    assert T.tag_owner_scan("Leak", "nowhere", listdir=missing) == []


def test_the_driver_scan_reads_in_chunks_and_finds_a_tag_across_a_chunk_boundary(tmp_path):
    (tmp_path / "a.sys").write_bytes(b"x" * 6 + b"Leak" + b"y" * 5)          # tag straddles the 8-byte chunks
    (tmp_path / "b.sys").write_bytes(b"nothing here")
    reads = []

    def read_chunk(fh, n):
        reads.append(n)
        return fh.read(n)
    found, nxt = T.tag_owner_scan_step("Leak", str(tmp_path), read_chunk=read_chunk, chunk=8)
    assert found == ["a.sys"] and nxt is None and max(reads) == 8             # never a whole file at once


def test_the_driver_scan_stops_at_its_budget_and_resumes_where_it_left_off(tmp_path):
    for n in ("a", "b", "c", "d"):
        (tmp_path / (n + ".sys")).write_bytes(b"Leak" if n in "bd" else b"none")
    ticks = iter(range(100))
    found, nxt = T.tag_owner_scan_step("Leak", str(tmp_path), budget=2, clock=lambda: next(ticks))
    assert nxt is not None and nxt < 4
    found, nxt = T.tag_owner_scan_step("Leak", str(tmp_path), start=nxt, found=found, budget=1000)
    assert found == ["b.sys", "d.sys"] and nxt is None


def test_an_empty_owner_result_is_retried_after_a_while_but_a_found_owner_is_kept():
    assert T.owner_scan_due("Leak", {}, {}, NOW) is True
    assert T.owner_scan_due("Leak", {"Leak": ["a.sys"]}, {"Leak": 0}, NOW + 99 * HOUR) is False
    assert T.owner_scan_due("Leak", {"Leak": []}, {"Leak": NOW}, NOW + HOUR) is False
    assert T.owner_scan_due("Leak", {"Leak": []}, {"Leak": NOW}, NOW + 7 * HOUR) is True


def test_a_watch_pass_retries_an_empty_scan_and_resumes_an_unfinished_one():
    tags = [{"tag": "Leak", "paged": 0, "nonpaged": GB}]
    m = Fake(grow=0, tags=tags, owners=[])
    answers = iter([None, [], ["late.sys"]])
    m.tag_owner = lambda tag: (m.scanned.append(tag), next(answers))[1]
    last = NOW - 2 * 3600
    for i in range(24):
        m.pass_no = i
        m.tags = [{"tag": "Leak", "paged": 0, "nonpaged": GB + i * GB // 4}]
        W.tick(cfg(growth_gb_per_hour=0.0, growth_share_pct=0.0), m, now=last + i * STEP)
    assert len(m.scanned) == 2 and W.read_json("tag-owners.json") == {"Leak": []}      # unfinished once, then empty
    for i in range(24, 24 + 90):                        # a further 7.5 hours of passes
        m.pass_no = i
        m.tags = [{"tag": "Leak", "paged": 0, "nonpaged": GB + i * GB // 4}]
        W.tick(cfg(growth_gb_per_hour=0.0, growth_share_pct=0.0), m, now=last + i * STEP)
    assert W.read_json("tag-owners.json") == {"Leak": ["late.sys"]}


# ---- the alert before the commit line --------------------------------------------------------------------------
def test_a_fast_climber_alerts_with_what_grew_and_its_owner():
    s = run(24, lambda t, i: sample(t, groups={"leaky": GB + int(2 * GB * i * STEP / 3600)}))
    a = T.analyse(s, NOW)
    text = T.growth_alert(a, cfg(), NOW)
    assert "climbing before the commit line" in text and "program leaky" in text and "2.0 GB/h" in text
    assert "over the 1.0 GB/h line" in text


def test_a_slow_climber_does_not_alert_on_the_rate_line():
    s = run(24, lambda t, i: sample(t, groups={"slowly": GB + int(300 * MB * i * STEP / 3600)}))
    a = T.analyse(s, NOW)
    assert a["suspect"] and T.growth_alert(a, cfg(), NOW) == ""


def test_the_share_of_the_commit_limit_is_its_own_line():
    s = run(24, lambda t, i: sample(t, groups={"mid": GB + int(800 * MB * i * STEP / 3600)}, limit=10 * GB))
    a = T.analyse(s, NOW)
    assert T.growth_alert(a, cfg(growth_gb_per_hour=0, growth_share_pct=5.0), NOW).count("commit limit") == 1
    assert T.growth_alert(a, cfg(growth_gb_per_hour=0, growth_share_pct=0), NOW) == ""
    assert T.growth_alert(a, cfg(growth_gb_per_hour=0, growth_share_pct=50.0), NOW) == ""


# ---- the pass: history file, status, board, alert, dry run -----------------------------------------------------
class Fake(W.Machine):
    """A machine whose one program grows by `grow` bytes a pass."""

    def __init__(self, commit_pct=50, grow=GB // 2, elevated=True, boot=BOOT, tags=None, owners=()):
        self.pass_no, self.grow, self._elev, self.boot = 0, grow, elevated, boot
        self.commit_pct, self.alerts, self.tags, self.owners = commit_pct, [], tags, list(owners)
        self.scanned = []

    def memory(self):
        lim = 128 * GB
        return {"total": 64 * GB, "free": 32 * GB, "commit_limit": lim,
                "commit_free": int(lim * (100 - self.commit_pct) / 100)}

    def processes(self):
        return [{"pid": 1, "ppid": 0, "name": "leaky.exe", "bytes": GB, "private": 2 * GB + self.pass_no * self.grow,
                 "created": NOW - 9999, "cmd": "", "session": 1},
                {"pid": 2, "ppid": 0, "name": "calm.exe", "bytes": GB, "private": 3 * GB, "created": NOW - 9999,
                 "cmd": "", "session": 1}]

    def elevated(self):
        return self._elev

    def session(self):
        return 1

    def alert(self, text):
        self.alerts.append(text)
        return "alert sent"

    def isdir(self, p):
        return False

    def pool(self):
        return {"paged": GB, "nonpaged": GB}

    def pool_tags(self, n=10):
        return self.tags, ""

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

    def uptime(self):
        return None if self.boot is None else self.pass_no * STEP + 7200.0

    def tag_owner(self, tag):
        self.scanned.append(tag)
        return self.owners


def passes(m, n, **kw):
    rec = None
    for i in range(n):
        m.pass_no = i
        rec = W.tick(cfg(**kw), m, now=NOW - 3 * 3600 + i * STEP)
    return rec


def test_each_pass_adds_one_sample_and_a_pass_inside_the_interval_adds_none():
    m = Fake()
    W.tick(cfg(), m, now=NOW)
    W.tick(cfg(), m, now=NOW + 60)
    W.tick(cfg(), m, now=NOW + STEP)
    lines = W.read_log("history.jsonl")
    assert [s["t"] for s in lines] == [NOW, NOW + STEP]
    assert lines[0]["groups"] == {"leaky": 2 * GB, "calm": 3 * GB} and lines[0]["pool"] == {"paged": GB, "nonpaged": GB}


def test_history_off_records_nothing():
    W.tick(cfg(history_minutes=0.0), Fake(), now=NOW)
    assert W.read_log("history.jsonl") == []


def test_the_history_is_trimmed_to_the_hours_it_keeps():
    m = Fake()
    for i in range(80):
        m.pass_no = i
        W.tick(cfg(history_keep_hours=1.0), m, now=NOW + i * STEP)
    assert len(W.read_log("history.jsonl")) <= 12 * 1.25 + 1


def test_a_climbing_program_shows_in_status_and_the_pressure_record():
    rec = passes(Fake(grow=GB // 2), 30, growth_gb_per_hour=0.0, growth_share_pct=0.0)
    g = rec["growth"]
    assert g["name"] == "leaky" and g["kind"] == "group" and g["owner"] == "program leaky"
    assert g["rate"] == pytest.approx(6 * GB, rel=0.05)
    text = "\n".join(W.status_lines(json.loads(json.dumps(rec, default=str)), now=NOW))
    assert "growing fastest: program leaky, 6.0 GB/h, since" in text and "ALERT" not in text


def test_the_alert_goes_out_before_the_commit_line_and_only_once_per_cooldown():
    m = Fake(commit_pct=60, grow=GB // 2)
    rec = passes(m, 12)
    assert rec["hold"] is False and rec["over"] == []
    assert len(m.alerts) == 1 and "climbing before the commit line" in m.alerts[0] and "program leaky" in m.alerts[0]
    assert rec["growth"]["alert"] is True and rec["last_growth_alert"] > 0
    assert "[ALERT" in "\n".join(W.status_lines(rec, now=NOW))


def test_the_board_line_appears_below_every_line_only_when_the_alert_is_up():
    quiet = passes(Fake(commit_pct=60, grow=GB // 2), 30, growth_gb_per_hour=0.0, growth_share_pct=0.0)
    assert JQ.memory_lines(now=NOW - 3 * 3600 + 29 * STEP + 60, rec=json.loads(json.dumps(quiet, default=str))) == []
    loud = passes(Fake(commit_pct=60, grow=GB // 2), 30)
    lines = JQ.memory_lines(now=NOW - 3 * 3600 + 29 * STEP + 60, rec=json.loads(json.dumps(loud, default=str)))
    assert len(lines) == 1 and lines[0].startswith("growing fastest: program leaky")


def test_over_the_line_the_board_and_the_alert_carry_the_climber_too():
    m = Fake(commit_pct=60, grow=GB // 2)
    passes(m, 29)
    m.commit_pct = 95
    m.pass_no = 29
    rec = W.tick(cfg(), m, now=NOW - 3 * 3600 + 29 * STEP)
    assert rec["hold"] and "growing fastest: program leaky" in rec["alert"]["text"]
    lines = JQ.memory_lines(now=NOW - 3 * 3600 + 29 * STEP + 60, rec=json.loads(json.dumps(rec, default=str)))
    assert lines[0].startswith("memory:") and lines[-1].startswith("growing fastest:")


def test_a_restart_between_passes_resets_the_baseline_in_the_real_pass():
    m = Fake(grow=GB // 2)
    passes(m, 20, growth_gb_per_hour=0.0, growth_share_pct=0.0)
    m.boot = BOOT + 5000                  # up-time counter restarts: the machine was restarted
    for i in range(20, 26):
        m.pass_no = 0 + (i - 20)
        W.tick(cfg(growth_gb_per_hour=0.0, growth_share_pct=0.0), m, now=NOW - 3 * 3600 + i * STEP)
    samples = W.read_log("history.jsonl")
    a = T.analyse(samples, NOW)
    assert a["restarts"] >= 1 and a["baseline"] > samples[0]["t"]


def test_a_leaking_tag_gets_its_driver_scanned_once_and_cached_when_elevated():
    tags = [{"tag": "Leak", "paged": 0, "nonpaged": 1 * GB}]
    m = Fake(grow=0, tags=tags, owners=["fakedrv.sys"])
    n = 24
    for i in range(n):
        m.pass_no = i
        m.tags = [{"tag": "Leak", "paged": 0, "nonpaged": GB + i * GB // 4}]
        rec = W.tick(cfg(growth_gb_per_hour=0.0, growth_share_pct=0.0), m, now=NOW - 2 * 3600 + i * STEP)
    assert rec["growth"]["kind"] == "tag" and "fakedrv.sys" in rec["growth"]["owner"]
    assert m.scanned == ["Leak"] and W.read_json("tag-owners.json") == {"Leak": ["fakedrv.sys"]}


def test_not_elevated_the_tags_are_not_read_and_the_driver_is_not_scanned():
    m = Fake(grow=0, elevated=False, tags=[{"tag": "Leak", "paged": 0, "nonpaged": GB}])
    passes(m, 6)
    assert all(s["tags"] is None for s in W.read_log("history.jsonl")) and m.scanned == []


def test_a_dry_run_writes_no_history_and_no_cache_but_still_reports():
    m = Fake(grow=GB // 2)
    rec = W.tick(cfg(), m, now=NOW, dry_run=True)
    assert W.read_log("history.jsonl") == [] and W.read_json("tag-owners.json") is None and rec["growth"] is None


def test_a_broken_history_never_fails_the_pass(monkeypatch):
    def boom(*a, **k):
        raise ValueError("synthetic")
    monkeypatch.setattr(T, "make_sample", boom)
    rec = W.tick(cfg(), Fake(), now=NOW)
    assert rec["growth"] is None and rec["growth_error"] == "ValueError" and rec["hold"] is False


# ---- ramwatch history ------------------------------------------------------------------------------------------
class Args:
    def __init__(self, hours=0, json=False):
        self.hours, self.json = hours, json


def test_the_history_command_prints_the_trend(capsys):
    passes(Fake(grow=GB // 2), 30)
    now = NOW - 3 * 3600 + 29 * STEP
    real = W.time.time
    W.time.time = lambda: now
    try:
        assert W.cmd_history(Args()) == 0
        out = capsys.readouterr().out
        assert W.cmd_history(Args(hours=0.5, json=True)) == 0
        data = json.loads(capsys.readouterr().out)
    finally:
        W.time.time = real
    assert "growing fastest: program leaky" in out and "last hour:" in out and "since start-up:" in out
    assert data["suspect"]["name"] == "leaky" and data["samples"] <= 7


def test_the_history_command_with_no_history_says_so(capsys):
    assert W.cmd_history(Args()) == 0
    assert "no history yet" in capsys.readouterr().out


def test_the_new_settings_have_defaults_and_read_through():
    c = W.settings()
    assert (c["history_minutes"], c["history_keep_hours"]) == (5.0, 168.0)
    assert (c["growth_gb_per_hour"], c["growth_share_pct"]) == (1.0, 5.0)


# ---- a leak that starts after a flat stretch, a program that starts mid-history, a failing breakdown -------------
def test_a_leak_after_a_long_flat_stretch_is_steady_and_named_with_its_own_start():
    flat, leak = 288, 24                      # a day flat, then two hours at 1.2 GB/h
    s = run(flat + leak, lambda t, i: sample(t, groups={"leaky": GB if i < flat else GB + int(1.2 * 
        GB * (i - flat) * STEP / 3600), "calm": 3 * GB}, remainder=2 * GB))
    a = T.analyse(s, NOW)
    sus = a["suspect"]
    assert sus and sus["name"] == "leaky" and sus["steady"]
    assert 1.1 * GB < sus["rate"] < 1.3 * GB
    assert sus["since"] >= NOW - 2.5 * 3600            # the climb began two hours back, not a day back
    assert T.growth_alert(a, {"growth_gb_per_hour": 1.0, "growth_share_pct": 0.0, "alert_cooldown": 3600.0}, NOW)


def test_a_leak_after_a_flat_stretch_with_jitter_is_still_found():
    flat, leak = 288, 24
    s = run(flat + leak, lambda t, i: sample(t, groups={"leaky": (GB + wobble(i, 20 * MB)) if i < flat else
                                                        GB + int(GB * (i - flat) * STEP / 3600)}))
    sus = T.analyse(s, NOW)["suspect"]
    assert sus and sus["name"] == "leaky" and sus["steady"] and 0.9 * GB < sus["rate"] < 1.1 * GB


def test_a_program_that_starts_mid_history_is_not_a_jump_from_nothing():
    s = run(60, lambda t, i: sample(t, groups=({"calm": 3 * GB} if i < 36 else {
        "calm": 3 * GB, "newcomer": GB + int(GB * (i - 36) * STEP / 3600)})))
    sus = T.analyse(s, NOW)["suspect"]
    assert sus and sus["name"] == "newcomer" and sus["steady"] and 0.9 * GB < sus["rate"] < 1.1 * GB


def test_a_failing_breakdown_still_writes_pressure_json_and_the_history(monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(W, "explain", boom)
    rec = W.tick(cfg(), Fake(), now=NOW)
    assert rec["why_error"] == "OSError" and rec["why"] is None
    assert W.read_json("pressure.json")["why_error"] == "OSError"
    assert len(W.read_log("history.jsonl")) == 1
    assert "breakdown failed this pass (OSError)" in "\n".join(W.status_lines(rec, now=NOW))


def test_a_history_line_without_a_time_is_skipped_not_fatal(capsys):
    W.append_log("history.jsonl", {"commit": 1}, 100)
    rec = W.tick(cfg(), Fake(), now=NOW)
    assert not rec.get("growth_error")
    assert W.cmd_history(Args()) == 0
    capsys.readouterr()


def test_status_says_when_the_history_could_not_be_read():
    out = "\n".join(W.status_lines({"growth_error": "ValueError", "t": NOW}, now=NOW))
    assert "memory history could not be read (ValueError)" in out
