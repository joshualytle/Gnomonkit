"""`gnomonkit sync overlay clear`: terminal only, confirm word, changes only the overlay setting."""
import io
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "core"))

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _syncgate as G  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_")) or k == "CLAUDE_CONFIG_DIR":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    C._CACHE.clear()
    return tmp_path


def cli(capsys, *argv):
    rc = gnomonkit.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def with_overlay(home):
    remote = str(home / "overlay.git")
    cfg = {"overlay": {"remote": remote, "github": "", "branch": ""}, "suggested": {"signers": str(home / "s")}}
    C.atomic_write(G.config_path(), C.dumps(cfg))
    return remote


def typed(monkeypatch, text):
    monkeypatch.setattr(C, "is_terminal", lambda *a, **k: True)
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def test_clear_needs_a_terminal_and_changes_nothing(home, capsys):
    with_overlay(home)
    before = Path(G.config_path()).read_text(encoding="utf-8")
    rc, _, err = cli(capsys, "sync", "overlay", "clear")
    assert rc == 2 and "terminal" in err
    assert Path(G.config_path()).read_text(encoding="utf-8") == before


def test_clear_needs_the_confirm_word(home, capsys, monkeypatch):
    with_overlay(home)
    typed(monkeypatch, "yes\n")
    rc, _, err = cli(capsys, "sync", "overlay", "clear")
    assert rc == 2 and "not confirmed" in err and "overlay" in G.read_config()


def test_clear_removes_the_overlay_and_keeps_the_rest(home, capsys, monkeypatch):
    with_overlay(home)
    typed(monkeypatch, "clear\n")
    rc, out, err = cli(capsys, "sync", "overlay", "clear")
    assert rc == 0, err
    assert "Saved" in out
    cfg = G.read_config()
    assert "overlay" not in cfg and cfg["suggested"]["signers"] == str(home / "s")


def test_clear_with_no_overlay_asks_nothing(home, capsys):
    rc, out, _ = cli(capsys, "sync", "overlay", "clear")
    assert rc == 0 and "nothing to clear" in out and not os.path.exists(G.config_path())
