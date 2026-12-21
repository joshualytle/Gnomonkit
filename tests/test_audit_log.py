"""gnomonkit audit-log: the audit files merged, filtered and newest first. Synthetic records only."""
import datetime
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import audit_log as A  # noqa: E402

UTC = datetime.timezone.utc


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    C._CACHE.clear()
    yield tmp_path / "gk"
    C._CACHE.clear()


def write(home, area, *recs, raw=()):
    d = home / area
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
        for ln in raw:
            fh.write(ln + "\n")


def run(capsys, *argv):
    rc = gnomonkit.main(["audit-log", *argv])
    out, err = capsys.readouterr()
    return rc, out, err


def seed(home):
    write(home, "dispatch",
          {"time": "2026-01-10T08:00:00Z", "event": "decision", "action": "spawn", "decision": "allow",
           "to": "/work/demo-app"},
          {"time": "2026-01-12T09:30:00Z", "event": "handoff", "session": "s-2"},
          raw=["not json", "[1, 2]"])
    write(home, "trust", {"time": "2026-01-11T12:00:00Z", "event": "trust", "root": "/work"})
    write(home, "usage", {"time": "2026-01-09T07:00:00Z", "event": "allow", "share": 20})


def test_records_from_every_area_merge_newest_first(home, capsys):
    seed(home)
    rc, out, err = run(capsys, "--json")
    assert rc == 0, err
    got = json.loads(out)
    assert [(r["area"], r["event"]) for r in got["records"]] == [
        ("dispatch", "handoff"), ("trust", "trust"), ("dispatch", "decision"), ("usage", "allow")]
    assert got["skipped_lines"] == 2 and got["files"] == ["dispatch", "trust", "usage"]


def test_filters_by_area_kind_since_and_limit(home, capsys):
    seed(home)
    rc, out, _ = run(capsys, "--json", "--area", "dispatch")
    assert [r["event"] for r in json.loads(out)["records"]] == ["handoff", "decision"]
    rc, out, _ = run(capsys, "--json", "--kind", "decision", "--kind", "allow")
    assert [r["event"] for r in json.loads(out)["records"]] == ["decision", "allow"]
    rc, out, _ = run(capsys, "--json", "--since", "2026-01-11")
    assert [r["event"] for r in json.loads(out)["records"]] == ["handoff", "trust"]
    rc, out, _ = run(capsys, "--json", "--limit", "1")
    assert [r["event"] for r in json.loads(out)["records"]] == ["handoff"]


def test_text_lines_show_time_area_kind_and_the_rest(home, capsys):
    seed(home)
    rc, out, _ = run(capsys, "--kind", "decision")
    assert rc == 0
    first = out.splitlines()[0]
    assert first.startswith("2026-01-10T08:00:00Z  dispatch")
    assert "action=spawn" in first and "decision=allow" in first
    assert "2 lines not readable as JSON, skipped" in out


def test_an_empty_home_and_a_bad_since(home, capsys):
    rc, out, _ = run(capsys)
    assert rc == 0 and "no audit files" in out
    rc, out, err = run(capsys, "--since", "last tuesday")
    assert rc == 2 and "--since" in err


def test_since_reads_ages_dates_and_times():
    now = datetime.datetime(2026, 1, 31, 12, 0, tzinfo=UTC)
    assert A.parse_since("12h", now) == datetime.datetime(2026, 1, 31, 0, 0, tzinfo=UTC)
    assert A.parse_since("7d", now) == datetime.datetime(2026, 1, 24, 12, 0, tzinfo=UTC)
    assert A.parse_since("30m", now) == datetime.datetime(2026, 1, 31, 11, 30, tzinfo=UTC)
    assert A.parse_since("2026-01-02", now) == datetime.datetime(2026, 1, 2, tzinfo=UTC)
    assert A.parse_since("2026-01-02T03:04:05Z", now) == datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert A.parse_since(None, now) is None


def test_a_record_without_a_time_sorts_last_and_a_since_drops_it(home, capsys):
    write(home, "dispatch", {"event": "label"}, {"time": "2026-01-01T00:00:00Z", "event": "stop-when-idle"})
    rc, out, _ = run(capsys, "--json")
    assert [r["event"] for r in json.loads(out)["records"]] == ["stop-when-idle", "label"]
    rc, out, _ = run(capsys, "--json", "--since", "2025-12-01")
    assert [r["event"] for r in json.loads(out)["records"]] == ["stop-when-idle"]


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_a_linked_audit_file_is_not_read(home, tmp_path, capsys):
    other = tmp_path / "elsewhere.jsonl"
    other.write_text(json.dumps({"time": "2026-01-01T00:00:00Z", "event": "planted"}) + "\n", encoding="utf-8")
    (home / "odd").mkdir(parents=True)
    os.symlink(other, home / "odd" / "audit.jsonl")
    rc, out, _ = run(capsys, "--json")
    assert json.loads(out)["records"] == []
