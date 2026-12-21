"""Stop enforcement (interjector/stopenforce.py) and the queue's side of it, with synthetic sessions only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "interjector", ROOT / "plugins" / "core"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from interjector import poll as TK  # noqa: E402
from interjector import stopenforce as SE  # noqa: E402

NOW = 2_000_000_000.0
MIN = 10.0
ORCH = "o" * 32          # an identified orchestrator not among the sessions, unless a test says so
I1 = NOW + MIN * 60 + 60     # the first re-check
I2 = I1 + MIN * 60 + 60      # the second


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return tmp_path / "gk"


@pytest.fixture
def projects(tmp_path):
    out = {}
    for name in ("demo-app", "demo-lib", "paused-app"):
        (tmp_path / "work" / name).mkdir(parents=True)
        out[name] = str(tmp_path / "work" / name)
    return out


def entry(sid, cwd, status="busy", name=None):
    return {"id": sid[:8], "sessionId": sid, "cwd": cwd, "status": status, "name": name or f"s-{sid[:4]}"}


def ceilings(all_=70.0, projects=()):
    return {"all": all_, "warn_points": 5.0, "projects": list(projects), "problems": []}


METER = {"pct": 75.0, "resets": NOW + 86400, "at": NOW}


class World:
    """Records what the pass sends and stops; tool calls and jobs are set per session."""

    def __init__(self):
        self.sent, self.stopped, self.tools, self.jobs = [], [], {}, []

    def send(self, sid, text):
        self.sent.append((sid, text))

    def stop(self, e):
        self.stopped.append(e["sessionId"])

    def tool_at(self, e):
        return self.tools.get(e["sessionId"])

    def run(self, entries, store=None, now=NOW, **kw):
        kw.setdefault("orchestrators", {ORCH})
        kw.setdefault("meter", METER)
        kw.setdefault("ceilings", ceilings())
        return SE.run(entries, store or {}, now=now, send=self.send, stop=self.stop, tool_at=self.tool_at,
                      jobs=self.jobs, minutes=MIN, **kw)


def test_no_stop_tells_nobody(projects):
    w = World()
    st = w.run([entry("a" * 32, projects["demo-app"])], meter=dict(METER, pct=50.0))
    assert w.sent == [] and st["sessions"] == {} and not st["active"]


def test_one_message_per_session_per_stop(projects):
    w = World()
    es = [entry("a" * 32, projects["demo-app"]), entry("b" * 32, projects["demo-lib"])]
    w.run(es)
    w.run(es, now=NOW + 60)
    w.run(es, now=NOW + 120)
    assert sorted(s for s, _ in w.sent) == ["a" * 32, "b" * 32]
    assert "Finish the current step" in w.sent[0][1]


def test_complies(projects):
    w = World()
    sid = "c" * 32
    w.run([entry(sid, projects["demo-app"])])
    w.tools[sid] = NOW + 120                      # finished its step inside the interval
    st = w.run([entry(sid, projects["demo-app"], status="idle")], now=NOW + MIN * 60 + 1)
    assert st["sessions"][sid]["state"] == SE.COMPLIED and w.stopped == []


def test_mid_turn_inside_interval_is_not_working_on(projects):
    w = World()
    sid = "d" * 32
    w.run([entry(sid, projects["demo-app"])])
    w.tools[sid] = NOW + MIN * 60 - 5
    st = w.run([entry(sid, projects["demo-app"])], now=NOW + MIN * 60 + 30)
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.TOLD   # still busy: checked again next pass


def test_ignores_is_hard_stopped_and_listed_for_the_queue(projects, home):
    w = World()
    sid = "e" * 32
    w.run([entry(sid, projects["demo-app"])])
    w.tools[sid] = I1 - 10
    st = w.run([entry(sid, projects["demo-app"])], now=I1)
    assert w.stopped == [] and st["sessions"][sid]["strikes"] == 1       # one busy re-check is not enough
    w.tools[sid] = I2 - 10
    st = w.run([entry(sid, projects["demo-app"])], now=I2)
    assert w.stopped == [sid] and st["sessions"][sid]["state"] == SE.STOPPED
    q = json.loads((home / "queue" / "stopped-sessions.json").read_text(encoding="utf-8"))
    assert sid in q["sessions"]
    log = [json.loads(x) for x in (home / "dispatch" / "stop-enforce.log").read_text(encoding="utf-8").splitlines()]
    assert [x["event"] for x in log] == ["told", "still working (checked again)", "stopped"]
    assert any(k.endswith(":stopped") for k, _ in SE.poll_findings(st))


def test_queued_job_after_interval_counts_as_working(projects):
    w = World()
    sid = "f" * 32
    w.run([entry(sid, projects["demo-app"])])
    w.jobs = [{"id": 7, "session": sid, "asked": I1 - 10}]
    w.run([entry(sid, projects["demo-app"])], now=I1)
    w.jobs.append({"id": 8, "session": sid, "asked": I2 - 10})
    w.run([entry(sid, projects["demo-app"])], now=I2)
    assert w.stopped == [sid]


def test_retired_parent_and_paused_project_are_covered(projects):
    w = World()
    sub, other = "1" * 32, "2" * 32
    store = {"retired-primary": {"role": "primary", "retired": "x", "project": projects["demo-app"]},
             sub[:8]: {"role": "sub", "project": projects["demo-app"], "parent": "retired-primary", "sessionId": sub}}
    w.run([entry(sub, projects["demo-app"]), entry(other, projects["paused-app"])], store=store)
    assert {s for s, _ in w.sent} == {sub, other}


def test_exempt_is_not_told_and_expires(projects):
    w = World()
    sid = "3" * 32
    state = {}
    SE.exempt(state, sid, 1.0, "approved follow-up", "orchestrator", now=NOW)
    st = w.run([entry(sid, projects["demo-app"])], state=state)
    assert w.sent == [] and st["sessions"][sid]["state"] == SE.EXEMPT
    st = w.run([entry(sid, projects["demo-app"])], now=NOW + 3700, state=st)   # expired: told now
    assert [s for s, _ in w.sent] == [sid] and sid not in st["exempt"]


def test_orchestrator_told_last_and_never_stopped(projects):
    w = World()
    orch, sub = "4" * 32, "5" * 32
    es = [entry(orch, projects["demo-app"]), entry(sub, projects["demo-lib"])]
    w.run(es, orchestrators={orch})
    assert [s for s, _ in w.sent] == [sub, orch]
    w.tools = {orch: I1 - 5, sub: I1 - 5}
    w.run(es, now=I1, orchestrators={orch})
    w.tools = {orch: I2 - 5, sub: I2 - 5}
    st = w.run(es, now=I2, orchestrators={orch})
    assert w.stopped == [sub] and st["sessions"][orch]["state"] == SE.IGNORED


def test_per_project_ceiling_and_ordered_stop(projects):
    w = World()
    a, b = "6" * 32, "7" * 32
    es = [entry(a, projects["demo-app"]), entry(b, projects["demo-lib"])]
    w.run(es, ceilings=ceilings(None, [{"folder": projects["demo-app"], "at": 70.0}]))
    assert [s for s, _ in w.sent] == [a]
    w2 = World()
    SE.order("owner ordered a stop", "owner", now=NOW)
    w2.run(es, meter=None, ordered=SE.read_order())
    assert [s for s, _ in w2.sent] == [b]          # a was told under the ceiling: the order is the same stop to it
    assert SE.lift("owner") and SE.read_order() is None


def test_stop_lifts_clears_queue_file(projects, home):
    w = World()
    sid = "8" * 32
    w.run([entry(sid, projects["demo-app"])])
    w.tools[sid] = I1 - 10
    w.run([entry(sid, projects["demo-app"])], now=I1)
    w.tools[sid] = I2 - 10
    st = w.run([entry(sid, projects["demo-app"])], now=I2)
    assert st["sessions"][sid]["state"] == SE.STOPPED
    st = w.run([entry(sid, projects["demo-app"])], now=NOW + 7200, meter=dict(METER, pct=10.0), state=st)
    q = json.loads((home / "queue" / "stopped-sessions.json").read_text(encoding="utf-8"))
    assert q["sessions"] == {} and not st["active"]


def test_dry_run_sends_and_saves_nothing(projects, home):
    w = World()
    st = w.run([entry("9" * 32, projects["demo-app"])], dry_run=True)
    assert w.sent == [] and st["events"][0]["event"] == "would tell"
    assert not (home / "dispatch" / "stop-enforce.json").exists()


def test_view_shape(projects):
    w = World()
    w.run([entry("a1" * 16, projects["demo-app"])])
    v = SE.view()
    assert set(v) >= {"active", "stops", "ran", "counts", "sessions", "exempt", "order", "log"}
    assert v["counts"][SE.TOLD] == 1 and v["sessions"][0]["state"] == SE.TOLD
    assert SE.board_line().startswith("Stop enforced: 1 told")


def test_last_tool_use_reads_transcript(tmp_path):
    p = tmp_path / "t.jsonl"
    rows = [{"type": "assistant", "timestamp": "2033-05-18T03:33:20Z",
             "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
            {"type": "user", "timestamp": "2033-05-18T03:40:00Z", "message": {"content": "tool_use"}}]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert SE.last_tool_use(p) == SE.epoch("2033-05-18T03:33:20Z")
    assert SE.last_tool_use(tmp_path / "missing.jsonl") is None


def test_poll_wakes_once_per_stop_finding():
    found = [("stop-enforce:x:s1:stopped", "stop enforcement: stopped s1")]
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], enforce=lambda: found)
    state = {}
    assert t.poll(state) == ["stop enforcement: stopped s1"]
    assert t.poll(state) == []


# ---- the queue ---------------------------------------------------------------------------------
def _queue(monkeypatch):
    from gnomonkit_cmds import _common as C
    from gnomonkit_cmds import jobqueue as Q
    return C, Q


def _stopped(home, sid):
    (home / "queue").mkdir(parents=True, exist_ok=True)
    (home / "queue" / "stopped-sessions.json").write_text(json.dumps({"sessions": {sid: {"at": "x"}}}),
                                                          encoding="utf-8")


def test_queue_refuses_a_stopped_session(home, monkeypatch):
    C, Q = _queue(monkeypatch)
    sid = "b" * 32
    _stopped(home, sid)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    with pytest.raises(C.CommandError, match="stop enforcement"):
        Q.enqueue(Q.new_job("tests", 1, "test", False, False, 0, cwd=str(home), tier={}))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "c" * 32)
    assert Q.enqueue(Q.new_job("tests", 1, "test", False, False, 0, cwd=str(home), tier={}))["id"] == 1


def test_queue_cancels_waiting_and_running_per_setting(home, monkeypatch):
    _C, Q = _queue(monkeypatch)
    sid = "d" * 32
    state = {"v": 1, "seq": 3, "jobs": [
        {"id": 1, "state": "running", "session": sid, "pid": 999999, "label": "a"},
        {"id": 2, "state": "waiting", "session": sid, "label": "b"},
        {"id": 3, "state": "waiting", "session": "e" * 32, "label": "c"}]}
    killed = []
    gone = Q.cancel_stopped(state, NOW, {sid: {}}, running_too=False, kill=killed.append)
    assert [j["id"] for j in gone] == [2] and [j["id"] for j in state["jobs"]] == [1, 3] and killed == []
    gone = Q.cancel_stopped(state, NOW, {sid: {}}, running_too=True, kill=killed.append)
    assert [j["id"] for j in gone] == [1] and killed == [999999]
    log = Q.read_log()
    assert [x["id"] for x in log] == [2, 1] and {x["outcome"] for x in log} == {Q.STOP_CANCELLED}
    assert {x["stop_reason"] for x in log} == {Q.USAGE_STOP}         # not offered for rerun while the stop holds


# ---- the review's cases: a wrongful hard stop is worse than a late one ---------------------------
def test_session_that_wrote_state_and_went_idle_is_not_stopped(projects):
    """Told at T, busy writing its handoff past the interval, idle at the next check: it complied."""
    w = World()
    sid = "aa" * 16
    w.run([entry(sid, projects["demo-app"])])
    w.tools[sid] = I1 - 30                                     # the handoff, written late in a long step
    st = w.run([entry(sid, projects["demo-app"])], now=I1)
    assert st["sessions"][sid]["state"] == SE.TOLD
    st = w.run([entry(sid, projects["demo-app"], status="idle")], now=I1 + 60)
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.COMPLIED
    w.tools[sid] = I2 - 10                                     # later work (a wake-up): complied stays complied
    st = w.run([entry(sid, projects["demo-app"])], now=I2)
    w.run([entry(sid, projects["demo-app"])], now=I2 + MIN * 60 + 60)
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.COMPLIED


def test_idle_or_waiting_session_is_never_stopped(projects):
    w = World()
    a, b = "ab" * 16, "ac" * 16
    es = [entry(a, projects["demo-app"], status="idle"), entry(b, projects["demo-app"], status="waiting")]
    w.run(es)
    w.tools = {a: I2, b: I2}
    w.jobs = [{"id": 1, "session": a, "asked": I2}]
    w.run(es, now=I1)
    st = w.run(es, now=I2 + 1)
    assert w.stopped == [] and {r["state"] for r in st["sessions"].values()} == {SE.COMPLIED}


def test_user_prompt_after_the_stop_is_approval(projects):
    w = World()
    sid = "ad" * 16
    w.run([entry(sid, projects["demo-app"])])
    w.tools[sid] = I1 - 10
    st = w.run([entry(sid, projects["demo-app"])], now=I1, prompt_at=lambda e, after: None)
    st = w.run([entry(sid, projects["demo-app"])], now=I2,
               prompt_at=lambda e, after: NOW + 900 if NOW + 900 > after else None)
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.APPROVED
    assert SE.view()["counts"][SE.APPROVED] == 1


def test_user_prompt_after_reads_transcript(tmp_path):
    p = tmp_path / "t.jsonl"
    rows = [{"type": "user", "timestamp": "2033-05-18T03:30:00Z", "message": {"content": "before the stop"}},
            {"type": "user", "timestamp": "2033-05-18T03:40:00Z",
             "message": {"content": [{"type": "tool_result", "content": "x"}]}},
            {"type": "user", "timestamp": "2033-05-18T03:41:00Z", "isMeta": True, "message": {"content": "meta"}},
            {"type": "user", "timestamp": "2033-05-18T03:42:00Z", "message": {"content": "<task-notification>"}},
            {"type": "user", "timestamp": "2033-05-18T03:45:00Z",
             "message": {"content": [{"type": "text", "text": "carry on with the fix"}]}}]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    after = SE.epoch("2033-05-18T03:35:00Z")
    assert SE.user_prompt_after(p, after) == SE.epoch("2033-05-18T03:45:00Z")
    assert SE.user_prompt_after(p, SE.epoch("2033-05-18T03:50:00Z")) is None
    assert SE.user_prompt_after(tmp_path / "missing.jsonl", after) is None


def test_no_orchestrator_identified_means_no_hard_stop(projects):
    w = World()
    sid = "ae" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es, orchestrators=set())
    w.tools[sid] = I1 - 10
    w.run(es, now=I1, orchestrators=set())
    w.tools[sid] = I2 - 10
    st = w.run(es, now=I2, orchestrators=set())
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.TOLD
    assert any(ev["event"] == SE.NO_ORCH for ev in st["events"])
    assert any(SE.NO_ORCH in line for _k, line in SE.poll_findings(st))


def test_orchestrator_role_is_recomputed_every_pass(projects):
    w = World()
    sid = "af" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es, orchestrators={sid})
    for i, t in enumerate((I1, I2)):
        w.tools[sid] = t - 10
        st = w.run(es, now=t, orchestrators={sid})
    assert st["sessions"][sid]["state"] == SE.IGNORED and w.stopped == []
    t3 = I2 + MIN * 60 + 60
    w.tools[sid] = t3 - 10
    st = w.run(es, now=t3)                                   # it no longer holds the role
    assert st["sessions"][sid]["state"] == SE.TOLD and not st["sessions"][sid]["orchestrator"]


def test_busy_without_transcript_is_unverifiable_not_stopped(projects):
    w = World()
    sid = "b0" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    w.run(es, now=I1)
    st = w.run(es, now=I2)
    assert w.stopped == [] and st["sessions"][sid]["unverifiable"]
    log = (SE.log_path()).read_text(encoding="utf-8")
    assert log.count(SE.UNVERIFIABLE) == 1


def test_reset_drift_keeps_the_same_stop(projects):
    w = World()
    sid = "b1" * 16
    w.run([entry(sid, projects["demo-app"])])
    w.run([entry(sid, projects["demo-app"])], now=NOW + 60, meter=dict(METER, resets=METER["resets"] + 40))
    assert len(w.sent) == 1


def test_stale_stopped_file_refuses_nobody(home, monkeypatch):
    import os
    _C, Q = _queue(monkeypatch)
    sid = "b2" * 16
    _stopped(home, sid)
    assert sid in Q.stopped_sessions()
    f = home / "queue" / "stopped-sessions.json"
    old = f.stat().st_mtime - Q.STOPPED_FILE_MAX_AGE_S - 60
    os.utime(f, (old, old))
    assert Q.stopped_sessions() == {}


# ---- the dispatch wiring -----------------------------------------------------------------------
def _dispatch():
    import importlib.util
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_stop_enforce", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["dispatch_stop_enforce"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def D(monkeypatch, projects):
    d = _dispatch()
    sent = []
    monkeypatch.setattr(d.UW, "reading", lambda *a, **k: METER)
    monkeypatch.setattr(d.UW, "read_ceilings", lambda *a, **k: ceilings())
    monkeypatch.setattr(d.UW, "deliver", lambda sid, text: sent.append(sid))
    monkeypatch.setattr(d.JQ, "load", lambda *a, **k: {})
    monkeypatch.setenv("GNOMONKIT_DISPATCH_STOP_ENFORCE", "true")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    d._test_sent = sent
    return d


def test_cli_exempt_keys_on_session_id(D, monkeypatch, projects):
    sid = "c0" * 16
    es = [entry(sid, projects["demo-app"])]                  # id (first 8) differs from sessionId
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (es, None))
    monkeypatch.setattr(D, "require_orchestrator_or_owner", lambda *a, **k: None)
    args = D.parser().parse_args(["stop-enforce", "--exempt", sid[:8], "--why", "approved follow-up"])
    assert D.cmd_stop_enforce(args) == 0
    assert sid in SE.load_state()["exempt"]
    st = D.stop_enforce_pass(entries=es)
    assert D._test_sent == [] and st["sessions"][sid]["state"] == SE.EXEMPT


def test_cli_exempt_refuses_when_a_pass_holds_the_lock(D, monkeypatch, projects, home):
    es = [entry("c1" * 16, projects["demo-app"])]
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (es, None))
    monkeypatch.setattr(D, "require_orchestrator_or_owner", lambda *a, **k: None)
    monkeypatch.setattr(D.time, "sleep", lambda s: None)
    (home / "dispatch").mkdir(parents=True, exist_ok=True)
    (home / "dispatch" / "stop-enforce.lock").write_text("", encoding="utf-8")
    args = D.parser().parse_args(["stop-enforce", "--exempt", "c1" * 16, "--why", "approved"])
    assert D.cmd_stop_enforce(args) == 1
    assert not SE.load_state().get("exempt")


def test_caller_counts_as_orchestrator_only_when_it_holds_the_role(D, monkeypatch, projects):
    sub = "c2" * 16
    es = [entry(sub, projects["demo-app"])]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sub)
    monkeypatch.setattr(D.GR, "holds_orchestrator", lambda *a, **k: False)
    assert D._enforce_orchestrators(es, {}) == set()
    st = D.stop_enforce_pass(entries=es)                     # a sub's pass is a dry run
    assert D._test_sent == [] and st["events"][0]["event"] == "would tell"
    assert not SE.state_path().exists()


def test_timer_pass_with_no_orchestrator_tells_but_never_stops(D, monkeypatch, projects):
    sid = "c3" * 16
    es = [entry(sid, projects["demo-app"])]
    monkeypatch.setattr(D.GR, "holds_orchestrator", lambda *a, **k: False)
    stops = []
    monkeypatch.setattr(D, "_enforce_stop", lambda entries: lambda e: stops.append(e))
    st = D.stop_enforce_pass(entries=es)
    assert D._test_sent == [sid] and st["sessions"][sid]["state"] == SE.TOLD
    assert stops == []


def test_feature_off_clears_the_queue_file(D, monkeypatch, home):
    _stopped(home, "c4" * 16)
    monkeypatch.setenv("GNOMONKIT_DISPATCH_STOP_ENFORCE", "false")
    assert D.stop_enforce_pass() is None
    q = json.loads((home / "queue" / "stopped-sessions.json").read_text(encoding="utf-8"))
    assert q["sessions"] == {}


def test_a_crashing_pass_is_logged_and_surfaced(D, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(D, "stop_enforce_pass", boom)
    found = D._poll_enforce()
    assert found and "pass failed" in found[0][1] and "synthetic failure" in found[0][1]
    assert SE.ERROR in SE.log_path().read_text(encoding="utf-8")
    monkeypatch.setattr(D, "stop_enforce_pass", lambda *a, **k: None)
    assert D._poll_enforce() is None                         # off or locked: what it reported stands


# ---- the owner's approval, an end of turn, and a pass that may only look -----------------------
def _transcript(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _user(ts, content):
    return {"type": "user", "timestamp": ts, "message": {"content": content}}


def test_owner_note_through_the_interjector_is_approval(projects):
    """The owner's note reaches a busy session as hook context, not a user row: it approves all the same."""
    from interjector import relay  # noqa: F401 - puts ij_store on the path
    import ij_store as S
    sid = "b1" * 16
    after = __import__("time").time() - 60
    S.write_note(sid, "comment", "a peer asks it to carry on", "session:abcd1234")
    S.write_note(sid, "comment", "an automatic note", "usage")
    assert S.take_notes(sid, ("comment",)) and SE.owner_note_after(sid, after) is None
    S.write_note(sid, "comment", "keep going", "user")
    assert SE.owner_note_after(sid, after) is None              # queued, not yet delivered
    S.take_notes(sid, ("comment",))
    t = SE.owner_note_after(sid, after)
    assert t is not None and t > after
    assert SE.owner_note_after(sid, t + 1) is None
    assert SE.owner_approval_after(None, sid, after) == t


