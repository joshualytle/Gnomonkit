"""The orchestrator's work log (core `gnomonkit orch`): add, note, close with proof, overdue lines, the import of a
hand-kept Markdown table, and the refusal for a sub-session.

Synthetic data only: made-up projects, threads and work items, and a temporary GNOMONKIT_HOME.
"""
import datetime as dt
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _orchlog as L  # noqa: E402

PROJ = "demo-orchestrator"
SID = "0c0c0c0c-0000-4000-8000-0000000000c1"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "gk"
    h.mkdir()
    monkeypatch.setenv("GNOMONKIT_HOME", str(h))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.delenv("GNOMONKIT_DISPATCH_ROLE", raising=False)
    return h


def cli(capsys, *argv):
    rc = gnomonkit.main(["orch", *argv, "--project", PROJ])
    out, err = capsys.readouterr()
    return rc, out, err


def T(h=0, m=0):
    return dt.datetime(2030, 3, 5, 9, 0).astimezone() + dt.timedelta(hours=h, minutes=m)


def test_add_note_close_with_proof(home, capsys):
    a = L.add(PROJ, "Relay the review result to the demo project", "me", "tell its primary", "2h",
              "example-org/demo-app#7", now=T())
    b = L.add(PROJ, "Second thread", now=T())
    assert (a["id"], b["id"]) == ("O-1", "O-2")
    assert L.parse_check("2h", T()) == a["check"]
    # A line with no --check is due after the orch.check_hours setting (24 by default).
    assert L.lines(PROJ)[1]["check"] == L.parse_check("24h", T())
    L.note(PROJ, "1", "asked once", ball="demo-app:main", check="30m", now=T(1))
    with pytest.raises(C.CommandError):
        L.close(PROJ, "O-1", "   ")                  # proof is required
    L.close(PROJ, "O-1", "relayed; its primary answered", now=T(2))
    ls = L.lines(PROJ)
    assert ls[0]["closed"] and ls[0]["proof"] == "relayed; its primary answered" and ls[0]["ball"] == "demo-app:main"
    assert ls[0]["notes"][0]["text"] == "asked once"
    with pytest.raises(C.CommandError):
        L.close(PROJ, "O-1", "again")
    with pytest.raises(C.CommandError):
        L.note(PROJ, "O-1", "late")
    with pytest.raises(C.CommandError):
        L.find(PROJ, "O-9")
    assert L.summary(PROJ, T(2)) | {"path": ""} == {"project": PROJ, "open": 1, "overdue": 0, "closed": 1, "path": ""}


def test_overdue_lines_and_the_due_command(home, capsys):
    L.add(PROJ, "Due soon", check="30m", now=T())
    L.add(PROJ, "Due later", check="1d", now=T())
    L.add("other-project", "Elsewhere", check="10m", now=T())
    assert sorted((x["project"], x["what"]) for x in L.due(now=T(1))) == [(PROJ, "Due soon"),
                                                                          ("other-project", "Elsewhere")]
    assert L.due([PROJ], now=T(-1)) == []
    # The CLI reads the clock, which is past 2030-03-05 only in the far future: give it a line due in the past.
    L.add(PROJ, "Overdue now", check=L.J.iso(L.J.now() - dt.timedelta(minutes=5)))
    rc, out, _ = cli(capsys, "due", "--json")
    d = json.loads(out)["due"]
    assert rc == 0 and [x["what"] for x in d] == ["Overdue now"] and d[0]["project"] == PROJ
    rc, out, _ = cli(capsys, "list")
    assert "OVERDUE since" in out and "3 open, 1 overdue" in out


def test_check_parsing():
    now = dt.datetime(2030, 3, 5, 22, 0).astimezone()
    assert L.parse_check("08:30", now).startswith("2030-03-06T08:30")       # tomorrow when today's has passed
    assert L.parse_check("23:15", now).startswith("2030-03-05T23:15")
    assert L.parse_check("1d", now).startswith("2030-03-06T22:00")
    with pytest.raises(C.CommandError):
        L.parse_check("someday", now)


