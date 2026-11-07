"""Session backends: a read-only `beluga` backend beside Claude Code, and `hooks active`.

Synthetic data only. The "Beluga folder" is a made-up directory under pytest's tmp_path holding a made-up
workspaces.json in the shape the backend reads; nothing here touches a real install, runs a program, or
reads the developer's own settings.
"""
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "interjector"))
sys.path.insert(0, str(ROOT / "plugins" / "core"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from interjector import backends as BK  # noqa: E402
from interjector import board as B  # noqa: E402
from test_session_dispatch import env  # noqa: E402,F401  (a fixture)

import gnomonkit  # noqa: E402


def workspaces(*recs):
    return {"workspaces": list(recs)}


REC_A = {"id": "w1", "projectRoot": "/example/app", "name": "fix the widget", "path": "/example/app-w1",
         "kind": "worktree", "branch": "fix-widget", "createdAt": 1700000000000, "sessionId": "aaaa1111-0000"}
REC_B = {"id": "w2", "projectRoot": "/example/app", "name": "old spike", "path": "/example/app-w2",
         "kind": "worktree", "createdAt": 1690000000000, "archived": True}


@pytest.fixture
def beluga(tmp_path, monkeypatch):
    home = tmp_path / "beluga-home"
    home.mkdir()
    (home / "workspaces.json").write_text(json.dumps(workspaces(REC_A, REC_B)), encoding="utf-8")
    for k in ("GNOMONKIT_DISPATCH_BACKENDS", "GNOMONKIT_DISPATCH_BELUGA_HOME", "BELUGA_HOME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    return home


def digest(folder):
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


# ---- the backend -----------------------------------------------------------------------------------------
def test_rows_have_the_shape_of_a_session_list_entry(beluga):
    rows, err = BK.BelugaBackend(beluga).list()
    assert err is None and [r["id"] for r in rows] == ["beluga:w1", "beluga:w2"]
    a, b = rows
    assert a["backend"] == "beluga" and a["cwd"] == "/example/app-w1" and a["sessionId"] == "aaaa1111-0000"
    assert a["name"] == "fix the widget" and a["branch"] == "fix-widget" and a["startedAt"] == 1700000000000
    assert B._state(a) == "idle"          # a workspace that is not archived: the registry cannot say busy or waiting
    assert B._state(b) == "ended"         # archived: nothing running


def test_the_backend_never_writes_to_the_folder(beluga):
    before = digest(beluga)
    backend = BK.BelugaBackend(beluga)
    backend.list()
    backend.stop("beluga:w1")
    backend.message("beluga:w1", "hello")
    assert digest(beluga) == before and not backend.writable


def test_stop_and_message_say_where_to_do_it(beluga):
    backend = BK.BelugaBackend(beluga)
    assert "stop its agent in Beluga" in backend.stop("beluga:w1")
    assert "send the message in Beluga" in backend.message("beluga:w1", "x")


def test_a_missing_folder_is_no_sessions_and_a_broken_file_is_an_error(tmp_path):
    assert BK.BelugaBackend(tmp_path / "absent").list() == ([], None)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "workspaces.json").write_text("{not json", encoding="utf-8")
    rows, err = BK.BelugaBackend(bad).list()
    assert rows == [] and "not in the shape" in err
    (bad / "workspaces.json").write_text(json.dumps({"workspaces": [{"id": "x"}, "junk", REC_A]}), encoding="utf-8")
    assert [r["id"] for r in BK.BelugaBackend(bad).list()[0]] == ["beluga:w1"]   # entries without a path are skipped


# ---- switching it on ---------------------------------------------------------------------------------------
def test_nothing_is_on_by_default(beluga):
    assert BK.enabled_names() == ([], [])
    assert BK.extra_entries() == ([], None)


def test_the_env_list_enables_it_and_names_mistakes(beluga, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BACKENDS", json.dumps(["claude", "beluga", "Beluga", "other"]))
    names, problems = BK.enabled_names()
    assert names == ["beluga"] and len(problems) == 1 and "other" in problems[0]
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BACKENDS", "nope")
    assert BK.enabled_names() == ([], ["GNOMONKIT_DISPATCH_BACKENDS is not JSON"])


def test_the_home_is_beluga_home_unless_overridden(beluga, monkeypatch, tmp_path):
    monkeypatch.setenv("BELUGA_HOME", str(beluga))
    assert BK.beluga_home() == beluga
    other = tmp_path / "elsewhere"
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BELUGA_HOME", str(other))
    assert BK.beluga_home() == other


def test_extra_entries_read_the_enabled_backend(beluga, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BACKENDS", '["beluga"]')
    monkeypatch.setenv("BELUGA_HOME", str(beluga))
    rows, err = BK.extra_entries()
    assert err is None and len(rows) == 2


def test_a_failing_backend_never_hides_claude_sessions(beluga, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BACKENDS", '["beluga"]')
    monkeypatch.setenv("BELUGA_HOME", str(beluga))
    claude = [{"id": "c1", "sessionId": "c1", "cwd": "/x", "kind": "background", "status": "busy", "name": "n"}]
    monkeypatch.setattr(B, "fetch_agents", lambda: (claude, None))

    def boom(self):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(BK.BelugaBackend, "list", boom)
    entries, err = B.fetch_all()
    assert entries == claude and "beluga backend failed" in err


# ---- dispatch list / stop / the board ---------------------------------------------------------------------------
def test_list_shows_beluga_sessions_only_when_enabled(env, beluga):
    env["agents"]([])
    rc, out, _ = env["run"]("list", "--json", env_extra={"BELUGA_HOME": str(beluga)})
    assert rc == 0 and json.loads(out) == []
    extra = {"BELUGA_HOME": str(beluga), "GNOMONKIT_DISPATCH_BACKENDS": '["beluga"]'}
    rc, out, err = env["run"]("list", "--json", env_extra=extra)
    rows = json.loads(out)
    assert rc == 0, err
    assert [(r["id"], r["state"], r["kind"], r["name"]) for r in rows] == [("beluga:w1", "idle", "beluga", "fix the widget")]
    rc, out, _ = env["run"]("list", "--json", "--all", env_extra=extra)
    assert {r["id"]: r["state"] for r in json.loads(out)} == {"beluga:w1": "idle", "beluga:w2": "ended"}


def test_stop_of_a_beluga_session_is_refused_and_calls_nothing(env, beluga):
    env["agents"]([])
    extra = {"BELUGA_HOME": str(beluga), "GNOMONKIT_DISPATCH_BACKENDS": '["beluga"]'}
    rc, _, err = env["run"]("stop", "beluga:w1", env_extra=extra)
    assert rc == 1 and "stop its agent in Beluga" in err
    assert [c for c in env["calls"]() if "stop" in c["args"]] == []


def test_the_board_counts_beluga_sessions(beluga, monkeypatch, tmp_path):
    monkeypatch.setenv("GNOMONKIT_DISPATCH_BACKENDS", '["beluga"]')
    monkeypatch.setenv("BELUGA_HOME", str(beluga))
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setattr(B, "fetch_agents", lambda: ([], None))
    monkeypatch.setattr(B, "git_info", lambda cwd: {})
    monkeypatch.setattr(B, "host_blocks", lambda now, only=None: [])
    data = B.collect(include_all=True)
    assert data["counts"]["idle"] == 1 and data["counts"]["ended"] == 1
    assert {s["id"] for s in data["sessions"]} == {"beluga:w1", "beluga:w2"}


# ---- hooks active ---------------------------------------------------------------------------------------------
@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = tmp_path / "claude-config"
    install = c / "plugins" / "cache" / "example-market" / "core" / "1.0.0"
    (install / "hooks").mkdir(parents=True)
    (install / "hooks" / "one.py").write_text("print('synthetic')\n", encoding="utf-8")
    cmd = 'exec python "${CLAUDE_PLUGIN_ROOT}/hooks/one.py"'
    (install / "hooks" / "hooks.json").write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": cmd}]}]}}), encoding="utf-8")
    (c / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "core@example-market": [{"scope": "user", "installPath": str(install), "version": "1.0.0"}]}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(c))
    return {"config": c, "install": install}


def active(capsys, *argv):
    rc = gnomonkit.main(["hooks", "active", *argv])
    return rc, capsys.readouterr().out


def test_active_when_installed_enabled_and_openable(cfg, capsys):
    (cfg["config"] / "settings.json").write_text(json.dumps({"enabledPlugins": {"core@example-market": True}}), encoding="utf-8")
    rc, out = active(capsys, "--json")
    rep = json.loads(out)
    assert rc == 0 and rep["ok"] and rep["scripts"] == 1 and rep["enabled_in_user_settings"] == ["core@example-market"]
    rc, out = active(capsys)
    assert rc == 0 and "hooks will run" in out


def test_not_active_when_only_a_project_would_enable_it(cfg, capsys):
    (cfg["config"] / "settings.json").write_text(json.dumps({"enabledPlugins": {}}), encoding="utf-8")
    rc, out = active(capsys)
    assert rc == 1 and "NOT run" in out and "not switched on in the user settings" in out
    (cfg["config"] / "settings.json").write_text(json.dumps({"enabledPlugins": {"core@example-market": False}}), encoding="utf-8")
    assert active(capsys, "--json")[0] == 1


def test_not_active_when_a_script_cannot_be_opened(cfg, capsys):
    (cfg["config"] / "settings.json").write_text(json.dumps({"enabledPlugins": {"core@example-market": True}}), encoding="utf-8")
    (cfg["install"] / "hooks" / "one.py").unlink()
    rc, out = active(capsys)
    assert rc == 1 and "1 of 1 hook scripts cannot be opened" in out and "one.py" in out


def test_not_active_when_not_installed_and_other_plugins_by_name(cfg, capsys):
    (cfg["config"] / "settings.json").write_text(json.dumps({"enabledPlugins": {"core@example-market": True}}), encoding="utf-8")
    rc, out = active(capsys, "--plugin", "absent")
    assert rc == 1 and "absent is not installed" in out


def test_a_missing_settings_file_is_not_active(cfg, capsys):
    assert not os.path.exists(cfg["config"] / "settings.json")
    rc, out = active(capsys)
    assert rc == 1 and "not switched on" in out
