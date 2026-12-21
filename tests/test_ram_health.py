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


def would(i, kind, reason="synthetic reason"):
    """A row of `dispatch.py stop-finished --dry-run --json`: the one classifier ram reads."""
    return {"id": "ab%06d" % i, "key": "ab%06d" % i, "kind": kind, "action": "would stop", "reason": reason}


def test_sessions_stop_exactly_what_stop_finished_would_stop():
    procs = [proc(100 + i, "claude.exe", size=0.5) for i in range(1, 8)] + [
        proc(500, "python.exe", ppid=101, size=0.2, created=200, cmd="python mcp")]
    entries = [entry(1, name="a:main-v1"), entry(2, "working", name="b:main-v1"), entry(3, name="sub:a/x"),
               entry(4, name="sub:c/y"), entry(5, name="c:main-v2"), entry(6, kind="interactive", name="tab"),
               entry(7, name="adhoc")]
    rows = [row(1, "retired", "a:main-v1"), row(2, "retired", "b:main-v1"),
            row(3, "sub", "sub:a/x", parent="a:main-v1"), row(4, "sub", "sub:c/y", parent="c:main-v2"),
            row(5, "primary", "c:main-v2"), row(6, "retired", "tab")]
    # ram's own guesses no longer count: a retired primary or an orphan stops only when dispatch says so.
    assert all(s["stop"] == "" for s in RAM.sessions(procs, entries, rows))
    finished = [would(1, "retired"), would(2, "retired"), would(3, "orphan"),
                {"id": "ab000004", "action": "skip", "reason": "not reported done"}]
    r = RAM.build({}, procs, entries, rows, finished, [])
    by = {s["name"]: s for s in r["sessions"]}
    assert by["a:main-v1"]["stop"].startswith("retired (stop-finished)")
    assert by["a:main-v1"]["children"] == int(0.2 * GB)               # its MCP child counts with it
    assert by["b:main-v1"]["stop"] == ""                               # working here: never, whatever the row says
    assert by["sub:a/x"]["stop"].startswith("orphan (stop-finished)")
    assert by["sub:c/y"]["stop"] == ""                                 # stop-finished skips it
    assert by["c:main-v2"]["stop"] == "" and by["tab"]["stop"] == "" and by["adhoc"]["stop"] == ""


def test_build_sums_what_a_cleanup_frees_and_reads_dry_run_rows():
    procs = [proc(101, "claude.exe", size=1.0), proc(102, "claude.exe", size=0.5),
             proc(300, "dart.exe", ppid=999, size=0.25, cmd="dart language-server")]
    entries = [entry(1, name="a:main-v1"), entry(2, name="sub:a/z")]
    rows = [row(1, "retired", "a:main-v1"), row(2, "sub", "sub:a/z", parent="z:main-v9")]
    finished = [would(1, "retired"), would(2, "done-blocked"), {"id": "zz", "action": "skip"},
                {"id": "ab000002", "action": "stop"}]          # not a dry-run action: ignored
    r = RAM.build({"total": 8 * GB, "free": GB}, procs, entries, rows, finished, [None, "x failed"])
    assert [f["kind"] for f in r["finished"]] == ["retired", "done-blocked"]
    assert r["reclaimable"] == int(1.75 * GB)
    assert r["errors"] == ["x failed"]
    text = RAM.render(r, clean=True, close_editor_too=False)
    assert "1.0 GB free of 8.0 GB" in text and "STOP: retired (stop-finished)" in text and "frees about 1.8 GB" in text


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
                  [would(1, "retired")], [])
    assert RAM.apply(r, close_editor_too=False) == 0
    assert calls == [("stop-finished",)]               # one pass, the watch loop's, which re-reads each session
    assert killed == [300]


# ---- dispatch health ---------------------------------------------------------------------------------
@pytest.fixture
def D(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))   # never the machine's plugin record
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
    caller = "-".join(["9999aaaa", "orch"])          # a recorded primary that is neither session being fixed
    store[caller] = {"role": "primary", "name": "o:main", "sessionId": caller}
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", caller)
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


def _record(*entries, key="core@example-market"):
    """A synthetic installed-plugins record: the shape Claude Code keeps, with made-up folders."""
    return {"version": 2, "plugins": {key: list(entries),
                                      "other@example-market": [{"scope": "project", "projectPath": "/w/z",
                                                                "version": "0.0.1"}]}}


