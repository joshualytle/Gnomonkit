#!/usr/bin/env python3
"""Fixtures for browser_nudge: a browser task with the browser plugin off for this project gets the one
local-scope enable command; anything else stays quiet.

Every prompt and settings file here is synthetic, built in temporary folders (a fake Claude config folder,
a fake project, a fake Gnomonkit home). Nothing reads or writes the real settings."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import browser_nudge as bn  # noqa: E402

FAILS = []
PW = "playwright@claude-plugins-official"


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


FIRE = [
    "Open the site in a browser and tell me whether the header overlaps the menu",
    "Take a screenshot of the dashboard page after it loads",
    "Use playwright to log in to the staging site and check the orders page",
    "Go to http://localhost:3000 and click the Save button, then see what happens",
    "Navigate to the settings page and fill in the profile form with test values",
    "Check that the landing page renders correctly in the browser on a narrow window",
    "Can you test the signup flow in the browser end to end?",
    "Click the login link on the home page and tell me where it goes",
    "Visit https://example.test/docs and read the install section for me",
    "Look at the app in Chrome and tell me why the chart is blank",
]
QUIET = [
    # code about browsers, not a browser task
    "Fix the browser compatibility bug in utils.js",
    "Add a playwright test for the checkout flow in tests/checkout.spec.ts",
    "Update playwright.config.ts so the tests run in parallel",
    "Write a function that detects the user's browser from the user agent",
    # browser as a topic
    "Which browser should I recommend for older laptops?",
    "Summarise the differences between the two browser engines",
    # a screenshot file, not a page
    "The screenshot in the README is out of date, replace it with docs/img/new.png",
    # unrelated
    "Rename the config loader and update its callers",
    "What does this error mean?",
    "",
]

fire_hits = [p for p in FIRE if bn.wants_browser(p)]
quiet_hits = [p for p in QUIET if bn.wants_browser(p)]
for p in FIRE:
    check("fires: " + p[:60], p in fire_hits)
for p in QUIET:
    check("quiet: " + (p[:60] or "(empty)"), p not in quiet_hits)
print(f"  {len(fire_hits)}/{len(FIRE)} fire cases fired, {len(quiet_hits)}/{len(QUIET)} quiet cases fired")


# ---- the settings check, against synthetic config and project folders --------------------------------
def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


class Env:
    """A fake Claude config folder, project and Gnomonkit home in one temp folder."""

    def __init__(self, user=None, project=None, local=None, installed=(PW,), profile=None):
        self.root = tempfile.mkdtemp(prefix="gk-browser-nudge-")
        self.config = os.path.join(self.root, "config")
        self.project = os.path.join(self.root, "proj")
        self.home = os.path.join(self.root, "gkhome")
        os.makedirs(self.project)
        os.makedirs(self.home)
        if user is not None:
            write(os.path.join(self.config, "settings.json"), {"enabledPlugins": user})
        if project is not None:
            write(os.path.join(self.project, ".claude", "settings.json"), {"enabledPlugins": project})
        if local is not None:
            write(os.path.join(self.project, ".claude", "settings.local.json"), {"enabledPlugins": local})
        write(os.path.join(self.config, "plugins", "installed_plugins.json"),
              {"version": 2, "plugins": {k: [{"scope": "user", "version": "1.0.0"}] for k in installed}})
        if profile:
            write(os.path.join(self.home, "personal.toml"), profile)

    def run(self, prompt, session="s-1", **extra):
        e = {k: v for k, v in os.environ.items()
             if k not in ("GNOMONKIT_BROWSER_NUDGE", "GNOMONKIT_PERSONAL_PROFILE")
             and not k.startswith("CLAUDE_PLUGIN_OPTION_")}
        e.update({"CLAUDE_CONFIG_DIR": self.config, "GNOMONKIT_HOME": self.home}, **extra)
        payload = {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "cwd": self.project,
                   "session_id": session}
        r = subprocess.run([sys.executable, os.path.join(HERE, "browser_nudge.py")], capture_output=True,
                           text=True, input=json.dumps(payload), env=e)
        out = json.loads(r.stdout) if r.stdout.strip() else None
        return r.returncode, ((out or {}).get("hookSpecificOutput") or {}).get("additionalContext", ""), out

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


ASK = FIRE[0]

env = Env(user={PW: False})
rc, ctx, out = env.run(ASK)
check("off user-wide, browser task: fires", rc == 0 and bool(ctx))
check("gives the local-scope enable command", "claude plugin enable %s --scope local" % PW in ctx)
check("says how to load it without a restart", "/reload-plugins" in ctx)
check("names the untracked file it writes", "settings.local.json" in ctx)
check("tells the agent not to run it itself", "do not run it yourself" in ctx.lower())
check("never blocks", "decision" not in (out or {}))
check("event name is UserPromptSubmit",
      ((out or {}).get("hookSpecificOutput") or {}).get("hookEventName") == "UserPromptSubmit")
check("the user's words are not echoed back", "header overlaps" not in ctx)
rc, ctx, _ = env.run(FIRE[1])
check("once per session: the second browser prompt is quiet", rc == 0 and not ctx)
rc, ctx, _ = env.run(FIRE[1], session="s-2")
check("a new session hears it again", bool(ctx))
rc, ctx, _ = env.run(QUIET[0], session="s-3")
check("not a browser task: quiet", rc == 0 and not ctx)
rc, ctx, _ = env.run(ASK, session="s-4", GNOMONKIT_BROWSER_NUDGE="off")
check("GNOMONKIT_BROWSER_NUDGE=off turns it off", rc == 0 and not ctx)
env.close()

env = Env(user={PW: False}, local={PW: True})
check("enabled at local scope: quiet", not env.run(ASK)[1])
env.close()

env = Env(user={PW: True})
check("enabled user-wide: quiet", not env.run(ASK)[1])
env.close()

env = Env(user={PW: True}, local={PW: False})
check("switched off for this project only: fires", bool(env.run(ASK)[1]))
env.close()

env = Env(user={}, project={PW: True})
check("enabled in the tracked project settings: quiet", not env.run(ASK)[1])
env.close()

env = Env(user={PW: False}, installed=())
check("browser plugin not installed: quiet (not ours to suggest)", not env.run(ASK)[1])
env.close()

env = Env(user={}, installed=(PW,))
check("installed, never enabled anywhere: fires", bool(env.run(ASK)[1]))
env.close()

other = "webdriver@example-market"
env = Env(user={other: False}, installed=(PW, other), profile='[browser]\nplugins = ["%s"]\n' % other)
rc, ctx, _ = env.run(ASK, GNOMONKIT_PERSONAL_PROFILE=os.path.join(env.home, "personal.toml"))
check("browser.plugins names another plugin: its command is given", "enable %s --scope local" % other in ctx)
check("browser.plugins replaces the default", PW not in ctx)
env.close()

env = Env(user={PW: False, other: True}, installed=(PW, other),
          profile='[browser]\nplugins = ["%s", "%s"]\n' % (PW, other))
check("any listed browser plugin enabled: quiet",
      not env.run(ASK, GNOMONKIT_PERSONAL_PROFILE=os.path.join(env.home, "personal.toml"))[1])
env.close()

env = Env(user={PW: False})
write(os.path.join(env.config, "settings.json"), "{not json")
rc, ctx, _ = env.run(ASK)
check("unreadable user settings: exit 0, never raises", rc == 0)
env.close()

r = subprocess.run([sys.executable, os.path.join(HERE, "browser_nudge.py")], capture_output=True, text=True,
                   input="not json")
check("garbage input: exit 0, no output", r.returncode == 0 and not r.stdout.strip())

print(f"\n  {len(FAILS)} failed" if FAILS else "\n  all ok")
sys.exit(1 if FAILS else 0)
