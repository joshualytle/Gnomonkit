"""gnomonkit hooks check: which hook scripts Python can't open, and which folders to allow.

    gnomonkit hooks check [--json]
    gnomonkit hooks active [--plugin NAME] [--json]

Claude Code installs each plugin in a folder named for its version,
<claude config>/plugins/cache/<marketplace>/<plugin>/<version>/, so a new folder appears with every
update. An application-control or allow-list policy that names that folder needs a new exception
each time; one that names the marketplace folder, <claude config>/plugins/cache/<marketplace>/,
keeps working across updates.

`check` reads Claude Code's record of installed plugins (installed_plugins.json in CLAUDE_CONFIG_DIR,
else ~/.claude), takes every Python script each plugin's hooks/hooks.json runs, and tries to open it
the way the hook loader does. It prints the scripts that failed, with the error, and the stable folders
to allow. Exit 0 when every script opens, 1 when one doesn't. It runs with this Python and this
account: a policy that treats Python started by Claude Code differently may still differ.

`active` answers a different question: would an agent that loads only the user's settings (the way a
tool built on the Agent SDK with settingSources ["user"] does, Beluga for one) run this plugin's hooks?
It needs the plugin installed, switched on in the *user* settings (enabledPlugins in settings.json in
the config folder; a plugin enabled only by a project's settings is not loaded there), and every hook
script openable. Run it with CLAUDE_CONFIG_DIR set to the config folder the tool uses. Exit 0 when the
plugin's hooks will run, 1 when not. It reads files only.
"""
from __future__ import annotations

import json
import os
import re

from . import _common as C

SCRIPT = re.compile(r'"\$\{CLAUDE_PLUGIN_ROOT\}/([^"]+?\.py)"')


def register(sub) -> None:
    p = sub.add_parser("hooks", help="which hook scripts Python can't open, and the folders to allow",
                       description=__doc__.split("\n\n")[0])
    hs = p.add_subparsers(dest="hooks_cmd", metavar="<check>")
    q = hs.add_parser("check", help="try to open every installed plugin's hook scripts (reads only)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_check)
    a = hs.add_parser("active", help="would an agent that loads only user settings run this plugin's hooks")
    a.add_argument("--plugin", default="core", help="the plugin to check (default: core)")
    a.add_argument("--json", action="store_true", help="machine-readable output")
    a.set_defaults(func=cmd_active)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_check)


def cache_root() -> str:
    return os.path.join(C.claude_home(), "plugins", "cache")


def stable_folder(install_path: str) -> str:
    """The folder that stays the same across updates: <cache>/<marketplace> for a plugin in Claude Code's
    plugin cache, else the install folder itself (a plugin loaded from a checkout keeps its path)."""
    root = cache_root()
    if C.path_within(install_path, root) and C.normalise_path(install_path) != C.normalise_path(root):
        rel = os.path.relpath(os.path.abspath(install_path), os.path.abspath(root))
        return os.path.join(root, rel.split(os.sep)[0])
    return install_path


def hook_scripts(install_path: str) -> list:
    """The scripts (relative paths, in first-seen order) that the plugin's hooks/hooks.json runs."""
    data = C._read_json(os.path.join(install_path, "hooks", "hooks.json"))
    out: list = []

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "command" and isinstance(v, str):
                    out.extend(m for m in SCRIPT.findall(v) if m not in out)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data.get("hooks") if isinstance(data, dict) else None)
    return out


def installed() -> list:
    """[(plugin key, version, install path)] from installed_plugins.json, each install path once."""
    record = C._read_json(os.path.join(C.claude_home(), "plugins", "installed_plugins.json"))
    plugins = record.get("plugins") if isinstance(record, dict) else None
    out, seen = [], set()
    for key, entries in sorted(plugins.items()) if isinstance(plugins, dict) else ():
        for e in entries if isinstance(entries, list) else [entries]:
            path = e.get("installPath") if isinstance(e, dict) else None
            if not isinstance(path, str) or not path or C.normalise_path(path) in seen:
                continue
            seen.add(C.normalise_path(path))
            out.append((str(key), str(e.get("version") or ""), path))
    return out


