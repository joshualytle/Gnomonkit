#!/usr/bin/env python3
"""UserPromptSubmit: when a prompt needs a browser and the browser plugin is off for this project, give the
one command that turns it on here only.

WHY. A browser automation plugin (Playwright's, by default) holds a browser per session and cannot be
shared between sessions, so people switch it off user-wide and keep it on only in the projects that
need it (docs/RAM.md). A session in a project without it then has no browser tools: it fails, or asks the
user to edit settings files by hand. This hook notices the browser task first and hands the agent the
command that enables the plugin at local scope, which writes the project's untracked
`.claude/settings.local.json` and leaves the tracked settings and every other project alone.

WHEN IT FIRES. All of these:
  - the prompt reads like a browser task: open or visit a page, click or fill something on it, take a
    screenshot of it, check how it renders, or drive a named browser tool. Code about browsers ("add a
    playwright test", "fix the browser bug in utils.js") and browsers as a topic stay quiet;
  - one of the browser plugins (the `browser.plugins` setting, default the Playwright plugin) is
    installed (installed_plugins.json in the Claude config folder), so it is the user's to switch on;
  - none of them is enabled for this session: enabledPlugins in the user settings, then the project's
    .claude/settings.json, then .claude/settings.local.json, the most specific file winning;
  - it has not already said so in this session (one marker per session under ~/.gnomonkit/browser-nudge/).

The agent is told not to run the command itself: it changes the user's settings, so the user runs it
(`! <command>` in the prompt runs it in the session's folder) and then /reload-plugins.

Never blocks, never echoes the prompt back, never calls the network. GNOMONKIT_BROWSER_NUDGE=off turns it
off. Any failure exits 0 silently.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

DEFAULT_PLUGINS = ["playwright@claude-plugins-official"]
MIN_WORDS = 4
KEEP_DAYS = 7  # session markers older than this are removed

_FENCE = re.compile(r"```.*?(```|$)", re.S)
_INLINE = re.compile(r"`[^`\n]*`")

_PAGE = r"(page|site|website|web ?app|app|dashboard|portal|ui|form|screen|home ?page|landing page|login page|tab)"
# A browser task. Fixtures in test_browser_nudge.py hold synthetic prompts that must fire and prompts that
# must stay quiet (detector-calibration).
_TASK = re.compile("|".join([
    r"\b(open|load|view|check|test|try|look at|see|show)\b[^.?!\n]{0,60}\bin (a|the|your) (browser|web browser)\b",
    r"\bin (the |a )?(browser|chrome|firefox|edge|safari)\b",
    r"\b(open|visit|load|browse to|navigate to|go to)\s+(https?://|localhost\b|127\.0\.0\.1\b)",
    r"\b(open|visit|load|browse to|navigate to|go to)\s+(the |that |this |our )?(\w+ )?" + _PAGE + r"\b",
    r"\b(take|grab|capture) (a |an )?screenshots? of\b",
    r"\bscreenshot (of )?(the |this |that )?(\w+ )?" + _PAGE + r"\b",
    r"\bclick (on )?(the |a )?(\w+ ){0,3}(button|link|tab|menu|checkbox|icon)\b",
    r"\bfill (in|out) (the |a )?(\w+ )?form\b",
    r"\b(log ?in|sign ?in) (to|on) (the )?(\w+ )?(site|website|web ?app|dashboard|portal|staging|admin)\b",
    r"\b(check|see|verify|confirm) (that |how |whether |if )?(the )?(\w+ )?" + _PAGE +
    r" (renders|looks|loads|displays|works)\b",
    r"\b(use|with|using|via|through) (the )?(playwright|puppeteer|selenium|a headless browser|browser automation)\b",
]), re.I)
# Code about browsers: the answer is a change to code, which needs no browser plugin.
_CODE = re.compile(
    r"\b(fix|refactor|implement|rename|write|add|create|update|edit|change|delete|remove) (a |an |the |our )?"
    r"(\w+ ){0,2}(test|tests|spec|function|method|class|module|config|configuration|bug|script|helper|hook|"
    r"component)\b|"
    r"\.(py|js|ts|tsx|jsx|mjs|cjs|go|rs|java|kt|cs|rb|php|dart|swift|sh|ps1|json|ya?ml|toml)\b", re.I)


def _clean(prompt: str) -> str:
    return _INLINE.sub(" ", _FENCE.sub(" ", prompt or ""))


def wants_browser(prompt: str) -> bool:
    text = _clean(prompt)
    if len(re.findall(r"[A-Za-z0-9]+", text)) < MIN_WORDS:
        return False
    if _CODE.search(text):
        return False
    return bool(_TASK.search(text))


# ---- settings ---------------------------------------------------------------------------------------
def claude_home() -> str:
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def gnomonkit_home() -> str:
    return os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")


def read_json(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001 - missing or unreadable: treated as empty
        return None


def browser_plugins() -> list:
    """The browser.plugins setting (personal profile), else the default. Never raises."""
    try:
        core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if core not in sys.path:
            sys.path.append(core)
        from gnomonkit_cmds import _common
        v = _common.checked_profile_value("browser.plugins")
        if v:
            return [str(x) for x in v if str(x).strip()]
    except Exception:  # noqa: BLE001 - the profile is optional
        pass
    return list(DEFAULT_PLUGINS)


def enabled_here(home: str, cwd: str) -> dict:
    """enabledPlugins as this session sees it: user, then project, then local settings."""
    merged: dict = {}
    for path in (os.path.join(home, "settings.json"),
                 os.path.join(cwd, ".claude", "settings.json"),
                 os.path.join(cwd, ".claude", "settings.local.json")):
        d = read_json(path)
        ep = d.get("enabledPlugins") if isinstance(d, dict) else None
        if isinstance(ep, dict):
            merged.update(ep)
    return merged


def installed(home: str) -> set:
    d = read_json(os.path.join(home, "plugins", "installed_plugins.json"))
    plugins = d.get("plugins") if isinstance(d, dict) else None
    return set(plugins) if isinstance(plugins, dict) else set()


def plugin_to_enable(cwd: str):
    """The browser plugin to switch on here, or None when one is already on or none is installed."""
    home = claude_home()
    wanted = browser_plugins()
    enabled = enabled_here(home, cwd)
    if any(enabled.get(p) is True for p in wanted):
        return None
    have = installed(home)
    for p in wanted:
        if p in have:
            return p
    return None


# ---- once per session ----------------------------------------------------------------------------
def _marker(session: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:120]
    return os.path.join(gnomonkit_home(), "browser-nudge", safe)


def already_said(session: str) -> bool:
    return bool(session) and os.path.exists(_marker(session))


def mark_said(session: str) -> None:
    if not session:
        return
    path = _marker(session)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("")
        cutoff = time.time() - KEEP_DAYS * 86400
        folder = os.path.dirname(path)
        for name in os.listdir(folder):
            p = os.path.join(folder, name)
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except OSError:
                pass
    except OSError:
        pass


def note(plugin: str) -> str:
    cmd = "claude plugin enable %s --scope local" % plugin
    return ("GNOMONKIT: this task needs a browser, and the browser plugin %s is installed but not enabled for "
            "this project, so its tools are not loaded. Before trying it another way, tell the user in one "
            "line, with the command: `%s` (it switches the plugin on for this project only, in its untracked "
            ".claude/settings.local.json, and leaves the tracked settings and other projects alone). They can "
            "type `! %s` here to run it in this session's folder, then /reload-plugins. Do not run it "
            "yourself: it changes their settings. Do not ask them to edit settings files, enable it at user "
            "or project scope, or uninstall anything." % (plugin, cmd, cmd))


def _off() -> bool:
    return os.environ.get("GNOMONKIT_BROWSER_NUDGE", "").strip().lower() in ("0", "off", "false", "no")


def main() -> int:
    try:
        if _off():
            return 0
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict):
            return 0
        prompt = str(data.get("prompt") or "")
        if not wants_browser(prompt):
            return 0
        session = str(data.get("session_id") or "")
        if already_said(session):
            return 0
        cwd = str(data.get("cwd") or os.getcwd())
        plugin = plugin_to_enable(cwd)
        if not plugin:
            return 0
        mark_said(session)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": note(plugin)}}))
    except Exception:  # noqa: BLE001 -- a hook must never break the session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