def test_stale_core_lists_project_and_local_installs_older_than_the_user_one(D):
    rec = _record({"scope": "user", "version": "2.3.0"},
                  {"scope": "project", "projectPath": "/w/old", "version": "2.1.9"},
                  {"scope": "local", "projectPath": "/w/older", "version": "1.9.0"},
                  {"scope": "project", "projectPath": "/w/same", "version": "2.3.0"},
                  {"scope": "local", "projectPath": "/w/ahead", "version": "2.4.0"},
                  {"scope": "project", "projectPath": "/w/odd", "version": "not-a-version"})
    got = D.stale_core_installs(rec)
    assert [(s["folder"], s["scope"], s["version"], s["user_version"]) for s in got] == [
        ("/w/old", "project", "2.1.9", "2.3.0"), ("/w/older", "local", "1.9.0", "2.3.0")]
    assert got[0]["command"] == "claude plugin update core@example-market --scope project"
    assert got[1]["command"] == "claude plugin update core@example-market --scope local"


def test_stale_core_is_empty_without_a_user_install_or_a_record(D):
    assert D.stale_core_installs(_record({"scope": "project", "projectPath": "/w/a", "version": "1.0.0"})) == []
    assert D.stale_core_installs(None) == [] and D.stale_core_installs({"plugins": []}) == []


def test_health_counts_and_prints_a_stale_core_install(D, monkeypatch, capsys, tmp_path):
    cfg = tmp_path / "claude-config" / "plugins"
    cfg.mkdir(parents=True)
    import json as _json
    (cfg / "installed_plugins.json").write_text(_json.dumps(_record(
        {"scope": "user", "version": "2.3.0"}, {"scope": "project", "projectPath": "/w/old", "version": "2.1.9"})),
        encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    monkeypatch.setattr(D.B, "fetch_agents", lambda: ([], None))
    monkeypatch.setattr(D.K, "pinned", lambda: set())
    monkeypatch.setattr(D, "_claude_json", lambda *a: {"loggedIn": True})
    monkeypatch.setattr(D.R, "load", lambda: {})
    assert D.main(["health"]) == 1
    out = capsys.readouterr().out
    assert "/w/old" in out and "2.1.9" in out and "2.3.0" in out
    assert "claude plugin update core@example-market --scope project" in out
    assert D.main(["health", "--json"]) == 1
    assert _json.loads(capsys.readouterr().out)["stale_core"][0]["folder"] == "/w/old"


def test_apply_with_yes_runs_off_a_terminal(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))        # the caller check reads this, not the machine's
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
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


# ---- ram: commit charge (Windows) -------------------------------------------------------------------
def winmem(total=32, free=12, limit=64, cfree=10):
    return {"total": int(total * GB), "free": int(free * GB), "commit_limit": int(limit * GB),
            "commit_free": int(cfree * GB)}


def pproc(pid, name, size, private, **kw):
    p = proc(pid, name, size=size, **kw)
    p["private"] = int(private * GB)
    return p


def test_commit_shows_used_limit_free_and_what_no_process_accounts_for():
    procs = [pproc(1, "a.exe", 1.0, 20.0), pproc(2, "a.exe", 1.0, 10.0), pproc(3, "b.exe", 2.0, 4.0)]
    r = RAM.build(winmem(), procs, [], [], [], [], floor=4 * GB)
    c = r["commit"]
    assert (c["used"], c["limit"], c["free"]) == (54 * GB, 64 * GB, 10 * GB)
    assert c["processes"] == 34 * GB and c["unaccounted"] == 20 * GB
    assert c["low"] is False
    by = {g["name"]: g for g in r["groups"]}
    assert by["a"]["private"] == 30 * GB and by["a"]["bytes"] == 2 * GB


def test_commit_below_the_floor_warns_while_ram_looks_free():
    r = RAM.build(winmem(free=13, cfree=3), [pproc(1, "a.exe", 1.0, 2.0)], [], [], [], [], floor=4 * GB)
    assert r["commit"]["low"] is True
    text = RAM.render(r, clean=False, close_editor_too=False)
    assert "13.0 GB free of 32.0 GB" in text
    assert "Commit: 61.0 GB used of 64.0 GB limit, 3.0 GB free" in text
    assert "warning: free commit 3.0 GB is below the 4.0 GB floor" in text
    assert "health: commit LOW" in RAM.health_line(r)


def test_a_floor_of_zero_turns_the_warning_off():
    r = RAM.build(winmem(cfree=0.5), [], [], [], [], [], floor=0)
    assert r["commit"]["low"] is False
    assert "warning" not in RAM.render(r, clean=False, close_editor_too=False)
    assert "health: commit ok" in RAM.health_line(r)


