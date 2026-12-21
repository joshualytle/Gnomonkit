"""The poll wakes the orchestrator only for findings that need a decision.

Each finding has a class (decide, route, bookkeeping, info); the tick settles bookkeeping and info itself, gives route
findings to a cheaper handler when one is set, and wakes for the rest. The tests count what wakes and what does not.

Synthetic data only: invented projects, sessions, work-log lines, owner asks and reports; every program is a stub.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import digest as DG  # noqa: E402
from interjector import poll as TK  # noqa: E402
from interjector import routine as RT  # noqa: E402
from test_scripted_orchestration import NOW, Recorder, home  # noqa: E402,F401  (home is a fixture)

OWN = ["hub-repo"]


class Mover:
    def __init__(self, refuse=()):
        self.moves, self.refuse = [], set(refuse)

    def __call__(self, project, line_id, by, note):
        if line_id in self.refuse:
            return "core could not move it"
        self.moves.append((project, line_id, by))
        return None


def orch_key(project, lid, check="2026-01-05T10:00", day="2026-01-05"):
    return f"orchlog:{project}:{lid}:{check}:{day}"


def test_every_finding_has_one_of_the_classes():
    own = {"hub-repo"}
    table = {
        "journal:silent:abcd1234:d": "bookkeeping", "queue-stopped:7": "bookkeeping",
        "keep:sub-idle:sess-1": "bookkeeping",
        "reconcile|demo|local-branch|feat/x": "info", "closeout:app:3": "info",
        "health|budget-near|demo:main": "info", "health|over-budget|demo:main": "decide",
        "owner:acme/widgets#4": "route",
        "reconcile|demo|pr-green|12": "unsure", "digest:urgent:r1": "decide", "resume-refused:abc": "decide",
        orch_key("other-repo", "L1"): "info",
    }
    for key, want in table.items():
        assert RT.classify(key, own) == want, key
        assert want in RT.CLASSES
    assert RT.classify(orch_key("hub-repo", "L2"), own, ball="the user") == "bookkeeping"
    assert RT.classify(orch_key("hub-repo", "L2"), own, ball="me") == "decide"
    assert RT.classify(orch_key("hub-repo", "L2"), own, ball="hub-repo:main-v3", me="hub-repo:main-v3") == "decide"
    assert RT.classify(orch_key("hub-repo", "L2"), own, ball="the user", moved=True) == "info"     # #984
    assert RT.classify(orch_key("hub-repo", "L2"), own) == "decide"            # ball not known: as before
    assert RT.classify(orch_key("hub-repo", "L2"), None, ball="nobody") == "decide"   # own project not known


def test_a_work_log_line_waiting_on_someone_else_is_moved_once_then_stays_in_the_digest():
    rec, move = Recorder(), Mover()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=OWN, move=move, me="hub-repo:main-v3")
    st.balls = {("hub-repo", "L1"): "the user", ("hub-repo", "L2"): "me", ("hub-repo", "L3"): "nobody",
                ("hub-repo", "L4"): "hub-repo:main-v3"}
    rows = [(orch_key("hub-repo", lid), f"work log: hub-repo {lid} is past its check") for lid in ("L1", "L2", "L3", "L4")]
    settled, wake = st.settle(rows)
    assert [m[1] for m in move.moves] == ["L1", "L3"] and all(m[2] == RT.ORCH_MOVE_BY for m in move.moves)
    assert sorted(k for k, _ in wake) == [orch_key("hub-repo", "L2"), orch_key("hub-repo", "L4")]
    assert {r["class"] for r in settled} == {"bookkeeping"} and len(rec.logged) == 2
    # past its moved check: a new key (new check time); not moved twice, and it is info now: the poll's gate keeps it
    # in the digest and the log's overdue list instead of waking (#984)
    again = [(orch_key("hub-repo", "L1", check="2026-01-05T14:00"), "work log: hub-repo L1 is past its check")]
    settled, wake = st.settle(again)
    assert settled == [] and len(wake) == 1 and len(move.moves) == 2
    assert RT.final_class(again[0][0], st.classify(again[0][0])) == "info"


def test_a_move_that_fails_wakes(home):
    rec = Recorder()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=OWN, move=Mover(refuse={"L1"}))
    st.balls = {("hub-repo", "L1"): "the user"}
    settled, wake = st.settle([(orch_key("hub-repo", "L1"), "work log: hub-repo L1")])
    assert settled == [] and len(wake) == 1


def test_the_moved_record_survives_a_new_poll_and_ages_out(home):
    RT.save_moved({"hub-repo:L1": NOW})
    assert RT.load_moved(NOW + 60) == {"hub-repo:L1": NOW}
    assert RT.load_moved(NOW + RT.MOVED_KEEP_S + 1) == {}
    rec = Recorder()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=OWN, move=Mover(), moved=RT.load_moved(NOW + 60))
    st.balls = {("hub-repo", "L1"): "the user"}
    settled, wake = st.settle([(orch_key("hub-repo", "L1"), "work log: hub-repo L1")])
    assert settled == [] and len(wake) == 1                              # moved by an earlier poll: wakes


def test_health_notes_about_sessions_that_hand_off_alone_go_to_the_digest():
    rec = Recorder()
    st = RT.Settler(rec.send, rec.rerun, rec.log)
    rows = real_health_rows()
    settled, wake = st.settle(rows)
    assert [r["key"] for r in settled] == [rows[0][0]] and settled[0]["class"] == "info"
    assert [k for k, _ in wake] == [rows[1][0]]


def test_route_findings_wake_without_a_handler_and_not_when_it_takes_them():
    rec = Recorder()
    rows = [("owner:acme/widgets#4", "owner queue: acme/widgets#4 sign in"),
            ("owner:acme/widgets#5", "owner queue: acme/widgets#5 pick a name")]
    settled, wake = RT.Settler(rec.send, rec.rerun, rec.log).settle(rows)
    assert settled == [] and len(wake) == 2
    seen = []

    def handler(given):
        seen.extend(given)
        return ["owner:acme/widgets#4"]                                # it took one; the other still wakes
    settled, wake = RT.Settler(rec.send, rec.rerun, rec.log, route=handler).settle(rows)
    assert len(seen) == 2 and [r["key"] for r in settled] == ["owner:acme/widgets#4"]
    assert settled[0]["class"] == "route" and [k for k, _ in wake] == ["owner:acme/widgets#5"]
    settled, wake = RT.Settler(rec.send, rec.rerun, rec.log, route=lambda r: 1 / 0).settle(rows)
    assert settled == [] and len(wake) == 2                              # a broken handler: they wake


def test_an_owner_ask_already_on_the_owner_page_is_not_a_finding(home):
    asks = [{"ref": "acme/widgets#4", "title": "sign in", "sessions": ["widgets:main"], "last_asked": NOW},
            {"ref": "acme/widgets#5", "title": "pick a name", "sessions": ["widgets:main"], "last_asked": NOW}]
    state = {"owner_baseline": True, "owner_complete_at": NOW - 100}
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: asks, clock=lambda: NOW,
                on_page=lambda: {("acme/widgets#4", "acme/widgets#4 sign in")})
    lines = t.poll(state)
    assert len(lines) == 1 and "acme/widgets#5" in lines[0]
    t2 = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: asks, clock=lambda: NOW,
                 on_page=lambda: None)                                 # page unreadable: both are news, as before
    assert len(t2.poll({"owner_baseline": True, "owner_complete_at": NOW - 100})) == 2


def test_an_urgent_report_already_sent_as_a_message_is_not_a_wake(home):
    DG.add("cannot push: protected branch", "sub:demo/y", "demo-repo", level="blocked", now=NOW, messaged=True)
    DG.add("needs a sign-in", "sub:demo/z", "demo-repo", level="needs-owner", now=NOW)    # the message failed
    assert len(DG.poll_findings(NOW, 0)) == 2                                # both wake: a queued note is no proof


def test_the_digest_stays_on_one_screen(home):
    for i in range(25):
        DG.add(f"[bookkeeping] queue: #{i} stopped -> put job #{i} back in line", "tick (settled by script)", now=NOW + i)
    DG.add("PR 12 merged", "sub:demo/x", "demo-repo", now=NOW + 30)
    text = DG.text(DG.unread()).splitlines()
    assert len(text) <= 2 + DG.TICK_SHOWN + 1
    assert "19 older line(s)" in text[1] and "19 bookkeeping" in text[1]
    assert any("PR 12 merged" in ln for ln in text) and any("#24" in ln for ln in text)


def test_a_mixed_poll_wakes_only_for_decisions(home):
    """A poll's worth of synthetic findings: count what wakes and what is settled."""
    rec, move = Recorder(), Mover()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=OWN, move=move)
    st.balls = {("hub-repo", "L1"): "the user", ("hub-repo", "L2"): "me"}
    rows = [("journal:silent:abcd1234:d", "journal reminder"), ("queue-stopped:7", "queue: #7 stopped"),
            ("keep:sub-idle:sess-1", "sub idle"), ("reconcile|demo|worktree|wt-1", "close-out worktree"),
            ("closeout:app:2", "app entries"), (real_health_rows()[0][0], "near budget"),
            (orch_key("other-repo", "L9"), "other project's line"), (orch_key("hub-repo", "L1"), "waits on the user"),
            (orch_key("hub-repo", "L2"), "the orchestrator's own"), ("owner:acme/widgets#6", "new owner ask"),
            (real_health_rows()[1][0], "past budget"), ("reconcile|demo|pr-green|12", "green PR")]
    settled, wake = st.settle(rows)
    counts = RT.counts(wake, settled, set(OWN))
    assert len(settled) == 8 and len(wake) == 4
    assert counts == {"bookkeeping": 4, "info": 4, "route": 1, "decide": 2, "unsure": 1}
    assert {k for k, _ in wake} == {orch_key("hub-repo", "L2"), "owner:acme/widgets#6", real_health_rows()[1][0],
                                    "reconcile|demo|pr-green|12"}


