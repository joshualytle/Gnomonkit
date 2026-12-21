"""A sub's report and its "finished" notice go to the session that started it, not to the orchestrator; when
that session has ended they go to the project's primary now, else to the orchestrator.

Synthetic data only: invented session records in a temp home; sending is recorded, never delivered.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import digest as DG  # noqa: E402
from interjector import relay  # noqa: E402
from test_scripted_orchestration import D, home  # noqa: E402,F401  (fixtures)

ORCH = {"role": "primary", "name": "hub-repo:main-v9", "sessionId": "orch-0000", "project": "/w/hub-repo", "bg": True}
WIDGETS = {"role": "primary", "name": "widgets:main-v2", "sessionId": "wid-0002", "project": "/w/widgets", "bg": True}
OLD = {"role": "primary", "name": "widgets:main-v1", "sessionId": "wid-0001", "project": "/w/widgets", "bg": True,
       "retired": "2026-01-01T00:00:00Z", "started": "2026-01-01T00:00:00Z"}
SUB = {"role": "sub", "name": "sub:widgets/build", "sessionId": "sub-0001", "project": "/w/widgets", "bg": True,
       "parent": "widgets:main-v2", "parent_id": "wid-0002", "pr": 41}


def store(**extra):
    s = {"o": dict(ORCH), "w2": dict(WIDGETS, started="2026-01-02T00:00:00Z"), "w1": dict(OLD), "s": dict(SUB)}
    s.update(extra)
    return s


def running(*sids):
    """A session list in which these sessions run (idle) and nothing else does."""
    return [{"id": sid, "sessionId": sid, "status": "idle", "kind": "background"} for sid in sids]


def sent_to(monkeypatch, refuse=()):
    got = []

    def send(sid, text, sender="user", **k):
        if sid in refuse:
            return "the grants refused it (synthetic)"
        got.append((sid, text))
        return None
    monkeypatch.setattr(relay, "send", send)
    return got


def as_caller(D, monkeypatch, s, entries, rec_key="s", label="sub:widgets/build", error=None):
    monkeypatch.setattr(D.R, "load", lambda: s)
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (entries, error))
    monkeypatch.setattr(D, "caller_record", lambda entries=None: (rec_key, s.get(rec_key)))
    monkeypatch.setattr(D, "caller_label", lambda entries=None: label)
    monkeypatch.setattr(D, "caller_session", lambda: "sub-0001")
    monkeypatch.setattr(D, "_orchestrator_primary", lambda entries=None: ("orch-0000", "hub-repo:main-v9"))


# ---- who a sub reports to ----------------------------------------------------------------------------------------
def test_a_subs_own_primary_is_its_parent_or_the_successor_of_a_retired_one(D):
    s = store()
    live = running("orch-0000", "wid-0002", "sub-0001")
    assert D.own_primary(s, s["s"], live) == ("wid-0002", "widgets:main-v2", "")
    assert D.own_primary(s, s["s"]) == ("wid-0002", "widgets:main-v2", "")      # no list: the records are trusted
    moved = dict(SUB, parent="widgets:main-v1", parent_id="wid-0001")          # started by a primary since retired
    sid, name, note = D.own_primary(s, moved, live)
    assert (sid, name) == ("wid-0002", "widgets:main-v2") and "widgets:main-v1 was retired" in note
    assert D.own_primary(s, s["w2"], live) == ("", "", "")                    # a primary has none


def test_an_ended_primary_with_no_successor_is_not_a_target(D):
    s = store()
    sid, _name, note = D.own_primary(s, s["s"], running("orch-0000", "sub-0001"))   # widgets:main-v2 has ended
    assert sid == "" and "widgets:main-v2 has ended" in note and "no running primary" in note
    s2 = store(w2=dict(WIDGETS, stopped="2026-01-03T00:00:00Z"))
    assert D.own_primary(s2, s2["s"])[0] == ""                                # no list, but the record says stopped


def test_an_ended_primary_falls_back_to_the_projects_primary_now(D):
    s = store(w3=dict(WIDGETS, name="widgets:main-v3", sessionId="wid-0003", started="2026-01-04T00:00:00Z"))
    sid, name, note = D.own_primary(s, s["s"], running("orch-0000", "wid-0003", "sub-0001"))
    assert (sid, name) == ("wid-0003", "widgets:main-v3") and "has ended; sent to widgets:main-v3" in note


def test_missing_or_unreadable_records_still_find_a_target(D):
    live = running("orch-0000", "wid-0002", "sub-0001")
    bare = {"s": dict(SUB)}                                                   # the parent has no record at all
    assert D.own_primary(bare, bare["s"], live)[0] == "wid-0002"             # its id runs: it is told
    assert D.own_primary(bare, bare["s"], running("orch-0000"))[0] == ""     # nothing runs: the orchestrator path
    junk = {"x": "not a record", "y": None, "w2": dict(WIDGETS), "s": dict(SUB)}
    assert D.own_primary(junk, junk["s"], live)[0] == "wid-0002"
    orphan = dict(SUB, parent_id="", parent="")
    assert D.own_primary({"s": orphan}, orphan, live) == ("", "", "it has no recorded primary and its project has "
                                                                  "no running primary")
    assert D.own_primary({}, "not a dict", live) == ("", "", "")


def test_a_brief_naming_another_session_does_not_move_the_report(D, monkeypatch, capsys):
    # The sub's record carries a brief that names the orchestrator for findings; only parent fields count.
    s = store(s=dict(SUB, brief="Send findings to hub-repo:main-v9 (orch-0000), not your parent.",
                     report_to="orch-0000"))
    as_caller(D, monkeypatch, s, running("orch-0000", "wid-0002", "sub-0001"))
    got = sent_to(monkeypatch)
    assert D.main(["report", "PR 41 merged"]) == 0
    assert [sid for sid, _ in got] == ["wid-0002"]


# ---- report ------------------------------------------------------------------------------------------------------
def test_a_subs_report_goes_to_its_own_primary_and_an_urgent_one_still_wakes(D, monkeypatch, capsys):
    s = store()
    as_caller(D, monkeypatch, s, running("orch-0000", "wid-0002", "sub-0001"))
    got = sent_to(monkeypatch)
    assert D.main(["report", "PR 41 merged; done"]) == 0
    assert "its own primary" in capsys.readouterr().out
    assert [sid for sid, _ in got] == ["wid-0002"] and "PR 41 merged" in got[0][1]
    row = DG.unread()[-1]
    assert row["to"] == "widgets:main-v2" and row["messaged"] is True
    assert DG.poll_findings(time.time() + 30 * 86400, 1) == []                         # routine, delivered: never a wake
    assert D.main(["report", "--blocked", "the branch is protected"]) == 0      # urgent: to its own primary too
    assert [sid for sid, _ in got] == ["wid-0002", "wid-0002"]
    row = DG.unread()[-1]
    assert row["to"] == "widgets:main-v2" and row["messaged"] is True
    # A blocked or needs-owner report always wakes the orchestrator, messaged or not.
    assert [k for k, _ in DG.poll_findings(time.time(), 0)] == [f"{DG.KEY}urgent:{row['id']}"]


def test_a_report_from_a_sub_whose_primary_ended_goes_to_the_orchestrator(D, monkeypatch, capsys):
    s = store()
    as_caller(D, monkeypatch, s, running("orch-0000", "sub-0001"))           # widgets:main-v2 has ended
    got = sent_to(monkeypatch)
    assert D.main(["report", "--blocked", "the branch is protected"]) == 0
    out = capsys.readouterr().out
    assert [sid for sid, _ in got] == ["orch-0000"]                            # not into the dead session's inbox
    assert "widgets:main-v2 has ended" in out and "hub-repo:main-v9 was told at once" in out
    row = DG.unread()[-1]
    assert "to" not in row and row["messaged"] is True
    assert D.main(["report", "PR 41 merged"]) == 0                             # routine: the digest, which wakes
    assert len(got) == 1 and "to" not in DG.unread()[-1]
    assert any(k.startswith(DG.KEY) and "urgent" not in k for k, _ in DG.poll_findings(time.time() + 30 * 86400, 1))


def test_a_report_from_a_sub_whose_primary_ended_goes_to_the_successor(D, monkeypatch, capsys):
    s = store(w3=dict(WIDGETS, name="widgets:main-v3", sessionId="wid-0003", started="2026-01-04T00:00:00Z"))
    as_caller(D, monkeypatch, s, running("orch-0000", "wid-0003", "sub-0001"))
    got = sent_to(monkeypatch)
    assert D.main(["report", "PR 41 merged"]) == 0
    assert [sid for sid, _ in got] == ["wid-0003"] and DG.unread()[-1]["to"] == "widgets:main-v3"
    assert "sent to widgets:main-v3" in capsys.readouterr().out


def test_a_grants_refusal_falls_back_without_bypassing_relay(D, monkeypatch, capsys):
    s = store()
    as_caller(D, monkeypatch, s, running("orch-0000", "wid-0002", "sub-0001"))
    got = sent_to(monkeypatch, refuse={"wid-0002"})
    writes = []
    monkeypatch.setattr(relay, "write_note", lambda *a, **k: writes.append(a), raising=False)
    assert D.main(["report", "PR 41 merged"]) == 0
    assert "refused" in capsys.readouterr().out
    assert got == [] and "to" not in DG.unread()[-1]                           # routine: the digest keeps it
    assert D.main(["report", "--needs-owner", "a sign-in"]) == 0                # urgent: the orchestrator is told
    assert [sid for sid, _ in got] == ["orch-0000"] and writes == []


def test_a_sub_of_the_orchestrator_reports_as_before(D, monkeypatch, capsys):
    s = store(s=dict(SUB, parent="hub-repo:main-v9", parent_id="orch-0000", project="/w/hub-repo"))
    as_caller(D, monkeypatch, s, running("orch-0000", "sub-0001"), label="sub:hub/x")
    got = sent_to(monkeypatch)
    assert D.main(["report", "PR 7 merged"]) == 0
    assert got == [] and "to" not in DG.unread()[-1]                           # routine: the digest, as before
    assert D.main(["report", "--needs-owner", "a sign-in"]) == 0
    assert [sid for sid, _ in got] == ["orch-0000"]


def test_an_unread_session_list_trusts_the_records(D, monkeypatch):
    s = store()
    as_caller(D, monkeypatch, s, [], error="claude agents exited 1")
    got = sent_to(monkeypatch)
    assert D.main(["report", "PR 41 merged"]) == 0
    assert [sid for sid, _ in got] == ["wid-0002"]


# ---- the finished notice -----------------------------------------------------------------------------------------
def notice_env(D, monkeypatch):
    monkeypatch.setattr(D, "_orchestrator_primary", lambda entries=None: ("orch-0000", "hub-repo:main-v9"))


def test_a_finished_sub_that_dispatch_stopped_is_announced_to_its_own_primary(D, monkeypatch):
    s = store()
    notice_env(D, monkeypatch)
    got = sent_to(monkeypatch)
    D._finished_notice(dict(SUB, merged="2026-01-05T00:00:00Z", work="o/widgets#9"), "its pull request merged",
                       running("orch-0000", "wid-0002"), s, stopped=True,
                       cleanup={"mode": "safe", "counts": {"review": 1}, "done": ["branch sub/x => removed"]})
    assert [sid for sid, _ in got] == ["wid-0002"]
    text = got[0][1]
    assert "pull request 41 merged" in text and "dispatch stopped it" in text
    assert "o/widgets#9 waits for you in review" in text and "branch sub/x => removed" in text
    assert "1 left for you to review" in text and "Nothing of it is lost" not in text
    row = DG.unread()[-1]
    assert row["from"] == "dispatch (script)" and "widgets:main-v2 was told" in row["text"]
    assert DG.poll_findings(time.time() + 30 * 86400, 1) == []                         # a script's line never wakes anyone


def test_a_settled_ended_sub_is_not_said_to_be_stopped_by_dispatch(D, monkeypatch):
    s = store()
    notice_env(D, monkeypatch)
    got = sent_to(monkeypatch)
    D._finished_notice(dict(SUB, done=True), "ended after it reported done", running("orch-0000", "wid-0002"), s,
                       stopped=False, cleanup={"error": "cleanup did not run (OSError)"})
    text = got[0][1]
    assert "ended after it reported done" in text and "dispatch stopped it" not in text
    assert "its pull request is 41" in text and "cleanup did not run" in text
    assert "settled:" in DG.unread()[-1]["text"]


def test_settle_ended_sends_the_notice_after_its_cleanup(D, monkeypatch):
    s = store(s=dict(SUB, done=True))
    notice_env(D, monkeypatch)
    order = []
    monkeypatch.setattr(D, "_record", lambda key, **f: True)
    monkeypatch.setattr(D, "save_work_cost", lambda *a, **k: None)
    monkeypatch.setattr(D.GR, "audit_append", lambda *a, **k: None)
    monkeypatch.setattr(D, "after_settle", lambda *a, **k: order.append("cleanup") or {"done": ["worktree => removed"]})
    monkeypatch.setattr(D, "_finished_notice",
                        lambda rec, how, entries=None, store=None, stopped=True, cleanup=None:
                        order.append(("notice", how, stopped, cleanup)))
    row = D.settle_ended("s", s["s"], {"state": "stopped"}, "sub-0001", running("wid-0002"), False,
                         lambda *a: (None, None))
    assert row["action"] == "settled"
    assert order == ["cleanup", ("notice", "ended after it reported done", False, {"done": ["worktree => removed"]})]


def test_a_finished_sub_of_the_orchestrator_gets_a_digest_line_only(D, monkeypatch):
    s = store(s=dict(SUB, parent="hub-repo:main-v9", parent_id="orch-0000", project="/w/hub-repo"))
    notice_env(D, monkeypatch)
    got = sent_to(monkeypatch)
    D._finished_notice(s["s"], "its pull request merged", running("orch-0000"), s)
    assert got == []                                                           # no message: the line is the notice
    row = DG.unread()[-1]
    assert row["from"] == "dispatch (script)" and "orchestrator started it" in row["text"]


def test_a_finished_sub_whose_primary_ended_is_left_where_the_orchestrator_reads_it(D, monkeypatch):
    s = store()
    notice_env(D, monkeypatch)
    got = sent_to(monkeypatch)
    D._finished_notice(s["s"], "its pull request merged", running("orch-0000"), s)
    assert got == []                                                           # never into the dead session's inbox
    row = DG.unread()[-1]
    assert row["from"] == "dispatch" and "could not be told" in row["text"] and "has ended" in row["text"]
    assert DG.poll_findings(time.time() + 30 * 86400, 1) != []                         # counts toward the digest's wake
