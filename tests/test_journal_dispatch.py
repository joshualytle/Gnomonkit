"""The activity journal in the interjector: the tick's journal pass, the board's /journal.json and reply action, the
owner's reply reaching a project's primary through the answer queue, dispatch's own records, and the briefs.

Synthetic data only: made-up projects, session ids and records, a temporary GNOMONKIT_HOME; no real session is
started, messaged or stopped.
"""
import datetime as dt
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "interjector" / "hooks"))
sys.path.insert(0, str(ROOT / "plugins" / "core"))

from interjector import journalpass as JP  # noqa: E402
from interjector import poll as TK  # noqa: E402

TOKEN = "board-" + "j" * 6 + "-" + "y" * 14
NOW = dt.datetime(2026, 11, 4, 15, 0).timestamp()
PA, PB, SUBX = "primaaaa-0000-4000-8000-0000000000a1", "primbbbb-0000-4000-8000-0000000000b2", "subxxxxx-0000-4000"


def state_of(e):
    return e.get("st", "busy")


def record_for(store, e):
    return e["id"], store.get(e["id"])


def rows(started_h=5):
    st = (NOW - started_h * 3600) * 1000
    return [{"id": "bg1", "sessionId": PA, "name": "demo-app:main", "startedAt": st},
            {"id": "bg2", "sessionId": PB, "name": "sample-tool:main", "startedAt": st},
            {"id": "bg3", "sessionId": SUBX, "name": "sub:demo/x", "startedAt": st},
            {"id": "bg4", "sessionId": "endedzzz-1", "name": "old", "startedAt": st, "st": "ended"}]


STORE = {"bg1": {"role": "primary", "project": "/work/demo-app", "name": "demo-app:main"},
         "bg2": {"role": "primary", "project": "/work/sample-tool", "name": "sample-tool:main"},
         "bg3": {"role": "sub", "project": "/work/demo-app", "name": "sub:demo/x"},
         "bg4": {"role": "sub", "project": "/work/demo-app", "name": "old"}}


def tick_data(**kw):
    d = {"date": "2026-11-04", "planning_due": ["demo-app", "sample-tool"], "silent_hours": 3,
         "writers": {"demo-app": [PA[:8]]}, "import_errors": []}
    d.update(kw)
    return d


# ---- the journal pass ----------------------------------------------------------------------------------------
def test_planning_on_schedule_tells_each_due_projects_primary_once_a_day():
    sent, mem = [], {}
    send = lambda sid, text, ents: sent.append((sid, text)) and None  # noqa: E731
    found = JP.run(tick_data(), rows(), STORE, state_of, record_for, send, NOW, mem, gk="gk")
    assert [s for s, _ in sent] == [PA, PB]
    assert all("journal plan" in t and "planning-sessions" in t for _, t in sent)
    assert mem["planning"] == {"demo-app": "2026-11-04", "sample-tool": "2026-11-04"}
    JP.run(tick_data(), rows(), STORE, state_of, record_for, send, NOW, mem, gk="gk")
    assert len(sent) == 2                                   # once a day
    JP.run(tick_data(date="2026-11-05"), rows(), STORE, state_of, record_for, send, NOW + 86400, mem, gk="gk")
    assert len(sent) == 4                                   # the next day, again
    keys = [k for k, _ in found]
    assert not any("plan-refused" in k for k in keys)


def test_a_refused_planning_prompt_is_a_finding_and_is_tried_again():
    mem = {}
    found = JP.run(tick_data(planning_due=["demo-app"]), rows(), STORE, state_of, record_for,
                   lambda *a: "no grant to message it", NOW, mem)
    assert ("journal:plan-refused:demo-app:2026-11-04",
            "journal: planning is due for demo-app, but its primary could not be told (no grant to message it)") in found
    assert mem["planning"] == {}


def poll_through(hours, state_of=state_of, is_paused=None, step_s=600.0, mem=None, tick=None):
    """Run the pass every `step_s` seconds for `hours` hours up to NOW; return the last poll's findings."""
    mem = {} if mem is None else mem
    found, t = [], NOW - hours * 3600
    while t <= NOW:
        found = JP.run(tick or tick_data(planning_due=[]), rows(), STORE, state_of, record_for, lambda *a: None, t,
                       mem, is_paused=is_paused)
        t += step_s
    return dict(found)