def test_the_poll_gives_the_settler_each_lines_ball(home):
    rec, move = Recorder(), Mover()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=OWN, move=move)
    due = [{"project": "hub-repo", "id": "L1", "check": "2026-01-05T10:00", "what": "waits", "ball": "the user"},
           {"project": "hub-repo", "id": "L2", "check": "2026-01-05T10:00", "what": "mine", "ball": "me"}]
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], clock=lambda: NOW, settle=st,
                orchlog=lambda: due)
    lines = t.poll({})
    assert [m[1] for m in move.moves] == ["L1"] and len(lines) == 1 and "L2" in lines[0]


# ---- after review of #975: real keys, and what must still wake -------------------------------------------------
from interjector import health as HL  # noqa: E402


def real_health_rows():
    return HL.poll_findings({"findings": [{"id": "budget-near|demo:main", "text": "near its budget"},
                                          {"id": "over-budget|demo:sub", "text": "past its budget"}]})


def test_a_real_budget_near_finding_is_info_and_settled():
    rows = real_health_rows()
    keys = [k for k, _ in rows]
    assert RT.classify(keys[0]) == "info" and RT.classify(keys[1]) == "decide"
    rec = Recorder()
    settled, wake = RT.Settler(rec.send, rec.rerun, rec.log).settle(rows)
    assert [r["key"] for r in settled] == [keys[0]] and [k for k, _ in wake] == [keys[1]]


