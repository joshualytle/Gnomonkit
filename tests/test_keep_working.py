"""Keep working (interjector/keepgoing.py, dispatch.py keep-working): idle sessions with work are prompted by the
tick, once per item and once an hour; subs are nudged once and then reported. Never a prompt, a question, a pause
or a usage stop.

Synthetic only: made-up records, session-list entries, transcript tails and work items. The dispatch pass runs with
its readers and its prompt replaced, so no session is started or stopped.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import keepgoing as KG  # noqa: E402

NOW = 3_000_000.0
ISO_OLD = "1970-02-04T17:00:00Z"        # well before NOW


def iso(t):
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def tail(reply="Done with that step.", at=NOW - 3600, limit=False):
    recs = [{"type": "user", "timestamp": iso(at - 10), "message": {"content": "go"}},
            {"type": "assistant", "timestamp": iso(at), "message": {"content": [{"type": "text", "text": reply}]}}]
    if limit:
        recs.append({"type": "assistant", "timestamp": iso(at + 5), "apiError": KG.LIMIT_ERROR,
                     "message": {"content": [{"type": "text", "text": "limit reached"}]}})
    return recs


def entry(sid, state="done", status="idle", kind="background"):
    return {"id": sid, "sessionId": sid + "-0000-0000", "name": "n", "kind": kind, "state": state, "status": status,
            "cwd": "/work/demo-repo", "pid": 1}


def rec(name, role="primary", **kw):
    r = {"name": name, "role": role, "project": "/work/demo-repo", "bg": True}
    r.update(kw)
    return r


def live(r):
    return None if not (r.get("done") or r.get("stopped") or r.get("client") == "tab") else "ended"


def asks(text):
    return "?" if text.rstrip().endswith("?") else None


def select(store, entries, tails, stop=None, paused=(), now=NOW, leave=None):
    by_id = {e["id"]: e for e in entries}
    return KG.select(store, entries, live, lambda es, k, r: by_id.get(k), lambda e: tails.get(e["id"], []), asks,
                     list(paused), (lambda p: stop) if stop else None, now, 15 * 60, 30 * 60,
                     is_paused=lambda f, p: next((x for x in p if x in str(f)), None), leave=leave)


def test_an_idle_primary_with_work_is_prompted_with_the_next_item_once():
    store = {"p1": rec("demo-repo:main")}
    rows = select(store, [entry("p1")], {"p1": tail()})
    assert rows[0]["action"] == "candidate"
    state = {}
    work = [{"ref": "o/r#5", "title": "Synthetic item"}, {"ref": "o/r#6", "title": "Another"}]
    KG.decide(rows, state, NOW, lambda r: work, 1800)
    assert rows[0]["action"] == "nudge" and rows[0]["item"]["ref"] == "o/r#5" and rows[0]["more"] == 1
    KG.record(state, rows[0], NOW, "resumed")
    text = KG.primary_brief(rows[0]["item"], 1)
    assert "o/r#5 Synthetic item" in text and "not the owner typing" in text
    again = select(store, [entry("p1")], {"p1": tail()}, now=NOW + 1800)
    KG.decide(again, state, NOW + 1800, lambda r: work, 1800)
    assert again[0]["action"] == "wait" and "once an hour" in again[0]["reason"]
    later = select(store, [entry("p1")], {"p1": tail()}, now=NOW + 7200)
    KG.decide(later, state, NOW + 7200, lambda r: work, 1800)
    assert later[0]["item"]["ref"] == "o/r#6"                   # once per item: the next one
    last = select(store, [entry("p1")], {"p1": tail()}, now=NOW + 99999)
    KG.record(state, dict(later[0]), NOW + 7200, "resumed")
    KG.decide(last, state, NOW + 99999, lambda r: work, 1800)
    assert last[0]["action"] == "skip" and "every startable item" in last[0]["reason"]


@pytest.mark.parametrize("why,kw", [
    ("blocked", dict(entries=[entry("p1", state="blocked", status=None)])),            # a permission prompt
    ("waiting", dict(entries=[entry("p1", status="waiting")])),                        # done, but its process waits
    ("waitingFor", dict(entries=[dict(entry("p1"), waitingFor="permission")])),
    ("left alone", dict(leave={"p1": "the orchestrator: its poll wakes it"})),
    ("busy", dict(entries=[entry("p1", state="working", status="busy")])),
    ("asks", dict(tails={"p1": tail("Shall I merge it, or do you want to look first?")})),
    ("limit", dict(tails={"p1": tail(limit=True)})),
    ("paused", dict(paused=["demo-repo"])),
    ("stop", dict(stop={"id": "order:1", "why": "the owner ordered a stop"})),
    ("young", dict(tails={"p1": tail(at=NOW - 60)})),
    ("tab", dict(store={"p1": rec("demo-repo:main", client="tab")})),
])
def test_never_a_session_that_must_be_left_alone(why, kw):
    store = kw.get("store") or {"p1": rec("demo-repo:main")}
    rows = select(store, kw.get("entries") or [entry("p1")], kw.get("tails") or {"p1": tail()},
                  stop=kw.get("stop"), paused=kw.get("paused") or (), leave=kw.get("leave"))
    assert rows[0]["action"] == "skip", (why, rows[0])


def test_a_primary_with_no_startable_work_or_unreadable_work_is_left_alone():
    for work, why in (([], "no startable work"), (None, "could not be read")):
        rows = select({"p1": rec("demo-repo:main")}, [entry("p1")], {"p1": tail()})
        KG.decide(rows, {}, NOW, lambda r, w=work: w, 1800)
        assert rows[0]["action"] == "skip" and why in rows[0]["reason"]


def test_a_sub_is_nudged_once_then_reported_once():
    store = {"s1": rec("demo-repo:sub-x", role="sub", parent_id="p1")}
    state = {}
    rows = select(store, [entry("s1")], {"s1": tail()})
    KG.decide(rows, state, NOW, lambda r: [], 1800)
    assert rows[0]["action"] == "nudge"
    KG.record(state, rows[0], NOW, "resumed")
    assert "run `done`" in KG.sub_brief()
    soon = select(store, [entry("s1")], {"s1": tail(at=NOW + 60)}, now=NOW + 900)
    KG.decide(soon, state, NOW + 900, lambda r: [], 1800)
    assert soon[0]["action"] == "skip"                            # idle only 14 min since its nudge
    late = select(store, [entry("s1")], {"s1": tail(at=NOW + 60)}, now=NOW + 2400)
    KG.decide(late, state, NOW + 2400, lambda r: [], 1800)
    assert late[0]["action"] == "report"
    key, line = KG.finding(late[0])
    assert key.startswith(KG.FINDING + "sub-idle:") and "its parent was told" in line
    KG.record(state, late[0], NOW + 2400, "reported")
    after = select(store, [entry("s1")], {"s1": tail(at=NOW + 60)}, now=NOW + 9000)
    KG.decide(after, state, NOW + 9000, lambda r: [], 1800)
    assert after[0]["action"] == "skip" and "reported" in after[0]["reason"]


def test_the_history_follows_the_name_across_a_resume_that_changed_the_id():
    work = [{"ref": "o/r#5", "title": "Synthetic item"}]
    state = {}
    rows = select({"p1": rec("demo-repo:main")}, [entry("p1")], {"p1": tail()})
    KG.decide(rows, state, NOW, lambda r: work, 1800)
    KG.record(state, rows[0], NOW, "resumed")
    moved = select({"p2": rec("demo-repo:main")}, [entry("p2")], {"p2": tail()}, now=NOW + 7200)
    KG.decide(moved, state, NOW + 7200, lambda r: work, 1800)
    assert moved[0]["action"] == "skip" and "every startable item" in moved[0]["reason"]


def test_a_refused_prompt_is_tried_again_only_after_an_hour():
    state = {}
    rows = select({"p1": rec("demo-repo:main")}, [entry("p1")], {"p1": tail()})
    KG.decide(rows, state, NOW, lambda r: [{"ref": "o/r#5"}], 1800)
    KG.record(state, rows[0], NOW, "refused")
    again = select({"p1": rec("demo-repo:main")}, [entry("p1")], {"p1": tail()}, now=NOW + 600)
    KG.decide(again, state, NOW + 600, lambda r: [{"ref": "o/r#5"}], 1800)
    assert again[0]["action"] == "wait" and "failed" in again[0]["reason"]


def test_a_sub_that_reported_done_is_left_alone():
    rows = select({"s1": rec("demo-repo:sub-x", role="sub", done=True)}, [entry("s1")], {"s1": tail()})
    assert rows[0]["action"] == "skip"


def test_last_turn_reads_the_reply_and_the_limit():
    t = KG.last_turn(tail("All set.", limit=True))
    assert t["limit"] and t["reply"] == "All set." and t["at"] is not None
    assert KG.last_turn([])["at"] is None


# ---- the dispatch pass, with its readers and its prompt replaced ------------------------------------------------
@pytest.fixture
def D(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_keep_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_keep_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_pass_prompts_logs_and_never_wakes_for_a_prompt_that_worked(D, monkeypatch, tmp_path):
    store = {"p1": rec("demo-repo:main", sessionId="p1-0000-0000"),
             "s1": rec("demo-repo:sub-x", role="sub", parent_id="p9")}
    entries = [entry("p1"), entry("s1")]
    monkeypatch.setattr(D.R, "load", lambda: store)
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (entries, None))
    monkeypatch.setattr(D.R, "entry_for", lambda es, k, r: next((e for e in es if e["id"] == k), None))
    monkeypatch.setattr(D.LR, "tail_records", lambda p: tail())
    monkeypatch.setattr(D.R, "transcript_path", lambda *a: "t")
    monkeypatch.setattr(D.R, "transcript_size", lambda *a: 0)
    monkeypatch.setattr(D, "_revive_lock", lambda: tmp_path / "lock")
    monkeypatch.setattr(D, "_keep_stop_for", lambda: (lambda p: None))
    monkeypatch.setattr(D, "keep_work_for", lambda r, s, c: [{"ref": "o/r#5", "title": "Synthetic item"}])
    prompted = []
    monkeypatch.setattr(D, "_keep_prompt", lambda row, text, es, dry, hidden: prompted.append((row["id"], text)) or {})
    monkeypatch.setattr(D, "_record", lambda *a, **k: True)
    monkeypatch.setattr(D, "_follow_new_id", lambda *a: None)
    monkeypatch.setattr(D, "_twins_after_resume", lambda: [])
    monkeypatch.setattr(D.GR, "audit_append", lambda *a, **k: None)
    monkeypatch.setattr(D, "caller_session", lambda: "")
    monkeypatch.setattr(D, "_enforce_orchestrators", lambda e, s: set())
    out = D.keep_working_pass(now=NOW)
    assert [p[0] for p in prompted] == ["p1", "s1"]
    assert "o/r#5" in prompted[0][1] and "run `done`" in prompted[1][1]
    assert out["findings"] == [] and "2 prompted" in out["summary"]
    log = KG.load_state()["log"]
    assert [x["result"] for x in log] == ["resumed", "resumed"]
    assert D.keep_working_pass(now=NOW + 60)["rows"][0]["action"] == "wait"        # not again within the hour


def test_a_failure_on_one_session_keeps_the_record_of_the_others(D, monkeypatch, tmp_path):
    store = {"p1": rec("demo-repo:main"), "p2": rec("other-repo:main", project="/work/other-repo")}
    entries = [entry("p1"), entry("p2")]
    monkeypatch.setattr(D.R, "load", lambda: store)
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (entries, None))
    monkeypatch.setattr(D.R, "entry_for", lambda es, k, r: next((e for e in es if e["id"] == k), None))
    monkeypatch.setattr(D.LR, "tail_records", lambda p: tail())
    monkeypatch.setattr(D.R, "transcript_path", lambda *a: "t")
    monkeypatch.setattr(D.R, "transcript_size", lambda *a: 0)
    monkeypatch.setattr(D, "_revive_lock", lambda: tmp_path / "lock")
    monkeypatch.setattr(D, "_keep_stop_for", lambda: (lambda p: None))
    monkeypatch.setattr(D, "_keep_leave", lambda e, s: {})
    monkeypatch.setattr(D, "keep_work_for", lambda r, s, c: [{"ref": "o/r#5", "title": "Synthetic item"}])
    monkeypatch.setattr(D, "_keep_prompt", lambda row, *a: {})
    monkeypatch.setattr(D, "_record", lambda *a, **k: True)
    monkeypatch.setattr(D, "_twins_after_resume", lambda: [])
    monkeypatch.setattr(D.GR, "audit_append", lambda *a, **k: None)

    def follow(row, plan, es):
        if row["id"] == "p2":
            raise OSError("synthetic: a file was locked")
    monkeypatch.setattr(D, "_follow_new_id", follow)
    out = D.keep_working_pass(now=NOW)
    assert {r["id"]: r.get("result") for r in out["rows"]} == {"p1": "resumed", "p2": "error"}
    sessions = KG.load_state()["sessions"]
    assert "o/r#5" in sessions["demo-repo:main"]["items"] and sessions["other-repo:main"]["tried"] == NOW
    assert out["findings"] and out["findings"][0][0].startswith("keep:error:")


def test_the_session_running_the_pass_the_orchestrator_and_a_primary_whose_subs_run_are_left_alone(D, monkeypatch):
    store = {"p1": rec("demo-repo:main", sessionId="p1-0000-0000"), "o1": rec("hub:main"),
             "p3": rec("third-repo:main", sessionId="p3-0000-0000"),
             "s3": rec("third-repo:sub", role="sub", parent_id="p3", sessionId="s3-0000-0000")}
    entries = [entry("p1"), entry("o1"), entry("p3"), dict(entry("s3"), state="working")]
    monkeypatch.setattr(D, "caller_session", lambda: "p1-0000-0000")
    monkeypatch.setattr(D, "_enforce_orchestrators", lambda e, s: {"o1"})
    leave = D._keep_leave(entries, store)
    assert leave["p1-0000-0000"] == "it runs this pass" and "orchestrator" in leave["o1"]
    assert leave["p3"] == "its subs still run" and "s3" not in leave


def test_the_pass_is_off_with_the_setting(D, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_KEEP_WORKING", "false")
    assert D.keep_working_pass(now=NOW)["summary"].startswith("off")


def test_startable_work_is_what_it_holds_then_what_its_subs_handed_back(D, monkeypatch):
    items = [{"ref": "o/r#1", "title": "held", "state": "active", "claimed_by": "demo-repo:main"},
             {"ref": "o/r#2", "title": "review", "state": "review", "claimed_by": "demo-repo:sub-x"},
             {"ref": "o/r#3", "title": "someone else's", "state": "active", "claimed_by": "other:main"},
             {"ref": "o/r#4", "title": "closed by id", "state": "open", "claimed_by": "demo:p1abcdef"}]
    monkeypatch.setattr(D, "_work_list", lambda f: items)
    monkeypatch.setattr(D, "plan_projects", lambda *a: [])
    store = {"s1": {"name": "demo-repo:sub-x", "parent_id": "p1"}}
    row = {"key": "p1", "id": "p1", "sessionId": "p1abcdef-0000", "name": "demo-repo:main", "folder": "/w",
           "project": "/w"}
    got = D.keep_work_for(row, store, {})
    assert [i["ref"] for i in got] == ["o/r#1", "o/r#4", "o/r#2"]


def test_the_pass_records_startable_work_only_for_primaries_whose_subs_run(D, monkeypatch, tmp_path):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    items = [{"ref": "o/r#9", "title": "held", "state": "active", "claimed_by": "third-repo:main"}]
    monkeypatch.setattr(D, "_work_list", lambda f: items)
    monkeypatch.setattr(D, "plan_projects", lambda *a: [])
    rows = [{"key": "p3", "id": "p3", "sessionId": "p3-0000-0000", "name": "third-repo:main", "folder": "/w",
             "project": "/w", "role": "primary", "reason": "its subs still run"},
            {"key": "p1", "id": "p1", "sessionId": "p1-0000-0000", "name": "demo-repo:main", "folder": "/v",
             "project": "/v", "role": "primary", "reason": "busy"}]
    D._note_startable(rows, {}, {}, NOW)
    assert KG.startable_for(("/w|third-repo:main",), NOW + 1) == ["o/r#9"]
    assert KG.startable_for(("p3-0000-0000",), NOW + 1) == ["o/r#9"]
    assert KG.startable_for(("demo-repo:main", "p1-0000-0000"), NOW + 1) is None


def test_an_item_a_running_sub_works_is_not_startable_for_its_primary(D, monkeypatch, tmp_path):
    """Review of #974, must-fix 1: the item a sub is already doing is not work the primary can start."""
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    items = [{"ref": "o/r#9", "title": "delegated", "state": "active", "claimed_by": "third-repo:main"},
             {"ref": "o/r#10", "title": "free", "state": "active", "claimed_by": "third-repo:main"}]
    monkeypatch.setattr(D, "_work_list", lambda f: items)
    monkeypatch.setattr(D, "plan_projects", lambda *a: [])
    store = {"p3": rec("third-repo:main", sessionId="p3-0000-0000"),
             "s3": rec("third-repo:sub", role="sub", parent_id="p3", sessionId="s3-0000-0000", work="o/r#9"),
             "s4": rec("third-repo:old", role="sub", parent_id="p3", sessionId="s4-0000-0000", work="o/r#10",
                       done="2026-01-01T00:00:00Z")}
    rows = [{"key": "p3", "id": "p3", "sessionId": "p3-0000-0000", "name": "third-repo:main", "folder": "/w",
             "project": "/w", "role": "primary", "reason": "its subs still run"}]
    D._note_startable(rows, store, {}, NOW)
    assert KG.startable_for(("p3-0000-0000",), NOW + 1) == ["o/r#10"]     # o/r#9 is its running sub's


def test_two_primaries_with_one_name_keep_their_own_startable_work(D, monkeypatch, tmp_path):
    """Review of #974, must-fix 3: a shared name never mixes two primaries' records."""
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    lists = {"/a": [{"ref": "o/a#1", "title": "a", "state": "active", "claimed_by": "repo:main"}], "/b": []}
    monkeypatch.setattr(D, "_work_list", lambda f: lists[f])
    monkeypatch.setattr(D, "plan_projects", lambda *a: [])
    rows = [{"key": "pa", "id": "pa", "sessionId": "pa-0000", "name": "repo:main", "folder": "/a", "project": "/a",
             "role": "primary", "reason": "its subs still run"},
            {"key": "pb", "id": "pb", "sessionId": "pb-0000", "name": "repo:main", "folder": "/b", "project": "/b",
             "role": "primary", "reason": "its subs still run"}]
    D._note_startable(rows, {}, {}, NOW)
    assert KG.startable_for(("pa-0000",), NOW + 1) == ["o/a#1"]
    assert KG.startable_for(("pb-0000",), NOW + 1) == []
    assert KG.startable_for(("repo:main",), NOW + 1) is None                # never by the bare name
