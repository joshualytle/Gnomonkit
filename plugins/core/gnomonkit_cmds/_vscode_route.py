"""The VS Code route for each step only a person may take.

Four steps are terminal-only by design: `grants add`, trusting a folder, the bench's subscription login
and the one-time "allow this extension to open links" click. Someone who works from VS Code (and a phone)
has no terminal to open, so each step has a VS Code action that comes first in the text handed over, with
the terminal command second:

    task      a tasks.json entry (`gnomonkit vscode tasks --write`) that runs the guarded command in the
              integrated terminal, which is a real terminal: the grants and trust guards still see a person
              and still refuse an agent's shell. A task adds no way round them.
    setting   a vscode://settings/<id> link that lands on the exact setting.

Nothing here runs a step or changes a permission.
"""
from __future__ import annotations

import json
import os

from . import _common as C

LINK_SETTING = "extensions.confirmedUriHandlerExtensionIds"
LINK_EXTENSION = "anthropic.claude-code"
TASK_PREFIX = "Gnomonkit: "

# step key -> (task label, the guarded command's arguments after the gnomonkit script, or None for a raw command)
STEPS = ("grants", "trust", "bench-login", "link-allow")


def settings_link(setting: str = LINK_SETTING) -> str:
    return "vscode://settings/" + setting


def task_label(step: str) -> str:
    return TASK_PREFIX + {
        "grants": "allow this project's sessions (grants add)",
        "trust": "trust my folders (trust sync)",
        "bench-login": "sign in for the bench (Claude login)",
        "security": "security setup",
    }[step]


def tasks() -> dict:
    """The tasks.json contribution: tasks and the inputs they prompt for."""
    prog = C.python_name()
    script = C.gnomonkit_script()

    def shell(label: str, args: list, group_inputs: list | None = None, env: dict | None = None) -> dict:
        t = {"label": label, "type": "shell", "command": prog, "args": [script] + args,
             "presentation": {"reveal": "always", "panel": "dedicated", "focus": True, "clear": True},
             "problemMatcher": []}
        if env:
            t["options"] = {"env": env}
        return t

    return {
        "tasks": [
            shell(task_label("grants"), ["grants", "add", "--from", "${input:gnomonkitFrom}",
                                         "--to", "${input:gnomonkitTo}", "--actions", "${input:gnomonkitActions}"]),
            shell(task_label("trust"), ["trust", "sync"]),
            shell(task_label("security"), ["setup", "security"]),
            {"label": task_label("bench-login"), "type": "shell", "command": "claude", "args": ["auth", "login"],
             "options": {"env": {"CLAUDE_CONFIG_DIR": "${input:gnomonkitAuthDir}"}},
             "presentation": {"reveal": "always", "panel": "dedicated", "focus": True, "clear": True},
             "problemMatcher": []},
        ],
        "inputs": [
            {"id": "gnomonkitFrom", "type": "promptString", "description": "Sessions started from this folder",
             "default": "${workspaceFolder}"},
            {"id": "gnomonkitTo", "type": "promptString", "description": "may act on this folder",
             "default": "${workspaceFolder}"},
            {"id": "gnomonkitActions", "type": "promptString", "description": "Actions to allow",
             "default": "spawn,handoff,stop"},
            {"id": "gnomonkitAuthDir", "type": "promptString",
             "description": "Folder to keep the bench's login in (the folder you pass to bench --auth-dir)"},
        ],
    }


def merge(existing: dict | None) -> dict:
    """tasks.json with our tasks and inputs added or refreshed by label/id; everything else kept."""
    out = dict(existing or {})
    out.setdefault("version", "2.0.0")
    mine = tasks()
    for key, ident in (("tasks", "label"), ("inputs", "id")):
        have = [x for x in out.get(key, []) if not (isinstance(x, dict) and
                                                    str(x.get(ident, "")).startswith(
                                                        TASK_PREFIX if ident == "label" else "gnomonkit"))]
        out[key] = have + mine[key]
    return out


def write_tasks(project: str) -> tuple[str, str]:
    """Add the tasks to <project>/.vscode/tasks.json. Returns (path, "written" | "refused: why").
    A tasks.json that is not plain JSON (comments) is left alone: the block is printed instead."""
    path = os.path.join(os.path.abspath(os.path.expanduser(project)), ".vscode", "tasks.json")
    existing = None
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                existing = json.load(fh)
            if not isinstance(existing, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as e:
            return path, "refused: %s is not plain JSON (%s); merge the tasks by hand" % (path, e)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(merge(existing), fh, indent=2)
        fh.write("\n")
    return path, "written"


def handover(step: str, *, project: str = "<project folder>", client: str | None = None) -> str:
    """The text for one step: the VS Code action first, the terminal command second. `client` is the
    profile's primary client; 'terminal' puts the terminal command first for someone who prefers it."""
    prog = C.command_line
    if step == "grants":
        vs = ("run the task \"%s\" (Terminal > Run Task, or Ctrl+Shift+P > Tasks: Run Task); the task asks for "
              "the folders and actions, then you type the confirmation word." % task_label("grants"))
        term = '%s grants add --from "%s" --to "%s" --actions spawn,handoff,stop' % (prog("").rstrip(), project, project)
    elif step == "trust":
        vs = ("run the task \"%s\" (Terminal > Run Task), or open the folder in VS Code and accept "
              "its \"Do you trust the authors\" prompt, then start `claude` there once from the integrated terminal."
              % task_label("trust"))
        term = "run `claude` once in %s and accept the trust prompt, or %s" % (project, prog("trust", "sync"))
    elif step == "bench-login":
        vs = ("run the task \"%s\" (Terminal > Run Task); it signs in inside the integrated terminal "
              "and keeps the login in the folder you give it." % task_label("bench-login"))
        term = "CLAUDE_CONFIG_DIR=<auth folder> claude auth login, then pass that folder to the bench's --auth-dir"
    elif step == "link-allow":
        vs = ("answer \"Allow 'Claude Code' extension to open this URI?\" with Don't ask again, or "
              "open %s (Settings) and add %s." % (settings_link(), LINK_EXTENSION))
        term = "none: the setting is VS Code's own, so there is no command"
    else:
        raise ValueError("unknown step %r" % step)
    if client == "terminal":
        return "  Terminal: %s\n  VS Code: %s" % (term, vs)
    return "  VS Code: %s\n  Terminal: %s" % (vs, term)
