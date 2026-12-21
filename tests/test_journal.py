"""The activity journal (core `gnomonkit journal`): records, measured actuals, the feed, the interim importer, goals,
the day summary, planning and the allocation view.

Synthetic data only: made-up projects, work items and session ids, transcripts from tests/cost_fixtures.py, and a
temporary GNOMONKIT_HOME and Claude config folder.
"""
import datetime as dt
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cost_fixtures as F  # noqa: E402
import gnomonkit  # noqa: E402
from gnomonkit_cmds import _journal as J  # noqa: E402
from gnomonkit_cmds import journal as JC  # noqa: E402

SID = "5e55a1a1-0000-4000-8000-0000000000a1"
SUB = "5e55b2b2-0000-4000-8000-0000000000b2"
REF = "example-org/demo-app#12"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "gk"
    h.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(J, "rate", lambda: {"usd_per_pct": 2.0, "source": "measured"})
    return h


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository named demo-app with one commit, as the current folder."""
    r = tmp_path / "work" / "demo-app"
    r.mkdir(parents=True)
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "@".join(["tester", "example.invalid"])],
                 ["config", "user.name", "Tester"]):
        subprocess.run(["git", *args], cwd=r, check=True, capture_output=True)
    (r / "a.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=r, check=True, capture_output=True)
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=r, check=True, capture_output=True,
                   env=dict(os.environ, GIT_COMMITTER_DATE=old, GIT_AUTHOR_DATE=old))
    monkeypatch.chdir(r)
    return r


def cli(capsys, *argv):
    rc = gnomonkit.main(["journal", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def at(minutes_ago: float) -> dt.datetime:
    return J.now() - dt.timedelta(minutes=minutes_ago)


# ---- parsing --------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,minutes", [
    ("49 minutes; usage not measured", 49), ("1 hour 30 minutes", 90), ("1 h 40 min", 100), ("about 2 hours", 120),
    ("2 to 3 h", 180), ("~20 minutes", 20), ("1h30m", 90), ("1.5h", 90), ("45m", 45), ("1 hour, medium", 60),
    ("not written beforehand", None), ("", None)])
def test_minutes_are_read_from_the_ways_people_write_them(text, minutes):
    assert J.parse_minutes(text) == minutes


def test_usage_verdict_and_pull_requests_are_read_from_text():
    assert J.parse_usage("1 hour, medium") == "medium" and J.parse_usage("about 1.5% of the window") == "1.5%"
    assert J.parse_usage("49 minutes") is None
    assert J.parse_verdict("49 minutes; medium; estimate was high") == "high"
    assert J.parse_verdict("took 20 min (low)") == "low" and J.parse_verdict("20 min") is None
    assert J.prs_in("pull request 130 (merged)") == [130]
    assert J.prs_in("pull requests 130 and 131; #140, PR 141") == [130, 131, 140, 141]


def test_the_verdict_compares_minutes_within_fifteen_percent():
    assert J.verdict(60, 66) == "right" and J.verdict(60, 49) == "high" and J.verdict(60, 90) == "low"
    assert J.verdict(None, 30) is None


# ---- a task: start, then done with its actual measured ----------------------------------------------
def test_a_task_is_estimated_before_and_measured_after(home, repo, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    rc, out, err = cli(capsys, "start", "Skip empty rows in the importer", "--estimate", "30m", "--usage", "medium",
                       "--ref", REF, "--why", "the import goal")
    assert rc == 0, err
    task_id = out.split()[1]
    # the task started 30 minutes ago; the session's transcript holds two turns inside it and one before it
    recs, _ = J.load("demo-app")
    recs[0]["at"] = J.iso(at(30))
    path = J.day_path("demo-app", J.now().strftime("%Y-%m-%d"))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({k: v for k, v in recs[0].items() if k != "_date"}) + "\n")
    now = J.now().timestamp()
    F.write_transcript(tmp_path / "claude" / "projects", SID,
                       [F.turn("m0", now - 40 * 60), F.turn("m1", now - 20 * 60), F.turn("m2", now - 10 * 60)])
    (repo / "b.txt").write_text("two\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", "skip empty rows"], cwd=repo, check=True, capture_output=True)
    J.append({"event": "pr", "project": "demo-app", "pr": 41, "who": J.who(SID), "by": "script"})

    rc, out, err = cli(capsys, "done", "--text", "empty rows are skipped", "--left-over", "nothing")
    assert rc == 0, err
    day = JC.day_view("demo-app", J.now().strftime("%Y-%m-%d"))
    e = day["entries"][0]
    assert e["task"] == task_id and e["status"] == "done" and e["ref"] == REF
    assert e["estimate"] == {"text": "30m, medium", "minutes": 30, "usage": "medium", "basis": "session"}
    a = e["actual"]
    assert a["minutes"] == 30 and a["verdict"] == "right" and a["usd"] == pytest.approx(2.0)
    assert a["pct"] == pytest.approx(1.0) and a["usage"] == "medium" and a["source"] == "transcript"
    assert e["pull_requests"] == [41]
    assert "skip empty rows" in e["commits"]              # the commit made since the start
    assert "first" not in e["commits"]                    # the one before it is not
    assert e["left_over"] == "nothing" and e["done"]["text"] == "empty rows are skipped"
    assert F.MODEL in e["who"]
    text = JC.day_text(day)
    assert "Skip empty rows in the importer" in text and "#41" in text and "estimate was right" in text


def test_start_refuses_a_task_without_an_estimate(home, repo, capsys):
    rc, _out, err = cli(capsys, "start", "Something", "--estimate", "soon")
    assert rc != 0 and "--estimate" in err
    assert J.load("demo-app")[0] == []


def test_done_without_a_transcript_says_usage_was_not_measured(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "start", "Small fix", "--estimate", "10m")
    rc, _out, err = cli(capsys, "done", "--text", "fixed")
    assert rc == 0, err
    a = J.entry_index("demo-app", J.now().strftime("%Y-%m-%d"))[0]["actual"]
    assert a["source"] == "not measured" and "usd" not in a and "usage not measured" in a["text"]


def test_a_merge_attaches_to_the_sessions_running_task_and_otherwise_stands_alone(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "start", "Rename the export", "--estimate", "1h")
    assert cli(capsys, "record", "merge", "--pr", "77", "--title", "rename the export")[0] == 0
    assert cli(capsys, "record", "merge", "--pr", "78", "--session", SUB, "--title", "other work")[0] == 0
    ents = J.entry_index("demo-app", J.now().strftime("%Y-%m-%d"))
    assert ents[0]["pull_requests"] == [77] and "pull request 77 merged" in ents[0]["other"]
    assert ents[1]["kind"] == "note" and ents[1]["pull_requests"] == [78] and "#78 merged" in ents[1]["title"]


def test_finish_closes_the_tasks_a_sub_left_running(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SUB)
    cli(capsys, "start", "Sub's task", "--estimate", "20m")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    rc, out, _ = cli(capsys, "record", "finish", "--session", SUB, "--pr", "90", "--name", "sub:demo/one", "--json")
    assert rc == 0 and len(json.loads(out)["closed"]) == 1
    ents = J.entry_index("demo-app", J.now().strftime("%Y-%m-%d"))
    assert ents[0]["status"] == "done" and ents[0]["pull_requests"] == [90] and ents[0]["by"] == "session"
    assert ents[1]["title"] == "sub:demo/one reported done (pull request #90)"
    assert J.open_tasks("demo-app", SUB) == []


# ---- goals and the day summary ----------------------------------------------------------------------
def test_goals_carry_over_and_a_closed_item_meets_them(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "goal", "open", "Imports never stop on a bad row", "--ref", REF)
    cli(capsys, "goal", "open", "Docs for the export")
    rc, out, _ = cli(capsys, "goals", "--json")
    assert [g["text"] for g in json.loads(out)] == ["Imports never stop on a bad row", "Docs for the export"]
    assert J.item_closed(REF) == ["demo-app"]
    rc, out, _ = cli(capsys, "goals", "--json")
    assert [g["text"] for g in json.loads(out)] == ["Docs for the export"]
    gid = json.loads(out)[0]["id"]
    assert cli(capsys, "goal", "met", gid[:6], "--text", "written")[0] == 0
    assert cli(capsys, "goals")[1].startswith("no open goals")
    titles = [e["title"] for e in J.entry_index("demo-app", J.now().strftime("%Y-%m-%d"))]
    assert "Work item %s closed; goal met: Imports never stop on a bad row" % REF in titles
    assert "Goal met: Docs for the export (written)" in titles


def test_the_script_builds_a_day_summary_and_a_written_one_wins(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "goal", "open", "Ship the importer", "--ref", REF)
    cli(capsys, "start", "First half", "--estimate", "15m")
    cli(capsys, "done", "--text", "half done", "--pr", "51")
    cli(capsys, "start", "Second half", "--estimate", "15m")
    cli(capsys, "plan", "--item", "1. Second half (15 min)", "--item", "2. Docs (30 min)")
    today = J.now().strftime("%Y-%m-%d")
    s = JC.day_view("demo-app", today)["day_summary"]
    assert s["source"] == "script" and s["accomplished"] == ["First half (#51)"]
    assert s["goals_open"] == ["Ship the importer (%s)" % REF]
    assert s["tomorrow_first"] == ["Second half", "1. Second half (15 min)", "2. Docs (30 min)"]
    cli(capsys, "summary", "--accomplished", "First half of the importer", "--next", "Second half, 15 min")
    s = JC.day_view("demo-app", today)["day_summary"]
    assert s["source"] == "session" and s["accomplished"] == ["First half of the importer"]
    assert s["goals_open"] == ["Ship the importer (%s)" % REF]      # none written: the open goals


# ---- planning ------------------------------------------------------------------------------------
def test_planning_is_due_per_project_and_recorded_in_the_journal(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    J.append({"event": "note", "project": "demo-app", "text": "started", "by": "session", "who": J.who()})
    J.append({"event": "planning", "project": "sample-tool", "items": ["1. old plan"], "by": "session"},
             at=at(30 * 60))
    assert J.planning_due(24, ["demo-app", "sample-tool"]) == ["demo-app", "sample-tool"]
    rc, out, _ = cli(capsys, "plan", "--project", "sample-tool")
    assert rc == 0 and "Planning inputs for sample-tool" in out and "gnomonkit journal plan --item" in out
    for p in ("demo-app", "sample-tool"):
        assert cli(capsys, "plan", "--project", p, "--item", "1. First thing (1 h)", "--item", "2. Next (30 min)")[0] == 0
    assert J.planning_due(24, ["demo-app", "sample-tool"]) == []
    feed = J.feed(5)
    plans = [e for p in feed["days"][0]["projects"] for e in p["entries"] if e["kind"] == "planning"]
    assert len(plans) == 2 and all(e["items"] == ["1. First thing (1 h)", "2. Next (30 min)"] for e in plans)


def test_tick_imports_reports_due_planning_and_who_wrote_today(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "note", "a note")
    J.append({"event": "merge", "project": "demo-app", "pr": 3, "who": J.who(SUB), "by": "script"})
    rc, out, _ = cli(capsys, "tick", "--json")
    data = json.loads(out)
    assert data["planning_due"] == ["demo-app"] and data["writers"] == {"demo-app": [SID[:8]]}
    assert data["planning_every_hours"] == 24 and data["silent_hours"] == 3


# ---- the feed --------------------------------------------------------------------------------------
FEED_KEYS = {"version", "source", "generated_at", "days", "replies", "errors"}
PROJECT_KEYS = {"project", "heading", "intro", "usage_share", "totals", "entries", "day_summary"}
ENTRY_KEYS = {"id", "time", "title", "ref", "kind", "status", "who", "estimate", "why", "done", "commits",
              "pull_requests", "actual", "left_over", "items", "other"}
TOTAL_KEYS = {"entries", "done", "running", "planning", "pull_requests", "estimated_minutes", "actual_minutes"}


def test_the_feed_has_the_apps_shape(home, repo, capsys, monkeypatch):
    (home / "usage-allocation.toml").write_text(
        'version = 1\n[budget]\nweekly = 100\nunit = "plan"\n[[project]]\nfolder = %s\nshare = 25\n'
        % json.dumps(str(repo)), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    J.append({"event": "note", "project": "sample-tool", "text": "yesterday's note", "by": "session"}, at=at(24 * 60))
    cli(capsys, "start", "Task one", "--estimate", "1h", "--ref", REF)
    cli(capsys, "done", "--text", "done", "--pr", "7")
    cli(capsys, "start", "Task two", "--estimate", "45m")
    rc, out, _ = cli(capsys, "feed", "--json", "--days", "1")
    feed = json.loads(out)
    assert FEED_KEYS <= set(feed) and feed["version"] == 1 and feed["source"] == "journal"
    assert feed["replies"] == [] and feed["errors"] == [] and len(feed["days"]) == 1
    day = feed["days"][0]
    assert day["date"] == J.now().strftime("%Y-%m-%d") and set(day["totals"]) == TOTAL_KEYS
    (p,) = day["projects"]
    assert PROJECT_KEYS <= set(p) and p["project"] == "demo-app"
    assert p["usage_share"] == {"percent": 25, "text": "25% of the 7-day window"}
    assert p["totals"] == {"entries": 2, "done": 1, "running": 1, "planning": 0, "pull_requests": 1,
                           "estimated_minutes": 105, "actual_minutes": 0}
    for i, e in enumerate(p["entries"], 1):
        assert ENTRY_KEYS <= set(e) and e["id"] == "demo-app/%s/%d" % (day["date"], i)
        assert all(isinstance(e[k], str) for k in ("who", "why", "commits", "left_over", "time", "title"))
    assert p["entries"][1]["status"] == "running" and p["entries"][1]["done"] is None and p["entries"][1]["actual"] is None
    feed2 = J.feed(14)
    assert [d["date"] for d in feed2["days"]] == sorted([d["date"] for d in feed2["days"]], reverse=True)
    assert len(feed2["days"]) == 2 and feed2["days"][1]["projects"][0]["project"] == "sample-tool"


def test_a_file_that_cannot_be_read_is_an_error_and_a_bad_line_is_skipped(home):
    J.append({"event": "note", "project": "demo-app", "text": "fine", "by": "session"})
    path = J.day_path("demo-app", J.now().strftime("%Y-%m-%d"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    bad = os.path.join(J.journal_dir(), "sample-tool", "2026-01-02.jsonl")
    os.makedirs(os.path.dirname(bad))
    with open(bad, "wb") as fh:
        fh.write(b"\xff\xfe\x00bad")
    feed = J.feed(14)
    assert feed["errors"] == [{"project": "sample-tool", "date": "2026-01-02", "error": "not UTF-8"}]
    assert feed["days"][0]["projects"][0]["totals"]["entries"] == 1


def test_entry_ids_stay_put_as_entries_are_added(home):
    J.append({"event": "note", "project": "demo-app", "text": "one", "by": "session"})
    first = J.entry_index("demo-app", J.now().strftime("%Y-%m-%d"))
    J.append({"event": "note", "project": "demo-app", "text": "two", "by": "session"})
    second = J.entry_index("demo-app", J.now().strftime("%Y-%m-%d"))
    assert second[0]["id"] == first[0]["id"] and second[0]["title"] == "one" and second[1]["title"] == "two"


def test_a_project_name_cannot_leave_the_journal_folder(home):
    for bad in ("..", "a/b", "../x", ""):
        with pytest.raises(J.JournalError):
            J.check_project(bad)


# ---- the interim day files ---------------------------------------------------------------------------
INTERIM = """# demo-app (the sample project): 2026-11-02

