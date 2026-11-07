"""`gnomonkit hooks check` (plugins/core/gnomonkit_cmds/hooks.py): which hook scripts Python can't open,
and the stable folders an allow-list should name.

Synthetic data only: a made-up Claude config folder under pytest's tmp_path, holding a made-up plugin
cache, installed_plugins.json and hooks.json files. The developer's own config is never read.
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)

import gnomonkit  # noqa: E402

LOADER_CMD = ('case "$OSTYPE" in msys*|cygwin*) py=python;; *) py=python3;; esac; '
              'exec "$py" -c "..." "${CLAUDE_PLUGIN_ROOT}/hooks/%s"')


def hooks_json(*scripts):
    return {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": LOADER_CMD % s} for s in scripts]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": LOADER_CMD % scripts[0]}]}]}}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(c))
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    cache = c / "plugins" / "cache" / "example-market"
    good, bad = cache / "alpha" / "1.2.3", cache / "beta" / "0.4.0"
    for root, scripts in ((good, ("one.py", "two.py")), (bad, ("ok.py", "gone.py", "folder.py"))):
        (root / "hooks").mkdir(parents=True)
        (root / "hooks" / "hooks.json").write_text(json.dumps(hooks_json(*scripts)), encoding="utf-8")
    for p in (good / "hooks" / "one.py", good / "hooks" / "two.py", bad / "hooks" / "ok.py"):
        p.write_text("print('synthetic')\n", encoding="utf-8")
    (bad / "hooks" / "folder.py").mkdir()          # a directory: Python can't open it as a file
    no_hooks = cache / "gamma" / "2.0.0"
    no_hooks.mkdir(parents=True)
    dev = tmp_path / "checkout" / "delta"
    (dev / "hooks").mkdir(parents=True)
    (dev / "hooks" / "hooks.json").write_text(json.dumps(hooks_json("d.py")), encoding="utf-8")
    (dev / "hooks" / "d.py").write_text("", encoding="utf-8")
    (c / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "alpha@example-market": [{"scope": "user", "installPath": str(good), "version": "1.2.3"},
                                 {"scope": "project", "installPath": str(good), "version": "1.2.3"}],
        "beta@example-market": [{"scope": "user", "installPath": str(bad), "version": "0.4.0"}],
        "gamma@example-market": [{"scope": "user", "installPath": str(no_hooks), "version": "2.0.0"}],
        "delta@local": [{"scope": "user", "installPath": str(dev)}]}}), encoding="utf-8")
    return {"config": c, "cache": cache, "dev": dev, "bad": bad}


def run(capsys, *argv):
    rc = gnomonkit.main(list(argv))
    return rc, capsys.readouterr().out


def test_names_each_script_python_cannot_open(cfg, capsys):
    rc, out = run(capsys, "hooks", "check")
    assert rc == 1
    assert "Hook scripts Python could not open (2 of 6)" in out
    assert str(cfg["bad"] / "hooks" / "gone.py") in out and "FileNotFoundError" in out
    assert str(cfg["bad"] / "hooks" / "folder.py") in out
    assert os.sep + "one.py" not in out and os.sep + "ok.py" not in out


def test_names_the_stable_folders_to_allow(cfg, capsys):
    rc, out = run(capsys, "hooks", "check", "--json")
    rep = json.loads(out)
    assert rc == 1 and len(rep["scripts"]) == 6 and len(rep["failed"]) == 2
    # one folder per marketplace, without the version, and a checkout keeps its own path
    assert rep["allow"] == [str(cfg["cache"]), str(cfg["dev"])]
    assert all(r["error"] is None for r in rep["scripts"] if not r["script"].endswith(("gone.py", "folder.py")))


def test_all_open_exits_zero(cfg, capsys):
    (cfg["bad"] / "hooks" / "gone.py").write_text("", encoding="utf-8")
    (cfg["bad"] / "hooks" / "folder.py").rmdir()
    (cfg["bad"] / "hooks" / "folder.py").write_text("", encoding="utf-8")
    rc, out = run(capsys, "hooks")
    assert rc == 0 and "All 6 hook scripts open." in out and str(cfg["cache"]) in out


def test_no_record_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
    rc, out = run(capsys, "hooks", "check")
    assert rc == 0 and out.startswith("No installed plugin runs a Python hook script")


def test_the_docs_name_the_folder_and_the_command():
    with open(os.path.join(CORE, "README.md"), encoding="utf-8") as fh:
        readme = fh.read()
    assert "plugins/cache/<marketplace>/" in readme and "hooks check" in readme
