"""The start pass's job-finished and timer events (dispatch.py job_finished_pass, keep-working's _timer_gate).

A heavy-queue job that ended runs the start pass for the session that queued it; the tick's idle nudge runs it with
event timer, so a usage stop, a paused project or a ceiling leaves the session; neither resumes a session revive or
limit-resume just handled. Synthetic only: made-up sessions, queue logs and transcript tails under a temp home; the
prompt is replaced, so no session is started or stopped.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import jobq as JQ  # noqa: E402
from interjector import startpass as SP  # noqa: E402

NOW = time.time()
SID = "71a0c0de-0000-4000-8000-00000000000" + "1"
OTHER = "71a0c0de-0000-4000-8000-00000000000" + "2"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def tail(at, reply="Waiting for the test job."):
    return [{"type": "user", "timestamp": iso(at - 10), "message": {"content": "go"}},
            {"type": "assistant", "timestamp": iso(at), "message": {"content": [{"type": "text", "text": reply}]}}]


def entry(sid, state="done", status="idle", folder="/work/demo-repo"):
    return {"id": sid[:8], "sessionId": sid, "name": "n", "kind": "background", "state": state, "status": status,
            "cwd": folder, "pid": 1}


def rec(name, sid, role="sub", **kw):
    r = {"name": name, "role": role, "project": "/work/demo-repo", "bg": True, "sessionId": sid}
    r.update(kw)
    return r


@pytest.fixture
def D(tmp_path, monkeypatch):
    home = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_events_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_events_under_test"] = mod
    spec.loader.exec_module(mod)
    mod._test_home = home
    return mod


def queue_files(home, ended=(), waiting=()):
    q = home / "queue"
    q.mkdir(parents=True, exist_ok=True)
    (q / "log.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ended), encoding="utf-8")
    (q / "state.json").write_text(json.dumps({"jobs": list(waiting)}), encoding="utf-8")


def ended_job(i, sid=SID, ago=300, outcome="ok", rc=0):
    return {"id": i, "label": "pytest -q", "kind": "test", "session": sid, "cwd": "/work/demo-repo",
            "outcome": outcome, "rc": rc, "started": NOW - ago - 60, "ended": NOW - ago}


def wire(D, monkeypatch, store, entries, tails, tmp_path):
    """The readers and the prompt replaced; the start pass's own lookups read the temp home."""
    monkeypatch.setattr(D.R, "load", lambda: store)
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (entries, None))
    monkeypatch.setattr(D.R, "transcript_path", lambda sid, cwd=None: sid)
    monkeypatch.setattr(D.LR, "tail_records", lambda p: tails.get(p, []))
    monkeypatch.setattr(D.R, "transcript_size", lambda *a: 0)
    monkeypatch.setattr(D, "_revive_lock", lambda: tmp_path / "lock")
    monkeypatch.setattr(D, "_record", lambda *a, **k: True)
    monkeypatch.setattr(D, "_follow_new_id", lambda *a: None)
    monkeypatch.setattr(D, "_twins_after_resume", lambda: [])
    monkeypatch.setattr(D.GR, "audit_append", lambda *a, **k: None)
    monkeypatch.setattr(D, "caller_session", lambda: "")
    monkeypatch.setattr(D, "_enforce_orchestrators", lambda e, s: set())
    prompted = []
    monkeypatch.setattr(D, "_keep_prompt",
                        lambda row, text, es, dry, hidden: prompted.append((row["sessionId"], text)) or {})
    return prompted


def stop_order(home):
    d = home / "dispatch"
    d.mkdir(parents=True, exist_ok=True)
    (d / "stop-order.json").write_text(json.dumps({"id": "order:1", "why": "synthetic stop", "by": "owner",
                                                   "at": iso(time.time())}), encoding="utf-8")


def last_pass(home):
    return json.loads((home / "dispatch" / "start-pass.json").read_text(encoding="utf-8"))


# ---- the rules ----------------------------------------------------------------------------------------------
CLEAR = {"usage.stop_in_force": False, "usage.window_exhausted": False, "usage.project_at_ceiling": False,
         "project.paused": False, "session.finished": False}


