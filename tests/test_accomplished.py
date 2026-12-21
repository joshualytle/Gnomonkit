"""What was accomplished (core `gnomonkit journal accomplished`, _accomplished.py) and the board's Done section.

Synthetic data only: made-up projects, work items and texts, and a temporary GNOMONKIT_HOME.
"""
import datetime as dt
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "plugins", "core"))
sys.path.insert(0, os.path.join(ROOT, "plugins", "interjector"))

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _accomplished as A  # noqa: E402
from gnomonkit_cmds import _journal as J  # noqa: E402

REPO = "example-org/demo-app"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "gk"
    h.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    return h


def at(days=0, hours=0):
    base = J.now().replace(hour=12, minute=0, second=0, microsecond=0)
    return base - dt.timedelta(days=days, hours=hours)


def task(project, tid, title, ref, done_text, when, prs=()):
    J.append({"event": "task", "id": tid, "project": project, "title": title, "ref": ref, "who": {"session": "s1"}},
             at=when - dt.timedelta(hours=1))
    J.append({"event": "done", "project": project, "task": tid, "text": done_text, "prs": list(prs),
              "who": {"session": "s1"}}, at=when)


def test_a_task_that_crossed_into_the_first_day_of_the_window_counts(home):
    first = (J.now() - dt.timedelta(days=6)).replace(hour=1, minute=0, second=0, microsecond=0)   # build(7)'s first day
    J.append({"event": "task", "id": "t9", "project": "demo-app", "title": "Night job", "ref": REPO + "#11",
              "who": {"session": "s1"}}, at=first - dt.timedelta(hours=3))                         # the evening before
    J.append({"event": "done", "project": "demo-app", "task": "t9", "text": "The night job finished", "prs": [],
              "who": {"session": "s1"}}, at=first)
    v = A.build(7)
    texts = json.dumps(v)
    assert "The night job finished" in texts
    task("demo-app", "t8", "Older", REPO + "#12", "Finished before the window", first - dt.timedelta(hours=2))
    assert "Finished before the window" not in json.dumps(A.build(7))


def test_major_by_rule_and_routine_counted(home):
    task("demo-app", "t1", "Export", REPO + "#7", "The demo exports PDFs", at(0), prs=[31])
    task("demo-app", "t2", "Export again", REPO + "#7", "PDF export handles long pages", at(0, -1), prs=[32])
    task("demo-app", "t3", "Tidy", "", "Renamed a helper", at(0))
    J.append({"event": "merge", "project": "demo-app", "pr": 40, "title": "Bump a pin", "by": "script"}, at=at(0))
    J.append({"event": "merge", "project": "demo-site", "pr": 5, "title": "New page", "ref": "example-org/demo-site#2",
              "by": "script"}, at=at(1))
    task("demo-app", "t4", "Old", REPO + "#1", "Too old to show", at(12))
    # Closed in the work summary: an owner step, one a finished task already names, and one with no journal entry.
    (home / "work").mkdir()
    iso = lambda t: t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")      # noqa: E731
    (home / "work" / "items.json").write_text(json.dumps({"version": 1, "repos": {REPO: {"items": [], "closed": [
        {"number": 9, "title": "Approve the layout", "closed_at": iso(at(0, 1)), "owner": True},
        {"number": 7, "title": "Export", "closed_at": iso(at(0)), "owner": False},
        {"number": 8, "title": "Quiet fix", "closed_at": iso(at(1)), "owner": False}]}}}), encoding="utf-8")
    v = A.build(7)
    today, yesterday = v["days"][0], v["days"][1]
    app = {p["project"]: p for p in today["projects"]}["demo-app"]
    refs = [x["ref"] for x in app["major"]]
    assert refs.count(REPO + "#7") == 1                              # one entry per item a day, all its PRs
    seven = next(x for x in app["major"] if x["ref"] == REPO + "#7")
    assert [p["number"] for p in seven["prs"]] == [31, 32] and seven["text"] == "PDF export handles long pages"
    assert seven["url"] == "https://github.com/%s/issues/7" % REPO and seven["prs"][0]["url"].endswith("/pull/31")
    step = next(x for x in app["major"] if x["ref"] == REPO + "#9")
    assert step["kind"] == "owner-step" and step["text"].startswith("Your step done: ")
    assert app["routine"] == 2                                       # the tidy task and the unlinked merge
    assert {p["project"] for p in yesterday["projects"]} == {"demo-site", "demo-app"}
    site = {p["project"]: p for p in yesterday["projects"]}["demo-site"]
    assert site["major"][0]["kind"] == "merge" and site["major"][0]["ref"] == "example-org/demo-site#2"
    assert all("Too old" not in json.dumps(d) for d in v["days"])


def test_the_command_writes_the_file_the_board_reads(home, capsys):
    task("demo-app", "t1", "Export", REPO + "#7", "The demo exports PDFs", at(0))
    assert gnomonkit.main(["journal", "accomplished", "--days", "3"]) == 0
    out = capsys.readouterr()[0]
    assert "1 major" in out and "The demo exports PDFs" in out
    saved = json.loads((home / "journal" / "accomplished.json").read_text(encoding="utf-8"))
    assert saved["days"][0]["projects"][0]["major"][0]["ref"] == REPO + "#7"
    from interjector import board as B
    got = B.read_accomplished()
    html = B._accomplished_section(got)
    assert "The demo exports PDFs" in html and 'href="https://github.com/%s/issues/7"' % REPO in html


def test_the_board_section_escapes_and_drops_bad_links(home):
    from interjector import board as B
    v = {"days": [{"date": "2030-03-05", "projects": [{"project": "demo<app>", "routine": 2, "major": [
        {"at": "2030-03-05T09:00:00+00:00", "text": "<script>x</script>", "ref": "a/b#1", "url": "javascript:alert(1)"}]}]}]}
    html = B._accomplished_section(v)
    assert "<script>" not in html and "javascript:" not in html and "demo&lt;app&gt;" in html and "2 routine" in html
    assert B._accomplished_section({"days": []}) == ""
    assert B.read_accomplished() is None                              # no file yet


def test_a_utc_close_reads_in_local_time_beside_journal_entries(home):
    # GitHub writes closing times in UTC; the file holds every time in local time, so the clock time a view cuts
    # out of it and the day it is grouped under agree with the journal's entries.
    (home / "work").mkdir()
    closed = at(0).astimezone(dt.timezone.utc)
    (home / "work" / "items.json").write_text(json.dumps({"version": 1, "repos": {REPO: {"items": [], "closed": [
        {"number": 3, "title": "Done item", "closed_at": closed.strftime("%Y-%m-%dT%H:%M:%SZ")}]}}}), encoding="utf-8")
    task("demo-app", "t1", "Earlier", REPO + "#1", "Earlier work", at(0, 2))
    v = A.build(3)
    major = v["days"][0]["projects"][0]["major"]
    assert [x["ref"] for x in major] == [REPO + "#3", REPO + "#1"]         # newest first across both sources
    assert major[0]["at"] == J.iso(at(0)) and major[0]["at"][11:16] == at(0).strftime("%H:%M")
    assert major[1]["at"] == J.iso(at(0, 2))                              # the done record's full time


def test_the_board_survives_a_bad_routine_count(home):
    from interjector import board as B
    html = B._accomplished_section({"days": [{"date": "2030-03-05", "projects": [{"project": "demo", "routine": "x",
                                                                                     "major": [{"text": "ok"}]}]}]})
    assert "ok" in html and "routine" not in html.split("</ul>")[0]