def test_cli_add_list_close(home, capsys):
    rc, out, _ = cli(capsys, "add", "Follow up on the demo build", "--ball", "the user", "--check", "3h",
                     "--link", "example-org/demo-app#3")
    assert rc == 0 and "added O-1" in out
    rc, out, _ = cli(capsys, "close", "O-1", "--proof", "build 12 installed")
    assert rc == 0 and "closed O-1" in out
    rc, out, _ = cli(capsys, "list", "--all", "--json")
    v = json.loads(out)
    assert v["summary"]["closed"] == 1 and v["lines"][0]["proof"] == "build 12 installed"
    rc, out, _ = cli(capsys, "list", "--md")
    assert "## Closed" in out and "| O-1 |" in out and "build 12 installed" in out


def test_a_sub_session_is_refused(home, capsys, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROLE", "sub")
    rc, out, err = cli(capsys, "add", "Not mine")
    assert rc != 0 and "sub-session keeps no work log" in out + err and L.lines(PROJ) == []
    # A primary's session record wins over the environment.
    (home / "dispatch").mkdir()
    (home / "dispatch" / "roles.json").write_text(json.dumps({SID: {"role": "primary", "name": "demo:main"}}),
                                                  encoding="utf-8")
    rc, out, _ = cli(capsys, "add", "Mine")
    assert rc == 0 and len(L.lines(PROJ)) == 1


HAND_KEPT = """# A work log

Some words before the table.

## Open (newest first)

| id | opened | what | ball | next | link |
|---|---|---|---|---|---|
| O-3 | 03-05 21:50 | Wait for the demo site's first report | demo-site:main | first report | example-org/demo-site#2 |
| O-2 | 03-05 | Ask whether the second folder is meant to be untrusted | me | next page edit | - |
| O-1 | 03-05 | Release on Saturday: three items and the changelog | me | Sat midday | example-org/demo-app#10 |

## Closed

| id | closed | what | proof |
|---|---|---|---|
| C-1 | 03-05 20:50 | Prune the old backups | prune job complete |
"""


def test_import_a_hand_kept_table(home, tmp_path, capsys):
    p = tmp_path / "log.md"
    p.write_text(HAND_KEPT, encoding="utf-8")
    rc, out, _ = cli(capsys, "import", str(p))
    assert rc == 0 and "would import" in out and L.lines(PROJ) == []            # a dry run writes nothing
    rc, out, _ = cli(capsys, "import", str(p), "--apply")
    assert "imported 4 line(s)" in out and "3 open, 1 closed" in out
    ls = L.lines(PROJ)
    # The table's order is kept: its oldest open line becomes O-1.
    assert [x["what"][:12] for x in ls] == ["Release on S", "Ask whether ", "Wait for the", "Prune the ol"]
    assert ls[1]["link"] == "" and ls[2]["ball"] == "demo-site:main"
    assert "T21:50" in ls[2]["opened"] and ls[3]["closed"] and ls[3]["proof"] == "prune job complete"
    rc, out, _ = cli(capsys, "import", str(p), "--apply")
    assert "imported 0 line(s)" in out and "4 already there" in out                 # a second run adds nothing


def test_a_handoff_carries_the_log_by_reference(home):
    # The log lives in a file the next primary reads with `orch list`: nothing is copied, so a line added by
    # one primary is there for the next, and a close by the next shows for everyone.
    L.add(PROJ, "Thread across a handoff", "me", check="1h", now=T())
    s = L.summary(PROJ, T())
    assert s["open"] == 1 and s["path"].endswith(os.path.join("orchlog", PROJ + ".jsonl"))
    L.close(PROJ, "O-1", "done by the next primary", now=T(3))
    assert L.summary(PROJ, T(3))["open"] == 0


def _module(name, rel):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, *rel.split("/")))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_the_turn_end_nudge_reads_overdue_lines_without_core(home):
    sys.path.insert(0, os.path.join(ROOT, "plugins", "interjector", "hooks"))
    TE = _module("ij_turn_end_t", "plugins/interjector/hooks/ij_turn_end.py")
    L.add(PROJ, "Late one", check="30m", now=T())
    L.add(PROJ, "Moved on", check="30m", now=T())
    L.note(PROJ, "O-2", check="1d", now=T())
    L.add(PROJ, "Closed one", check="10m", now=T())
    L.close(PROJ, "O-3", "done", now=T())
    later = T(2).timestamp()
    assert TE.overdue_lines("/work/" + PROJ, later) == ["O-1"]
    assert TE.overdue_lines("/work/" + PROJ, T(-1).timestamp()) == []
    assert TE.overdue_lines("/work/no-such-project", later) == []


