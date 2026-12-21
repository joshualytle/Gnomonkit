"""The interjector's usage watch: a warning before and a stop order at each project's ceiling, sent to its
running primary once per window, from the plan reading and the user's ceilings. It never stops a session.

Synthetic data only: made-up project folders under pytest's tmp_path, a temporary GNOMONKIT_HOME holding a
plan reading written by the writer module, and session-list entries built here.
"""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IJ = ROOT / "plugins" / "interjector"
for p in (str(IJ), str(IJ / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)

import gk_planmeter as PM  # noqa: E402
import ij_store as S  # noqa: E402
from interjector import board as B  # noqa: E402
from interjector import limitresume as LR  # noqa: E402
from interjector import usagewatch as UW  # noqa: E402

SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID")
DAY = 86400.0


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_") or k in SESSION_VARS:
            monkeypatch.delenv(k, raising=False)
    gk = tmp_path / "gk"
    monkeypatch.setenv("GNOMONKIT_HOME", str(gk))
    return gk


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    for name in ("alpha", "beta", "gamma"):
        (root / name).mkdir(parents=True)
    return root


def ceilings(home, work, all_=None, **at):
    lines = ["version = 1"]
    if all_ is not None:
        lines += ["[ceilings]", f"all = {all_}"]
    for name, pct in at.items():
        lines += ["[[ceiling]]", f"folder = {json.dumps(str(work / name))}", f"at = {pct}"]
    home.mkdir(parents=True, exist_ok=True)
    (home / "usage-allocation.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def meter(pct, resets, now):
    assert PM.record([{"kind": "seven_day", "percentUsed": pct, "resetsAt": PM.iso(resets)}],
                     at_ms=int(now * 1000), now=now)


def session(sid, folder, status="idle"):
    return {"id": sid, "sessionId": sid, "cwd": str(folder), "kind": "background", "status": status,
            "name": f"primary-{Path(folder).name}", "startedAt": 1}


def primary(sid, folder):
    return {"role": "primary", "project": str(folder), "sessionId": sid, "name": f"primary-{Path(folder).name}"}


class Sent(list):
    def __call__(self, sid, text):
        self.append((sid, text))
        return None


@pytest.fixture
def now():
    return float(int(time.time()))


def setup(home, work, now, pct, **kw):
    ceilings(home, work, **kw)
    meter(pct, now + 3 * DAY, now)
    entries = [session("s-a", work / "alpha"), session("s-b", work / "beta"), session("s-g", work / "gamma")]
    store = {"s-a": primary("s-a", work / "alpha"), "s-b": primary("s-b", work / "beta"),
             "s-g": primary("s-g", work / "gamma")}
    return entries, store


def kinds(sent):
    return [(sid, "stop" if "STOP ORDER" in text else "warn") for sid, text in sent]


def test_ceilings_read_with_all_as_the_upper_bound(home, work):
    ceilings(home, work, all_=90, alpha=50, beta=75)
    c = UW.read_ceilings()
    assert c["all"] == 90 and c["warn_points"] == UW.WARN_POINTS and not c["problems"]
    assert UW.ceiling_for(str(work / "alpha"), c) == 50
    assert UW.ceiling_for(str(work / "alpha" / "sub" / "dir"), c) == 50          # a folder inside the project
    assert UW.ceiling_for(str(work / "gamma"), c) == 90                          # only `all` applies
    ceilings(home, work, all_=60, beta=75)
    assert UW.ceiling_for(str(work / "beta"), UW.read_ceilings()) == 60          # the lower one wins
    (home / "usage-allocation.toml").write_text("[ceilings\nall = 9", encoding="utf-8")
    assert UW.read_ceilings()["problems"]


def test_warn_then_stop_once_per_window(home, work, now):
    entries, store = setup(home, work, now, 47, all_=90, alpha=50, beta=75)
    sent = Sent()
    out = UW.run(entries, store, now=now, send=sent)
    assert kinds(sent) == [("s-a", "warn")]                     # alpha is 3 points under 50: a warning
    assert "finish the current step" in sent[0][1].lower() and "start no builder" in sent[0][1]
    assert {r["project"]: r["level"] for r in out["rows"]}[str(work / "beta")] == "ok"
    UW.run(entries, store, now=now + 60, send=sent)
    assert len(sent) == 1                                       # once per window
    meter(52, now + 3 * DAY, now + 120)
    UW.run(entries, store, now=now + 120, send=sent)
    assert kinds(sent)[1:] == [("s-a", "stop")]
    stop = sent[1][1]
    for words in ("Stop starting work", "write your", "end the turn", "no wake-ups"):
        assert words in stop
    UW.run(entries, store, now=now + 180, send=sent)
    assert len(sent) == 2
    # The next window starts over.
    meter(48, now + 10 * DAY, now + 240)
    UW.run(entries, store, now=now + 240, send=sent)
    assert kinds(sent)[2:] == [("s-a", "warn")]


def test_a_stop_with_no_warning_sends_only_the_stop(home, work, now):
    entries, store = setup(home, work, now, 91, all_=90, alpha=50, beta=75)
    sent = Sent()
    UW.run(entries, store, now=now, send=sent)
    assert sorted(kinds(sent)) == [("s-a", "stop"), ("s-b", "stop"), ("s-g", "stop")]
    meter(91.5, now + 3 * DAY, now + 60)
    UW.run(entries, store, now=now + 60, send=sent)
    assert len(sent) == 3                                       # no late warning after the stop


def test_the_orchestrators_project_is_still_stopped_by_the_plan_ceilings(home, work, now):
    entries, store = setup(home, work, now, 91, all_=90, alpha=50)
    (home / "usage-orders.json").write_text(json.dumps({"on": True, "project": str(work / "alpha")}),
                                            encoding="utf-8")
    sent = Sent()
    UW.run(entries, store, now=now, send=sent)
    assert ("s-a", "stop") in kinds(sent)                         # its own ceiling, and `all`, still apply
    assert ("s-g", "stop") in kinds(sent)                         # `all` alone, for a project with none of its own
    ceilings(home, work, all_=90)
    sent2 = Sent()
    UW.run(entries, store, now=now + 60, send=sent2)
    assert ("s-a", "stop") in kinds(sent2)                        # `all` alone stops the orchestrator project too


def test_raising_a_ceiling_starts_its_messages_over(home, work, now):
    entries, store = setup(home, work, now, 52, alpha=50)
    sent = Sent()
    UW.run(entries, store, now=now, send=sent)
    assert kinds(sent) == [("s-a", "stop")]
    ceilings(home, work, alpha=55)
    UW.run(entries, store, now=now + 60, send=sent)
    assert kinds(sent)[1:] == [("s-a", "warn")]


def test_no_running_primary_waits_and_sends_later(home, work, now):
    entries, store = setup(home, work, now, 76, beta=75)
    entries = [e for e in entries if e["sessionId"] != "s-b"]
    sent = Sent()
    out = UW.run(entries, store, now=now, send=sent)
    [row] = [r for r in out["rows"] if r["project"] == str(work / "beta")]
    assert row["action"] == "waiting" and not sent
    ended = [dict(e) for e in entries] + [dict(session("s-b", work / "beta"), status=None)]
    UW.run(ended, store, now=now + 60, send=sent)
    assert not sent                                             # an ended session is not messaged
    UW.run(entries + [session("s-b2", work / "beta")], dict(store, **{"s-b2": primary("s-b2", work / "beta")}),
           now=now + 120, send=sent)
    assert kinds(sent) == [("s-b2", "stop")]


def test_subs_get_nothing_only_primaries(home, work, now):
    entries, store = setup(home, work, now, 99, all_=90)
    store["s-g"] = dict(store["s-g"], role="sub")
    sent = Sent()
    UW.run(entries, store, now=now, send=sent)
    assert sorted(s for s, _ in sent) == ["s-a", "s-b"]


def test_dry_run_sends_nothing_and_keeps_no_state(home, work, now):
    entries, store = setup(home, work, now, 99, alpha=50)
    sent = Sent()
    out = UW.run(entries, store, dry_run=True, now=now, send=sent)
    assert not sent and [r["action"] for r in out["rows"]] == ["would send stop"]
    assert not UW.state_path().exists()


def test_a_refused_send_is_tried_again(home, work, now):
    entries, store = setup(home, work, now, 99, alpha=50)
    out = UW.run(entries, store, now=now, send=lambda sid, text: "no message grant")
    assert out["rows"][0]["action"] == "refused"
    sent = Sent()
    UW.run(entries, store, now=now + 60, send=sent)
    assert kinds(sent) == [("s-a", "stop")]


def test_nothing_to_do_without_ceilings_or_reading(home, work, now):
    sent = Sent()
    assert UW.run([], {}, now=now, send=sent)["summary"].startswith("no ceilings set")
    ceilings(home, work, all_=90)
    assert UW.run([], {}, now=now, send=sent)["summary"].startswith("no plan reading")
    assert not sent


def test_the_real_message_path_queues_a_labelled_note(home, work, now):
    """Outside Claude Code (the scheduled task) no grant applies; the note lands in the session's inbox with
    the usage watch's own label."""
    entries, store = setup(home, work, now, 99, alpha=50)
    UW.run(entries, store, now=now)
    [note] = S.pending("s-a", ("comment",))
    assert note["source"] == UW.SOURCE and "STOP ORDER" in note["text"]
    assert "usage watch" in S.LABELS[UW.SOURCE]


def test_never_stops_a_session(home, work, now, monkeypatch):
    import subprocess
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append(a) or None)
    entries, store = setup(home, work, now, 99, all_=90)
    UW.run(entries, store, now=now)
    assert calls == []


def test_status_and_board_line(home, work, now):
    assert UW.board_line(now) is None                           # no ceilings: no line
    ceilings(home, work, all_=90, alpha=50, beta=75)
    assert "no reading" in UW.board_line(now)
    meter(72, now + 3 * DAY, now)
    line = UW.board_line(now)
    assert "7-day 72%" in line and "alpha 50% STOP" in line and "beta 75% WARN" in line and "all 90%" in line
    s = UW.status(now)
    assert {r["project"]: r["level"] for r in s["levels"]}["all"] == "ok" and not s["stale"]
    assert UW.status(now + UW.STALE_S + 60)["stale"]


def test_board_collect_carries_the_line(home, work, now, monkeypatch):
    ceilings(home, work, alpha=50)
    meter(60, now + 3 * DAY, now)
    monkeypatch.setattr(B, "fetch_all", lambda: ([], None))
    board = B.collect(now=now, hosts=False, queue=False)
    assert "alpha 50% STOP" in board["usage"]
    assert "alpha 50% STOP" in B.render(board)


def test_limit_resume_holds_a_project_over_its_ceiling(home, work, now):
    ceilings(home, work, alpha=50)
    meter(60, now + 3 * DAY, now)
    rows = [{"action": "candidate", "project": str(work / "alpha")},
            {"action": "candidate", "project": str(work / "beta")}, {"action": "skip", "project": str(work / "alpha")}]
    assert UW.hold_over_ceiling(rows, now) == 1
    assert [r["action"] for r in rows] == ["wait", "candidate", "skip"] and "usage ceiling" in rows[0]["reason"]


def test_sessions_are_told_the_rule_at_start(home, work, monkeypatch):
    import ij_leftovers as L
    monkeypatch.setattr(L, "close_out_line", lambda cwd, script: None)
    from interjector import cleanup as CL
    monkeypatch.setattr(CL, "pickup", lambda sid, cwd: [])
    monkeypatch.setattr(CL, "nudge", lambda: None)
    assert L.build({"session_id": "s-a", "cwd": str(work / "alpha")}) is None      # no ceiling: nothing said
    ceilings(home, work, all_=90, alpha=50)
    text = L.build({"session_id": "s-a", "cwd": str(work / "alpha")})
    assert "ceiling of 50%" in text and "STOP ORDER" in text and "no wake-ups" in text and "Obey" in text
    assert "ceiling of 90%" in L.build({"session_id": "s-g", "cwd": str(work / "gamma")})
    monkeypatch.setenv("GNOMONKIT_DISPATCH_ROLE", "sub")
    assert L.build({"session_id": "s-x", "cwd": str(work / "alpha")}) is None      # subs hear it from the primary


def test_the_scheduled_task_runs_usage_watch():
    text = LR.launcher_text("C:/somewhere/dispatch.py", 5, UW.TIMER)
    compile(text, "usage_watch_timer.py", "exec")
    assert "'usage-watch', \"--scheduled\"" in text and "usage-watch.log" in text
    ps = LR.install_script("C:/Py thon/pythonw.exe", Path("C:/gk/dispatch/usage_watch_timer.py"), 5,
                           lambda s: "'" + s.replace("'", "''") + "'", lambda s: s, UW.TIMER)
    assert "'Gnomonkit Dispatch Usage Watch'" in ps and "-Minutes 5" in ps
    assert "'Gnomonkit Dispatch Usage Watch'" in LR.uninstall_script(lambda s: "'" + s + "'", UW.TIMER)
    service, timer = LR.systemd_units("/usr/bin/python3", Path("/h/.gnomonkit/dispatch/t.py"), 5, UW.TIMER)
    assert "ceilings" in service and "OnUnitActiveSec=5min" in timer
    assert LR.systemd_paths(UW.TIMER)[1].name == UW.UNIT_NAME + ".timer"
    assert UW.PLIST_LABEL.encode() in LR.launchd_plist("/usr/bin/python3", Path("/x/t.py"), 5, UW.TIMER)
    # limit-resume's own timer is unchanged by the shared code.
    assert "'limit-resume', \"--scheduled\"" in LR.launcher_text("C:/x/dispatch.py", 5)


def test_deliver_writes_the_note_and_asks_for_no_message_grant(monkeypatch):
    """The docs say the watch sends without a message grant (a scheduled task has no session to ask from)."""
    written = []
    monkeypatch.setattr(S, "write_note", lambda sid, kind, text, source: written.append((sid, kind, source)))

    def asked(*a, **k):
        raise AssertionError("the usage watch must not ask the grants guard")
    monkeypatch.setattr(UW.GR, "authorize", asked)
    assert UW.deliver("s1", "text") is None
    assert written == [("s1", "comment", UW.SOURCE)]