def test_a_session_busy_for_hours_today_is_a_finding_and_a_writer_is_not():
    found = poll_through(5)
    assert set(found) == {"journal:silent:%s:2026-11-04" % PB[:8], "journal:silent:%s:2026-11-04" % SUBX[:8]}
    assert "sub:demo/x (demo-app) has worked 5 h today" in found["journal:silent:%s:2026-11-04" % SUBX[:8]]
    # busy for an hour only: not yet
    assert poll_through(1) == {}


def test_hours_since_midnight_are_not_work_for_an_idle_session_across_midnight():
    # started yesterday, idle since: hours of wall-clock today, none of them work (the issue's quiet fixture)
    idle = lambda e: "idle"  # noqa: E731
    assert poll_through(5, state_of=idle) == {}
    assert poll_through(5, state_of=lambda e: "waiting") == {}
    # a first poll alone, on a session started days ago, adds nothing
    assert JP.run(tick_data(planning_due=[]), rows(started_h=72), STORE, state_of, record_for, lambda *a: None,
                  NOW, {}) == []


def test_a_session_that_was_busy_part_of_the_time_counts_only_that_part():
    mem = {}
    # two hours busy, then three hours idle: two hours worked, below the three-hour line
    poll_through(2, mem=mem)
    later = JP.run(tick_data(planning_due=[]), rows(), STORE, lambda e: "idle", record_for, lambda *a: None,
                   NOW + 3 * 3600, mem)
    assert later == [] and 1.9 * 3600 < mem["busy"]["secs"][SUBX[:8]] < 2.1 * 3600


def test_a_paused_projects_session_is_not_reminded():
    paused = lambda folder: str(folder).endswith("demo-app")  # noqa: E731
    found = poll_through(5, is_paused=paused)
    assert set(found) == {"journal:silent:%s:2026-11-04" % PB[:8]}      # sample-tool still fires


def test_busy_time_restarts_each_day_and_a_long_gap_between_polls_is_not_work():
    mem = {}
    JP.run(tick_data(planning_due=[]), rows(), STORE, state_of, record_for, lambda *a: None, NOW, mem)
    JP.run(tick_data(planning_due=[]), rows(), STORE, state_of, record_for, lambda *a: None, NOW + 6 * 3600, mem)
    assert max(mem["busy"]["secs"].values()) <= JP.MAX_GAP_S                    # a six-hour gap adds one cap
    JP.run(tick_data(planning_due=[], date="2026-11-05"), rows(), STORE, state_of, record_for, lambda *a: None,
           NOW + 86400, mem)
    assert mem["busy"]["date"] == "2026-11-05" and not any(mem["busy"]["secs"].values())


def test_an_interim_file_that_failed_to_import_is_reported():
    found = JP.run(tick_data(planning_due=[], silent_hours=0, import_errors=[
        {"project": "demo-app", "date": "2026-11-03", "error": "not UTF-8"}]), [], {}, state_of, record_for,
        lambda *a: None, NOW, {})
    assert found == [("journal:import:demo-app:2026-11-03",
                      "journal: the interim day file demo-app/2026-11-03.md could not be imported (not UTF-8)")]


def test_the_poll_wakes_once_per_journal_finding_and_keeps_its_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    calls = []

    def journal(mem):
        calls.append(dict(mem))
        mem["planning"] = {"demo-app": "2026-11-04"}
        return [("journal:silent:abc:2026-11-04", "journal: x has worked 4 h today and written nothing")]
    t = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], journal=journal, clock=lambda: NOW)
    state = {}
    assert t.poll(state) == ["journal: x has worked 4 h today and written nothing"]
    assert t.poll(state) == []
    assert calls[1] == {"planning": {"demo-app": "2026-11-04"}} and state["journal"]["planning"]
    broken = TK.Tick(resume=lambda: None, queue=lambda: None, owner=lambda: [], journal=lambda m: 1 / 0,
                     clock=lambda: NOW)
    assert broken.poll(state) == [] and "journal:silent:abc:2026-11-04" in state["reported"]


