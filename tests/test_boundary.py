"""gnomonkit boundary: one line per piece, local or remote, with the setting that decides it. Synthetic settings only."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import boundary as B  # noqa: E402

ENV = ("GNOMONKIT_HISTORY", "GNOMONKIT_LESSONS", "GNOMONKIT_ORCHESTRATOR_MODE", "GNOMONKIT_OLLAMA_URL",
       "CLAUDE_PLUGIN_OPTION_OLLAMA_URL", "GNOMONKIT_WORK_REPO", "CLAUDE_PLUGIN_OPTION_WORK_REPO",
       "GNOMONKIT_CORRECTIONS_REPO", "CLAUDE_PLUGIN_OPTION_CORRECTIONS_REPO", "GNOMONKIT_DISPATCH_HOSTS",
       "CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE", "GNOMONKIT_PERSONAL_PROFILE")
NO_BACKEND = {"installed": False, "mcp": False, "where": [], "backends": []}


@pytest.fixture
def home(tmp_path, monkeypatch):
    for n in ENV:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    (tmp_path / "gk").mkdir()
    monkeypatch.setattr(C, "mempalace_status", lambda *a, **k: dict(NO_BACKEND))
    C._CACHE.clear()
    yield tmp_path / "gk"
    C._CACHE.clear()


def profile(home, text):
    (home / "personal.toml").write_text(text, encoding="utf-8")
    C._CACHE.clear()


def rows():
    return {r["piece"]: r for r in B.report()}


def test_defaults_keep_everything_but_the_public_reads_local_or_off(home):
    r = rows()
    assert r["history index"]["where"] == "local" and r["history index"]["setting"] == "memory.history"
    assert r["skill orchestrator"]["where"] == "off"
    assert r["release review summary"]["where"] == "off"
    assert r["learned triggers"]["where"] == "off"
    assert r["dispatch hosts"]["where"] == "local"
    assert r["Remote Control"]["where"] == "local"
    assert r["history companion"]["where"] == "off"
    assert {p for p, x in r.items() if x["where"] == "remote"} == {
        "release review downloads", "plugin update check", "work items"}


def test_profile_settings_move_pieces_to_remote_and_name_the_source(home):
    org = "example" + "-org"
    profile(home, '[orchestrator]\nmode = "api"\n[corrections]\nrepo = "%s/notes"\n[working]\nremote = "yes"\n'
                  '[alerts]\ndestination = "slack"\n[[dispatch.hosts]]\nname = "box-a"\n' % org)
    r = rows()
    assert r["skill orchestrator"]["where"] == "remote" and r["skill orchestrator"]["source"] == "personal profile"
    assert r["learned triggers"]["where"] == "remote" and r["learned triggers"]["value"] == org + "/notes"
    assert r["Remote Control"]["where"] == "remote"
    assert r["alerts"]["where"] == "remote"
    assert r["dispatch hosts"]["where"] == "remote" and r["dispatch hosts"]["value"] == "box-a"


def test_environment_wins_and_a_non_loopback_model_url_is_reported_as_refused(home, monkeypatch):
    profile(home, '[orchestrator]\nmode = "api"\n')
    monkeypatch.setenv("GNOMONKIT_ORCHESTRATOR_MODE", "ollama")
    monkeypatch.setenv("GNOMONKIT_OLLAMA_URL", "http://198.51.100.7:11434")
    r = rows()
    assert r["skill orchestrator"]["source"] == "GNOMONKIT_ORCHESTRATOR_MODE"
    assert r["skill orchestrator"]["where"] == "off" and "loopback" in r["skill orchestrator"]["detail"]
    assert r["release review summary"]["where"] == "off" and "refuses" in r["release review summary"]["detail"]
    monkeypatch.setenv("GNOMONKIT_OLLAMA_URL", "http://127.0.0.1:11434")
    r = rows()
    assert r["skill orchestrator"]["where"] == "local"
    assert r["release review summary"]["where"] == "local"


def test_an_azure_devops_tracker_is_named(home, monkeypatch):
    monkeypatch.setenv("GNOMONKIT_WORK_REPO", "dev.azure.com/" + "org-x/proj-y")
    r = rows()["work items"]
    assert r["where"] == "remote" and "Azure DevOps" in r["detail"] and r["source"] == "GNOMONKIT_WORK_REPO"


def test_a_memory_backend_makes_the_companion_a_check_and_turns_the_own_index_off(home, monkeypatch):
    monkeypatch.setattr(C, "mempalace_status",
                        lambda *a, **k: {"installed": True, "mcp": False, "where": ["x"], "backends": ["mempalace"]})
    r = rows()
    assert r["history companion"]["where"] == "check" and "embedding" in r["history companion"]["detail"]
    assert r["history index"]["where"] == "off"


def test_cli_prints_one_line_per_piece_and_json(home, capsys):
    assert gnomonkit.main(["boundary"]) == 0
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if ln.strip()]
    pieces = rows()
    assert len(lines) == len(pieces) + 1
    assert all(any(ln.startswith(p) for ln in lines) for p in pieces)
    assert gnomonkit.main(["boundary", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {"piece", "where", "setting", "value", "source", "detail"} <= set(data["pieces"][0])


def test_a_failing_piece_is_reported_not_raised(home, monkeypatch):
    def boom():
        raise RuntimeError("synthetic")
    monkeypatch.setattr(B, "PIECES", (boom, B.portal))
    got = B.report()
    assert got[0]["where"] == "check" and "synthetic" in got[0]["detail"] and got[1]["piece"] == "portal"
