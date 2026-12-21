"""Long-running servers that keep old code after a plugin update (interjector/servers.py) and the health check's
`server-outdated` finding. Synthetic records, versions and process tables only."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
IJ = ROOT / "plugins" / "interjector"
sys.path.insert(0, str(IJ))
sys.path.insert(0, str(IJ / "hooks"))

from interjector import boardserver as BS  # noqa: E402
from interjector import health as HL  # noqa: E402
from interjector import servers as SV  # noqa: E402

NOW = 1_800_000_000.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    cfg = tmp_path / "claude"
    (cfg / "plugins").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    return tmp_path


def installed(home, version: str, scope: str = "user") -> None:
    rec = {"plugins": {"interjector@demo-market": [{"scope": scope, "version": version,
                                                    "installPath": str(home / "cache" / version)}]}}
    (home / "claude" / "plugins" / "installed_plugins.json").write_text(json.dumps(rec), encoding="utf-8")


def plugin(home, version: str) -> Path:
    root = home / "cache" / version
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "interjector", "version": version}),
                                                         encoding="utf-8")
    return root


def procs(*rows):
    return [{"pid": pid, "ppid": 1, "name": "python", "created": created} for pid, created in rows]


def test_a_server_on_the_installed_version_is_not_outdated(home):
    installed(home, "2.0.0")
    SV.register("board", "restart it", pid=4242, root=plugin(home, "2.0.0"), procs=procs((4242, 777)))
    table = procs((4242, 777))
    assert [r["name"] for r in SV.running(table)] == ["board"]
    assert SV.outdated(table) == []


def test_a_server_left_on_an_older_version_is_outdated_with_how_to_restart_it(home):
    installed(home, "2.1.0")
    SV.register("board", "use the logon task", pid=4242, root=plugin(home, "2.0.0"), procs=procs((4242, 777)))
    got = SV.outdated(procs((4242, 777)))
    assert [(r["name"], r["version"], r["installed"], r["restart"]) for r in got] == [
        ("board", "2.0.0", "2.1.0", "use the logon task")]


def test_a_gone_or_recycled_process_is_dropped_not_reported(home):
    installed(home, "2.1.0")
    root = plugin(home, "2.0.0")
    SV.register("board", "x", pid=4242, root=root, procs=procs((4242, 777)))
    if os.name == "nt":                              # the same pid, started later: another process
        assert SV.outdated(procs((4242, 999))) == []
        assert not (SV.servers_dir() / "board.json").exists()
        SV.register("board", "x", pid=4242, root=root, procs=procs((4242, 777)))
    assert SV.outdated(procs((1, 5))) == []          # the pid is not running
    assert not (SV.servers_dir() / "board.json").exists()


def test_nothing_is_said_without_an_install_record_or_a_process_table(home):
    SV.register("board", "x", pid=4242, root=plugin(home, "2.0.0"), procs=procs((4242, 777)))
    assert SV.outdated(procs((4242, 777))) == []     # no installed_plugins.json: no version to compare with
    installed(home, "2.1.0")
    assert SV.outdated([]) == []                     # the process table could not be read
    assert (SV.servers_dir() / "board.json").exists()
    installed(home, "2.1.0", scope="project")
    assert SV.installed_version() == ""              # only the user-scope install counts


def test_unregister_leaves_a_newer_servers_record_alone(home):
    SV.register("board", "x", pid=4242, root=plugin(home, "2.0.0"), procs=procs((4242, 777)))
    SV.unregister("board", pid=1)
    assert (SV.servers_dir() / "board.json").exists()
    SV.unregister("board", pid=4242)
    assert not (SV.servers_dir() / "board.json").exists()
    with pytest.raises(ValueError):
        SV.register("../escape", "x")


def test_the_health_check_reports_an_outdated_server_as_an_alert(home):
    out = HL.evaluate([], NOW, servers=[{"name": "board", "pid": 4242, "version": "2.0.0", "installed": "2.1.0",
                                         "restart": "use the logon task"}])
    f = [x for x in out["findings"] if x["kind"] == "server-outdated"]
    assert [x["id"] for x in f] == ["server-outdated|board"]
    assert "runs interjector 2.0.0 but 2.1.0 is installed" in f[0]["text"] and "use the logon task" in f[0]["text"]
    HL._settle(f, [])
    assert f[0]["severity"] == "alert"
    assert HL.evaluate([], NOW)["findings"] == []


def test_the_board_server_records_itself_while_it_serves_and_drops_the_record_after(home, monkeypatch):
    seen = []

    class Fake:
        token = "synthetic-token-0000"
        server_address = ("127.0.0.1", 4321)

        def serve_forever(self):
            p = SV.servers_dir() / f"{BS.SERVER_NAME}.json"
            seen.append(json.loads(p.read_text(encoding="utf-8")))
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(BS, "make_server", lambda port, run: Fake())
    monkeypatch.setattr(BS.GR, "is_owner", lambda *a, **k: False)
    BS.serve(0, lambda k, a: (0, ""), announce=lambda s: None)
    assert seen and seen[0]["pid"] == os.getpid() and seen[0]["version"] == SV.plugin_version()
    assert seen[0]["restart"] == BS.RESTART_HINT
    assert not (SV.servers_dir() / f"{BS.SERVER_NAME}.json").exists()