def check() -> dict:
    rows, folders = [], []
    for key, version, path in installed():
        scripts = hook_scripts(path)
        if not scripts:
            continue
        folder = stable_folder(path)
        if folder not in folders:
            folders.append(folder)
        for rel in scripts:
            full = os.path.join(path, *rel.split("/"))
            try:
                open(full, "rb").close()
                err = None
            except OSError as e:
                err = "%s: %s" % (type(e).__name__, e.strerror or e)
            rows.append({"plugin": key, "version": version, "script": full, "error": err})
    return {"scripts": rows, "failed": [r for r in rows if r["error"]], "allow": folders,
            "record": os.path.join(C.claude_home(), "plugins", "installed_plugins.json")}


def cmd_check(args) -> int:
    rep = check()
    if getattr(args, "json", False):
        print(json.dumps(rep, indent=1))
        return 1 if rep["failed"] else 0
    if not rep["scripts"]:
        print("No installed plugin runs a Python hook script (read %s)." % rep["record"])
        return 0
    if rep["failed"]:
        print("Hook scripts Python could not open (%d of %d); each of these hooks is skipped:"
              % (len(rep["failed"]), len(rep["scripts"])))
        for r in rep["failed"]:
            print("  %s %s: %s (%s)" % (r["plugin"], r["version"], r["script"], r["error"]))
    else:
        print("All %d hook scripts open." % len(rep["scripts"]))
    print("To allow them by path, allow these folders; they stay the same when a plugin updates "
          "(the version folder inside them changes):")
    for f in rep["allow"]:
        print("  %s" % f)
    return 1 if rep["failed"] else 0


def user_enabled() -> dict:
    """enabledPlugins from the user settings.json in the config folder ({} when absent or unreadable)."""
    data = C._read_json(os.path.join(C.claude_home(), "settings.json"))
    v = data.get("enabledPlugins") if isinstance(data, dict) else None
    return v if isinstance(v, dict) else {}


def active(plugin: str = "core") -> dict:
    """Whether `plugin`'s hooks load for an agent that reads only the user settings: installed, enabled
    there, every hook script openable. `reason` says what is missing (empty when it will run)."""
    enabled = user_enabled()
    rows = [(k, v, p) for k, v, p in installed() if k.split("@")[0] == plugin]
    out = {"plugin": plugin, "config": C.claude_home(), "installed": [k for k, _, _ in rows],
           "enabled_in_user_settings": [], "scripts": 0, "failed": [], "reason": "", "ok": False}
    if not rows:
        out["reason"] = "%s is not installed (no entry in installed_plugins.json)" % plugin
        return out
    on = [(k, v, p) for k, v, p in rows if enabled.get(k) is True]
    out["enabled_in_user_settings"] = [k for k, _, _ in on]
    if not on:
        out["reason"] = ("%s is installed but not switched on in the user settings (enabledPlugins in %s); "
                         "a plugin enabled only by a project's settings is not loaded"
                         % (plugin, os.path.join(C.claude_home(), "settings.json")))
        return out
    for key, version, path in on:
        for rel in hook_scripts(path):
            out["scripts"] += 1
            try:
                open(os.path.join(path, *rel.split("/")), "rb").close()
            except OSError as e:
                out["failed"].append({"plugin": key, "version": version, "script": rel,
                                      "error": "%s: %s" % (type(e).__name__, e.strerror or e)})
    if not out["scripts"]:
        out["reason"] = "%s has no Python hook scripts to run" % plugin
    elif out["failed"]:
        out["reason"] = "%d of %d hook scripts cannot be opened" % (len(out["failed"]), out["scripts"])
    else:
        out["ok"] = True
    return out


def cmd_active(args) -> int:
    rep = active(getattr(args, "plugin", "core") or "core")
    if getattr(args, "json", False):
        print(json.dumps(rep, indent=1))
    elif rep["ok"]:
        print("%s hooks will run: enabled in the user settings of %s, %d hook scripts open."
              % (rep["plugin"], rep["config"], rep["scripts"]))
    else:
        print("%s hooks will NOT run in an agent that loads only the user settings of %s: %s."
              % (rep["plugin"], rep["config"], rep["reason"]))
        for r in rep["failed"]:
            print("  %s %s: %s" % (r["plugin"], r["script"], r["error"]))
    return 0 if rep["ok"] else 1