def test_the_defaults_resume_a_finished_job_only_with_nothing_else_waiting_and_nudge_on_the_timer():
    d = SP.defaults()
    assert SP.validate(d) == []
    assert SP.decide(d, dict(CLEAR, event="job-finished", **{"queue.waiting_for_session": 0})) == \
        ("resume", "job-finished-resumes")
    assert SP.decide(d, dict(CLEAR, event="job-finished", **{"queue.waiting_for_session": 2}))[0] == "leave"
    assert SP.decide(d, dict(CLEAR, event="job-finished"))[0] == "leave"          # the queue could not be read
    assert SP.decide(d, dict(CLEAR, event="timer")) == ("resume", "timer-nudges")
    for guard, rule in (("usage.stop_in_force", "stop-leaves-everything"), ("project.paused", "paused-project"),
                        ("usage.project_at_ceiling", "project-at-ceiling")):
        for event in ("job-finished", "timer"):
            assert SP.decide(d, dict(CLEAR, event=event, **{guard: True, "queue.waiting_for_session": 0})) == \
                ("leave", rule)


def test_the_queue_reader_gives_ended_session_jobs_in_the_window_and_never_a_cancelled_one():
    log = [ended_job(1, ago=30), ended_job(2, ago=600), ended_job(3, sid=None, ago=600),
           ended_job(4, ago=600, outcome="cancelled (stop)", rc=None), ended_job(5, ago=99_999)]
    got = JQ.ended_jobs(NOW - 3600, NOW - 60, log=log)
    assert [j["id"] for j in got] == [2]


# ---- job-finished ---------------------------------------------------------------------------------------------
def test_a_finished_job_prompts_its_idle_session_once_and_records_the_pass(D, monkeypatch, tmp_path):
    home = D._test_home
    queue_files(home, ended=[ended_job(7)])
    store = {SID: rec("demo-repo:sub-a", SID, parent_id="p0")}
    prompted = wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 900)}, tmp_path)
    out = D.job_finished_pass(now=NOW)
    assert [p[0] for p in prompted] == [SID]
    assert "#7 pytest -q (ok, exit 0)" in prompted[0][1] and "not the owner typing" in prompted[0][1]
    row = out["rows"][0]
    assert (row["decision"], row["rule"], row["result"]) == ("resume", "job-finished-resumes", "resumed")
    rec_ = last_pass(home)
    assert rec_["event"] == "job-finished" and rec_["rows"][0]["rule"] == "job-finished-resumes"
    assert D.job_finished_pass(now=NOW + 60)["summary"] == "no heavy job of a session ended"   # never twice


def test_queue_waiting_for_session_reflects_the_jobs_it_still_has_in_line(D, monkeypatch, tmp_path):
    home = D._test_home
    queue_files(home, ended=[ended_job(7)],
                waiting=[{"id": 8, "state": "waiting", "session": SID, "label": "build", "seq": 8},
                         {"id": 9, "state": "waiting", "session": OTHER, "label": "other", "seq": 9}])
    store = {SID: rec("demo-repo:sub-a", SID)}
    prompted = wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 900)}, tmp_path)
    facts = []
    real = D._facts_for
    monkeypatch.setattr(D, "_facts_for", lambda *a, **k: facts.append(real(*a, **k)) or facts[-1])
    out = D.job_finished_pass(now=NOW)
    assert prompted == []
    row = out["rows"][0]
    assert row["decision"] == "leave" and row["rule"] == SP.UNMATCHED_RULE
    assert facts[0]["queue.waiting_for_session"] == 1 and last_pass(home)["rows"][0]["rule"] == SP.UNMATCHED_RULE