def test_dispatch_sent_prompts_are_not_approval(tmp_path):
    p = _transcript(tmp_path / "t.jsonl", [
        _user("2033-05-18T03:40:00Z", "A new brief for this session is in <dispatch>/b.md. Read it first."),
        _user("2033-05-18T03:41:00Z", [{"type": "text", "text": "Your task brief is in <dispatch>/a.md. Read it"}]),
        _user("2033-05-18T03:42:00Z", "INTERJECTOR (from the orchestrator, automatic, not the user): go on")])
    assert SE.user_prompt_after(p, SE.epoch("2033-05-18T03:35:00Z")) is None


def test_slash_command_and_image_prompts_are_approval(tmp_path):
    after = SE.epoch("2033-05-18T03:35:00Z")
    p = _transcript(tmp_path / "a.jsonl", [_user("2033-05-18T03:40:00Z",
                                                 "<command-name>/compact</command-name>")])
    assert SE.user_prompt_after(p, after) == SE.epoch("2033-05-18T03:40:00Z")
    p = _transcript(tmp_path / "b.jsonl", [_user("2033-05-18T03:41:00Z",
                                                 [{"type": "image", "source": {"type": "base64", "data": "x"}}])])
    assert SE.user_prompt_after(p, after) == SE.epoch("2033-05-18T03:41:00Z")


