"""No subprocess call in shipped plugin code may open a console window on Windows.

A parent with no console (a background service, a GUI-subsystem interpreter) gives every console child
its own visible window unless the call passes the no-window creation flag. This scans the source of every
shipped plugin and fails on a call that neither sets the flag nor is on the commented allow-list below.
"""
from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "plugins"
CALLS = {"run", "Popen", "check_output", "check_call", "call"}

# Calls that must show a window or are not shipped runtime code. Key: (path relative to plugins/, enclosing function).
# Every entry needs a reason; an entry that no longer matches a call fails the test, so the list cannot rot.
_PS = "reads the process table with ps on Linux or macOS, where there is no console window to open"
ALLOW: dict[tuple[str, str], str] = {
    ("core/gnomonkit_cmds/_gamemode.py", "process_names"): _PS,
    ("core/gnomonkit_cmds/ram.py", "processes"): _PS,
    ("core/hooks/gk_grants.py", "_posix_processes"): _PS,
    ("interjector/hooks/gk_grants.py", "_posix_processes"): _PS,
    ("interjector/interjector/cleanup.py", "processes"): _PS,
    ("interjector/interjector/revive.py", "boot_time"): "macOS only (sysctl), no console window exists there",
    ("core/gnomonkit_cmds/ramwatch.py", "cmd_diagnose"):
        "runs only in an elevated terminal the user is looking at; the report must print into that window",
    ("interjector/skills/session-dispatch/dispatch.py", "cmd_attach"):
        "an interactive `claude attach` in the user's own terminal; it must use that console",
    # With the flag a child that has no output redirect gets its own hidden console, so its output (and any
    # prompt) never reaches the terminal the user is reading.
    ("core/gnomonkit_cmds/ram.py", "dispatch_run"): "prints the child's report and prompts on the user's terminal",
    ("core/gnomonkit_cmds/jobqueue.py", "run_command"):
        "`queue run` passes the job's output through to the caller's terminal; whether the job shows a window is "
        "the queue's own hidden-desktop and --window logic",
}


def _flag_ok(call: ast.Call, fn_src: str) -> bool:
    """The call passes the flag itself, or a variable / **kwargs that its own function builds with it."""
    named = False
    for kw in call.keywords:
        if kw.arg == "creationflags":
            if "NO_WINDOW" in ast.unparse(kw.value):
                return True
            named = isinstance(kw.value, ast.Name)
        elif kw.arg is None:
            named = named or True
    return named and "NO_WINDOW" in fn_src


def _shipped(path: pathlib.Path) -> bool:
    name = path.name
    return not (name.startswith("test_") or name == "live_test.py" or name == "conftest.py")


def _scan():
    found, allowed_seen = [], set()
    for path in sorted(PLUGINS.rglob("*.py")):
        if not _shipped(path):
            continue
        rel = path.relative_to(PLUGINS).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            via_module = (isinstance(node.func, ast.Attribute) and node.func.attr in CALLS
                          and isinstance(node.func.value, ast.Name) and node.func.value.id in ("subprocess", "sp"))
            # `runner(...)` is subprocess.run passed in by the portal; other runners are not subprocess calls
            via_injected = (isinstance(node.func, ast.Name) and node.func.id == "runner"
                            and any(k.arg == "capture_output" for k in node.keywords))
            if not (via_module or via_injected):
                continue
            fn, fn_src, cur = "<module>", "", node
            while cur in parents:
                cur = parents[cur]
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    body = cur.body
                    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                        body = body[1:]                      # the docstring is not code that sets a flag
                    fn, fn_src = cur.name, "\n".join(ast.unparse(s) for s in body)
                    break
            key = (rel, fn)
            if _flag_ok(node, fn_src):
                continue
            if key in ALLOW:
                allowed_seen.add(key)
                continue
            found.append("%s:%d in %s()" % (rel, node.lineno, fn))
    return found, allowed_seen


def test_every_shipped_subprocess_call_hides_its_console_window():
    found, _ = _scan()
    assert not found, (
        "subprocess call(s) without creationflags=...CREATE_NO_WINDOW (a windowless parent would open a console "
        "window for each); pass the flag, or add a commented ALLOW entry if the call must show a window:\n  "
        + "\n  ".join(found))


def test_no_other_way_to_start_a_program_hides_from_the_scan():
    # The scan only sees `subprocess.<call>`; `from subprocess import run`, a module alias or os.system would slip by.
    bad = []
    for path in sorted(PLUGINS.rglob("*.py")):
        if not _shipped(path):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                bad.append("%s:%d from subprocess import" % (path.name, node.lineno))
            elif isinstance(node, ast.Import):
                bad += ["%s:%d import subprocess as %s" % (path.name, node.lineno, a.asname)
                        for a in node.names if a.name == "subprocess" and a.asname and a.asname != "sp"]
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and isinstance(node.func.value, ast.Name) and node.func.value.id == "os"
                  and node.func.attr in ("system", "popen")):
                bad.append("%s:%d os.%s" % (path.name, node.lineno, node.func.attr))
    assert not bad, "start programs with subprocess.<call> and the no-window flag, so the scan sees them: %s" % bad


def test_allow_list_has_no_stale_entries():
    _, seen = _scan()
    assert set(ALLOW) <= seen, "stale ALLOW entries: %s" % sorted(set(ALLOW) - seen)
