#!/usr/bin/env python3
"""A fresh user's first run of Gnomonkit, scripted, in a scratch profile.

    python tests/onboarding_walkthrough.py [SCRATCH_DIR]

Everything runs against a scratch home folder (HOME, USERPROFILE, GNOMONKIT_HOME and CLAUDE_CONFIG_DIR all
point into it), with the network pointed at a closed port, so the person running it keeps their own profile,
settings and plugins untouched. It walks what a new user meets, in order: the first session start (setup
offered, machine questions), the machine answers, the disclaimer, the default set, an interrupted setup and its
resume, a re-run that changes one answer and keeps the rest, the end of setup, the first what-is-new check (it
records and says nothing on a fresh install), the coverage list, every command the getting-started guide and
the onboarding skill name, and an unreadable profile. It prints one line per step and exits 1 at the first
failure. tests/test_onboarding.py runs it.
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORE = os.path.join(ROOT, "plugins", "core")
GK = os.path.join(CORE, "gnomonkit.py")
PROFILE_HOOK = os.path.join(CORE, "hooks", "session_profile.py")
WHATS_NEW_HOOK = os.path.join(CORE, "hooks", "whats_new.py")
# The getting-started guide and the onboarding skill first; every other user doc, README and core skill too.
GUIDES = tuple([os.path.join(ROOT, "docs", "ONBOARDING.md"), os.path.join(CORE, "skills", "onboarding", "SKILL.md"),
                os.path.join(ROOT, "README.md")]
               + sorted(glob.glob(os.path.join(ROOT, "docs", "*.md")))
               + sorted(glob.glob(os.path.join(ROOT, "plugins", "*", "README.md")))
               + sorted(glob.glob(os.path.join(CORE, "skills", "*", "SKILL.md"))))


class Failed(Exception):
    pass


class Walk:
    def __init__(self, scratch: str):
        self.home = os.path.join(scratch, "home")
        self.gk_home = os.path.join(self.home, ".gnomonkit")
        self.project = os.path.join(scratch, "project")
        for d in (self.home, self.project, os.path.join(self.home, ".claude")):
            os.makedirs(d, exist_ok=True)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("GNOMONKIT_", "CLAUDE_PLUGIN_OPTION_", "CLAUDE_CODE_", "CLAUDE_CONFIG_DIR"))}
        env.update(HOME=self.home, USERPROFILE=self.home, GNOMONKIT_HOME=self.gk_home,
                   CLAUDE_CONFIG_DIR=os.path.join(self.home, ".claude"),
                   HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="",
                   GNOMONKIT_OWNER_QUEUE="off", GNOMONKIT_GH_PACE="off", PYTHONIOENCODING="utf-8")
        self.env = env
        self.steps = 0

    # -- running things -------------------------------------------------------------------------
    def gk(self, *args, ok=True) -> str:
        r = subprocess.run([sys.executable, GK, *args], capture_output=True, text=True, encoding="utf-8",
                           env=self.env, cwd=self.project, timeout=120)
        out = r.stdout + r.stderr
        if ok and r.returncode != 0:
            raise Failed("`gnomonkit %s` exited %d: %s" % (" ".join(args), r.returncode, out[-600:]))
        if not ok and r.returncode == 0:
            raise Failed("`gnomonkit %s` should have refused" % " ".join(args))
        return out

    def session_start(self, hook=PROFILE_HOOK, source="startup") -> str:
        event = {"hook_event_name": "SessionStart", "source": source, "cwd": self.project}
        r = subprocess.run([sys.executable, hook], input=json.dumps(event), capture_output=True, text=True,
                           encoding="utf-8", env=self.env, cwd=self.project, timeout=60)
        if r.returncode != 0:
            raise Failed("%s exited %d: %s" % (os.path.basename(hook), r.returncode, r.stderr[-600:]))
        if not r.stdout.strip():
            return ""
        data = json.loads(r.stdout)
        return (data.get("hookSpecificOutput") or {}).get("additionalContext", "") + "\n" + data.get("systemMessage", "")

    def personal(self) -> str:
        p = os.path.join(self.gk_home, "personal.toml")
        return open(p, encoding="utf-8").read() if os.path.exists(p) else ""

    def step(self, name: str, check) -> None:
        self.steps += 1
        try:
            check()
        except Failed as e:
            print("FAIL %2d %s: %s" % (self.steps, name, e))
            raise
        print("ok   %2d %s" % (self.steps, name))

    @staticmethod
    def expect(cond, why: str) -> None:
        if not cond:
            raise Failed(why)

    # -- the walk --------------------------------------------------------------------------------
    def run(self) -> None:
        state = {}

        def first_start():
            ctx = self.session_start()
            self.expect("FIRST-RUN SETUP" in ctx, "the first session start offers no setup")
            self.expect("NO MACHINE PROFILE" in ctx, "the first session start asks no machine questions")
            self.expect("Offer 1 of 2" in ctx, "the offer is not counted")
            m = re.search(r"--write-machine (.*)", ctx)
            state["flags"] = m.group(1) if m else ""
        self.step("first session start offers setup and asks about the machine", first_start)

        def machine():
            args = ["--write-machine", "--kind", "personal"]
            shells = re.search(r"found: ([^)]+)\)", self.session_start())
            if shells:
                args += ["--shell", shells.group(1).split(",")[0].strip()]
            r = subprocess.run([sys.executable, PROFILE_HOOK, *args], capture_output=True, text=True,
                               env=self.env, cwd=self.project, timeout=60)
            self.expect(r.returncode == 0, "saving the machine profile failed: %s" % r.stderr)
            self.expect("NO MACHINE PROFILE" not in self.session_start(), "the machine questions come back")
        self.step("machine answers are saved once", machine)

        self.step("setup status before setup", lambda: self.expect(
            "not done" in self.gk("setup", "status"), "setup status does not say setup is not done"))

        def disclaimer():
            self.gk("profile", "set", "acknowledged.disclaimer=1")
            self.gk("setup", "progress", "disclaimer")
            self.expect("acknowledged" in self.gk("setup", "status"), "the disclaimer is not acknowledged")
        self.step("step 1: the disclaimer", disclaimer)

        def defaults():
            show = json.loads(self.gk("profile", "show", "--json"))
            settings = show["settings"] if isinstance(show, dict) else show
            pairs = []
            for s in settings:
                if s.get("group") != "default" or s["key"].startswith("machine.") or s["key"] == "working.remote":
                    continue
                v = s.get("default")
                if v is None:
                    continue
                pairs.append("%s=%s" % (s["key"], ",".join(v) if isinstance(v, list) else v))
            self.expect(len(pairs) >= 8, "the default set has only %d questions" % len(pairs))
            self.gk("profile", "set", *pairs)
            self.gk("setup", "progress", "defaults")
            state["defaults"] = pairs
        self.step("step 2: the default set, saved in one call", defaults)

        def interrupted():
            ctx = self.session_start()
            self.expect("SETUP NOT FINISHED" in ctx and "defaults" in ctx, "an interrupted setup is not resumed")
            self.expect("FIRST-RUN SETUP" not in ctx, "the first-run offer is repeated")
            self.expect("resume at memory" in self.gk("setup", "status"), "setup status does not say where to resume")
        self.step("an interrupted setup offers to carry on from the next step", interrupted)

        def rerun():
            before = self.personal()
            self.gk("profile", "set", "communication.reply_length=short")
            after = self.personal()
            self.expect('reply_length = "short"' in after, "the changed answer is not saved")
            for key in ("decisions", "ask_before_acting", "disclaimer"):
                self.expect(key in after, "re-running lost the earlier answer %s" % key)
            self.expect(before != after, "nothing changed")
        self.step("changing one answer keeps every other", rerun)

        def finish():
            for step in ("memory", "advanced", "launcher"):
                self.gk("setup", "progress", step)
            self.gk("setup", "done")
            ctx = self.session_start()
            self.expect("FIRST-RUN" not in ctx and "SETUP NOT FINISHED" not in ctx, "setup is offered after done")
            self.expect("Reply length: short" in ctx, "the profile block does not carry the answers")
        self.step("setup done: no more offers, answers in every session", finish)

        def whats_new_fresh():
            out = self.session_start(WHATS_NEW_HOOK)
            self.expect(not out.strip(), "a fresh install is shown a what-is-new notice")
            seen = os.path.join(self.gk_home, "whats-new", "seen.json")
            self.expect(os.path.exists(seen), "the installed versions are not recorded")
        self.step("a fresh install gets no what-is-new notice, and is recorded", whats_new_fresh)

        def coverage():
            out = self.gk("setup", "coverage")
            self.expect(out.count("| `") > 150, "the coverage list is short")
            self.expect("| asked |" in out and "| terminal |" in out, "the coverage list has no classes")
        self.step("every setting is covered", coverage)

        def guide_commands():
            named = set()
            for path in dict.fromkeys(GUIDES):
                text = open(path, encoding="utf-8").read()
                named.update(re.findall(r"`gnomonkit ([a-z][a-z-]+)", text))
            self.expect(len(named) > 5, "found too few commands in the guides")
            for cmd in sorted(named):
                self.gk(cmd, "--help")
            state["commands"] = sorted(named)
        self.step("every command the guides name exists", guide_commands)

        def unreadable():
            path = os.path.join(self.gk_home, "personal.toml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("[communication\nreply_length = 'short\n")
            broken = self.personal()
            ctx = self.session_start()
            self.expect("can't be read" in ctx, "the session start does not say the profile can't be read")
            out = self.gk("profile", "set", "communication.reply_length=normal", ok=False)
            self.expect(path in out or "personal.toml" in out, "the refusal does not name the file: %s" % out)
            self.expect(self.personal() == broken, "the unreadable profile was overwritten")
        self.step("an unreadable profile is reported and never overwritten", unreadable)
        print("walkthrough passed: %d steps; guide commands checked: %s" % (self.steps, ", ".join(state["commands"])))


def main(argv) -> int:
    scratch = argv[0] if argv else tempfile.mkdtemp(prefix="gnomonkit-walkthrough-")
    try:
        Walk(scratch).run()
    except Failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