# ---- the board server --------------------------------------------------------------------------------------------
@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "home"))
    import importlib
    import ij_store
    importlib.reload(ij_store)
    from interjector import boardserver
    importlib.reload(boardserver)
    calls, texts = [], []

    def run(kind, argv):
        calls.append((kind, argv))
        if "--text-file" in argv:
            texts.append(Path(argv[argv.index("--text-file") + 1]).read_text(encoding="utf-8"))
        return 0, "ok"
    s = boardserver.make_server(0, run, token=TOKEN, collect=lambda: {})
    s.journal = lambda days: {"version": 1, "source": "journal", "days": [], "asked": days}
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield {"s": s, "calls": calls, "texts": texts, "base": f"http://127.0.0.1:{s.server_address[1]}"}
    s.shutdown()
    s.server_close()


def call(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def test_journal_json_is_served_behind_the_token_with_days_checked(srv):
    H = {"X-Board-Token": TOKEN}
    assert call(srv["base"] + "/journal.json")[0] == 401
    code, body = call(srv["base"] + "/journal.json", headers=H)
    assert code == 200 and body["source"] == "journal" and body["asked"] == 14
    assert call(srv["base"] + "/journal.json?days=3", headers=H)[1]["asked"] == 3
    for bad in ("0", "61", "x"):
        assert call(srv["base"] + "/journal.json?days=" + bad, headers=H)[0] == 400
    srv["s"].journal = lambda days: 1 / 0
    code, body = call(srv["base"] + "/journal.json", headers=H)
    assert code == 500 and "could not be read" in body["error"]


def test_a_reply_goes_to_dispatch_with_the_words_in_a_private_file_removed_after(srv):
    H = {"X-Board-Token": TOKEN}
    body = {"project": "demo-app", "date": "2026-11-04", "entry_id": "demo-app/2026-11-04/2",
            "entry_title": "Importer fix", "text": "Do the docs first."}
    code, out = call(srv["base"] + "/api/journal-reply", "POST", body, H)
    assert code == 200 and out["ok"]
    kind, argv = srv["calls"][0]
    assert kind == "dispatch" and argv[:8] == ["journal-reply", "--project", "demo-app", "--date", "2026-11-04",
                                               "--entry", "demo-app/2026-11-04/2", "--title"]
    assert argv[-1] == "--from-board" and "Do the docs first." not in argv
    assert srv["texts"] == ["Do the docs first."]
    assert not Path(argv[argv.index("--text-file") + 1]).exists()
    for bad in ({**body, "entry_id": "other/2026-11-04/1"}, {**body, "text": ""}, {**body, "text": "x" * 2001},
                {**body, "date": "yesterday"}, {**body, "project": "-x"}):
        assert call(srv["base"] + "/api/journal-reply", "POST", bad, H)[0] == 400


# ---- dispatch: the reply reaches the primary, and dispatch's own records ------------------------------------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "interjector").mkdir(parents=True)
    (home / "interjector" / "board_token").write_text(TOKEN, encoding="utf-8")
    monkeypatch.setenv("GNOMONKIT_HOME", str(home))
    monkeypatch.setenv("GNOMONKIT_PERSONAL_PROFILE", str(tmp_path / "no-profile.toml"))
    for v in ("GNOMONKIT_BOARD_ACTION", "GNOMONKIT_DISPATCH_BOARD_TOKEN", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(v, raising=False)
    for k in list(os.environ):
        if k.startswith("GNOMONKIT_DISPATCH_ANSWERS"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.syspath_prepend(str(ROOT / "plugins" / "interjector" / "skills" / "session-dispatch"))
    before = sys.modules.pop("dispatch", None)
    import dispatch
    sys.modules.pop("dispatch", None)
    if before is not None:
        sys.modules["dispatch"] = before
    proj = tmp_path / "work" / "demo-app"
    proj.mkdir(parents=True)
    rows_ = [{"id": "bg01", "sessionId": PA, "name": "demo-app:main", "status": "idle", "cwd": str(proj),
              "startedAt": time.time() * 1000}]
    monkeypatch.setattr(dispatch.B, "fetch_agents", lambda *a, **k: (rows_, None))
    notes = []
    from interjector import relay
    monkeypatch.setattr(relay, "send", lambda sid, text, sender="user", kind="comment", entries=None, **k:
                        notes.append((sid, text)) and None)
    monkeypatch.setattr(dispatch, "_start_ingestion", lambda *a, **k: {"started": False})
    dispatch.R.update("bg01", **dispatch.R.new_record("primary", proj, "lead", "demo-app:main", None, "spawn",
                                                       session_id=PA))
    import gk_grants as G
    G.forget_caller()

    def run(argv, board=False):
        G.forget_caller()
        if board:
            monkeypatch.setenv("GNOMONKIT_BOARD_ACTION", TOKEN)
        else:
            monkeypatch.delenv("GNOMONKIT_BOARD_ACTION", raising=False)
        try:
            return dispatch.main(argv)
        finally:
            G.forget_caller()
    return {"D": dispatch, "run": run, "notes": notes, "home": home, "proj": proj, "tmp": tmp_path}


def journal_records(home, project):
    out = []
    for f in sorted((home / "journal" / project).glob("*.jsonl")):
        out += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return out


def test_the_owners_reply_on_an_entry_reaches_the_projects_primary(env, capsys):
    from interjector import answers as A
    words = env["tmp"] / "reply.txt"
    words.write_text("Do the docs first, then the importer.", encoding="utf-8")
    argv = ["journal-reply", "--project", "demo-app", "--date", "2026-11-04", "--entry", "demo-app/2026-11-04/2",
            "--title", "Importer fix", "--text-file", str(words), "--from-board"]
    assert env["run"](argv, board=True) == 0
    capsys.readouterr()
    (rec,) = A.read(PA)["records"]
    assert rec["item"] == "journal:demo-app/2026-11-04/2" and rec["state"] == "delivered"
    assert "Do the docs first, then the importer." in rec["answer"] and "Importer fix" in rec["answer"]
    assert [s for s, _ in env["notes"]] == [PA]                     # the primary was told where its queue is
    (rep,) = [r for r in journal_records(env["home"], "demo-app") if r["event"] == "reply"]
    assert rep["entry"] == "demo-app/2026-11-04/2" and rep["answer"] == rec["id"]


def test_a_reply_without_the_boards_proof_queues_nothing(env, capsys):
    from interjector import answers as A
    words = env["tmp"] / "reply.txt"
    words.write_text("Stop.", encoding="utf-8")
    rc = env["run"](["journal-reply", "--project", "demo-app", "--date", "2026-11-04", "--text-file", str(words),
                     "--from-board"])
    assert rc != 0 and "board" in capsys.readouterr().err
    assert A.sessions() == [] and journal_records(env["home"], "demo-app") == []


def test_dispatch_writes_its_own_records_to_the_journal(env):
    D = env["D"]
    assert D.journal_event(env["proj"], "spawn", "--name", "sub:demo/x", "--ref", "example-org/demo-app#5",
                           "--title", "fix the importer")
    assert D.journal_event(None, "merge", "--project", "demo-app", "--pr", "9", "--title", "fix")
    assert D.journal_event(None, "handoff", "--project", "demo-app", "--from", "demo-app:main", "--to", "v2")
    evs = [r["event"] for r in journal_records(env["home"], "demo-app")]
    assert evs == ["spawn", "merge", "handoff"]
    assert all(r["by"] == "script" for r in journal_records(env["home"], "demo-app"))


def test_every_brief_carries_the_journal_and_a_primarys_also_planning(env):
    D = env["D"]
    sub, prim = D.journal_note(D.R.SUB), D.journal_note(D.R.PRIMARY)
    assert "journal start" in sub and "--estimate" in sub and "journal done" in sub and "journal plan" not in sub
    assert "journal plan" in prim and "journal summary" in prim and "answer-queue" in prim