def test_a_primary_handoff_brief_points_at_the_log_and_copies_no_line(home, monkeypatch):
    sys.path.insert(0, os.path.join(ROOT, "plugins", "interjector"))
    D = _module("dispatch_orch_t", "plugins/interjector/skills/session-dispatch/dispatch.py")
    L.add(PROJ, "A private-looking thread text", "me", check="1h", now=T())
    s = L.summary(PROJ, T(2))
    monkeypatch.setattr(D, "_orch", lambda *a, **k: {"summary": s, "lines": L.lines(PROJ)})
    b = D.orchlog_brief(PROJ)
    assert "## Your work log" in b and "1 open line(s), 1 past" in b and "orch list --project" in b
    assert "private-looking" not in b                                        # by reference, never copied
    monkeypatch.setattr(D, "_orch", lambda *a, **k: None)
    assert D.orchlog_brief(PROJ) == ""                                       # no core, no log: no section
    assert "orch add" in D.PRIMARY_RULES                                     # every primary is told to keep it


def test_ids_are_taken_under_a_lock(home):
    # A lock left by another command makes add wait; a stale one (crashed command) is taken over.
    L.add(PROJ, "First", now=T())
    lock = L.log_path(PROJ) + ".lock"
    open(lock, "w").close()
    old = os.path.getmtime(lock) - 60
    os.utime(lock, (old, old))
    assert L.add(PROJ, "Second", now=T())["id"] == "O-2" and not os.path.exists(lock)
    assert L.projects() == [PROJ]                                   # the lock file is not a log


# ---- review fixes ------------------------------------------------------------------------------------
def test_a_bad_byte_or_a_bad_line_costs_that_line_only(home, capsys):
    L.add(PROJ, "Good line", check="10m", now=T())
    with open(L.log_path(PROJ), "ab") as fh:
        fh.write(b'\xff\xfe{"broken\n{"event":"add","id":["x"]}\n{"v":1,"event":"add","id":"O-7","what":5}\n')
    assert [x["id"] for x in L.lines(PROJ)] == ["O-1", "O-7"] and L.lines(PROJ)[1]["what"] == ""
    assert [x["id"] for x in L.due(now=T(1))] == ["O-1"]                 # the tick's read still works
    sys.path.insert(0, os.path.join(ROOT, "plugins", "interjector", "hooks"))
    TE = _module("ij_turn_end_bad", "plugins/interjector/hooks/ij_turn_end.py")
    assert TE.overdue_lines("/work/" + PROJ, T(1).timestamp()) == ["O-1"]


def test_an_add_after_a_cut_short_line_starts_on_a_fresh_line(home):
    L.add(PROJ, "First", now=T())
    with open(L.log_path(PROJ), "a", encoding="utf-8") as fh:
        fh.write('{"v":1,"event":"note","id":"O-1","text":"cut sh')          # no newline: a write cut short
    rec = L.add(PROJ, "Second", now=T())
    assert rec["id"] == "O-2" and [x["what"] for x in L.lines(PROJ)] == ["First", "Second"]


