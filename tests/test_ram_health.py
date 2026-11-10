"""`gnomonkit ram` (what a cleanup stops) and `dispatch.py health` (each project's primary checked).

Synthetic data only: made-up processes, sessions and records. Nothing here lists, stops or kills a real process.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "plugins" / "core", ROOT / "plugins" / "interjector"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import ram as RAM  # noqa: E402

GB = 1024 ** 3


def proc(pid, name, ppid=1, size=0.1, created=100, cmd=""):
    return {"pid": pid, "ppid": ppid, "name": name, "bytes": int(size * GB), "created": created, "cmd": cmd}


# ---- ram: orphans ------------------------------------------------------------------------------------
def test_a_helper_whose_parent_is_gone_is_an_orphan():
    procs = [proc(1, "init", ppid=0, created=1),
             proc(10, "dart.exe", ppid=999, cmd="dart language-server --protocol=lsp"),
             proc(11, "python.exe", ppid=999, cmd="python -m some_mcp_server")]
    assert [p["pid"] for p in RAM.orphans(procs)] == [10, 11]


def test_a_helper_with_a_live_parent_or_an_unrelated_command_is_left_alone():
    procs = [proc(1, "init", ppid=0, created=1), proc(20, "Code.exe", created=50),
             proc(21, "dart.exe", ppid=20, cmd="dart language-server"),        # parent alive and older
             proc(22, "python.exe", ppid=999, cmd="python my_script.py"),      # not a server by its command line
             proc(23, "notepad.exe", ppid=999, cmd="notepad mcp.txt")]         # not a helper by name
    assert RAM.orphans(procs) == []


def test_a_reused_parent_pid_does_not_hide_an_orphan():
    procs = [proc(1, "init", ppid=0, created=1), proc(30, "other.exe", created=500),   # took the dead parent's pid
             proc(31, "node.exe", ppid=30, created=200, cmd="node mcp-server.js")]
    assert [p["pid"] for p in RAM.orphans(procs)] == [31]


# ---- ram: sessions -----------------------------------------------------------------------------------
def entry(i, state="idle", kind="background", name=None):
    return {"pid": 100 + i, "id": "ab%06d" % i, "sessionId": "ab%06d-0000" % i, "kind": kind, "state": state,
            "name": name or "p%d:job" % i}


def row(i, role, name=None, parent="", state="idle"):
    return {"id": "ab%06d" % i, "role": role, "name": name or "p%d:job" % i, "parent": parent, "state": state}


def test_sessions_stop_only_idle_retired_primaries_and_orphaned_subs():
    procs = [proc(100 + i, "claude.exe", size=0.5) for i in range(1, 8)] + [
        proc(500, "python.exe", ppid=101, size=0.2, created=200, cmd="python mcp")]
    entries = [entry(1, name="a:main-v1"), entry(2, "working", name="b:main-v1"), entry(3, name="sub:a/x"),
               entry(4, name="sub:c/y"), entry(5, name="c:main-v2"), entry(6, kind="interactive", name="tab"),
               entry(7, name="adhoc")]
    rows = [row(1, "retired", "a:main-v1"), row(2, "retired", "b:main-v1"),
            row(3, "sub", "sub:a/x", parent="a:main-v1"), row(4, "sub", "sub:c/y", parent="c:main-v2"),
            row(5, "primary", "c:main-v2"), row(6, "retired", "tab")]
    by = {s["name"]: s for s in RAM.sessions(procs, entries, rows)}
    assert by["a:main-v1"]["stop"] == "retired primary, idle"
    assert by["a:main-v1"]["children"] == int(0.2 * GB)               # its MCP child counts with it
    assert by["b:main-v1"]["stop"] == ""                               # working: never stopped
    assert by["sub:a/x"]["stop"].startswith("idle sub whose primary")  # its primary is retired
    assert by["sub:c/y"]["stop"] == ""                                 # its primary runs
    assert by["c:main-v2"]["stop"] == "" and by["tab"]["stop"] == "" and by["adhoc"]["stop"] == ""


def test_build_counts_finished_subs_once_and_sums_what_a_cleanup_frees():
    procs = [proc(101, "claude.exe", size=1.0), proc(102, "claude.exe", size=0.5),
             proc(300, "dart.exe", ppid=999, size=0.25, cmd="dart language-server")]
    entries = [entry(1, name="a:main-v1"), entry(2, name="sub:a/z")]
    rows = [row(1, "retired", "a:main-v1"), row(2, "sub", "sub:a/z", parent="z:main-v9")]
    finished = [{"id": "ab000002", "action": "stop"}, {"id": "zz", "action": "skip"}]
    r = RAM.build({"total": 8 * GB, "free": GB}, procs, entries, rows, finished, [None, "x failed"])
    assert r["finished"] == []                      # already stopped as an orphaned sub: not listed twice
    assert r["reclaimable"] == int(1.75 * GB)
    assert r["errors"] == ["x failed"]
    text = RAM.render(r, clean=True, close_editor_too=False)
    assert "1.0 GB free of 8.0 GB" in text and "STOP: retired primary" in text and "frees about 1.8 GB" in text


def test_apply_is_refused_off_a_terminal(monkeypatch):
    monkeypatch.setattr(RAM, "collect", lambda: pytest.fail("nothing is collected before the refusal"))
    monkeypatch.setattr(RAM, "_is_terminal", lambda: False)
    ns = type("A", (), {"clean": True, "apply": True, "close_vscode": False, "health": False, "json": False})()
    with pytest.raises(C.CommandError) as e:
        RAM.cmd_ram(ns)
    assert e.value.code == 2


def test_apply_stops_through_dispatch_and_kills_only_orphans(monkeypatch, capsys):
    calls, killed = [], []
    procs = [proc(1, "init", ppid=0, created=1), proc(101, "claude.exe"),
             proc(300, "dart.exe", ppid=999, cmd="dart language-server")]
    monkeypatch.setattr(RAM, "processes", lambda: procs)
    monkeypatch.setattr(RAM, "memory", lambda: {})
    monkeypatch.setattr(RAM, "dispatch_run", lambda *a: calls.append(a) or 0)
    monkeypatch.setattr(RAM, "kill", lambda pid, tree=True: killed.append(pid))
    monkeypatch.setattr(RAM, "SETTLE_S", 0)
    r = RAM.build({}, procs, [entry(1, name="a:main-v1")], [row(1, "retired", "a:main-v1")],
                  [{"id": "ffffffff", "action": "stop"}], [])
    assert RAM.apply(r, close_editor_too=False) == 0
    assert calls == [("stop-finished",), ("stop", "ab000001-0000")]
    assert killed == [300]


# ---- dispatch health ---------------------------------------------------------------------------------
@pytest.fixture
def D(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    path = ROOT / "plugins" / "interjector" / "skills" / "session-dispatch" / "dispatch.py"
    spec = importlib.util.spec_from_file_location("dispatch_health_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def bg(i, state="idle", kind="background", project="/w/p"):
    return {"pid": 900 + i, "status": "idle", "id": "cd%06d" % i, "sessionId": "cd%06d-1111" % i, "kind": kind,
            "state": state, "name": "p:main-v%d" % i, "cwd": project}


def prec(e, **f):
    return dict({"role": "primary", "project": e["cwd"], "name": e["name"], "sessionId": e["sessionId"],
                 "remote": True}, **f)


def problems(r):
    return [(p["fix"], p["what"]) for row in r["projects"] for p in row["problems"]]


def test_a_healthy_primary_has_no_problems(D):
    e = bg(1)
    r = D.health([e], {e["id"]: prec(e)}, {e["id"]}, {"loggedIn": True})
    assert problems(r) == [] and r["problems"] == 0 and r["auth"]["loggedIn"]


def test_health_names_each_problem_and_its_fix(D):
    tab, unpinned, done = bg(1, kind="interactive", project="/w/a"), bg(2, project="/w/b"), bg(3, "done", project="/w/c")
    store = {tab["id"]: prec(tab), unpinned["id"]: prec(unpinned, remote=False), done["id"]: prec(done),
             "old": {"role": "primary", "project": "/w/d", "name": "d:main-v1"}}
    r = D.health([tab, unpinned, done], store, {done["id"]}, {"loggedIn": False},
                 "good: npx thing - Connected\nremote-svc: https://example.invalid/mcp - Needs authentication\n")
    got = problems(r)
    assert ("adopt", "p:main-v1 is a tab: it ends when the editor closes") in got
    assert ("pin", "p:main-v2 is not pinned in agent view: it is parked when idle") in got
    assert any(f == "" and "Remote Control off" in w for f, w in got)
    assert any(f == "" and "p:main-v3 ended its turn" in w for f, w in got)
    assert any(w == "no primary running" for _, w in got)
    assert r["mcp_needs_sign_in"] == ["remote-svc"]
    assert not r["auth"]["loggedIn"] and "/login" in r["auth"]["todo"]


def test_the_tab_pin_and_remote_checks_apply_only_on_the_background_route(D):
    tab, unpinned = bg(1, kind="interactive", project="/w/a"), bg(2, project="/w/b")
    store = {tab["id"]: prec(tab), unpinned["id"]: prec(unpinned, remote=False)}
    args = ([tab, unpinned], store, set(), {"loggedIn": True})
    on = [w for _, w in problems(D.health(*args, background_route=True))]
    assert any("is a tab" in w for w in on) and any("not pinned" in w for w in on)
    assert any("remote clients cannot reach it" in w for w in on) and not any("phone" in w for w in on)
    assert problems(D.health(*args, background_route=False)) == []


def test_health_reads_the_route_from_the_primary_client_setting(D, monkeypatch, capsys):
    tab = bg(1, kind="interactive")
    monkeypatch.setattr(D.B, "fetch_agents", lambda: ([tab], None))
    monkeypatch.setattr(D.K, "pinned", lambda: set())
    monkeypatch.setattr(D, "_claude_json", lambda *a: {"loggedIn": True})
    monkeypatch.setattr(D.R, "load", lambda: {tab["id"]: prec(tab)})
    for client, expect in (("terminal", 1), ("vscode", 0)):
        monkeypatch.setattr(D.R, "setting", lambda name, c=client: c if name == "primary_client" else None)
        assert D.main(["health", "--json"]) == expect


def test_two_running_primaries_and_retired_ones(D):
    a, b, old = bg(1), bg(2), bg(3)
    store = {a["id"]: prec(a), b["id"]: prec(b), old["id"]: prec(old, retired="2026-01-01")}
    r = D.health([a, b, old], store, {a["id"], b["id"]}, {"loggedIn": True})
    assert [w for _, w in problems(r)] == ["2 primaries running"]


def test_health_fix_is_refused_off_a_terminal(D, monkeypatch, capsys):
    monkeypatch.setattr(D.B, "fetch_agents", lambda: pytest.fail("nothing is read before the refusal"))
    assert D.main(["health", "--fix"]) == 2
    assert "needs --yes" in capsys.readouterr().err


def test_health_fix_with_yes_pins_but_never_adopts_off_a_terminal(D, monkeypatch, capsys):
    tab, unpinned = bg(1, kind="interactive", project="/w/a"), bg(2, project="/w/b")
    store = {tab["id"]: prec(tab), unpinned["id"]: prec(unpinned)}
    pinned = []
    monkeypatch.setattr(D.R, "setting", lambda name: "terminal" if name == "primary_client" else None)
    monkeypatch.setattr(D.B, "fetch_agents", lambda: ([tab, unpinned], None))
    monkeypatch.setattr(D.R, "load", lambda: store)
    monkeypatch.setattr(D.K, "pinned", lambda: set())
    monkeypatch.setattr(D.K, "set_pin", lambda sid, on=True: pinned.append(sid))
    monkeypatch.setattr(D, "_claude_json", lambda *a: {"loggedIn": True})
    monkeypatch.setattr(D, "_ask", lambda q: pytest.fail("nothing is asked off a terminal"))
    monkeypatch.setattr(D.R, "update", lambda *a, **k: None)
    D.main(["health", "--fix", "--yes"])
    assert pinned == [unpinned["id"]]
    assert "pinned" in capsys.readouterr().out


def test_apply_with_yes_runs_off_a_terminal(monkeypatch, capsys):
    monkeypatch.setattr(RAM, "_is_terminal", lambda: False)
    monkeypatch.setattr(RAM, "collect", lambda: RAM.build({}, [], [], [], [], []))
    monkeypatch.setattr(RAM, "apply", lambda r, close: 0)
    ns = type("A", (), {"clean": True, "apply": True, "yes": True, "close_vscode": False, "health": False,
                        "json": False})()
    assert RAM.cmd_ram(ns) == 0


class _R:
    def __init__(self, rc, out=""):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def test_close_editor_asks_again_until_no_window_is_left():
    codes = iter([0, 0, 0, 128])
    calls, waits = [], []

    def run():
        calls.append(1)
        return _R(next(codes), "no such process")

    assert RAM.close_editor(run=run, wait=waits.append) is None
    assert len(calls) == 4 and len(waits) == 3


def test_close_editor_stops_after_its_tries_and_reports_no_editor():
    calls = []

    def run():
        calls.append(1)
        return _R(0)

    assert RAM.close_editor(run=run, wait=lambda s: None, tries=3) is None and len(calls) == 3
    assert RAM.close_editor(run=lambda: _R(128, "ERROR: not found"), wait=lambda s: None) == "ERROR: not found"
