#!/usr/bin/env python3
"""Advisory hook text on tool calls: no load orders, one showing a session, a per-session cap (#965).

Self-contained: exits non-zero on failure (tests/test_plugin_hooks.py runs it with the rest). Every
state folder and profile is a fresh temporary folder; the notes are synthetic.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import notice_budget as NB  # noqa: E402
import dispatch  # noqa: E402
import lessons_inject as LI  # noqa: E402
from gnomonkit_cmds import _common as C  # noqa: E402

FAILS = []


def check(cond, what):
    if not cond:
        FAILS.append(what)
        print("FAIL:", what)


def isolated(tmp):
    """The env a hook gets: every folder it could read or write is inside `tmp`."""
    return {"GNOMONKIT_HOME": tmp, "HOME": tmp, "USERPROFILE": tmp, "CLAUDE_CONFIG_DIR": tmp,
            "GNOMONKIT_ROUTER_STATE_DIR": os.path.join(tmp, "router"),
            "GNOMONKIT_NOTICE_STATE_DIR": os.path.join(tmp, "notices"),
            "GNOMONKIT_PERSONAL_PROFILE": os.path.join(tmp, "personal.toml"),
            "CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE": ""}


def run(script, payload, env):
    r = subprocess.run([sys.executable, os.path.join(HERE, script)], input=json.dumps(payload),
                       capture_output=True, text=True, env=dict(os.environ, **env))
    return r.returncode, r.stdout, r.stderr


def context(out):
    for line in out.splitlines():
        if line.startswith("{"):
            return (json.loads(line).get("hookSpecificOutput") or {}).get("additionalContext") or ""
    return ""


def profile(path, value):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[notices]\ntool_notes_max = %s\n" % value)
    C._CACHE.clear()


class Env:
    def __init__(self, tmp):
        self.env = isolated(tmp)

    def __enter__(self):
        self.saved = dict(os.environ)
        os.environ.update(self.env)
        C._CACHE.clear()
        return self.env

    def __exit__(self, *a):
        os.environ.clear()
        os.environ.update(self.saved)
        C._CACHE.clear()


# 1. admit(): a repeat is dropped, changed content shows again, the cap holds and the last one says so.
with tempfile.TemporaryDirectory() as tmp, Env(tmp):
    sid = "s-budget-1"
    check(NB.admit(sid, "note alpha", limit=3) == "note alpha", "a first note is shown")
    check(NB.admit(sid, "note alpha", limit=3) is None, "the same note is not repeated in the session")
    check(NB.admit(sid, "note  alpha\n", limit=3) is None, "whitespace alone is not a change")
    check(NB.admit(sid, "note alpha, changed", limit=3) == "note alpha, changed", "a changed note shows again")
    last = NB.admit(sid, "note beta", limit=3)
    check(last is not None and last.startswith("note beta") and NB.KEY in last,
          "the last note admitted says the cap is reached and names the setting")
    check(NB.admit(sid, "note gamma", limit=3) is None, "past the cap a new note is held back")
    check(NB.admit("s-budget-2", "note gamma", limit=3) == "note gamma", "the cap is per session")
    check(all(NB.admit("s-budget-3", "note %d" % i, limit=0) == "note %d" % i for i in range(30)), "0 is no cap")
    check(NB.admit("", "note x", limit=1) == "note x" and NB.admit("", "note x", limit=1) == "note x",
          "no session id: nothing to key on, the note shows")
    check(NB.seen_before(sid, "unit one") is False and NB.seen_before(sid, "unit one") is True,
          "seen_before records a unit once")
    check(os.path.isdir(os.path.join(tmp, "notices")), "state is kept in the redirected folder")
    check(NB._safe("@@") != NB._safe("##") and NB._safe("@@"), "ids with no safe characters keep their own file")
    with open(os.path.join(tmp, "notices", "s-bad-n.json"), "w", encoding="utf-8") as fh:
        fh.write('{"n": "x"}')
    check(NB.admit("s-bad-n", "note one", limit=5) == "note one", "a bad count is read as 0")
    check(NB.admit("s-bad-n", "note one", limit=5) is None, "and the state repairs itself")

# 2. The cap is read from the personal profile; a bad value falls back to the default.
with tempfile.TemporaryDirectory() as tmp, Env(tmp) as env:
    check(NB.cap() == NB.DEFAULT, "no profile: the default cap")
    profile(env["GNOMONKIT_PERSONAL_PROFILE"], 4)
    check(NB.cap() == 4, "the profile's notices.tool_notes_max is the cap")
    profile(env["GNOMONKIT_PERSONAL_PROFILE"], -3)
    check(NB.cap() == NB.DEFAULT, "a negative cap falls back to the default")
    check(C.SCHEMA_BY_KEY[NB.KEY].default == NB.DEFAULT, "the schema default is the hook's default")

# 3. The router: the one-line rule without a load order or trigger quote, once for both phases.
with tempfile.TemporaryDirectory() as tmp:
    env = isolated(tmp)
    probe = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s-router-1",
             "tool_input": {"command": "git push origin main"}, "cwd": tmp}
    rc, out, _ = run("skill_router.py", probe, env)
    pre = context(out)
    check(rc == 0 and pre != "", "the router probe matches a rule")
    for banned in ("skill tool", "load this", "stated trigger"):
        check(banned not in pre.lower(), "the router note has no %r" % banned)
    rc, out, _ = run("skill_router.py", dict(probe, hook_event_name="PostToolUse"), env)
    check(rc == 0 and context(out) == "", "a rule shown before the call is not repeated after it")
    sc = os.path.join(os.path.dirname(os.path.dirname(HERE)), "supply-chain", "hooks", "skill_router.py")
    for path in (os.path.join(HERE, "skill_router.py"), sc):
        if os.path.exists(path):
            src = open(path, encoding="utf-8").read()
            check("with the Skill tool" not in src and "stated trigger" not in src, "no load order in " + path)

# 4. The dispatcher caps advisory notes, never a guard's: with a cap of 1 the second distinct rule note
# is held back, and a guard block still comes through whole.
with tempfile.TemporaryDirectory() as tmp:
    env = isolated(tmp)
    profile(env["GNOMONKIT_PERSONAL_PROFILE"], 1)
    first = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s-dispatch-cap",
             "tool_input": {"command": "git push origin main"}, "cwd": tmp}
    rc, out, _ = run("dispatch.py", first, env)
    c1 = context(out)
    check(rc == 0 and c1 != "", "the first rule note comes through the dispatcher")
    check(NB.KEY in c1, "with a cap of 1 the first note says the cap is reached")
    rc, out, _ = run("dispatch.py", dict(first, tool_input={"command": "git commit -m 'synthetic change'"}), env)
    check(rc == 0, "a held note never fails the call")
    check(context(out) == "", "past the cap the dispatcher holds a new rule note back")
    rc, out, err = run("dispatch.py", dict(first, tool_input={"command": "cat <<EOF\n\\n\nEOF"}), env)
    check(rc == 2 and "heredoc" in err.lower(), "a guard block past the cap is still a block")
    guards = {"heredoc_guard", "destructive_interlock", "grants_guard", "op_token_guard", "checker_guard",
              "sync_guard", "ci_guard", "game_guard", "usage_allocation"}
    check("skill_router" in dispatch.CAPPED["PreToolUse"] and "lessons_inject" in dispatch.CAPPED["PreToolUse"],
          "the router and the file lessons are capped")
    for event, names in dispatch.CAPPED.items():
        check(not guards & set(names), "%s: no guard is capped" % event)
    # _budget leaves a guard's own output alone, whatever it says
    guard_out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "near a share"}})
    check(dispatch._budget("ci_guard", "PreToolUse", guard_out, json.dumps(first)) == guard_out,
          "a guard note passes the budget untouched")

# 5. Lessons: no block for a scratch file.
for path, want in (("/u/AppData/Local/Temp/claude/s1/probe.py", True),
                   ("/tmp/claude-1000/job/probe.py", True),
                   ("/w/proj/.agent/scratchpad/x.md", True),
                   ("/w/proj/src/app.py", False),
                   ("/w/proj/tmp/notes.py", False)):
    check(LI.scratch(C, path) is want, "scratch(%s) is %s" % (path, want))

# 5b. A background job's own tmp folder, <home>/.claude/jobs/<job id>/tmp/..., in both slash directions and
# any case; and <CLAUDE_JOB_DIR>/tmp when that is set. A project that only has "jobs" or "tmp" in its path
# is not scratch. The home and job id are synthetic.
home, job = "/h/user-a", "job-" + "7f3e"
for path, want in (("%s/.claude/jobs/%s/tmp/probe.py" % (home, job), True),
                   ("C:\\Users\\user-a\\.claude\\jobs\\%s\\tmp\\probe.py" % job, True),
                   ("C:\\USERS\\User-A\\.Claude\\Jobs\\%s\\TMP\\Probe.py" % job.upper(), True),
                   ("%s/.claude/jobs/%s/notes.md" % (home, job), False),
                   ("/w/jobs/tmp/app.py", False),
                   ("/w/proj/jobs/%s/tmp/app.py" % job, False),
                   ("C:\\w\\Jobs\\TMP\\app.py", False)):
    check(LI.scratch(C, path) is want, "job tmp: scratch(%s) is %s" % (path, want))
with tempfile.TemporaryDirectory() as tmp:
    saved = os.environ.get("CLAUDE_JOB_DIR")
    jobdir = os.path.join(tmp, "somewhere", job)
    os.environ["CLAUDE_JOB_DIR"] = jobdir
    try:
        check(LI.scratch(C, C.normalise_path(os.path.join(jobdir, "tmp", "probe.py"))) is True,
              "CLAUDE_JOB_DIR/tmp is scratch")
        check(LI.scratch(C, C.normalise_path(os.path.join(jobdir, "src", "app.py"))) is False,
              "the rest of CLAUDE_JOB_DIR is not scratch")
    finally:
        if saved is None:
            os.environ.pop("CLAUDE_JOB_DIR", None)
        else:
            os.environ["CLAUDE_JOB_DIR"] = saved

if FAILS:
    sys.exit(1)
print("ok")