def test_an_urgent_report_wakes_even_when_it_was_messaged(home):
    DG.add("cannot push: protected branch", "sub:demo/y", "demo-repo", level="blocked", now=NOW, messaged=True)
    rows = DG.poll_findings(NOW, 0)
    assert len(rows) == 1 and RT.classify(rows[0][0]) == "decide"


def test_an_unknown_ball_wakes_instead_of_being_moved():
    rec, move = Recorder(), Mover()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=OWN, move=move)
    st.balls = {("hub-repo", "L1"): "whoever picks it up", ("hub-repo", "L2"): "the user",
                ("hub-repo", "L3"): "widgets:main-v2"}
    rows = [(orch_key("hub-repo", lid), f"line {lid}") for lid in ("L1", "L2", "L3")]
    settled, wake = st.settle(rows)
    assert [m[1] for m in move.moves] == ["L2", "L3"] and [k for k, _ in wake] == [orch_key("hub-repo", "L1")]


def test_a_second_ask_on_an_item_already_on_the_page_is_still_news(home):
    asks = [{"ref": "acme/widgets#4", "title": "sign in to the registry", "sessions": ["w:main"], "last_asked": NOW},
            {"ref": "acme/widgets#4", "title": "pick a release name", "sessions": ["w:main"], "last_asked": NOW}]
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: asks, clock=lambda: NOW,
                on_page=lambda: {("acme/widgets#4", "acme/widgets#4 sign in to the registry")})
    lines = t.poll({"owner_baseline": True, "owner_complete_at": NOW - 100})
    assert len(lines) == 1 and "pick a release name" in lines[0]


def test_the_report_is_kept_when_sending_it_raises(home, monkeypatch):
    import importlib
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
    from test_watch_wake_classes import dispatch_module
    D = dispatch_module()
    from interjector import relay
    monkeypatch.setattr(D.B, "fetch_agents", lambda *a, **k: ([], None))
    monkeypatch.setattr(D, "_orchestrator_primary", lambda entries=None: ("orch-0000", "hub:main"))
    monkeypatch.setattr(D, "caller_session", lambda: "sub-0000")

    def boom(*a, **k):
        raise RuntimeError("grant store unreadable")
    monkeypatch.setattr(relay, "send", boom)
    assert D.main(["report", "--blocked", "the branch is protected"]) == 0
    row = DG.unread()[-1]
    assert row["level"] == "blocked" and not row.get("messaged")


def test_what_must_still_wake_wakes():
    """Real key shapes from the poll's builders and checks: none of these is settled."""
    rec = Recorder()
    rows = [(TK.LOGIN + "warn|2026-01-05", "sign-in ends in 3 days"),
            (TK.TRUSTMON + "broken|demo|2026-01-05", "a project no session can start in"),
            ("resume-refused:abc12345", "a refused resume"),
            ("guard-blocks|demo", "a guard keeps refusing real work"),
            (real_health_rows()[1][0], "past budget, no handoff"),
            ("reconcile|demo|pr-green|12", "a green pull request"),
            ("digest:urgent:r1", "a session blocked on a decision"),
            ("owner:acme/widgets#9", "an owner answer to route"),
            ("something-new:x", "a kind nobody classed")]
    settled, wake = RT.Settler(rec.send, rec.rerun, rec.log).settle(rows)
    assert settled == [] and len(wake) == len(rows)
    rec2 = Recorder(refuse={"7"})                                         # a stopped job whose rerun fails
    settled, wake = RT.Settler(rec2.send, rec2.rerun, rec2.log).settle([("queue-stopped:7", "job #7 stopped")])
    assert settled == [] and len(wake) == 1