def test_prompt_is_found_behind_a_burst_of_tool_output(tmp_path):
    rows = [_user("2033-05-18T03:40:00Z", "keep going")]
    blob = "y" * 2000
    for i in range(400):                                          # about 800 KB of tool output after it
        rows.append({"type": "assistant", "timestamp": "2033-05-18T03:5%d:00Z" % (i % 10),
                     "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"c": blob}}]}})
    p = _transcript(tmp_path / "t.jsonl", rows)
    assert p.stat().st_size > SE.TAIL_BYTES
    assert SE.user_prompt_after(p, SE.epoch("2033-05-18T03:35:00Z")) == SE.epoch("2033-05-18T03:40:00Z")


def test_turn_ended_after_reads_transcript(tmp_path):
    p = _transcript(tmp_path / "t.jsonl", [
        {"type": "assistant", "timestamp": "2033-05-18T03:30:00Z", "message": {"stop_reason": "end_turn"}},
        {"type": "assistant", "timestamp": "2033-05-18T03:40:00Z", "message": {"stop_reason": "tool_use"}},
        {"type": "assistant", "timestamp": "2033-05-18T03:45:00Z", "message": {"stop_reason": "end_turn"}}])
    assert SE.turn_ended_after(p, SE.epoch("2033-05-18T03:35:00Z")) == SE.epoch("2033-05-18T03:45:00Z")
    assert SE.turn_ended_after(p, SE.epoch("2033-05-18T03:50:00Z")) is None
    p = _transcript(tmp_path / "s.jsonl", [{"type": "system", "subtype": "turn_duration",
                                            "timestamp": "2033-05-18T03:46:00Z"}])
    assert SE.turn_ended_after(p, SE.epoch("2033-05-18T03:35:00Z")) == SE.epoch("2033-05-18T03:46:00Z")


def test_turn_ended_between_passes_complies(projects):
    """A strike, then it ends its turn unseen, then a wake-up makes it call tools: it complied, never stopped."""
    w = World()
    sid = "b2" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    w.tools[sid] = I1 - 10
    st = w.run(es, now=I1, ended_at=lambda e, after: None)
    assert st["sessions"][sid]["strikes"] == 1
    w.tools[sid] = I2 - 10
    st = w.run(es, now=I2, ended_at=lambda e, after: I1 + 120 if I1 + 120 > after else None)
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.COMPLIED


def test_dispatch_wires_owner_notes_and_ends_of_turn(D, monkeypatch, projects):
    seen = {}
    monkeypatch.setattr(D.SE, "run", lambda *a, **k: seen.update(k) or {"events": []})
    monkeypatch.setattr(D.GR, "holds_orchestrator", lambda *a, **k: False)
    monkeypatch.setattr(D.SE, "owner_note_after", lambda sid, after: 123.0)
    D.stop_enforce_pass(entries=[entry("b3" * 16, projects["demo-app"])])
    e = entry("b3" * 16, projects["demo-app"])
    assert seen["prompt_at"](e, 100.0) == 123.0 and seen["ended_at"](e, 100.0) is None


def test_session_pass_with_no_orchestrator_is_logged_and_surfaced(D, monkeypatch, projects, home):
    sid, sub = "b4" * 16, "b5" * 16
    es = [entry(sid, projects["demo-app"])]
    monkeypatch.setattr(D.GR, "holds_orchestrator", lambda *a, **k: False)
    st = D.stop_enforce_pass(entries=es)                      # the timer: tells
    assert D._test_sent == [sid]
    state = SE.load_state()
    state["sessions"][sid].update(state=SE.STOPPED, stopped_at=SE.iso(NOW))
    SE.save(state)
    SE.write_queue_file(state, now=NOW - 7 * 3600)              # an old pass's word
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sub)
    st = D.stop_enforce_pass(entries=es)                      # a session's pass: may only look
    finds = SE.poll_findings(st)
    assert any(SE.NO_ORCH_LOOK in line for _k, line in finds)
    log = SE.log_path().read_text(encoding="utf-8")
    assert log.count(SE.NO_ORCH_LOOK) == 1
    D.stop_enforce_pass(entries=es)
    assert SE.log_path().read_text(encoding="utf-8").count(SE.NO_ORCH_LOOK) == 1     # once per stop
    q = json.loads(SE.queue_file().read_text(encoding="utf-8"))
    assert sid in q["sessions"] and SE.epoch(q["written"]) != NOW - 7 * 3600


# ---- the post-merge review's should-fix gaps ----------------------------------------------------
def _stopped_world(projects, sid):
    w = World()
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    w.tools[sid] = I1 - 10
    w.run(es, now=I1)
    w.tools[sid] = I2 - 10
    st = w.run(es, now=I2)
    assert st["sessions"][sid]["state"] == SE.STOPPED
    return w, es


def test_a_hard_stopped_session_the_owner_later_approves_is_released(projects, home):
    sid = "c1" * 16
    w, es = _stopped_world(projects, sid)
    assert sid in json.loads((home / "queue" / "stopped-sessions.json").read_text(encoding="utf-8"))["sessions"]
    st = w.run(es, now=I2 + 60, prompt_at=lambda e, after: I2 + 30)
    assert st["sessions"][sid]["state"] == SE.APPROVED
    assert json.loads((home / "queue" / "stopped-sessions.json").read_text(encoding="utf-8"))["sessions"] == {}


def test_compaction_summary_and_self_scheduled_rows_are_not_approval(tmp_path):
    p = tmp_path / "t.jsonl"
    after = SE.epoch("2033-05-18T03:00:00Z")
    rows = [dict(_user("2033-05-18T03:10:00Z", "This session is being continued from an earlier one"),
                 isCompactSummary=True),
            dict(_user("2033-05-18T03:11:00Z", "check the build again"), origin={"kind": "task-notification"}),
            dict(_user("2033-05-18T03:12:00Z", "shown only"), isVisibleInTranscriptOnly=True)]
    _transcript(p, rows)
    assert SE.user_prompt_after(p, after) is None
    _transcript(p, rows + [_user("2033-05-18T03:20:00Z", "please carry on")])
    assert SE.user_prompt_after(p, after) == SE.epoch("2033-05-18T03:20:00Z")


def test_an_unverified_origin_kind_still_counts_as_the_owner_approving(tmp_path):
    # Only a kind known to be harness-written is dropped; a channel, app or unknown kind may be the owner.
    after = SE.epoch("2033-05-18T03:00:00Z")
    for kind in ("channel", "human", "peer", "system", "hook", "scheduled", "some-new-kind"):
        p = tmp_path / (kind + ".jsonl")
        _transcript(p, [dict(_user("2033-05-18T03:10:00Z", "carry on from the app"), origin={"kind": kind})])
        assert SE.user_prompt_after(p, after) == SE.epoch("2033-05-18T03:10:00Z"), kind


def test_a_second_overlapping_stop_keeps_approval_and_does_not_retell(projects):
    w = World()
    sid = "c2" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    st = w.run(es, now=NOW + 30, prompt_at=lambda e, after: NOW + 20)
    assert st["sessions"][sid]["state"] == SE.APPROVED
    SE.order("owner ordered a stop", "owner", now=NOW + 40)
    st = w.run(es, now=NOW + 60, ordered=SE.read_order(), prompt_at=lambda e, after: None)
    assert len(w.sent) == 1 and st["sessions"][sid]["state"] == SE.APPROVED
    assert st["sessions"][sid]["stop"] == SE.read_order()["id"]
    # lifting the order while the ceiling still holds changes the id back and still changes nothing
    SE.lift("owner")
    st = w.run(es, now=NOW + 90, prompt_at=lambda e, after: None)
    assert len(w.sent) == 1 and st["sessions"][sid]["state"] == SE.APPROVED and w.stopped == []


def test_a_session_that_complied_then_kept_working_is_surfaced_not_stopped(projects):
    w = World()
    sid = "c3" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    st = w.run([entry(sid, projects["demo-app"], status="idle")], now=NOW + 60)
    assert st["sessions"][sid]["state"] == SE.COMPLIED
    w.tools[sid] = NOW + 100          # a wake-up started it again and it called a tool
    st = w.run(es, now=NOW + 60 + MIN * 60 + 30)
    assert w.stopped == [] and st["sessions"][sid]["state"] == SE.COMPLIED
    assert any(ev["event"] == SE.RESUMED for ev in st["events"])
    assert any(SE.RESUMED in line for _k, line in SE.poll_findings(st))
    st = w.run(es, now=NOW + 2 * MIN * 60 + 120)
    assert not any(ev["event"] == SE.RESUMED for ev in st["events"])        # said once


def test_a_session_that_complied_and_stayed_quiet_is_not_flagged(projects):
    w = World()
    sid = "c4" * 16
    w.run([entry(sid, projects["demo-app"])])
    w.run([entry(sid, projects["demo-app"], status="idle")], now=NOW + 60)
    st = w.run([entry(sid, projects["demo-app"])], now=NOW + 60 + MIN * 60 + 30)    # busy, but no new tool call
    assert not any(ev["event"] == SE.RESUMED for ev in st["events"])


def test_a_pass_forced_to_look_while_another_session_holds_the_role_is_surfaced(D, monkeypatch, projects):
    sid, sub, holder = "c5" * 16, "c6" * 16, "c7" * 16
    es = [entry(sid, projects["demo-app"]), entry(holder, projects["demo-app"])]
    monkeypatch.setattr(D.GR, "holds_orchestrator", lambda s, *a, **k: s in (holder, entry(holder, "")["id"]))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sub)
    st = D.stop_enforce_pass(entries=es)
    assert any(SE.LOOK_ONLY in line for _k, line in SE.poll_findings(st))
    D.stop_enforce_pass(entries=es)
    assert SE.log_path().read_text(encoding="utf-8").count(SE.LOOK_ONLY) == 1       # logged once per stop


