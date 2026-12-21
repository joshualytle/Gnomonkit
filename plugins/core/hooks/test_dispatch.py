#!/usr/bin/env python3
"""dispatch.py runs core's hooks in one process and must decide exactly as the standalone scripts do.

Self-contained: exits non-zero on failure (tests/test_plugin_hooks.py runs it with the rest).
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dispatch  # noqa: E402

FAILS = []


def check(cond, what):
    if not cond:
        FAILS.append(what)
        print("FAIL:", what)


def run(script, payload, env=None):
    e = dict(os.environ, **(env or {}))
    r = subprocess.run([sys.executable, os.path.join(HERE, script)], input=json.dumps(payload),
                       capture_output=True, text=True, env=e)
    return r.returncode, r.stdout, r.stderr


def bash(cmd, event="PreToolUse"):
    return {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": cmd},
            "session_id": "s-dispatch-test", "cwd": HERE}


with tempfile.TemporaryDirectory() as tmp:
    env = {"CLAUDE_CONFIG_DIR": tmp, "GNOMONKIT_HOME": tmp, "HOME": tmp, "USERPROFILE": tmp}
    os.environ.update(env)

    # 1. A block from the dispatcher is the block the standalone hook gives (same exit code and message).
    bs = chr(92)
    heredoc = "cat <<EOF\nx " + bs + "n\nEOF"
    want = run("heredoc_guard.py", bash(heredoc))
    got = run("dispatch.py", bash(heredoc))
    check(want[0] == 2 and got[0] == 2, "heredoc block keeps exit 2 (%s/%s)" % (want[0], got[0]))
    check(want[2].strip() in got[2], "heredoc block message is passed on")

    # 2. An ordinary call passes with exit 0.
    check(run("dispatch.py", bash("echo hello"))[0] == 0, "plain command passes")

    # 3. The tool filter: the Bash-only guard does not see a Write; the interlock still blocks a shell wipe.
    seen = []
    orig = dispatch.run_one
    dispatch.run_one = lambda name, raw: (seen.append(name), (0, "", ""))[1]
    dispatch.HOOKS_SAVE = None
    try:
        raw = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write",
                          "tool_input": {"file_path": "x.txt", "content": "y"}})
        sys.stdin = __import__("io").StringIO(raw)
        dispatch.main([])
    finally:
        sys.stdin = sys.__stdin__
        dispatch.run_one = orig
    check("heredoc_guard" not in seen and "destructive_interlock" not in seen, "shell guards skip a Write: %s" % seen)
    check({"grants_guard", "skill_router", "lessons_inject", "sync_guard"} <= set(seen), "write guards run: %s" % seen)

    # 4. Merge: contexts and messages join, a plain-text line survives, first value of other keys wins.
    merged = json.loads(dispatch.merge([
        json.dumps({"systemMessage": "a", "hookSpecificOutput": {"hookEventName": "X", "additionalContext": "one"}}),
        "",
        json.dumps({"systemMessage": "b", "hookSpecificOutput": {"hookEventName": "X", "additionalContext": "two"}}),
    ]))
    check(merged["systemMessage"] == "a\nb", "systemMessage joined")
    check(merged["hookSpecificOutput"]["additionalContext"] == "one\n\ntwo", "additionalContext joined")
    check(merged["hookSpecificOutput"]["hookEventName"] == "X", "event name kept once")
    check(dispatch.merge(["plain line"]) == "plain line", "plain text passes through")
    check(dispatch.merge(["", "  "]) == "", "nothing in, nothing out")

    # 5. Isolation: a hook that raises or calls sys.exit does not stop the next one.
    sys.path.insert(0, tmp)
    with open(os.path.join(tmp, "boom_hook.py"), "w", encoding="utf-8") as f:
        f.write("def main():\n    raise RuntimeError('boom')\n")
    with open(os.path.join(tmp, "exit_hook.py"), "w", encoding="utf-8") as f:
        f.write("import sys\ndef main():\n    print('hi')\n    sys.exit(2)\n")
    check(dispatch.run_one("boom_hook", "{}") == (0, "", ""), "an exception is swallowed")
    check(dispatch.run_one("exit_hook", "{}") == (2, "hi\n", ""), "sys.exit(2) is a block with its output")
    check(dispatch.run_one("no_such_hook_module", "{}")[0] == 0, "a missing module is skipped")
    saved = dispatch.HOOKS
    dispatch.HOOKS = {"PreToolUse": [("boom_hook", None), ("exit_hook", None), ("boom_hook", None)]}
    try:
        sys.stdin = __import__("io").StringIO(json.dumps(bash("echo hi")))
        check(dispatch.main([]) == 2, "a later block still lands after an earlier exception")
    finally:
        sys.stdin = sys.__stdin__
        dispatch.HOOKS = saved

    # 5b. A block is final: the hooks after it don't run, so a slow one can't time the block out.
    with open(os.path.join(tmp, "mark_hook.py"), "w", encoding="utf-8") as f:
        f.write("import os\ndef main():\n    open(os.environ['MARK_FILE'], 'w').close()\n    return 0\n")
    mark = os.path.join(tmp, "marked")
    os.environ["MARK_FILE"] = mark
    dispatch.HOOKS = {"PreToolUse": [("exit_hook", None), ("mark_hook", None)]}
    try:
        sys.stdin = __import__("io").StringIO(json.dumps(bash("echo hi")))
        check(dispatch.main([]) == 2, "the block lands")
        check(not os.path.exists(mark), "no hook runs after a block")
    finally:
        sys.stdin = sys.__stdin__
        dispatch.HOOKS = saved
        os.environ.pop("MARK_FILE", None)

    # 5c. Every blocking hook runs before any advisory one, in each event.
    BLOCKERS = {"heredoc_guard", "destructive_interlock", "grants_guard", "sync_guard", "ci_guard", "op_token_guard", "checker_guard",
                "usage_allocation"}
    for event, hooks in dispatch.HOOKS.items():
        names = [n for n, _ in hooks]
        first_advisory = next((i for i, n in enumerate(names) if n not in BLOCKERS), len(names))
        check(not any(n in BLOCKERS for n in names[first_advisory:]), "%s: blockers come first: %s" % (event, names))
    check("usage_allocation" in [n for n, _ in dispatch.HOOKS["UserPromptSubmit"]], "the usage hook is dispatched")

    # 6. Same output as the standalone skill_router on a trigger-matching call (the real rules, real merge).
    # Each run gets its own router state: the router shows a suggestion once per sitting, so a shared
    # state would leave the second run quiet. The probe must fire, or the comparison proves nothing.
    probe = bash("git push origin main")
    a = run("skill_router.py", probe, {"GNOMONKIT_ROUTER_STATE_DIR": os.path.join(tmp, "router-a")})
    b = run("dispatch.py", probe, {"GNOMONKIT_ROUTER_STATE_DIR": os.path.join(tmp, "router-b")})
    ctx_a = json.loads(a[1])["hookSpecificOutput"]["additionalContext"] if a[1].strip() else ""
    ctx_b = ""
    for line in b[1].splitlines():
        if line.startswith("{"):
            ctx_b = json.loads(line)["hookSpecificOutput"]["additionalContext"]
    check(a[0] == b[0] == 0, "router exit codes")
    check(ctx_a != "", "the router probe matches a rule")
    check(ctx_a in ctx_b, "router context is carried by the dispatcher")

# 6b. A guard that cannot load fails closed for a call naming what it guards, and only for that call.
# The broken module is a synthetic one placed ahead on sys.path; names are built from fragments.
with tempfile.TemporaryDirectory() as broken:
    for guard in ("grants_guard", "sync_guard"):
        with open(os.path.join(broken, guard + ".py"), "w", encoding="utf-8") as fh:
            fh.write("def main(:\n")  # a syntax error, as a bad update would leave
    saved_mods = {k: sys.modules.pop(k) for k in ("grants_guard", "sync_guard") if k in sys.modules}
    sys.path.insert(0, broken)
    try:
        protected = "gr" + "ants.toml"
        edit = lambda path: {"hook_event_name": "PreToolUse", "tool_name": "Edit",
                             "tool_input": {"file_path": path, "old_string": "a", "new_string": "b"}}
        code, _, err = dispatch.run_one("grants_guard", json.dumps(edit("/h/.gnomonkit/" + protected)))
        check(code == 2, "broken grants_guard blocks a protected-file edit")
        check("failed to run" in err and "owner step" in err and "work note" in err,
              "the block says the guard failed to load and how to report it")
        code, _, _ = dispatch.run_one("grants_guard", json.dumps(edit("/h/proj/readme.md")))
        check(code == 0, "broken grants_guard allows an ordinary edit")
        code, _, _ = dispatch.run_one("grants_guard", json.dumps(bash("echo hi")))
        check(code == 0, "broken grants_guard allows an ordinary command")
        code, _, _ = dispatch.run_one("grants_guard", json.dumps(bash("gnomonkit " + "gr" + "ants add x")))
        check(code == 2, "broken grants_guard blocks the grants command")
        # The limit route's inputs stay closed too: the allocation, the session records, the usage log,
        # the board token, the board-action variable and an adopt (which writes a role).
        for path in ("/h/.gnomonkit/usage-" + "allocation.toml", "/h/.gnomonkit/dispatch/" + "roles.json",
                     "/h/.gnomonkit/usage/" + "audit.jsonl", "/h/.gnomonkit/interjector/" + "board_token"):
            code, _, _ = dispatch.run_one("grants_guard", json.dumps(edit(path)))
            check(code == 2, "broken grants_guard blocks an edit of " + path.rsplit("/", 1)[-1])
        for cmd in ("GNOMONKIT_" + "BOARD_ACTION=1 python gnomonkit.py usage show",
                    "GNOMONKIT_" + "CLAUDE_CMD=/tmp/fake python dispatch.py list",
                    "python /opt/interjector/skills/session-dispatch/dispatch.py " + "adopt abc123"):
            code, _, _ = dispatch.run_one("grants_guard", json.dumps(bash(cmd)))
            check(code == 2, "broken grants_guard blocks " + cmd.split()[0][:24])
        code, _, _ = dispatch.run_one("grants_guard", json.dumps(bash("python dispatch.py list")))
        check(code == 0, "broken grants_guard allows an ordinary dispatch command")
        code, _, _ = dispatch.run_one("sync_guard", json.dumps(edit("/h/.gnomonkit/sync/a.md")))
        check(code == 2, "broken sync_guard blocks an edit inside the sync folder")
        code, _, _ = dispatch.run_one("sync_guard", json.dumps(edit("/h/proj/readme.md")))
        check(code == 0, "broken sync_guard allows an ordinary edit")
        # End to end through main(): the dispatcher itself exits 2 for the protected call.
        sys.stdin = __import__("io").StringIO(json.dumps(edit("C:\\h\\.gnomonkit\\" + protected)))
        out_save, err_save = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = __import__("io").StringIO(), __import__("io").StringIO()
        try:
            rc = dispatch.main(["PreToolUse"])
        finally:
            sys.stdout, sys.stderr = out_save, err_save
            sys.stdin = sys.__stdin__
        check(rc == 2, "dispatcher exits 2 with a broken grants_guard on a protected edit")
    finally:
        sys.path.remove(broken)
        for k in ("grants_guard", "sync_guard"):
            sys.modules.pop(k, None)
        sys.modules.update(saved_mods)

# 6c. Every blocking guard has a stand-in or a written reason; each stand-in blocks what its guard would and
# nothing ordinary; an unexpected exit code is handled like a crash; the stand-in reads the tool input only.
FALLBACK_GUARDS = ("grants_guard", "sync_guard", "destructive_interlock", "checker_guard")
check(set(dispatch.NO_FALLBACK) == {"heredoc_guard", "ci_guard", "op_token_guard", "game_guard"},
      "the guards without a stand-in are exactly the ones with a written reason")
for name, why in dispatch.NO_FALLBACK.items():
    check(len(why) > 40, "a plain reason for no stand-in: " + name)
blocking = {"heredoc_guard", "destructive_interlock", "grants_guard", "op_token_guard", "checker_guard",
            "sync_guard", "ci_guard", "game_guard"}
check(blocking == set(FALLBACK_GUARDS) | set(dispatch.NO_FALLBACK), "every blocking guard is decided one way")
check(blocking <= {n for n, _ in dispatch.HOOKS["PreToolUse"]}, "the decided guards are the dispatched ones")


def call(tool, ti, **extra):
    return json.dumps(dict({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": ti,
                            "session_id": "s-dispatch-test", "cwd": "/h/proj"}, **extra))


_rm = "r" + "m -r" + "f /srv/data"
CASES = {  # guard -> (a call it would block, an ordinary call)
    "grants_guard": (call("Edit", {"file_path": "/h/.gnomonkit/" + "gr" + "ants.toml"}),
                     call("Edit", {"file_path": "/h/proj/readme.md"})),
    "sync_guard": (call("Write", {"file_path": "/h/.gnomonkit/" + "sy" + "nc/x.md"}),
                   call("Write", {"file_path": "/h/proj/x.md"})),
    "destructive_interlock": (call("Bash", {"command": _rm}), call("Bash", {"command": "ls -la /srv"})),
    "checker_guard": (call("Edit", {"file_path": "/h/proj/src.py"}, agent_type="check" + "er"),
                      call("Write", {"file_path": os.path.join(dispatch._reviews_dir(), "r.md")},
                           agent_type="check" + "er")),
}
with tempfile.TemporaryDirectory() as broken:
    for guard in FALLBACK_GUARDS + tuple(dispatch.NO_FALLBACK):
        with open(os.path.join(broken, guard + ".py"), "w", encoding="utf-8") as fh:
            fh.write("def main(:\n")
    saved_mods = {k: sys.modules.pop(k) for k in FALLBACK_GUARDS + tuple(dispatch.NO_FALLBACK) if k in sys.modules}
    sys.path.insert(0, broken)
    try:
        for guard, (bad, ordinary) in CASES.items():
            code, _, err = dispatch.run_one(guard, bad)
            check(code == 2, "unimportable %s blocks a call it would block" % guard)
            check("owner step" in err and "work note" in err and "ask the owner" not in err.lower()
                  and "terminal" not in err.lower(), "the %s message names no owner step to take" % guard)
            check(dispatch.run_one(guard, ordinary)[0] == 0, "unimportable %s allows an ordinary call" % guard)
        for guard in dispatch.NO_FALLBACK:
            check(dispatch.run_one(guard, call("Bash", {"command": _rm}))[0] == 0,
                  "unimportable %s without a stand-in fails open, as documented" % guard)
        # The stand-in reads the tool input only: a protected path as the working folder, or in any other
        # payload field, blocks nothing; the same path in the tool input blocks.
        prot = "/h/.gnomonkit/" + "gr" + "ants.toml"
        only_cwd = call("Bash", {"command": "echo hi"}, cwd=prot, transcript_path=prot)
        check(dispatch.run_one("grants_guard", only_cwd)[0] == 0, "a protected path in the cwd field alone is allowed")
        check(dispatch.run_one("grants_guard", call("Bash", {"command": "cat " + prot}, cwd=prot))[0] == 2,
              "the same path in the tool input is blocked")
        check(dispatch.run_one("grants_guard", call("MultiEdit", {"edits": [{"new_string": "x"}], "file_path": prot}))[0] == 2,
              "a nested tool input is read")
        check(dispatch.run_one("destructive_interlock", call("Bash", {"command": "echo hi"}, cwd="/x/" + _rm))[0] == 0,
              "a destructive-looking cwd alone is allowed")
        check(dispatch.run_one("grants_guard", "not json " + prot)[0] == 2, "an unreadable payload naming it is blocked")
        # Unreadable payloads go to every stand-in as raw text: the interlock's and the checker's too.
        trunc = call("Bash", {"command": _rm})[:-3]
        check(dispatch.run_one("destructive_interlock", trunc)[0] == 2,
              "broken interlock: a truncated payload naming an irreversible command is blocked")
        check(dispatch.run_one("destructive_interlock", call("Bash", {"command": "ls -la /srv"})[:-3])[0] == 0,
              "broken interlock: a truncated ordinary payload is allowed")
        check(dispatch.run_one("destructive_interlock", trunc.replace(_rm, _rm + " # interlock-ok: listed"))[0] == 0,
              "broken interlock: the interlock-ok comment is honoured in raw text")
        code, _, err = dispatch.run_one("destructive_interlock", trunc)
        check("interlock-ok" in err and "coarse" in err, "the interlock stand-in says it is coarse and how to pass")
        ck = "check" + "er"
        check(dispatch.run_one("checker_guard", call("Edit", {"file_path": "/h/proj/src.py"}, agent_type=ck)[:-2])[0] == 2,
              "broken checker guard: a truncated payload naming a checker is blocked")
        check(dispatch.run_one("checker_guard", call("Edit", {"file_path": "/h/proj/" + ck + "/src.py"})[:-3])[0] == 0,
              "broken checker guard: a truncated payload with the word only in a path is allowed")
        # The checker stand-in reads the agent type as the guard does and knows only the real reviews folder.
        check(dispatch.run_one("checker_guard", call("Edit", {"file_path": "/h/proj/src.py"},
                                                     agent_type=" Plugin:" + ck.title() + " "))[0] == 2,
              "broken checker guard: a differently cased agent type still counts as a checker")
        check(dispatch.run_one("checker_guard", call("Write", {"file_path": "/h/proj/reviews/x.py"}, agent_type=ck))[0] == 2,
              "broken checker guard: some other reviews folder is not the findings folder")
        check(dispatch.run_one("checker_guard", call("Bash", {"command": "echo x > h.py"}, agent_type=ck))[0] == 2,
              "broken checker guard: a checker's shell redirect is blocked")
        check(dispatch.run_one("checker_guard", call("Bash", {"command": "git diff 2>&1"}, agent_type=ck))[0] == 0,
              "broken checker guard: a checker's read-only shell call is allowed")
        check(dispatch.run_one("checker_guard", call("Write", {"file_path": os.path.join(
            dispatch._reviews_dir(), "a..b.md")}, agent_type=ck))[0] == 0,
              "broken checker guard: a findings file with two dots in its name is allowed")
        check(dispatch.run_one("checker_guard", call("Write", {"file_path": os.path.join(
            dispatch._reviews_dir(), "..", "src.py")}, agent_type=ck))[0] == 2,
              "broken checker guard: a path that climbs out of the reviews folder is blocked")
    finally:
        sys.path.remove(broken)
        for k in FALLBACK_GUARDS + tuple(dispatch.NO_FALLBACK):
            sys.modules.pop(k, None)
        sys.modules.update(saved_mods)

# A guard that exits with a code other than 0 or 2 (a bare exit 1 from an error path) goes the crash route.
sys.dont_write_bytecode = True  # a rewritten stub of the same size must not load a stale compile
with tempfile.TemporaryDirectory() as odd:
    for code_ in (1, 3, 255):
        with open(os.path.join(odd, "grants_guard.py"), "w", encoding="utf-8") as fh:
            fh.write("import sys\ndef main():\n    sys.exit(%d)\n" % code_)
        sys.modules.pop("grants_guard", None)
        sys.path.insert(0, odd)
        try:
            check(dispatch.run_one("grants_guard", CASES["grants_guard"][0])[0] == 2,
                  "a guard exiting %d blocks a call naming what it guards" % code_)
            check(dispatch.run_one("grants_guard", CASES["grants_guard"][1])[0] == code_,
                  "a guard exiting %d on an ordinary call keeps its own code" % code_)
        finally:
            sys.path.remove(odd)
            sys.modules.pop("grants_guard", None)
    with open(os.path.join(odd, "grants_guard.py"), "w", encoding="utf-8") as fh:
        fh.write("def main():\n    return 1\n")
    sys.path.insert(0, odd)
    try:
        check(dispatch.run_one("grants_guard", CASES["grants_guard"][0])[0] == 2, "a returned 1 blocks too")
    finally:
        sys.path.remove(odd)
        sys.modules.pop("grants_guard", None)
    # Through main(): the block ends the run.
    with open(os.path.join(odd, "grants_guard.py"), "w", encoding="utf-8") as fh:
        fh.write("import sys\ndef main():\n    sys.exit(1)\n")
    sys.path.insert(0, odd)
    sys.stdin = __import__("io").StringIO(CASES["grants_guard"][0])
    o_, e_ = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = __import__("io").StringIO(), __import__("io").StringIO()
    try:
        rc = dispatch.main(["PreToolUse"])
    finally:
        sys.stdout, sys.stderr = o_, e_
        sys.stdin = sys.__stdin__
        sys.path.remove(odd)
        sys.modules.pop("grants_guard", None)
    check(rc == 2, "the dispatcher exits 2 when a guard exits with an unexpected code on a protected call")

# A guard whose list file is missing or broken: grants_guard cannot load (it imports the list) and neither can
# the list, yet ordinary calls still run and the short literal list still blocks the protected ones.
with tempfile.TemporaryDirectory() as nolist:
    for mod_ in ("guard_names", "grants_guard", "sync_guard"):
        with open(os.path.join(nolist, mod_ + ".py"), "w", encoding="utf-8") as fh:
            fh.write("raise ImportError('synthetic: missing list')\n")
    held = {k: sys.modules.pop(k) for k in ("guard_names", "grants_guard", "sync_guard") if k in sys.modules}
    sys.path.insert(0, nolist)
    try:
        for guard in ("grants_guard", "sync_guard"):
            for tool, ti in (("Bash", {"command": "ls -la"}), ("Edit", {"file_path": "/h/proj/readme.md"}),
                             ("Read", {"file_path": "/h/proj/readme.md"}), ("Grep", {"pattern": "todo"})):
                check(dispatch.run_one(guard, call(tool, ti))[0] == 0,
                      "no list file: %s allows an ordinary %s call" % (guard, tool))
        code, _, err = dispatch.run_one("grants_guard", CASES["grants_guard"][0])
        check(code == 2 and dispatch.LOAD_ERROR in err, "no list file: a protected edit is still blocked, and says why")
        check(dispatch.run_one("grants_guard", call("Bash", {"command": "gnomonkit " + "gr" + "ants add x"}))[0] == 2,
              "no list file: the gnomonkit grants command is still blocked")
        check(dispatch.run_one("sync_guard", CASES["sync_guard"][0])[0] == 2,
              "no list file: a write into the sync folder is still blocked")
    finally:
        sys.path.remove(nolist)
        for k in ("guard_names", "grants_guard", "sync_guard"):
            sys.modules.pop(k, None)
        sys.modules.update(held)

# A guard that returns something other than an int (True, a string) is doubtful, not an allow.
with tempfile.TemporaryDirectory() as odd2:
    with open(os.path.join(odd2, "grants_guard.py"), "w", encoding="utf-8") as fh:
        fh.write("def main():\n    return True\n")
    held = {k: sys.modules.pop(k) for k in ("grants_guard",) if k in sys.modules}
    sys.path.insert(0, odd2)
    try:
        check(dispatch.run_one("grants_guard", CASES["grants_guard"][0])[0] == 2, "a guard returning True blocks a protected call")
        check(dispatch.run_one("grants_guard", CASES["grants_guard"][1])[0] == 0, "a guard returning True allows an ordinary call")
    finally:
        sys.path.remove(odd2)
        sys.modules.pop("grants_guard", None)
        sys.modules.update(held)

# Bytes that are not valid text reach the guards as text with replacement marks, not as an empty payload.
r_ = subprocess.run([sys.executable, os.path.join(HERE, "dispatch.py"), "PreToolUse"],
                    input=b'{"tool_name": "Bash", "tool_input": {"command": "\xff\xfe ' + _rm.encode() + b'"',
                    capture_output=True, timeout=120, env=dict(os.environ, GNOMONKIT_BLOCK_LOG="off"))
check(r_.returncode == 2, "an undecodable, truncated payload naming an irreversible command is blocked")
r_ = subprocess.run([sys.executable, os.path.join(HERE, "dispatch.py"), "PreToolUse"],
                    input=b'{"tool_name": "Bash", "tool_input": {"command": "\xff\xfe ls -la"',
                    capture_output=True, timeout=120, env=dict(os.environ, GNOMONKIT_BLOCK_LOG="off"))
check(r_.returncode == 0, "an undecodable, truncated ordinary payload is allowed")

# The stand-ins' literal copies match what the shared list says.
check(dispatch._SYNC_FALLBACK.pattern == __import__("guard_names").sync_fallback().pattern,
      "the sync stand-in's literal is the shared list's sync pattern")
check(dispatch._NAMES_CHECKER.pattern == __import__("checker_guard").NAMES_CHECKER.pattern,
      "the checker stand-in and the guard read an unreadable payload the same way")
for fname, _k in __import__("guard_names").PROTECTED_NAMES:
    check(dispatch._GRANTS_LITERAL.search("/h/.gnomonkit/" + fname) is not None, "the literal list names " + fname)

# One list: the guard and the stand-in read the same names and agree on every one.
import grants_guard  # noqa: E402
import guard_names  # noqa: E402
check(grants_guard.PROTECTED_NAMES is guard_names.PROTECTED_NAMES, "the guard's protected names are the shared list")
check([(r.pattern, k) for r, k in grants_guard.NAMED] == list(guard_names.NAMED), "the guard's named patterns are the shared list")
fb = guard_names.grants_fallback()
for fname, kind in guard_names.PROTECTED_NAMES:
    check(fb.search("/h/.gnomonkit/" + fname) is not None, "the stand-in names " + fname)
    check(any(r.search("/h/.gnomonkit/" + fname) for r, _ in grants_guard.NAMED)
          or any(n == fname for n, _ in grants_guard.PROTECTED_NAMES), "the guard names " + fname)
for pat, kind in guard_names.NAMED:
    check(pat in fb.pattern, "the stand-in carries the named pattern for " + kind)
    sample = {"boardtoken": "interjector/board_token", "roles": "dispatch/roles.json", "answers": "dispatch/answers",
              "trust-state": ".gnomonkit/trust", "switches": "switches/audit.jsonl", "picks": "week-picks.json"}.get(kind)
    if sample:
        check(fb.search(sample) is not None and any(r.search(sample) for r, _ in grants_guard.NAMED),
              "stand-in and guard agree on " + kind)
for area in guard_names.GK_AREAS:
    check(fb.search("gnomonkit %s x" % area) is not None, "the stand-in names the gnomonkit %s command" % area)

# 7. hooks.json: each dispatcher entry's matcher is the union the table needs, and nothing else dispatches.
hj = json.load(open(os.path.join(HERE, "hooks.json"), encoding="utf-8"))["hooks"]
for event in dispatch.HOOKS:
    entries = [e for e in hj[event] if "dispatch.py" in e["hooks"][0]["command"]]
    check(len(entries) == 1, "%s has exactly one dispatcher entry" % event)
    if entries:
        check(entries[0].get("matcher", "") == dispatch.matcher(event), "%s matcher is the union" % event)
for event in ("UserPromptSubmit", "PreToolUse"):
    check(len(hj[event]) == 1, "%s is one process" % event)
for hook, _ in sum(dispatch.HOOKS.values(), []):
    check(os.path.exists(os.path.join(HERE, hook + ".py")), "hook script exists: " + hook)

if FAILS:
    sys.exit(1)
print("ok")
