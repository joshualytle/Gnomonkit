"""The VS Code route for person-only steps: handover text names a VS Code action before any terminal
command, the tasks.json contribution is valid, and the guards still refuse a non-terminal shell.

Synthetic data only: folders under pytest's tmp_path.
"""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
sys.path.insert(0, CORE)

import gnomonkit  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402
from gnomonkit_cmds import _vscode_route as V  # noqa: E402
from gnomonkit_cmds import setup  # noqa: E402


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("CLAUDE_PLUGIN_OPTION_") or k.startswith("GNOMONKIT_") or k == "CLAUDE_CONFIG_DIR":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GNOMONKIT_HOME", str(tmp_path / "gk"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    C._CACHE.clear()
    yield tmp_path / "gk"
    C._CACHE.clear()


def cli(capsys, *argv):
    rc = gnomonkit.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


@pytest.mark.parametrize("step", V.STEPS)
def test_each_step_names_vs_code_before_the_terminal(step):
    text = V.handover(step, project="/p", client="vscode")
    assert "VS Code:" in text and "Terminal:" in text
    assert text.index("VS Code:") < text.index("Terminal:")


def test_a_terminal_client_gets_the_terminal_first():
    text = V.handover("grants", project="/p", client="terminal")
    assert text.index("Terminal:") < text.index("VS Code:")


def test_the_link_step_lands_on_the_exact_setting():
    text = V.handover("link-allow", client="vscode")
    assert "vscode://settings/extensions.confirmedUriHandlerExtensionIds" in text


def test_the_remote_checklist_puts_vs_code_before_the_terminal():
    text = setup.remote_checklists(["/p"])
    assert text.index("from VS Code first") < text.index("in a terminal (an agent may not run these for you)")
    assert "Gnomonkit: allow this project's sessions (grants add)" in text


def test_tasks_cover_the_guarded_commands_and_prompt_for_arguments():
    t = V.tasks()
    labels = {x["label"] for x in t["tasks"]}
    assert V.task_label("grants") in labels and V.task_label("trust") in labels
    assert V.task_label("bench-login") in labels
    grants = next(x for x in t["tasks"] if x["label"] == V.task_label("grants"))
    assert grants["args"][1:3] == ["grants", "add"]
    ids = {i["id"] for i in t["inputs"]}
    assert all(a.split(":")[1].rstrip("}") in ids for a in grants["args"] if a.startswith("${input:"))


def test_write_tasks_merges_and_is_idempotent(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".vscode").mkdir(parents=True)
    (proj / ".vscode" / "tasks.json").write_text(json.dumps(
        {"version": "2.0.0", "tasks": [{"label": "mine", "type": "shell", "command": "echo"}]}), encoding="utf-8")
    path, result = V.write_tasks(str(proj))
    assert result == "written"
    V.write_tasks(str(proj))
    data = json.load(open(path, encoding="utf-8"))
    labels = [x["label"] for x in data["tasks"]]
    assert "mine" in labels and labels.count(V.task_label("grants")) == 1


def test_a_commented_tasks_file_is_left_alone(tmp_path):
    proj = tmp_path / "proj"
    (proj / ".vscode").mkdir(parents=True)
    f = proj / ".vscode" / "tasks.json"
    f.write_text('{ // mine\n "version": "2.0.0" }', encoding="utf-8")
    _path, result = V.write_tasks(str(proj))
    assert result.startswith("refused") and f.read_text(encoding="utf-8").startswith("{ // mine")


def test_the_command_prints_steps_and_writes_tasks(capsys, tmp_path):
    rc, out, _ = cli(capsys, "vscode", "steps", "--project", str(tmp_path), "--client", "vscode")
    assert rc == 0 and out.index("VS Code:") < out.index("Terminal:")
    rc, out, _ = cli(capsys, "vscode", "tasks", "--project", str(tmp_path), "--write")
    assert rc == 0 and (tmp_path / ".vscode" / "tasks.json").is_file()


def test_the_guards_still_refuse_a_shell_that_is_not_a_terminal(tmp_path):
    """What a task runs is the same guarded command; an agent running it gets no terminal, so it is refused."""
    env = dict(os.environ, GNOMONKIT_HOME=str(tmp_path / "gk"))
    for args in (["grants", "add", "--from", "/a", "--to", "/b", "--actions", "spawn"], ["setup", "security"]):
        r = subprocess.run([sys.executable, os.path.join(CORE, "gnomonkit.py")] + args, env=env, text=True,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        # The grants name their board route; `setup security` (the wizard) stays at a terminal.
        assert r.returncode == 2 and ("on the board" if args[0] == "grants" else "terminal") in (r.stderr + r.stdout)
    assert not (tmp_path / "gk" / "grants.toml").exists()