def test_a_stale_lock_is_taken_over_once_and_a_lock_is_removed_only_by_its_holder(home):
    L.add(PROJ, "First", now=T())
    lock = L.log_path(PROJ) + ".lock"
    with open(lock, "w") as fh:
        fh.write("someone-else")
    held = L._id_lock(PROJ)
    open(lock, "w").write("someone-else")
    held.__exit__(None, None, None)                                     # not its token: the lock stays
    assert os.path.exists(lock)
    old = os.path.getmtime(lock) - 120
    os.utime(lock, (old, old))
    assert L.add(PROJ, "Second", now=T())["id"] == "O-2" and not os.path.exists(lock)
    assert not [n for n in os.listdir(os.path.dirname(lock)) if ".stale-" in n]


def test_a_sub_may_not_note_close_or_import_either(home, capsys, monkeypatch, tmp_path):
    L.add(PROJ, "Primary's thread", now=T())
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROLE", "sub")
    for argv in (("note", "O-1", "x"), ("close", "O-1", "--proof", "y")):
        rc, out, err = cli(capsys, *argv)
        assert rc != 0 and "sub-session keeps no work log" in out + err
    p = tmp_path / "t.md"
    p.write_text(HAND_KEPT, encoding="utf-8")
    rc, out, err = cli(capsys, "import", str(p))                          # a dry run reads only: allowed
    assert rc == 0 and "would import" in out
    rc, out, err = cli(capsys, "import", str(p), "--apply")
    assert rc != 0 and len(L.lines(PROJ)) == 1


def test_import_keeps_escaped_pipes_skips_misaligned_rows_and_reads_a_list_back(home, tmp_path, capsys):
    table = ("﻿| id | opened | what | ball | next | check | link |\n|---|---|---|---|---|---|---|\n"
             "| O-2 | 03-05 | Compare a \\| b | me | - | 03-09 10:00 | - |\n"
             "| O-1 | 03-05 | Shifted | a | b | c | d | e |\n")
    p = tmp_path / "pipes.md"
    p.write_text(table, encoding="utf-8")
    rc, out, _ = cli(capsys, "import", str(p), "--apply")
    assert "imported 1 line(s)" in out and "1 row(s) skipped" in out
    ln = L.lines(PROJ)[0]
    assert ln["what"] == "Compare a | b" and ln["ball"] == "me" and "-03-09T10:00" in ln["check"]
    # Round trip: the Markdown `list --md` writes reads back with its pipes and its check.
    md = L.to_markdown(L.lines(PROJ), PROJ)
    assert "Compare a \\| b" in md
    assert L.parse_markdown(md)["open"][0]["what"] == "Compare a | b"


def test_a_month_day_ahead_of_today_is_last_years():
    jan = dt.datetime(2031, 1, 3, 9, 0).astimezone()
    assert L._when("12-28 10:00", 2031, jan).startswith("2030-12-28")
    assert L._when("01-02", 2031, jan).startswith("2031-01-02")
    assert L._when("01-20 08:00", 2031, jan, ahead=True).startswith("2031-01-20")


def test_an_absurd_check_is_refused_not_a_traceback():
    with pytest.raises(C.CommandError):
        L.parse_check("99999999999d", T())


def test_role_prefers_an_exact_record_and_an_empty_role_falls_back(home, monkeypatch):
    (home / "dispatch").mkdir()
    other = SID[:8] + "-other"
    (home / "dispatch" / "roles.json").write_text(json.dumps({other: {"role": "primary"}, SID: {"role": "sub"}}),
                                                  encoding="utf-8")
    assert L.session_role(SID) == "sub"                                  # the exact key, not the shared prefix
    (home / "dispatch" / "roles.json").write_text(json.dumps({SID: {"role": ""}}), encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROLE", "primary")
    assert L.session_role(SID) == "primary"