def test_no_commit_numbers_means_no_commit_section():
    r = RAM.build({"total": 8 * GB, "free": GB}, [proc(1, "a")], [], [], [], [], floor=4 * GB)
    assert r["commit"] == {}
    text = RAM.render(r, clean=False, close_editor_too=False)
    assert "Commit" not in text and "private" not in text
    assert RAM.health_line(r) == ""


def test_render_lists_private_commit_beside_working_set_and_the_pagefile():
    pf = RAM.parse_pagefile({"auto": False,
                             "settings": [{"Name": "X:\\pagefile.sys", "InitialSize": 4096, "MaximumSize": 16384}],
                             "usage": [{"Name": "X:\\pagefile.sys", "AllocatedBaseSize": 8192, "CurrentUsage": 1024}]})
    assert pf == {"automatic": False, "files": [{"path": "X:\\pagefile.sys", "initial_mb": 4096, "max_mb": 16384,
                                                 "system_sized": False, "allocated_mb": 8192, "used_mb": 1024}]}
    r = RAM.build(winmem(), [pproc(1, "a.exe", 1.0, 3.0)], [], [], [], [], pagefile=pf, floor=4 * GB)
    text = RAM.render(r, clean=False, close_editor_too=False)
    assert "private 3.0 GB" in text
    assert "not accounted to any process: 51.0 GB" in text
    assert "Page file: set by hand; X:\\pagefile.sys 4.0-16.0 GB, 8.0 GB allocated, 1.0 GB in use" in text


def test_parse_pagefile_system_managed_and_unreadable():
    pf = RAM.parse_pagefile({"auto": True, "settings": None,
                             "usage": {"Name": "X:\\pagefile.sys", "AllocatedBaseSize": 2048, "CurrentUsage": 0}})
    assert pf["automatic"] is True and pf["files"][0]["allocated_mb"] == 2048 and pf["files"][0]["max_mb"] is None
    assert RAM.render_pagefile(pf).startswith("Page file: system managed; X:\\pagefile.sys")
    assert RAM.parse_pagefile(None) == {} and RAM.parse_pagefile("junk") == {}
    assert RAM.render_pagefile({"automatic": False, "files": []}) == "Page file: none (the commit limit is RAM alone)"


def test_parse_pagefile_joins_one_file_named_in_two_cases_and_reads_a_system_sized_file():
    pf = RAM.parse_pagefile({"auto": False,
                             "settings": [{"Name": "x:\\pagefile.sys", "InitialSize": 0, "MaximumSize": 0}],
                             "usage": [{"Name": "X:\\pagefile.sys", "AllocatedBaseSize": 4096, "CurrentUsage": 512}]})
    assert len(pf["files"]) == 1 and pf["files"][0]["allocated_mb"] == 4096
    assert pf["files"][0]["system_sized"] is True
    assert RAM.render_pagefile(pf) == ("Page file: set by hand; X:\\pagefile.sys system-sized, 4.0 GB allocated, "
                                       "0.5 GB in use")


def test_commit_floor_reads_the_profile_and_the_option(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path))
    for name in ("GNOMONKIT_RAM_COMMIT_FLOOR_GB", "CLAUDE_PLUGIN_OPTION_RAM_COMMIT_FLOOR_GB",
                 "CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE", "GNOMONKIT_PERSONAL_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    C._CACHE.clear()
    assert RAM.commit_floor() == 4 * GB
    (tmp_path / "personal.toml").write_text("[ram]\ncommit_floor_gb = 6.5\n", encoding="utf-8")
    C._CACHE.clear()
    assert RAM.commit_floor() == int(6.5 * GB)
    monkeypatch.setenv("GNOMONKIT_RAM_COMMIT_FLOOR_GB", "0")
    assert RAM.commit_floor() == 0
    monkeypatch.setenv("GNOMONKIT_RAM_COMMIT_FLOOR_GB", "lots")
    assert RAM.commit_floor() == 4 * GB                                # unreadable: the default
    C._CACHE.clear()


def test_health_prints_the_commit_line_before_the_primaries_check(monkeypatch, capsys):
    monkeypatch.setattr(RAM, "collect", lambda: RAM.build(winmem(cfree=2), [], [], [], [], [], floor=4 * GB))
    monkeypatch.setattr(RAM, "dispatch_run", lambda *a: print("PRIMARIES") or 0)
    ns = type("A", (), {"clean": False, "apply": False, "yes": False, "close_vscode": False, "health": True,
                        "json": False})()
    assert RAM.cmd_ram(ns) == 1                           # a low commit is a health problem
    out = capsys.readouterr().out
    assert out.index("health: commit LOW") < out.index("PRIMARIES")
