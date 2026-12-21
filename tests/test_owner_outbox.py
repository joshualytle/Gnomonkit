"""Owner asks the GitHub pacing refuses are queued, not lost; a wait set for one run is honoured; the repository of a
folder is looked up once. Synthetic data only: every GitHub call and every subprocess is faked, nothing reaches
GitHub, and the Gnomonkit home is a temporary folder.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from gnomonkit_cmds import work  # noqa: E402
from interjector import ownerq as Q  # noqa: E402

LIMITED = "gnomonkit: GitHub is rate-limiting this machine's calls: this call would have had to wait 40 s in all"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    work._VISIBILITY.clear()
    yield tmp_path
    work._VISIBILITY.clear()


def args(**kw):
    base = dict(words=[], title="Sign in to the example service", body=None, body_file=None, command="example-cli login",
                name="sub:demo", note=None, repo=None, json=False)
    base.update(kw)
    return argparse.Namespace(**base)


class Runner:
    """A stand-in for ownerq.run_core: answers from a list, remembers every call."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, cwd, *argv, **kw):
        self.calls.append((cwd, argv, kw))
        return self.answers.pop(0) if self.answers else (0, "ok", "")


def outbox(home):
    return sorted((home / "gk" / "owner-outbox").glob("*.json"))


# ---- a wait set for one run is honoured ------------------------------------------------------------------------
def fake_subprocess(monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen["env"], seen["timeout"] = kw.get("env"), kw.get("timeout")
        return type("R", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()
    monkeypatch.setattr(Q.subprocess, "run", run)
    monkeypatch.setattr(Q, "core_script", lambda: Path("gnomonkit.py"))
    return seen


def test_a_wait_set_for_the_run_is_passed_on_whole_and_the_time_limit_holds_it(monkeypatch):
    seen = fake_subprocess(monkeypatch)
    monkeypatch.setenv("GNOMONKIT_GH_PACE_MAX_WAIT", "120")
    Q.run_core(None, "owner", "list")
    assert seen["env"]["GNOMONKIT_GH_PACE_MAX_WAIT"] == "120"
    assert seen["timeout"] >= 120 + Q.CALL_TIMEOUT_S


def test_without_a_setting_a_read_waits_a_third_of_its_time_limit(monkeypatch):
    seen = fake_subprocess(monkeypatch)
    Q.run_core(None, "owner", "list")
    assert seen["env"]["GNOMONKIT_GH_PACE_MAX_WAIT"] == str(int(Q.CALL_TIMEOUT_S / 3))
    assert seen["timeout"] == Q.CALL_TIMEOUT_S


def test_a_filing_gets_a_longer_wait_than_a_read(monkeypatch):
    seen = fake_subprocess(monkeypatch)
    rc = Q.needs_owner([], args(), own_name="sub:demo", folder=None)
    assert rc == 0 and seen["timeout"] == Q.FILE_TIMEOUT_S
    assert int(seen["env"]["GNOMONKIT_GH_PACE_MAX_WAIT"]) == Q.FILE_TIMEOUT_S // 3


# ---- a refused filing is queued ---------------------------------------------------------------------------------
def test_a_filing_the_pace_refuses_is_queued_and_the_session_is_told(home, capsys):
    run = Runner((1, "", LIMITED))
    assert Q.needs_owner([], args(), own_name="sub:demo", folder="/demo", runner=run) == 0
    err = capsys.readouterr().err
    assert "QUEUED" in err and "not lost" in err and "flush" in err
    (entry,) = outbox(home)
    saved = json.loads(entry.read_text(encoding="utf-8"))
    assert saved["argv"][:2] == ["owner", "file"] and "--title" in saved["argv"] and saved["folder"] == "/demo"


def test_a_body_file_is_kept_with_the_queued_filing(home, capsys):
    body = home / "body.md"
    body.write_text("Step one, step two.", encoding="utf-8")
    run = Runner((1, "", LIMITED))
    Q.needs_owner([], args(body_file=str(body)), runner=run)
    body.unlink()
    (entry,) = outbox(home)
    argv = json.loads(entry.read_text(encoding="utf-8"))["argv"]
    assert "--body-file" not in argv and argv[argv.index("--body") + 1] == "Step one, step two."


def test_two_filings_queued_in_the_same_millisecond_are_both_kept_in_order(home, monkeypatch):
    monkeypatch.setattr(Q.time, "time", lambda: 1800000000.123)
    assert Q.queue_filing(["owner", "file", "--title", "First"], None)
    assert Q.queue_filing(["owner", "file", "--title", "Second"], None)
    titles = [json.loads(p.read_text(encoding="utf-8"))["argv"][3] for p in outbox(home)]
    assert titles == ["First", "Second"]


def test_a_filing_refused_for_good_is_not_queued(home, capsys):
    run = Runner((1, "", "the repository example-org/x is public, so nothing was filed"))
    assert Q.needs_owner([], args(), runner=run) == 2
    assert outbox(home) == []


def test_the_next_call_files_what_was_queued_first(home, capsys):
    Q.needs_owner([], args(title="First"), runner=Runner((1, "", LIMITED)))
    run = Runner((0, "filed first", ""), (0, "filed second", ""))
    assert Q.needs_owner([], args(title="Second"), runner=run) == 0
    assert [c[1][3] for c in run.calls] == ["First", "Second"]
    assert outbox(home) == []
    assert "filed the queued owner step" in capsys.readouterr().err


def test_a_flush_that_is_refused_again_keeps_the_entry_and_stops(home):
    Q.needs_owner([], args(title="A"), runner=Runner((1, "", LIMITED)))
    Q.needs_owner([], args(title="B"), runner=Runner((1, "", LIMITED), (1, "", LIMITED)))
    run = Runner((1, "", LIMITED))
    lines = Q.flush_outbox(run, force=True)
    assert len(run.calls) == 1 and len(outbox(home)) == 2 and "waits" in lines[0]


def test_a_queued_filing_refused_for_good_is_set_aside_and_named(home):
    Q.needs_owner([], args(), runner=Runner((1, "", LIMITED)))
    lines = Q.flush_outbox(Runner((1, "", "can't find the repository example-org/x")), force=True)
    assert outbox(home) == [] and len(list((home / "gk" / "owner-outbox").glob("*.failed"))) == 1
    assert "refused for good" in lines[0]


def test_nothing_is_retried_during_the_shared_cool_down(home):
    Q.needs_owner([], args(), runner=Runner((1, "", LIMITED)))
    (home / "gk" / "gh-pace.json").write_text(json.dumps({"cool_until": time.time() + 120}), encoding="utf-8")
    run = Runner()
    assert Q.flush_outbox(run) == [] and run.calls == [] and len(outbox(home)) == 1
    assert Q.flush_outbox(run, force=True) and len(run.calls) == 1


def test_the_flush_verb_reports_an_empty_outbox(capsys):
    assert Q.needs_owner(["flush"], args(), runner=Runner()) == 0
    assert "nothing is queued" in capsys.readouterr().out


# ---- the repository of a folder is looked up once ---------------------------------------------------------------
def test_the_repository_of_a_folder_is_looked_up_once_and_shared(home, monkeypatch):
    calls = []

    def fake(args_, cwd=None):
        calls.append(cwd)
        return {"nameWithOwner": "example-org/demo", "isPrivate": True, "visibility": "PRIVATE"}
    monkeypatch.setattr(work, "_gh_json_paced", fake)
    folder = home / "proj"
    folder.mkdir()
    assert work._view_repo(None, str(folder)) == ("example-org/demo", "PRIVATE")
    work._VISIBILITY.clear()                      # another process: nothing in memory, the disk copy answers
    assert work._view_repo(None, str(folder)) == ("example-org/demo", "PRIVATE")
    assert len(calls) == 1
    other = home / "other"
    other.mkdir()
    work._view_repo(None, str(other))
    assert len(calls) == 2


def test_a_stale_folder_entry_is_looked_up_again(home, monkeypatch):
    calls = []
    monkeypatch.setattr(work, "_gh_json_paced", lambda a, cwd=None: calls.append(1) or
                        {"nameWithOwner": "example-org/demo", "isPrivate": True, "visibility": "PRIVATE"})
    work._view_repo(None, str(home))
    cache = Path(work._folder_cache_path())
    data = json.loads(cache.read_text(encoding="utf-8"))
    for v in data.values():
        v["at"] -= work.FOLDER_CACHE_S + 5
    cache.write_text(json.dumps(data), encoding="utf-8")
    work._view_repo(None, str(home))
    assert len(calls) == 2


def test_an_unknown_visibility_is_never_cached(home, monkeypatch):
    work._folder_cache_put(str(home), ("example-org/demo", "UNKNOWN"))
    assert work._folder_cache_get(str(home)) is None
