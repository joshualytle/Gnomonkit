"""gnomonkit vscode: the VS Code route for the steps only a person may take.

    gnomonkit vscode steps [--project DIR] [--client terminal|vscode]   each step, VS Code action first
    gnomonkit vscode tasks [--project DIR] [--write]                     the tasks.json entries; --write adds
                                                                          them to DIR/.vscode/tasks.json

The tasks run the guarded commands (`grants add`, `trust sync`, `setup security`, the bench login) in
VS Code's integrated terminal, which is a real terminal: the guards still see a person, and still refuse an
agent's shell. This command only writes the task file; it grants and trusts nothing.
"""
from __future__ import annotations

import json
import os

from . import _common as C
from . import _vscode_route as V


def register(sub) -> None:
    p = sub.add_parser("vscode", help="the VS Code route for terminal-only steps (steps, tasks)",
                       description=__doc__.split("\n\n")[0])
    vs = p.add_subparsers(dest="vscode_cmd", metavar="<steps|tasks>")
    q = vs.add_parser("steps", help="each person-only step, VS Code action first")
    q.add_argument("--project", default=None, help="the project folder (default: the current folder)")
    q.add_argument("--client", choices=("terminal", "vscode", "any"), default=None,
                   help="override the profile's dispatch.primary_client")
    q.set_defaults(func=cmd_steps)
    q = vs.add_parser("tasks", help="print the tasks.json entries, or add them with --write")
    q.add_argument("--project", default=None, help="the project folder (default: the current folder)")
    q.add_argument("--write", action="store_true", help="add them to <project>/.vscode/tasks.json")
    q.set_defaults(func=cmd_tasks)
    p.set_defaults(func=cmd_steps, project=None, client=None)


def cmd_steps(args) -> int:
    from . import setup as S
    project = os.path.abspath(os.path.expanduser(args.project or os.getcwd()))
    client = args.client or S.primary_client()
    titles = {"grants": "Let this project's sessions start, hand off to and stop sessions",
              "trust": "Trust the folder for the Claude Code terminal CLI",
              "bench-login": "Sign in for the bench (a subscription login)",
              "link-allow": "Allow the Claude Code extension to open links (once, before a dispatched tab opens)"}
    for step in V.STEPS:
        print("%s:" % titles[step])
        print(V.handover(step, project=project, client=client))
        print()
    print("An agent may not take these for you: the grants and trust commands refuse a shell that is not a "
          "terminal, and the guard hooks block an agent that tries.")
    return 0


def cmd_tasks(args) -> int:
    project = args.project or os.getcwd()
    if args.write:
        path, result = V.write_tasks(project)
        if result != "written":
            print(result)
            print(json.dumps(V.tasks(), indent=2))
            return 2
        print("Wrote the Gnomonkit tasks to %s. Run them from Terminal > Run Task." % path)
        return 0
    print(json.dumps(V.tasks(), indent=2))
    return 0
