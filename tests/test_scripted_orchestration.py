"""Scripted orchestration: the tick settles routine findings, reports wait in a digest, owner-page answers route by
script, the drain is one command, the orchestrator's brief stays small, and usage breaks down by script.

Synthetic data only: invented sessions, jobs, page sections and transcripts; every program is a stub.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "core"))

from interjector import digest as DG  # noqa: E402
from interjector import drain as DR  # noqa: E402
from interjector import ownerpage as OP  # noqa: E402
from interjector import poll as TK  # noqa: E402
from interjector import roles as R  # noqa: E402
from interjector import routine as RT  # noqa: E402
from interjector import standing as ST  # noqa: E402
from interjector import wakedigest as WD  # noqa: E402
from gnomonkit_cmds import _usage_breakdown as UB  # noqa: E402

NOW = 2_000_000.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "none.toml"))
    return tmp_path / "gk"


# ---- 1. the tick settles routine findings ------------------------------------------------------------------------
class Recorder:
    def __init__(self, refuse=()):
        self.sent, self.reruns, self.logged, self.refuse = [], [], [], set(refuse)

    def send(self, sid, text):
        if sid in self.refuse:
            return "refused by the grant"
        self.sent.append((sid, text))
        return None

    def rerun(self, job):
        if job in self.refuse:
            return "cannot be run again"
        self.reruns.append(job)
        return None

    def log(self, row):
        self.logged.append(row)


def test_each_finding_kind_is_classified():
    assert RT.kind("journal:silent:abcd1234:2026-01-02") == "remind"
    assert RT.kind("queue-stopped:7") == RT.kind("queue-lost:7") == RT.kind("queue-lease ran out:7") == "rerun"
    assert RT.kind("keep:sub-idle:sess-1") == "nudge"
    assert RT.kind("reconcile|demo-repo|local-branch|feat/x") == "digest"
    for key in ("reconcile|demo-repo|pr-green|12", "health:x", "owner:demo#3", "orchlog:demo:L1:t:d",
                "queue-wait:4", "closeout:error:x", "loginwatch|warn", "trustmon|x", "stop-enforce:x",
                "resume-refused:abc", "journal:plan-refused:demo:d", "digest:urgent:r1"):
        assert RT.kind(key) == "wake", key


def test_the_settler_acts_and_logs_and_a_failed_settle_wakes():
    rec = Recorder(refuse={"bad00000", "9"})
    st = RT.Settler(rec.send, rec.rerun, rec.log, gk="gk")
    rows = [("journal:silent:abcd1234:d", "journal: demo:sub has worked 3 h"),
            ("journal:silent:bad00000:d", "journal: refused one"),
            ("queue-stopped:7", "queue: #7 stopped"), ("queue-lost:9", "queue: #9 lost"),
            ("keep:sub-idle:sess-1", "keep working: sub idle"),
            ("reconcile|demo-repo|worktree|wt-1", "close-out: demo-repo: worktree wt-1"),
            ("health:limit", "health: a limit")]
    settled, wake = st.settle(rows)
    assert [r["key"] for r in settled] == ["journal:silent:abcd1234:d", "queue-stopped:7", "keep:sub-idle:sess-1",
                                          "reconcile|demo-repo|worktree|wt-1"]
    assert [k for k, _ in wake] == ["journal:silent:bad00000:d", "queue-lost:9", "health:limit"]
    assert rec.reruns == ["7"] and [s for s, _ in rec.sent] == ["abcd1234", "sess-1"]
    assert "gk journal start" in rec.sent[0][1] and "report" in rec.sent[1][1]
    assert len(rec.logged) == 4


def tick(**kw):
    return TK.Tick(resume=lambda: None, queue=lambda: kw.pop("snap", None), owner=lambda: [], clock=lambda: NOW, **kw)


def test_the_poll_keeps_running_when_every_finding_was_settled(home):
    snap = {"running": [], "waiting": [], "stopped": [
        {"id": 7, "label": "unit tests", "cwd": str(home.parent), "outcome": "stopped", "rc": 1, "ended": NOW, "cmd": ["x"]}]}
    rec = Recorder()
    t = TK.Tick(resume=lambda: None, queue=lambda: snap, owner=lambda: [], clock=lambda: NOW - 10,
                settle=RT.Settler(rec.send, rec.rerun, rec.log))
    state = {"since": NOW - 100}
    t.clock = lambda: NOW
    assert t.poll(state) == [] and rec.reruns == ["7"] and len(t.settled) == 1
    assert t.poll(state) == [] and rec.reruns == ["7"]                 # reported: never settled twice
    out, sleeps = [], []
    clock = [NOW]
    t.clock = lambda: clock[0]

    def sleep(s):
        sleeps.append(s)
        clock[0] += s
    rc = TK.run(t, every_s=1, heartbeat_s=3, sleep=sleep, out=out.append, load=lambda: state,
                save=lambda s: None)
    assert rc == 0 and len(sleeps) >= 1 and out and "heartbeat" in out[0]   # no WAKE for the settled job


def test_without_the_settler_the_same_finding_wakes(home):
    snap = {"stopped": [{"id": 7, "cwd": str(home.parent), "outcome": "stopped", "rc": 1, "ended": NOW, "cmd": ["x"]}]}
    t = TK.Tick(resume=lambda: None, queue=lambda: snap, owner=lambda: [], clock=lambda: NOW)
    assert any("#7" in line for line in t.poll({"since": NOW - 100}))


def test_a_settler_that_raises_leaves_every_finding_a_wake(home):
    class Broken:
        def settle(self, rows):
            raise RuntimeError("boom")
    snap = {"stopped": [{"id": 7, "cwd": str(home.parent), "outcome": "lost", "rc": 1, "ended": NOW, "cmd": ["x"]}]}
    t = TK.Tick(resume=lambda: None, queue=lambda: snap, owner=lambda: [], clock=lambda: NOW, settle=Broken())
    assert len(t.poll({"since": NOW - 100})) == 1


# ---- 2. reports go to a digest ------------------------------------------------------------------------------------
def test_reports_wait_in_the_digest_and_wake_once_per_interval(home):
    DG.add("took over from main-v1", "demo:main-v2", "demo-repo", now=NOW)
    DG.add("PR 12 merged", "sub:demo/x", "demo-repo", now=NOW)
    assert DG.poll_findings(NOW, 60) == []                              # quiet: nothing has waited an interval yet
    assert DG.poll_findings(NOW + 1800, 60) == []                       # half an interval: still quiet
    rows = DG.poll_findings(NOW + 3600, 60)
    assert len(rows) == 1 and "2 routine reports" in rows[0][1]         # fire: the oldest has waited the interval
    assert DG.poll_findings(NOW + 3660, 60)[0][0] == rows[0][0]         # same interval: the same finding
    assert DG.poll_findings(NOW + 7200, 60)[0][0] != rows[0][0]         # next interval: news again
    assert DG.poll_findings(NOW + 7200, 0) == []                        # 0: only at the next real turn
    assert DG.mark_read() == 2 and DG.unread() == [] and DG.poll_findings(NOW + 7200, 60) == []


def test_a_single_routine_report_does_not_wake_the_poll_at_once(home):
    DG.add("PR 12 merged", "sub:demo/x", "demo-repo", now=NOW)
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], clock=lambda: NOW + 120,
                digest=lambda: DG.poll_findings(NOW + 120, 60))
    assert t.poll({}) == []                                             # two minutes in: the poll keeps running
    t2 = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], clock=lambda: NOW + 3700,
                 digest=lambda: DG.poll_findings(NOW + 3700, 60))
    assert len(t2.poll({})) == 1                                        # an interval later it wakes once


def test_the_ticks_own_digest_lines_never_wake_the_poll(home):
    DG.add("journal: demo:sub has worked 3 h -> reminded the session", "tick (settled by script)", now=NOW)
    DG.add("drain: 2 items filed", "drain (script)", now=NOW)
    assert DG.poll_findings(NOW + 9 * 3600, 60) == []                   # unread for hours, still no wake
    DG.add("PR 12 merged", "sub:demo/x", "demo-repo", now=NOW)         # a session's report does
    rows = DG.poll_findings(NOW + 9 * 3600, 60)
    assert len(rows) == 1 and "1 routine report " in rows[0][1]
    assert "tick (settled by script)" in DG.text(DG.unread())          # and the script's lines are still read


def test_the_app_entry_count_is_settled_not_a_wake():
    assert RT.kind("closeout:app:1") == RT.kind("closeout:app:2") == "owner-only"
    rec = Recorder()
    st = RT.Settler(rec.send, rec.rerun, rec.log)
    settled, wake = st.settle([("closeout:app:2", "close-out: 21 Claude app entries to archive by hand")])
    assert wake == [] and len(settled) == 1 and "left for the owner" in settled[0]["done"]
    assert rec.logged and rec.logged[0]["key"] == "closeout:app:2"


def test_an_issue_done_finding_is_housekeeping_not_a_wake():
    assert RT.kind("reconcile|demo|issue-done|#12") == "digest"
    assert RT.kind("reconcile|demo|pr-green|#12") == "wake"        # a green pull request still needs a merge


def test_another_projects_work_log_line_is_left_to_its_primary():
    own = {"hub-repo"}
    assert RT.kind("orchlog:other-repo:L7:2026-12-09:2026-12-10", own) == "digest"
    assert RT.kind("orchlog:hub-repo:L7:2026-12-09:2026-12-10", own) == "wake"
    assert RT.kind("orchlog:other-repo:L7:2026-12-09:2026-12-10") == "wake"     # own project not known: as before
    rec = Recorder()
    st = RT.Settler(rec.send, rec.rerun, rec.log, own=["Hub-Repo"])
    settled, wake = st.settle([("orchlog:other-repo:L7:c:d", "work log: other-repo L7 is past its check"),
                               ("orchlog:hub-repo:L8:c:d", "work log: hub-repo L8 is past its check")])
    assert [r["key"] for r in settled] == ["orchlog:other-repo:L7:c:d"] and "own primary" in settled[0]["done"]
    assert [k for k, _ in wake] == ["orchlog:hub-repo:L8:c:d"]


def test_a_changing_app_entry_count_keeps_the_poll_running(home):
    rows = {"n": 1}
    st = RT.Settler(lambda *a: None, lambda *a: None, lambda row: DG.add(row["line"], "tick (settled by script)"))
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], clock=lambda: NOW, settle=st,
                closeout=lambda: [(f"closeout:app:{rows['n']}", f"close-out: {rows['n'] * 10} app entries")])
    t.poll({})                                                          # first sight: settled
    rows["n"] = 2
    assert t.poll({}) == []                                             # the count rose: still no wake
    rows["n"] = 3
    assert t.poll({}) == []
    assert DG.poll_findings(NOW + 5 * 3600, 60) == []                   # and the digest it wrote wakes nobody


def test_an_urgent_report_wakes_at_once_and_text_reads_well(home):
    DG.add("cannot push: the branch is protected", "sub:demo/y", "demo-repo", level="blocked", now=NOW)
    rows = DG.poll_findings(NOW, 0)
    assert len(rows) == 1 and rows[0][0].startswith("digest:urgent:") and "blocked" in rows[0][1]
    assert "[BLOCKED]" in DG.text(DG.unread())
    with pytest.raises(ValueError):
        DG.add("  ", "x")
    with pytest.raises(ValueError):
        DG.add("x", "y", level="loud")


def test_the_digest_rides_the_poll_and_a_headline_is_extra(home):
    DG.add("still throttled", "demo:main", now=NOW)
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], clock=lambda: NOW + 3600,
                digest=lambda: DG.poll_findings(NOW + 3600, 60, lambda texts: "1 report, nothing blocked"))
    lines = t.poll({})
    assert len(lines) == 1 and lines[0].startswith("digest: 1 routine report") and "nothing blocked" in lines[0]


def test_the_local_summary_headline_never_changes_the_reports():
    class Done:
        def __init__(self, out):
            self.stdout = out
    good = json.dumps({"ok": True, "model": "small", "machine": "box",
                       "answer": json.dumps({"headline": "two merged, none blocked"})})
    calls = []

    def run(argv, data, timeout):
        calls.append(argv)
        return Done(good)
    h = WD.headline(["a", "b"], [sys.executable], run=run)
    assert h.startswith("local summary, UNVERIFIED, small") and "--job" in calls[0] and "summarise" in calls[0]
    assert WD.headline(["a"], [sys.executable], run=lambda *a: Done("not json")) == ""
    assert WD.headline([], [sys.executable], run=run) == ""


# ---- 3. owner answers route by script ------------------------------------------------------------------------------
PAGE = """<html><body><h2 style="x">Group 1 of 2: Urgent, 2 items</h2>
<section id="s-release" data-ask="Yes|No"><h2>Approve the synthetic release (demo/demo-repo#12)</h2><p>Why.</p></section>
<section id="s-key" data-ask="Done"><h2>Make a test key</h2><a href="https://github.com/demo/other-repo/issues/4">Open</a></section>
<section id="s-loose" data-ask="Yes|No"><h2>Something with no item</h2></section>
</body></html>"""

SESSIONS = [{"id": "sid-asker", "name": "sub:demo/rel", "project": "demo-repo", "role": "sub", "live": True},
            {"id": "sid-demo", "name": "demo:main", "project": "demo-repo", "role": "primary", "live": True},
            {"id": "sid-other", "name": "other:main", "project": "other-repo", "role": "primary", "live": True},
            {"id": "sid-gone", "name": "other:old", "project": "other-repo", "role": "primary", "live": False}]


def test_page_items_are_read_and_removed():
    items = OP.items(PAGE)
    assert [i["id"] for i in items] == ["s-release", "s-key", "s-loose"]
    assert items[0]["ref"] == "demo/demo-repo#12" and items[0]["project"] == "demo-repo"
    assert items[1]["ref"] == "demo/other-repo#4" and items[1]["options"] == ["Done"]
    page, gone = OP.remove(PAGE, ["s-key", "nope"])
    assert gone == ["s-key"] and "s-key" not in page and "s-release" in page and "Group 1" in page


def test_an_answer_goes_to_the_asker_then_the_project_primary_then_the_orchestrator():
    items = {i["id"]: i for i in OP.items(PAGE)}
    queue = [{"ref": "demo/demo-repo#12", "sessions": ["sub:demo/rel"]}]
    assert OP.owner_of(items["s-release"], SESSIONS, queue, "sid-orch") == "sid-asker"
    assert OP.owner_of(items["s-release"], SESSIONS, [], "sid-orch") == "sid-demo"
    assert OP.owner_of(items["s-key"], SESSIONS, [], "sid-orch") == "sid-other"
    assert OP.owner_of(items["s-loose"], SESSIONS, queue, "sid-orch") == "sid-orch"
    text = OP.answer_text(items["s-release"], "Yes", "ship it friday")
    assert "Answer: Yes" in text and "Note: ship it friday" in text and "demo/demo-repo#12" in text


def test_removing_from_the_saved_page_is_atomic_and_missing_is_harmless(tmp_path):
    p = tmp_path / "index.html"
    p.write_text(PAGE, encoding="utf-8")
    assert OP.remove_from_file(p, ["s-release"]) == ["s-release"] and "s-release" not in p.read_text(encoding="utf-8")
    assert OP.remove_from_file(tmp_path / "missing.html", ["s-key"]) == []


# ---- 4. the drain is one command ----------------------------------------------------------------------------------
class Relay:
    def __init__(self):
        self.calls, self.unread = [], ["s-release"]

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[0] == "tick":
            rows = [{"op": "set", "collection": "answers", "doc_id": "s-key",
                     "data": {"section": "s-key", "verdict": "Done", "at": "2026-01-01T00:00:00Z"}}]
            return 3, json.dumps({"ok": True, "write_db": rows if "--html" in argv else [],
                                  "dashboard_unread": self.unread,
                                  "action_needed": ["write_db the 1 rows above", "add these filed owner steps to the "
                                                    "dashboard page: demo#9"]})
        if argv[0] == "merge-db":
            return 0, json.dumps({"ok": True, "merged": len(json.loads(Path(argv[1]).read_text(encoding="utf-8")))})
        return 0, json.dumps({"ok": True})


def test_the_drain_writes_routes_removes_and_republishes(tmp_path, home):
    page = tmp_path / "index.html"
    page.write_text(PAGE, encoding="utf-8")
    relay, prompts, delivered = Relay(), [], []

    def model(prompt, tools):
        prompts.append((prompt, tuple(tools)))
        if "db_list" in prompt:
            return "Done. " + json.dumps({"written": ["s-key"], "skipped": [], "errors": [],
                                          "docs": [{"id": "s-release", "data": {"section": "s-release",
                                                                                "verdict": "Yes", "note": "go"}}]})
        return json.dumps({"published": "v-2", "error": ""})

    def deliver(item, text):
        delivered.append((item["id"], text))
        return "demo:main"
    res = DR.Drain(relay, model, deliver, page, "art-1").run()
    assert res["written"] == 1 and res["merged"] == 1 and res["routed"] == [{"id": "s-release", "to": "demo:main"}]
    assert res["removed"] == ["s-release"] and res["published"] == "v-2" and res["model_runs"] == 2
    assert prompts[0][1] == DR.DATA_TOOLS and prompts[1][1] == DR.PUBLISH_TOOLS
    assert "Answer: Yes" in delivered[0][1] and "Note: go" in delivered[0][1]
    assert ["mark-synced", "s-key"] in relay.calls and ["ack", "s-release", "--by", "demo:main"] in relay.calls
    assert res["left"] == ["add these filed owner steps to the dashboard page: demo#9"]
    assert "s-release" not in page.read_text(encoding="utf-8")
    found = DR.findings(res, "2026-01-02")
    assert len(found) == 1 and found[0][0].startswith("drain:")


def test_a_drain_with_no_answers_runs_the_model_once_and_a_bad_reply_marks_nothing(tmp_path, home):
    page = tmp_path / "index.html"
    page.write_text(PAGE, encoding="utf-8")
    relay = Relay()
    relay.unread = []
    runs = []
    res = DR.Drain(relay, lambda p, t: runs.append(1) or json.dumps({"written": [], "skipped": ["s-key"],
                                                                      "docs": []}),
                   lambda i, t: None, page, "art-1").run()
    assert res["model_runs"] == 1 and res["published"] is None and len(runs) == 1
    relay2 = Relay()
    res = DR.Drain(relay2, lambda p, t: "I could not do it", lambda i, t: None, page, "art-1").run()
    assert res["errors"] and not any(c[0] == "mark-synced" for c in relay2.calls)


def test_the_dry_run_calls_no_model(tmp_path, home):
    page = tmp_path / "index.html"
    page.write_text(PAGE, encoding="utf-8")

    def model(prompt, tools):
        raise AssertionError("no model in a dry run")
    res = DR.Drain(Relay(), model, None, page, "art-1").run(dry_run=True)
    assert res["would_write"] == 1 and res["model_runs"] == 0


def test_the_model_step_is_headless_with_only_its_tools():
    argv = DR.model_argv("haiku", DR.DATA_TOOLS)
    assert argv[:3] == ["-p", "--model", "haiku"] and "--no-session-persistence" in argv
    assert argv[argv.index("--allowedTools") + 1] == ",".join(DR.DATA_TOOLS)
    assert DR.last_json('prose {"a": 1} more {"b": {"c": 2}}') == {"b": {"c": 2}}


# ---- 5. settings: hosts and models are settings, nothing hard-wired ---------------------------------------------
def test_the_settings_have_defaults_and_take_env(home, monkeypatch):
    for n in ("ROUTINE_SETTLE", "DIGEST_EVERY_MINUTES", "ROUTINE_HOST", "ROUTINE_MODEL", "DRAIN_RELAY"):
        monkeypatch.delenv("GNOMONKIT_DISPATCH_" + n, raising=False)
    assert R.setting("routine_settle") is True and R.setting("digest_every_minutes") == 0
    assert R.setting("routine_host") == "" and R.setting("routine_model") == "haiku" and R.setting("drain_relay") == ""
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROUTINE_SETTLE", "off")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_DIGEST_EVERY_MINUTES", "0")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROUTINE_HOST", "box")
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROUTINE_MODEL", "sonnet")
    assert R.setting("routine_settle") is False and R.setting("digest_every_minutes") == 0
    assert R.setting("routine_host") == "box" and R.setting("routine_model") == "sonnet"
    assert R._valid("drain_relay", ["python", "relay.py"]) == ["python", "relay.py"]
    assert R._valid("digest_every_minutes", -1) is None


# ---- 6. a small primary -------------------------------------------------------------------------------------------
BRIEF = """# Handoff

## State
Doing the thing.

## Standing orders from the owner
Never do X.
### Detail
More of it.

## Next step
Run the poll.

## Rules I keep
Short replies.
"""


def test_standing_sections_move_to_a_file_and_leave_a_pointer(home):
    body, note = ST.apply("demo-repo", BRIEF, "standing,rules", "dispatch.py")
    saved = ST.path("demo-repo").read_text(encoding="utf-8")
    assert "Never do X." in saved and "More of it." in saved and "Short replies." in saved
    assert "Never do X." not in body and "Doing the thing." in body and "Run the poll." in body
    assert "dispatch.py digest" in body and str(ST.path("demo-repo")) in body and "moved 2" in note
    body2, note2 = ST.apply("demo-repo", "# Handoff\n\n## State\nNew.\n", "standing", "dispatch.py")
    assert "kept" in note2 and str(ST.path("demo-repo")) in body2
    assert "Never do X." in ST.path("demo-repo").read_text(encoding="utf-8")      # carried over
    body3, note3 = ST.apply("fresh-repo", "## State\nx\n", "standing", "dispatch.py")
    assert note3 == "" and "small context" in body3 and "standing" not in body3.split("small context")[1]


def test_the_orchestrator_budget_falls_back_to_the_profile_default(monkeypatch):
    sys.path.insert(0, str(ROOT / "plugins" / "core" / "hooks"))
    import context_watch as CW
    monkeypatch.delenv("GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET", raising=False)
    monkeypatch.setattr(CW, "is_primary", lambda s: True)
    monkeypatch.setattr(CW, "is_orchestrating", lambda s, store=None: True)
    monkeypatch.setattr(CW, "_profile", lambda key: None)
    assert CW.orchestrator_budget("s", 250_000) == CW.ORCHESTRATOR_BUDGET == 150_000
    monkeypatch.setattr(CW, "_profile", lambda key: 0)
    assert CW.orchestrator_budget("s", 250_000) == 250_000              # 0: the ordinary budget
    monkeypatch.setenv("GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET", "90000")
    assert CW.orchestrator_budget("s", 250_000) == 90_000               # the project's setting wins
    monkeypatch.setattr(CW, "is_orchestrating", lambda s, store=None: False)
    assert CW.orchestrator_budget("s", 250_000) == 250_000              # not an orchestrator


# ---- 7. usage breakdown -------------------------------------------------------------------------------------------
def _line(**kw):
    return json.dumps(kw) + "\n"


def _assistant(mid, ts, inp=10, cr=1000, cw=50, out=20):
    return _line(type="assistant", timestamp=ts, message={"id": mid, "usage": {
        "input_tokens": inp, "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw, "output_tokens": out}})


def test_usage_breaks_down_by_project_role_and_wake_source(tmp_path):
    proj = tmp_path / "projects" / "C--work-demo-repo"
    (proj / "sid-primary" / "subagents").mkdir(parents=True)
    ts = "2030-01-01T00:00:00Z"
    with open(proj / "sid-primary.jsonl", "w", encoding="utf-8") as f:
        f.write(_line(type="user", cwd="/work/demo-repo", turnOrigin="human", message={"content": "do it"}))
        f.write(_assistant("m1", ts))
        f.write(_assistant("m1", ts))                                  # the same response twice: counted once
        f.write(_line(type="user", toolUseResult={}, message={"content": [{"type": "tool_result"}]}))
        f.write(_assistant("m2", ts))
        f.write(_line(type="user", turnOrigin="task_notification", message={
            "content": "<task-notification><summary>Background command \"Restart the scripted tick\" completed"
                       "</summary></task-notification>"}))
        f.write(_assistant("m3", ts, cr=5000))
        f.write(_line(type="user", turnOrigin="peer", isMeta=True, message={"content": "from another session"}))
        f.write(_assistant("m4", ts))
        f.write(_line(type="user", turnOrigin="task_notification", message={"content": "<summary>Agent done</summary>"}))
        f.write(_assistant("m5", ts))
        f.write(_line(type="user", turnOrigin="scheduled", isMeta=True, message={"content": "wake"}))
        f.write(_assistant("m6", ts))
        f.write(_assistant("old", "2000-01-01T00:00:00Z"))               # before the window: not counted
    with open(proj / "sid-primary" / "subagents" / "agent-a1.jsonl", "w", encoding="utf-8") as f:
        f.write(_line(type="user", cwd="/work/demo-repo.worktrees/feat-x", isSidechain=True,
                      message={"content": "subagent task"}))
        f.write(_assistant("s1", ts))
    files = UB.transcripts(str(tmp_path / "projects"), 0)
    rep = UB.view(UB.scan(files, {"sid-primary": "primary"}, "2029-01-01T00:00:00"))
    p = rep["projects"][0]
    assert p["project"] == "demo-repo" and p["share"] == 1.0
    assert p["roles"]["primary"]["turns"] == 6 and p["roles"]["subagent"]["turns"] == 1
    src = p["role_source"]["primary"]
    assert src["owner"]["turns"] == 2 and src["tick"]["turns"] == 2 and src["relayed"]["turns"] == 1
    assert src["notification"]["turns"] == 1
    assert 0.8 < p["cache_read_share"] < 1.0 and p["avg_context"] > 1000
    assert "demo-repo" in UB.text(rep, 7)


def test_project_names_fold_worktrees_and_sources_skip_tool_results():
    assert UB.project_of("/work/demo-repo") == "demo-repo"
    assert UB.project_of("/work/demo-repo.worktrees/feat-x") == "demo-repo"
    assert UB.project_of("C:\\work\\demo-repo\\.claude\\worktrees\\x") == "demo-repo"
    assert UB.source_of({"type": "user", "toolUseResult": {}}) is None
    assert UB.source_of({"type": "user", "isMeta": True, "message": {"content": "hook text"}}) is None
    assert UB.source_of({"type": "user", "message": {"content": "typed"}}) == "owner"
    assert UB.source_of({"type": "user", "origin": {"kind": "peer"}, "message": {"content": "x"}}) == "relayed"


# ---- the commands, wired through dispatch.py ---------------------------------------------------------------------
@pytest.fixture
def D(home, monkeypatch):
    for v in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "GNOMONKIT_DISPATCH_DRAIN_RELAY", "GNOMONKIT_DISPATCH_ROUTINE_RUNNER"):
        monkeypatch.delenv(v, raising=False)
    sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
    monkeypatch.syspath_prepend(str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    before = sys.modules.pop("dispatch", None)
    import dispatch
    sys.modules.pop("dispatch", None)
    if before is not None:
        sys.modules["dispatch"] = before
    monkeypatch.setattr(dispatch.B, "fetch_agents", lambda *a, **k: ([], None))
    return dispatch


def test_report_and_digest_commands(D, capsys):
    assert D.main(["report", "PR 12 merged"]) == 0
    assert "added to the digest (routine)" in capsys.readouterr().out
    assert D.main(["report", "--blocked", "the branch is protected"]) == 0
    assert "its poll wakes it" in capsys.readouterr().out          # no orchestrator running: the poll covers it
    assert D.main(["digest", "--peek"]) == 0
    out = capsys.readouterr().out
    assert "2 reports" in out and "[BLOCKED]" in out and len(DG.unread()) == 2
    assert D.main(["digest"]) == 0 and DG.unread() == []


def test_the_routine_runner_setting(D, monkeypatch):
    assert R.setting("routine_runner") == "session"
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROUTINE_RUNNER", "print")
    assert R.setting("routine_runner") == "print"
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROUTINE_RUNNER", "cloud")
    assert R.setting("routine_runner") == "session"                  # does not fit: the default stands


def test_the_poll_drain_starts_detached_and_reads_the_last_result(D, monkeypatch, home):
    assert D._poll_drain() == []                                      # no relay set: off
    monkeypatch.setenv("GNOMONKIT_DISPATCH_DRAIN_RELAY", "relay-prog")
    started = []
    monkeypatch.setattr(D.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    assert D._poll_drain() is None and started and started[0][-2:] == ["drain", "--record"]
    assert D._poll_drain() is None and len(started) == 1              # not due again within the hour
    _state, last = D._drain_paths()
    last.write_text(json.dumps({"at": 9e9, "result": {"left": ["add filed step demo#9 to the page"]}}),
                    encoding="utf-8")
    rows = D._poll_drain()
    assert len(rows) == 1 and "demo#9" in rows[0][1]
    assert D._poll_drain() is None                                    # read once


def test_answers_close_sends_the_owners_words_and_takes_the_item_off(D, monkeypatch, home):
    page = home / "dispatch" / "owner-page" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text(PAGE, encoding="utf-8")
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "owner")
    got = []
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda item, text: got.append((item["id"], text))
                        or "demo:main")
    args = D.parser().parse_args(["answers", "close", "s-release", "--text", "yes, ship it", "--no-publish"])
    assert D.cmd_answers(args) == 0
    assert got[0][0] == "s-release" and "Answer: yes, ship it" in got[0][1] and "in chat" in got[0][1]
    assert "s-release" not in page.read_text(encoding="utf-8")
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "sub")
    with pytest.raises(D.Refused):
        D.cmd_answers(D.parser().parse_args(["answers", "close", "s-key", "--text", "done"]))


def test_answers_route_page_routes_each_and_removes_them(D, monkeypatch, home, tmp_path):
    page = home / "dispatch" / "owner-page" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text(PAGE, encoding="utf-8")
    monkeypatch.setattr(D, "caller_kind", lambda entries=None: "orchestrator")
    monkeypatch.setattr(D, "_page_deliver", lambda entries: lambda item, text: None if item["id"] == "s-loose"
                        else "demo:main")
    f = tmp_path / "answers.json"
    f.write_text(json.dumps([{"id": "s-key", "data": {"section": "s-key", "verdict": "Done"}},
                             {"section": "s-loose", "verdict": "No"}]), encoding="utf-8")
    assert D.cmd_answers(D.parser().parse_args(["answers", "route-page", "--batch-file", str(f)])) == 1
    text = page.read_text(encoding="utf-8")
    assert "s-key" not in text and "s-loose" in text and "s-release" in text


def test_an_orchestrator_handoff_keeps_its_standing_sections_in_a_file(D, monkeypatch, home):
    monkeypatch.setattr(D.GR, "orchestrator_project", lambda *a, **k: ("/work/demo-repo", "profile"))
    assert D._orchestrator_folder(Path("/work/demo-repo")) and not D._orchestrator_folder(Path("/work/other"))