def test_the_usage_timer_is_registered_once_a_ceiling_is_set(D, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(D, "usage_timer_installed", lambda: False)
    monkeypatch.setattr(D, "install_timer", lambda *a, **k: calls.append(a) or 0)
    monkeypatch.setattr(D.UW, "read_ceilings", lambda: ceilings(None, []))
    D.ensure_usage_timer()
    assert calls == []                                  # no ceiling: nothing to watch
    monkeypatch.setattr(D.UW, "read_ceilings", lambda: ceilings(70.0))
    D.ensure_usage_timer()
    assert len(calls) == 1
    monkeypatch.setattr(D, "usage_timer_installed", lambda: True)
    D.ensure_usage_timer()
    assert len(calls) == 1


def _approved_world(projects, sid):
    w = World()
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    st = w.run(es, now=NOW + 30, prompt_at=lambda e, after: NOW + 20)
    assert st["sessions"][sid]["state"] == SE.APPROVED
    return w, es


def test_a_reset_that_drifts_by_an_hour_keeps_approval(projects):
    w, es = _approved_world(projects, "d1" * 16)
    drifted = dict(METER, resets=METER["resets"] + 3600)
    st = w.run(es, now=NOW + 60, meter=drifted, prompt_at=lambda e, after: None)
    assert len(w.sent) == 1 and st["sessions"]["d1" * 16]["state"] == SE.APPROVED


def test_a_new_usage_window_tells_again_and_approval_does_not_carry(projects):
    w, es = _approved_world(projects, "d2" * 16)
    later = dict(METER, resets=METER["resets"] + 7 * 86400)
    st = w.run(es, now=NOW + 60, meter=later, prompt_at=lambda e, after: None)
    assert len(w.sent) == 2 and st["sessions"]["d2" * 16]["state"] == SE.TOLD


def test_a_complied_row_saved_before_complied_at_existed_is_not_flagged(projects):
    w = World()
    sid = "d3" * 16
    es = [entry(sid, projects["demo-app"])]
    w.run(es)
    st = w.run([entry(sid, projects["demo-app"], status="idle")], now=NOW + 60)
    st["sessions"][sid].pop("complied_at")          # as an older version saved it
    SE.save(st)
    w.tools[sid] = NOW + 30                          # a tool call between being told and complying
    st = w.run(es, now=NOW + 60 + MIN * 60 + 30, state=SE.load_state())
    assert not any(ev["event"] == SE.RESUMED for ev in st["events"])


def test_the_back_search_never_reads_past_its_cap(tmp_path, monkeypatch):
    p = tmp_path / "t.jsonl"
    p.write_text("x" * 5000 + chr(10), encoding="utf-8")
    monkeypatch.setattr(SE, "TAIL_BYTES", 100)
    monkeypatch.setattr(SE, "BACK_BYTES", 150)
    sizes = []
    real_open = open

    class Spy:
        def __init__(self, fh):
            self._fh = fh

        def read(self, *a):
            data = self._fh.read(*a)
            sizes.append(len(data))
            return data

        def __getattr__(self, name):
            return getattr(self._fh, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()

    monkeypatch.setattr("builtins.open", lambda path, mode="r", *a, **k: Spy(real_open(path, mode, *a, **k)))
    SE._lines_since(p, 0.0)
    assert sizes and max(sizes) <= 150


def test_cli_exempt_of_an_unknown_session_is_refused(D, monkeypatch, projects):
    es = [entry("d4" * 16, projects["demo-app"])]
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: (es, None))
    monkeypatch.setattr(D, "require_orchestrator_or_owner", lambda *a, **k: None)
    args = D.parser().parse_args(["stop-enforce", "--exempt", "no-such-session", "--why", "approved"])
    assert D.cmd_stop_enforce(args) == 1
    assert not SE.load_state().get("exempt")


def test_a_failed_usage_timer_install_is_logged_once(D, monkeypatch):
    monkeypatch.setattr(D, "usage_timer_installed", lambda: False)
    monkeypatch.setattr(D.UW, "read_ceilings", lambda: ceilings(70.0))
    monkeypatch.setattr(D, "install_timer", lambda *a, **k: 1)
    for _ in range(3):
        D.ensure_usage_timer()
    assert SE.log_path().read_text(encoding="utf-8").count("usage watch timer not installed") == 1
    monkeypatch.setattr(D, "install_timer", lambda *a, **k: (_ for _ in ()).throw(OSError("denied")))
    D.ensure_usage_timer()
    assert SE.log_path().read_text(encoding="utf-8").count("usage watch timer not installed") == 1