Note: notes began at 10:00.

## 09:15  Planning: order the day
- who: the project's primary session, ModelA
- estimate: 10 minutes, small
- why now: start of the day
1. #12: importer fix. Estimate 1 h, medium usage.
2. #13: docs. Estimate 30 min, small usage.

## 09:30  Importer skips empty rows  (example-org/demo-app#12, #14)
- who: a builder session, ModelB
- estimate: 1 hour, medium
- why now: the import goal
- done 10:20: empty rows no longer stop an import
  and the log says how many were skipped
- commits / pull requests: pull request 41 (merged)
- actual: 50 minutes; medium; estimate was high
- left over: nothing

## 10:30  Docs for the export  (example-org/demo-app#13)
- who: a builder session, ModelB
- estimate: 2 to 3 h, large
- why now: asked for last week

## Running at 11:00 (not finished)

# Day summary
- accomplished: importer skips empty rows (#41)
- goals still open:
  - docs for the export (#13): in progress
- waiting on the owner:
- tomorrow first:
  1. finish the docs, 2 h
"""


def write_interim(home, project, date, text):
    d = home / "dispatch" / "journal" / project
    d.mkdir(parents=True, exist_ok=True)
    (d / (date + ".md")).write_text(text, encoding="utf-8")
    return d / (date + ".md")


def test_an_interim_file_is_read_by_the_apps_rules():
    p = J.parse_interim(INTERIM)
    assert p["heading"] == "demo-app (the sample project): 2026-11-02" and p["intro"] == "Note: notes began at 10:00."
    plan, task, docs, note = p["entries"]
    assert plan["kind"] == "planning" and plan["items"][0].startswith("1. #12")
    assert task["title"] == "Importer skips empty rows (#14)" and task["ref"] == "example-org/demo-app#12"
    assert task["done_at"] == "10:20" and task["fields"]["done"].endswith("how many were skipped")
    assert docs["kind"] == "task" and not docs["has_done"]
    assert note["kind"] == "note" and note["time"] == ""
    assert p["summary"] == {"accomplished": ["importer skips empty rows (#41)"],
                            "goals_open": ["docs for the export (#13): in progress"], "waiting_on_owner": [],
                            "tomorrow_first": ["finish the docs, 2 h"]}


def test_import_is_idempotent_and_picks_up_an_entry_finished_later(home, capsys):
    f = write_interim(home, "demo-app", "2026-11-02", INTERIM)
    write_interim(home, "sample-tool", "2026-11-03", "# sample-tool\n\n## 08:00  One note-free task\n- estimate: 20m\n")
    first = J.import_interim()
    assert first["errors"] == [] and first["added"] > 0 and sorted(first["projects"]) == ["demo-app", "sample-tool"]
    assert J.import_interim()["added"] == 0
    f.write_text(INTERIM.replace("- why now: asked for last week\n", "- why now: asked for last week\n"
                                 "- done 11:40: export documented\n- actual: 70 minutes; estimate was low\n"),
                 encoding="utf-8")
    again = J.import_interim()
    assert again["added"] == 1                               # only the new done record
    feed = J.feed(14)
    assert [d["date"] for d in feed["days"]] == ["2026-11-03", "2026-11-02"]
    proj = feed["days"][1]["projects"][0]
    assert proj["heading"].startswith("demo-app (the sample project)") and proj["intro"].startswith("Note:")
    plan, task, docs, note = proj["entries"]
    assert plan["kind"] == "planning" and plan["status"] == "planning" and len(plan["items"]) == 2
    assert task["status"] == "done" and task["pull_requests"] == [41] and task["time"] == "09:30"
    assert task["estimate"] == {"text": "1 hour, medium", "minutes": 60, "usage": "medium", "basis": "session"}
    assert task["actual"]["minutes"] == 50 and task["actual"]["verdict"] == "high"
    assert task["who"] == "a builder session, ModelB" and task["done"]["at"] == "10:20"
    assert docs["status"] == "done" and docs["actual"]["verdict"] == "low" and docs["estimate"]["minutes"] == 180
    assert note["kind"] == "note" and note["time"] == ""
    assert proj["day_summary"]["source"] == "session" and proj["day_summary"]["tomorrow_first"] == ["finish the docs, 2 h"]
    assert proj["totals"]["estimated_minutes"] == 60 + 180 and proj["totals"]["actual_minutes"] == 120


def test_an_interim_file_that_is_not_utf8_is_reported(home):
    d = home / "dispatch" / "journal" / "demo-app"
    d.mkdir(parents=True)
    (d / "2026-11-02.md").write_bytes(b"\xff\xfe bad")
    res = J.import_interim()
    assert res["errors"] == [{"project": "demo-app", "date": "2026-11-02", "error": "not UTF-8"}]


# ---- the allocation view and replies ----------------------------------------------------------------------
def test_the_week_shows_estimate_against_actual_per_project(home, repo, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "start", "One", "--estimate", "1h", "--usage", "1%")
    J.append({"event": "done", "project": "demo-app", "task": J.open_tasks("demo-app")[0]["id"],
              "actual": {"minutes": 75, "pct": 1.5, "usd": 3.0}, "by": "session"})
    cli(capsys, "start", "Two", "--estimate", "30m", "--usage", "small")
    start = J.now().replace(hour=0, minute=0, second=0, microsecond=0) - dt.timedelta(days=J.now().weekday())
    w = J.week_totals("demo-app", start)
    assert w["done"] == 1 and w["estimated_minutes"] == 60 and w["estimated_pct"] == 1.0
    assert w["actual_minutes"] == 75 and w["actual_pct"] == 1.5 and w["actual_usd"] == 3.0
    assert w["running"] == 1 and w["running_estimated_minutes"] == 30 and w["running_estimated_pct"] == 0.25
    from gnomonkit_cmds import usage as US
    line = US.journal_line(w)
    assert "1 done, estimated 1 h and 1.00%, took 1 h 15 min and 1.50%" in line


def test_the_owners_reply_is_recorded_for_the_day(home, repo, capsys, tmp_path):
    words = tmp_path / "reply.txt"
    words.write_text("Do the docs first tomorrow.", encoding="utf-8")
    J.append({"event": "note", "project": "demo-app", "text": "x", "by": "session"})
    today = J.now().strftime("%Y-%m-%d")
    rc, _o, err = cli(capsys, "record", "reply", "--project", "demo-app", "--entry", "demo-app/%s/1" % today,
                      "--date", today, "--answer", "a1b2c3", "--text-file", str(words))
    assert rc == 0, err
    v = JC.day_view("demo-app", today)
    assert v["replies"][0]["text"] == "Do the docs first tomorrow." and v["replies"][0]["answer"] == "a1b2c3"
    assert len(v["entries"]) == 1                           # a reply is not an entry; the app lists replies itself


# ---- the session-start reminder ------------------------------------------------------------------------------
def test_the_session_start_note_names_the_commands_and_todays_state(home, repo, capsys, monkeypatch):
    sys.path.insert(0, os.path.join(CORE, "hooks"))
    import journal_note as JN
    text = JN.note(str(repo))
    assert "journal start" in text and "--estimate" in text and "Nothing is in demo-app's journal today" in text
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    cli(capsys, "start", "A task", "--estimate", "10m")
    assert "1 entry, 1 running, and no planning pass yet" in JN.note(str(repo))
    monkeypatch.setenv("GNOMONKIT_JOURNAL_NOTE", "off")
    assert JN.main() == 0 and capsys.readouterr().out == ""