@pytest.mark.parametrize("why,setup", [
    ("busy", lambda e, s, t: e.update(status="busy")),
    ("ran since", lambda e, s, t: t.update({SID: tail(NOW - 100)})),
    ("asks", lambda e, s, t: t.update({SID: tail(NOW - 900, "Should I merge it?")})),
    ("revive", lambda e, s, t: s[SID].update(revived=iso(NOW - 120))),
    ("limit-resume", lambda e, s, t: s[SID].update(limit_resumed=iso(NOW - 120))),
    ("not dispatched", lambda e, s, t: s.clear()),
])
def test_a_session_that_sees_the_end_itself_or_was_just_resumed_is_left(D, monkeypatch, tmp_path, why, setup):
    queue_files(D._test_home, ended=[ended_job(7)])
    store = {SID: rec("demo-repo:sub-a", SID)}
    e = entry(SID)
    tails = {SID: tail(NOW - 900)}
    setup(e, store, tails)
    prompted = wire(D, monkeypatch, store, [e], tails, tmp_path)
    out = D.job_finished_pass(now=NOW)
    assert prompted == [] and out["rows"][0]["action"] == "skip", out["rows"]


def test_a_finished_job_during_a_stop_or_in_a_paused_project_starts_nothing(D, monkeypatch, tmp_path):
    home = D._test_home
    queue_files(home, ended=[ended_job(7)])
    stop_order(home)
    store = {SID: rec("demo-repo:sub-a", SID)}
    prompted = wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 900)}, tmp_path)
    out = D.job_finished_pass(now=NOW)
    assert prompted == [] and out["rows"][0]["rule"] == "stop-leaves-everything"
    (home / "dispatch" / "stop-order.json").unlink()
    queue_files(home, ended=[ended_job(8)])
    monkeypatch.setenv("GNOMONKIT_DISPATCH_PAUSED_PROJECTS", "demo-repo")
    out = D.job_finished_pass(now=NOW)
    assert prompted == [] and out["rows"][0]["rule"] == "paused-project"


def test_a_job_left_by_a_stop_is_looked_at_again_once_it_lifts_and_a_repeat_keeps_the_record(D, monkeypatch,
                                                                                               tmp_path):
    home = D._test_home
    queue_files(home, ended=[ended_job(7)])
    stop_order(home)
    store = {SID: rec("demo-repo:sub-a", SID)}
    prompted = wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 900)}, tmp_path)
    D.job_finished_pass(now=NOW)
    first = (home / "dispatch" / "start-pass.json").read_text(encoding="utf-8")
    out = D.job_finished_pass(now=NOW + 1)                      # the same decision again: the record stays
    assert out["pass"].get("repeat") and (home / "dispatch" / "start-pass.json").read_text(encoding="utf-8") == first
    (home / "dispatch" / "stop-order.json").unlink()
    D.job_finished_pass(now=NOW + 2)
    assert [p[0] for p in prompted] == [SID] and last_pass(home)["rows"][0]["rule"] == "job-finished-resumes"


def test_a_session_missing_from_the_list_for_a_tick_is_looked_at_again(D, monkeypatch, tmp_path):
    queue_files(D._test_home, ended=[ended_job(7)])
    store = {SID: rec("demo-repo:sub-a", SID)}
    entries = []
    prompted = wire(D, monkeypatch, store, entries, {SID: tail(NOW - 900)}, tmp_path)
    assert D.job_finished_pass(now=NOW)["rows"][0]["retry"]
    entries.append(entry(SID))
    D.job_finished_pass(now=NOW + 1)
    assert [p[0] for p in prompted] == [SID]


def test_a_broken_job_pass_never_stops_the_nudge(D, monkeypatch):
    def broken():
        raise OSError("synthetic: the state file is locked")
    monkeypatch.setattr(D, "job_finished_pass", broken)
    monkeypatch.setattr(D, "keep_working_pass", lambda: {"findings": [("k:k", "k")]})
    got = D._poll_keep()
    assert got[0][0].endswith("job-pass-error") and got[1] == ("k:k", "k")


def test_the_tick_runs_the_job_pass_before_the_nudge(D, monkeypatch):
    calls = []
    monkeypatch.setattr(D, "job_finished_pass", lambda: calls.append("job") or {"findings": [("k:j", "j")]})
    monkeypatch.setattr(D, "keep_working_pass", lambda: calls.append("keep") or {"findings": [("k:k", "k")]})
    assert D._poll_keep() == [("k:j", "j"), ("k:k", "k")] and calls == ["job", "keep"]


