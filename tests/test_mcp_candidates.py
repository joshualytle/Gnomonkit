"""gnomonkit mcp status --candidates: stdio MCP server commands that run once per session, not shared yet.

Synthetic only: a made-up process list and server table. Nothing here lists, stops or reads a real process.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins" / "core"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from gnomonkit_cmds import mcp as M  # noqa: E402
from gnomonkit_cmds import ram as RAM  # noqa: E402

MB = 2 ** 20
NODE = '"Z:\\tools\\node\\node.exe"'


def proc(pid, name, ppid=1, mb=10, cmd="", created=100):
    return {"pid": pid, "ppid": ppid, "name": name, "bytes": mb * MB, "created": created, "cmd": cmd}


def sessions(n, start=100):
    return [proc(start + i, "claude.exe", ppid=1, mb=300, cmd="claude", created=10) for i in range(n)]


def test_one_server_per_session_is_a_candidate_with_its_copies_and_memory():
    procs = [proc(1, "explorer.exe", ppid=0, created=1)] + sessions(3)
    for i in range(3):
        procs.append(proc(200 + i, "node.exe", ppid=100 + i, mb=40, cmd="%s Z:\\srv\\docs\\index.js --stdio" % NODE))
        procs.append(proc(300 + i, "node.exe", ppid=200 + i, mb=10, cmd="node worker.js", created=150))
    rows = M.candidates(procs, {})
    assert len(rows) == 1
    r = rows[0]
    assert r["command"] == "node Z:\\srv\\docs\\index.js --stdio"
    assert r["copies"] == 3 and r["bytes"] == 3 * 50 * MB                # each copy's helper counts with it
    assert r["pids"] == [200, 201, 202] and r["listed"] is None


def test_a_server_listed_in_mcp_toml_is_named():
    procs = sessions(2) + [proc(200 + i, "python.exe", ppid=100 + i, cmd="python -m docs_search_server")
                           for i in range(2)]
    specs = {"docs-search": {"command": ["python", "-m", "docs_search_server"]}}
    assert M.candidates(procs, specs)[0]["listed"] == "docs-search"


def test_what_is_not_a_repeated_stdio_server_is_left_out():
    procs = sessions(3) + [
        proc(200, "python.exe", ppid=100, cmd="python -m only_one_server"),           # one copy
        proc(210, "python.exe", ppid=100, cmd="python gnomonkit.py mcp relay docs"),  # the relay itself
        proc(211, "python.exe", ppid=101, cmd="python gnomonkit.py mcp relay docs"),
        proc(220, "dart.exe", ppid=100, cmd="dart language-server --protocol=lsp"),   # a language server
        proc(221, "dart.exe", ppid=101, cmd="dart language-server --protocol=lsp"),
        proc(230, "bash.exe", ppid=100, cmd="bash -c pytest"),                        # a tool's shell
        proc(231, "bash.exe", ppid=101, cmd="bash -c pytest"),
        proc(240, "python.exe", ppid=230, cmd="python -m pytest"),                    # what the shell runs
        proc(241, "python.exe", ppid=231, cmd="python -m pytest"),
        proc(250, "notepad.exe", ppid=100, cmd="notepad"),                            # not a server runtime
        proc(251, "notepad.exe", ppid=101, cmd="notepad"),
    ]
    assert M.candidates(procs, {}) == []


def test_a_server_started_through_cmd_and_npx_counts_once_per_session():
    procs = sessions(2)
    for i in range(2):
        procs += [proc(200 + i, "cmd.exe", ppid=100 + i, mb=2, cmd="cmd.exe /c npx -y some-mcp-server"),
                  proc(210 + i, "node.exe", ppid=200 + i, mb=30, cmd="%s npx-cli.js -y some-mcp-server" % NODE),
                  proc(220 + i, "node.exe", ppid=210 + i, mb=60, cmd="node some-mcp-server/dist/index.js")]
    rows = M.candidates(procs, {})
    assert [(r["command"], r["copies"], r["bytes"]) for r in rows] == [
        ("node npx-cli.js -y some-mcp-server", 2, 2 * 90 * MB)]


def test_an_orphaned_server_named_mcp_still_counts():
    procs = [proc(200 + i, "uvx.exe", ppid=999, cmd="uvx some-mcp-tool") for i in range(2)]
    assert M.candidates(procs, {})[0]["copies"] == 2


def test_status_candidates_prints_each_command(monkeypatch, capsys):
    procs = sessions(2) + [proc(200 + i, "python.exe", ppid=100 + i, mb=50, cmd="python -m a_server")
                           for i in range(2)]
    monkeypatch.setattr(M, "servers", lambda: {})
    monkeypatch.setattr(RAM, "processes", lambda: procs)
    ns = type("A", (), {"json": False, "candidates": True})()
    assert M.cmd_status(ns) == 0
    out = capsys.readouterr().out
    assert "x2" in out and "100 MB" in out and "python -m a_server" in out and "not in mcp.toml" in out
    ns.json = True
    assert M.cmd_status(ns) == 0
    assert json.loads(capsys.readouterr().out)[0]["copies"] == 2


def test_status_candidates_says_so_when_nothing_repeats(monkeypatch, capsys):
    monkeypatch.setattr(M, "servers", lambda: {})
    monkeypatch.setattr(RAM, "processes", lambda: sessions(2))
    assert M.cmd_status(type("A", (), {"json": False, "candidates": True})()) == 0
    assert "no MCP server command runs more than once" in capsys.readouterr().out


def test_ram_names_the_repeated_servers_in_one_line():
    rep = [{"command": "python -m a_server", "copies": 3, "bytes": 3 * 512 * MB, "pids": [1, 2, 3], "listed": None}]
    r = RAM.build({}, [], [], [], [], [], repeated=rep)
    text = RAM.render(r, clean=False, close_editor_too=False)
    assert "MCP servers running once per session: 1 command, 3 copies, 1.5 GB" in text
    assert "gnomonkit mcp status --candidates" in text
    assert "MCP servers running once" not in RAM.render(RAM.build({}, [], [], [], [], []), False, False)
