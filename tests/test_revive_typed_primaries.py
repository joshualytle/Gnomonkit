"""A background primary someone typed into (Remote Control, `claude attach`) stays a background session that
revive resumes after a restart; records an older release marked as a tab for that reason correct themselves;
revive leaves alone a sub whose pull request merged or that sat idle across a whole earlier run; and health
and `revive --dry-run` name a missing logon trigger with the command that registers it.

Synthetic data only: made-up projects, session ids and transcripts under a temp folder.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))

from interjector import revive as RV  # noqa: E402
from interjector import roles as R  # noqa: E402

H = 3600.0
ANCHOR = 1_790_000_000.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / "gk").mkdir()
    return tmp_path


def entry(i, kind="background", state="idle", alive=True, cwd="/w/demo"):
    e = {"id": "tp%02d" % i, "sessionId": "5150-aaaa-%04d" % i, "name": "demo:main-v%d" % i, "kind": kind,
         "cwd": cwd, "state": state, "startedAt": int((ANCHOR - H) * 1000)}
    if alive:
        e.update(pid=700 + i, status="idle")
    return e


def write_transcript(home, e, prompts):
    d = Path(home) / "cfg" / "projects" / R.project_slug(e["cwd"])
    d.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "message": {"content": p}}) for p in prompts]
    (d / (e["sessionId"] + ".jsonl")).write_text("\n".join(lines) + "\n", encoding="utf-8")


def primary(e, **f):
    return dict({"role": "primary", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"], "started": "2026-01-01T00:00:00Z"}, **f)


# ---- typing into a background primary does not make it a tab --------------------------------------
def test_a_typed_into_background_primary_stays_background_and_is_marked_typed(home):
    e = entry(1)
    write_transcript(home, e, ["Your task brief is in /x/brief.md. Read it.", "how is it going?"])
    R.update(e["id"], **primary(e))
    store = R.sync_opened([e])
    rec = store[e["id"]]
    assert rec["client"] == "background" and rec["bg"] is True and not rec.get("opened")
    assert rec["typed_at"] and R.user_touched(rec) and not R.is_opened(rec)
    # The cap still leaves it out (it is the user's now), and revive still sees a live background session.
    assert R.unattended([e], store) == []
    assert RV.why_not_live(rec) is None


def test_a_primary_listed_as_an_open_tab_is_still_recorded_as_a_tab(home):
    e = entry(2)
    tab = dict(entry(2, kind="interactive"), id="tab02")
    R.update(e["id"], **primary(e))
    rec = R.sync_opened([e, tab])[e["id"]]
    assert rec["client"] == "tab" and rec["bg"] is False and rec["opened_how"] == R.OPENED_AS_TAB
    assert R.is_opened(rec) and RV.why_not_live(rec) == "a tab, which its client reopens"


# ---- records an older release marked as a tab because someone typed into them ---------------------
def test_sync_kinds_corrects_a_record_marked_tab_only_because_someone_typed(home):
    e = entry(3, alive=False, state="done")            # after a restart: listed, no process
    R.update(e["id"], **primary(e, client="tab", bg=False, opened="2026-01-02T03:04:05Z",
                                opened_how=R.TYPED_INTO))
    rec = R.sync_kinds([e])[e["id"]]
    assert rec["client"] == "background" and rec["bg"] is True
    assert rec["opened"] is None and rec["opened_how"] is None and rec["typed_at"] == "2026-01-02T03:04:05Z"
    assert rec["kind_was"] == "tab/not bg"


def test_sync_kinds_leaves_a_real_tab_and_a_typed_record_a_tab_row_shows(home):
    a, b = entry(4), entry(5)
    tab_b = dict(entry(5, kind="interactive"), id="tab05")
    R.update(a["id"], **primary(a, client="tab", bg=False, opened="2026-01-02T00:00:00Z",
                                opened_how=R.OPENED_AS_TAB))
    R.update(b["id"], **primary(b, client="tab", bg=False, opened="2026-01-02T00:00:00Z",
                                opened_how=R.TYPED_INTO))
    store = R.sync_kinds([a, b, tab_b])
    assert store[a["id"]]["client"] == "tab" and store[b["id"]]["client"] == "tab"


def test_revive_resumes_a_typed_into_primary_before_any_correction(home):
    e = entry(6, alive=False, state="done")
    store = {e["id"]: primary(e, client="tab", bg=False, opened="2026-01-02T00:00:00Z",
                              opened_how=R.TYPED_INTO)}
    rows = RV.select(store, [e], ANCHOR, None, ANCHOR + 120, None, entry_for=R.entry_for, job=lambda _e: {})
    assert [(r["id"], r["action"], r.get("was")) for r in rows] == [("tp06", "resume", "idle")]


def test_revive_still_skips_a_primary_opened_as_a_tab(home):
    e = entry(7, alive=False, state="done")
    store = {e["id"]: primary(e, client="tab", bg=False, opened="2026-01-02T00:00:00Z",
                              opened_how=R.OPENED_AS_TAB)}
    rows = RV.select(store, [e], ANCHOR, None, ANCHOR + 120, None, entry_for=R.entry_for, job=lambda _e: {})
    assert rows[0]["action"] == "skip" and "tab" in rows[0]["reason"]


# ---- subs that were finished in a way their record missed -----------------------------------------
def sub(e, **f):
    return dict({"role": "sub", "project": e["cwd"], "name": e["name"], "bg": True, "client": "background",
                 "sessionId": e["sessionId"]}, **f)


def test_revive_skips_a_sub_whose_pull_request_merged():
    a, b, c = entry(8, alive=False, state="done"), entry(9, alive=False, state="blocked"), \
        entry(10, alive=False, state="done")
    store = {a["id"]: sub(a, pr="https://example.invalid/pr/1"), b["id"]: sub(b, pr="2"), c["id"]: sub(c)}
    asked = []

    def check(pr, folder):
        asked.append(pr)
        return ("MERGED" if pr.endswith("1") else "OPEN"), None

    rows = {r["id"]: r for r in RV.select(store, [a, b, c], ANCHOR, None, ANCHOR + 120, None,
                                          entry_for=R.entry_for, job=lambda _e: {}, check_pr=check)}
    assert rows["tp08"]["action"] == "skip" and "merged" in rows["tp08"]["reason"]
    assert rows["tp09"]["action"] == "resume" and rows["tp10"]["action"] == "resume"
    assert sorted(asked) == ["2", "https://example.invalid/pr/1"]


def test_revive_skips_a_sub_idle_or_waiting_since_before_the_previous_restart():
    prev = ANCHOR - 10 * H
    old, waiting, recent, prim = (entry(11, alive=False, state="done"), entry(12, alive=False, state="blocked"),
                                  entry(13, alive=False, state="done"), entry(14, alive=False, state="done"))
    store = {old["id"]: sub(old), waiting["id"]: sub(waiting), recent["id"]: sub(recent), prim["id"]: primary(prim)}
    jobs = {"tp11": {"updatedAt": RV.iso(prev - H)}, "tp12": {"updatedAt": RV.iso(prev - H)},
            "tp13": {"updatedAt": RV.iso(prev + H)}, "tp14": {"updatedAt": RV.iso(prev - H)}}
    rows = {r["id"]: r for r in RV.select(store, [old, waiting, recent, prim], ANCHOR, prev, ANCHOR + 120, None,
                                          entry_for=R.entry_for, job=lambda e: jobs.get(e["id"], {}),
                                          survivors=[x["sessionId"] for x in (old, waiting, recent, prim)])}
    assert rows["tp11"]["reason"] == "a sub idle since before the previous restart"
    assert rows["tp12"]["reason"] == "a sub waiting on the user since before the previous restart"
    assert rows["tp13"]["action"] == "resume" and rows["tp14"]["action"] == "resume"   # a primary is never stale


# ---- the logon trigger ----------------------------------------------------------------------------
@pytest.fixture
def D(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_trigger_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_trigger_check_reads_task_scheduler_and_only_reads(D):
    seen = []
    t = D.revive_trigger("win32", run=lambda cmd: seen.append(cmd) or 1)
    assert t["installed"] is False and seen == [["schtasks", "/Query", "/TN", RV.TASK_NAME]]
    assert t["command"].endswith("revive --install")
    line = D.revive_trigger_line(t)
    assert "NOT registered" in line and t["command"] in line
    assert D.revive_trigger("win32", run=lambda cmd: 0)["installed"] is True
    assert D.revive_trigger_line(D.revive_trigger("win32", run=lambda cmd: 0)) is None

    def broken(cmd):
        raise OSError("no schtasks")

    unknown = D.revive_trigger("win32", run=broken)
    assert unknown["installed"] is None and "could not tell" in D.revive_trigger_line(unknown)


def test_the_trigger_check_on_linux_and_macos_looks_for_the_unit_file(D, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    t = D.revive_trigger("linux")
    assert t["installed"] is False and "systemd user unit" in t["what"]
    RV.systemd_path().parent.mkdir(parents=True)
    RV.systemd_path().write_text("[Unit]\n", encoding="utf-8")
    assert D.revive_trigger("linux")["installed"] is True


def test_health_counts_a_missing_trigger_as_a_problem_and_never_fixes_it(D):
    e = {"pid": 1, "status": "idle", "id": "hx000001", "sessionId": "hx000001-1111", "kind": "background",
         "state": "idle", "name": "p:main-v1", "cwd": "/w/p"}
    store = {e["id"]: {"role": "primary", "project": "/w/p", "name": e["name"], "sessionId": e["sessionId"],
                       "remote": True}}
    missing = {"installed": False, "what": "the task", "command": "py dispatch.py revive --install"}
    r = D.health([e], store, {e["id"]}, {"loggedIn": True}, trigger=missing)
    assert r["problems"] == 1 and r["revive_trigger"] == missing
    ok = D.health([e], store, {e["id"]}, {"loggedIn": True}, trigger=dict(missing, installed=True))
    assert ok["problems"] == 0
    assert D.health([e], store, {e["id"]}, {"loggedIn": True})["problems"] == 0      # not checked: no problem