# ---- timer: the tick's nudge ------------------------------------------------------------------------------------
def keep_wire(D, monkeypatch, store, entries, tails, tmp_path):
    prompted = wire(D, monkeypatch, store, entries, tails, tmp_path)
    monkeypatch.setattr(D.R, "entry_for", lambda es, k, r: next((e for e in es if e["sessionId"] == k), None))
    monkeypatch.setattr(D, "_keep_stop_for", lambda: (lambda p: None))     # keep-working's own stop check passes
    monkeypatch.setattr(D, "keep_work_for", lambda r, s, c: [{"ref": "o/r#5", "title": "Synthetic item"}])
    return prompted


def test_the_nudge_runs_the_pass_with_event_timer(D, monkeypatch, tmp_path):
    store = {SID: rec("demo-repo:main", SID, role="primary")}
    prompted = keep_wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 3600)}, tmp_path)
    out = D.keep_working_pass(now=NOW)
    assert [p[0] for p in prompted] == [SID]
    assert out["pass"]["event"] == "timer" and out["pass"]["rows"][0]["rule"] == "timer-nudges"


def test_a_stop_or_a_ceiling_the_nudge_did_not_see_still_leaves_the_session(D, monkeypatch, tmp_path):
    home = D._test_home
    store = {SID: rec("demo-repo:main", SID, role="primary")}
    prompted = keep_wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 3600)}, tmp_path)
    stop_order(home)
    out = D.keep_working_pass(now=NOW)
    assert prompted == [] and "stop-leaves-everything" in out["rows"][0]["reason"]
    (home / "dispatch" / "stop-order.json").unlink()
    real = D.SP.usage_facts
    monkeypatch.setattr(D.SP, "usage_facts", lambda *a, **k: dict(real(*a, **k),
                                                                   **{"usage.project_at_ceiling": True}))
    out = D.keep_working_pass(now=NOW)
    assert prompted == [] and "project-at-ceiling" in out["rows"][0]["reason"]


def test_a_timer_pass_that_repeats_its_decision_keeps_the_record_and_sends_nothing_again(D, monkeypatch, tmp_path):
    home = D._test_home
    store = {SID: rec("demo-repo:main", SID, role="primary")}
    prompted = keep_wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 3600)}, tmp_path)
    acted = []
    monkeypatch.setattr(D, "_pass_action", lambda ctx, row, *a: acted.append(row["sessionId"]))
    stop_order(home)
    assert not D.keep_working_pass(now=NOW)["pass"].get("repeat") and acted == [SID]
    first = (home / "dispatch" / "start-pass.json").read_text(encoding="utf-8")
    out = D.keep_working_pass(now=NOW + 300)
    assert out["pass"].get("repeat") and acted == [SID] and prompted == []
    assert (home / "dispatch" / "start-pass.json").read_text(encoding="utf-8") == first


def test_a_user_rule_leaving_subs_on_the_timer_holds_the_nudge(D, monkeypatch, tmp_path):
    mine = SP.defaults()
    mine["rule"].insert(next(i for i, r in enumerate(mine["rule"]) if r["id"] == "timer-nudges"),
                        {"id": "no-sub-nudges", "why": "subs are not nudged", "decide": "leave",
                         "when": {"event": "timer", "session.role": "sub"}})
    f = tmp_path / "rules.toml"
    f.write_text(SP.to_toml(mine), encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_START_RULES", str(f))
    store = {SID: rec("demo-repo:sub-a", SID, parent_id="p0")}
    prompted = keep_wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 3 * 3600)}, tmp_path)
    out = D.keep_working_pass(now=NOW)
    assert prompted == [] and "no-sub-nudges" in out["rows"][0]["reason"]


def test_the_nudge_leaves_a_session_limit_resume_just_resumed(D, monkeypatch, tmp_path):
    store = {SID: rec("demo-repo:main", SID, role="primary", limit_resumed=iso(NOW - 600))}
    prompted = keep_wire(D, monkeypatch, store, [entry(SID)], {SID: tail(NOW - 3600)}, tmp_path)
    out = D.keep_working_pass(now=NOW)
    assert prompted == [] and "limit-resume resumed it" in out["rows"][0]["reason"]
