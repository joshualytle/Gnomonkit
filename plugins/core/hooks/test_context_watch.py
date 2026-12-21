#!/usr/bin/env python3
"""Fixtures for context_watch: synthetic transcripts only, written fresh into a temp folder.

Every number and line here is made up to exercise one branch each: crossing the budget, re-notify
at +100k, staying quiet below it, off at 0, garbage or missing transcripts, and the tail read; then
the compaction count: quiet at one, speaking at max_compactions and once per further count, off at 0,
subagent compactions ignored, and the incremental scan from a saved offset."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "context_watch.py")
sys.path.insert(0, HERE)
import context_watch as cw  # noqa: E402

FAILS = []
_FAKE_DIR = tempfile.mkdtemp(prefix="gk-cw-dispatch-")
FAKE_DISPATCH = os.path.join(_FAKE_DIR, "dispatch.py")
open(FAKE_DISPATCH, "w").close()


def check(name, cond):
    print(("  ok    " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append(name)


def turn(inp, read, create, sidechain=False):
    return json.dumps({"type": "assistant", "isSidechain": sidechain,
                       "message": {"role": "assistant", "content": [{"type": "text", "text": "ok"}],
                                   "usage": {"input_tokens": inp, "cache_read_input_tokens": read,
                                             "cache_creation_input_tokens": create,
                                             "output_tokens": 10}}})


def write_transcript(path, lines):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def clean_env(home, **extra):
    """No plugin option, GNOMONKIT_* setting or personal profile from the developer's own setup."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_"))}
    env["GNOMONKIT_HOME"] = home
    env["GNOMONKIT_DISPATCH_SCRIPT"] = FAKE_DISPATCH   # installed, whatever sits beside this plugin
    env.update(extra)
    return env


# What the owner must never be asked at the budget: to compact, or to start / open a session. Matched on
# every agent-facing text and the user notice when session-dispatch is installed. The exception clause
# ("may carry on into compaction") is allowed: it is not an ask.
OWNER_ASKS = (
    "ask the user to /compact", "tell the user they can run /compact", "you can /compact",
    "they can /compact", "or start a fresh session", "start a fresh session from it",
    "open a new session", "start a new session",
)


def asks_owner(text):
    """The owner-asks in `text`, outside sentences that forbid them ("Never ask the user to ...")."""
    low = re.sub(r"\bnever\b[^.]*\.", "", text.lower())
    return [p for p in OWNER_ASKS if p.lower() in low]


def run(home, transcript, session="synthetic-session", budget=None, dispatch=None, cwd=None, extra=None):
    env = clean_env(home, **(extra or {}))
    for k in [k for k, v in (extra or {}).items() if v is None]:
        env.pop(k, None)
    if budget is not None:
        env["CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET"] = str(budget)
    if dispatch is not None:
        env["GNOMONKIT_DISPATCH_SCRIPT"] = dispatch
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": "next step",
               "transcript_path": transcript}
    if cwd is not None:
        payload["cwd"] = cwd
    r = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True,
                       text=True, env=env)
    return r.returncode, r.stdout.strip()


with tempfile.TemporaryDirectory() as root:
    home = os.path.join(root, "gk")
    tr = os.path.join(root, "t.jsonl")
    user = json.dumps({"type": "user", "message": {"role": "user", "content": "go"}})

    write_transcript(tr, [user, turn(5, 120_000, 2_000)])
    code, out = run(home, tr)
    check("below budget stays quiet", code == 0 and out == "")

    write_transcript(tr, [user, turn(5, 120_000, 2_000), user, turn(10, 250_000, 5_000)])
    proj = os.path.join(root, "demo-project")
    code, out = run(home, tr, cwd=proj)
    check("crossing the budget speaks", code == 0 and out != "")
    if out:
        data = json.loads(out)
        ctx = data["hookSpecificOutput"]["additionalContext"]
        sm = data.get("systemMessage", "")
        check("names the context and budget", "Context is at 255k tokens (budget 250k)" in ctx)
        check("tells the user Claude hands off itself", "hand the work to a fresh session itself" in sm)
        check("says to write the handoff first", "write the handoff" in ctx and "Finish the current step" in ctx)
        check("gives the exact self-handoff line: this folder, retire this session",
              "dispatch.py" in ctx and f'handoff "{proj}"' in ctx and "--retire synthetic-session" in ctx)
        check("forbids asking the user to /compact or start a session",
              "Never ask the user to /compact, or to start or open a session" in ctx)
        check("says running subs are no reason to wait",
              "subs are no reason to wait" in ctx)
        check("no text asks the owner to compact or start a session", not asks_owner(ctx) and not asks_owner(sm))

    code, out = run(os.path.join(root, "gk-nodispatch"), tr, dispatch="off")
    check("without session-dispatch: still speaks", code == 0 and "255k" in out)
    if out:
        data = json.loads(out)
        ctx = data["hookSpecificOutput"]["additionalContext"]
        check("without session-dispatch: no retire line, says where the handoff is",
              "--retire" not in ctx and "handoff is written and where" in ctx and "/compact" not in ctx)
    fake = os.path.join(root, "mk", "interjector", "9.9.9", "skills", "session-dispatch")
    os.makedirs(fake)
    open(os.path.join(fake, "dispatch.py"), "w").close()
    code, out = run(os.path.join(root, "gk-path"), tr, dispatch=os.path.join(fake, "dispatch.py"),
                    session="")
    check("GNOMONKIT_DISPATCH_SCRIPT names the script; a missing id gets a placeholder",
          os.path.join("9.9.9", "skills") in out.replace("\\\\", "\\") and "--retire <your session id>" in out)
    code, out = run(os.path.join(root, "gk-gone"), tr, dispatch=os.path.join(root, "nowhere.py"))
    check("a GNOMONKIT_DISPATCH_SCRIPT that does not exist counts as not installed", "--retire" not in out)

    # Detection without the setting: the plugin cache layout, <mk>/core/<v>/hooks beside <mk>/interjector/<v>.
    import shutil
    cache_hooks = os.path.join(root, "cache", "mk", "core", "1.0.0", "hooks")
    os.makedirs(cache_hooks)
    shutil.copy(HOOK, cache_hooks)
    for v in ("1.2.0", "1.10.0"):
        d = os.path.join(root, "cache", "mk", "interjector", v, "skills", "session-dispatch")
        os.makedirs(d)
        open(os.path.join(d, "dispatch.py"), "w").close()
    e = clean_env(os.path.join(root, "gk-cache"))
    del e["GNOMONKIT_DISPATCH_SCRIPT"]
    r = subprocess.run([sys.executable, os.path.join(cache_hooks, "context_watch.py")], capture_output=True,
                       text=True, env=e, input=json.dumps({"session_id": "s1", "transcript_path": tr}))
    check("the cache layout is found, newest interjector version first",
          os.path.join("interjector", "1.10.0") in r.stdout.replace("\\\\", "\\") and "--retire s1" in r.stdout)
    shutil.rmtree(os.path.join(root, "cache", "mk", "interjector"))
    r = subprocess.run([sys.executable, os.path.join(cache_hooks, "context_watch.py")], capture_output=True,
                       text=True, env=e, input=json.dumps({"session_id": "s2", "transcript_path": tr}))
    check("no interjector in the cache: not installed", "255k" in r.stdout and "--retire" not in r.stdout)

    write_transcript(tr, [user, turn(10, 300_000, 5_000)])
    code, out = run(home, tr)
    check("same 100k band stays quiet", code == 0 and out == "")

    write_transcript(tr, [user, turn(10, 352_000, 0)])
    code, out = run(home, tr)
    check("re-notifies at +100k", code == 0 and "352k" in out)

    write_transcript(tr, [user, turn(10, 60_000, 0)])
    code, out = run(home, tr)
    check("after compact, no budget message", code == 0 and "Context is at" not in out)
    # Seen under its budget at the first prompt, so the automatic hand-off applies; with no handoff file
    # written it is not started, and that is said.
    check("three prompts after the ask with no hand-off started: says so", "no current handoff file" in out)
    write_transcript(tr, [user, turn(10, 260_000, 0)])
    code, out = run(home, tr)
    check("after compact, the next crossing speaks again", code == 0 and "260k" in out)

    code, out = run(home, tr, session="other-session")
    check("state is per session", code == 0 and "260k" in out)

    code, out = run(os.path.join(root, "gk-off"), tr, budget=0)
    check("budget 0 disables", code == 0 and out == "")

    code, out = run(os.path.join(root, "gk-low"), tr, budget="100000")
    check("budget option is read", code == 0 and "budget 100k" in out)

    # Precedence: the plugin option, then the personal profile (~/.gnomonkit/personal.toml), then 250k.
    ph = os.path.join(root, "gk-profile")
    os.makedirs(ph)
    with open(os.path.join(ph, "personal.toml"), "w", encoding="utf-8") as fh:
        fh.write("[context]\ncontext_budget = 200000\n")
    code, out = run(ph, tr)
    check("the profile's budget applies when no option is set", code == 0 and "budget 200k" in out)
    code, out = run(os.path.join(root, "gk-profile-opt"), tr, budget="270000")
    check("no profile, option above the context: quiet", code == 0 and out == "")
    os.makedirs(os.path.join(root, "gk-profile-opt2"))
    with open(os.path.join(root, "gk-profile-opt2", "personal.toml"), "w", encoding="utf-8") as fh:
        fh.write("[context]\ncontext_budget = 200000\n")
    code, out = run(os.path.join(root, "gk-profile-opt2"), tr, budget="270000")
    check("the option wins over the profile", code == 0 and out == "")
    os.makedirs(os.path.join(root, "gk-profile-bad"))
    with open(os.path.join(root, "gk-profile-bad", "personal.toml"), "w", encoding="utf-8") as fh:
        fh.write('[context]\ncontext_budget = "lots"\n')
    code, out = run(os.path.join(root, "gk-profile-bad"), tr)
    check("an invalid profile value falls back to the default", code == 0 and "budget 250k" in out)

    write_transcript(tr, [user, turn(10, 900_000, 0, sidechain=True), turn(1, 1_000, 0)])
    code, out = run(os.path.join(root, "gk-side"), tr)
    check("subagent (sidechain) turns are ignored", code == 0 and out == "")

    code, out = run(home, os.path.join(root, "missing.jsonl"))
    check("missing transcript exits 0 silently", code == 0 and out == "")

    with open(tr, "wb") as fh:
        fh.write(b"\x00\xff not json at all {{{\n" * 50)
    code, out = run(home, tr)
    check("garbage transcript exits 0 silently", code == 0 and out == "")

    env = clean_env(home)
    r = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True, env=env)
    check("garbage payload exits 0 silently", r.returncode == 0 and r.stdout.strip() == "")

    # Tail read: a large transcript whose head is unreadable to json; only the tail may be parsed.
    big = os.path.join(root, "big.jsonl")
    filler = ("{" + '"type": "user", "pad": "' + "x" * 2000 + '"}\n').encode()
    with open(big, "wb") as fh:
        fh.write(b"{broken head line that is not json\n")
        for _ in range(3_000):  # ~6 MB of synthetic filler
            fh.write(filler)
        fh.write((turn(10, 270_000, 0) + "\n").encode())
    t0 = time.perf_counter()
    ctx = cw.last_context(big)
    took = time.perf_counter() - t0
    check("tail read finds the last turn in a large file", ctx == 270_010)
    check("tail read is fast (no whole-file read)", took < 0.15)

    # A last turn longer than the first tail still parses from the larger tail.
    long_turn = json.loads(turn(10, 280_000, 0))
    long_turn["message"]["content"][0]["text"] = "y" * (200 * 1024)
    with open(big, "ab") as fh:
        fh.write((json.dumps(long_turn) + "\n").encode())
    check("a long last line is still found", cw.last_context(big) == 280_010)

    # --- compaction count (synthetic boundary and summary entries) ---
    def boundary(sidechain=False, trigger="auto"):
        return json.dumps({"type": "system", "subtype": "compact_boundary", "isSidechain": sidechain,
                           "content": "Conversation compacted", "compactMetadata": {"trigger": trigger}})

    def summary():
        return json.dumps({"type": "user", "isCompactSummary": True,
                           "message": {"role": "user", "content": "summary of earlier work"}})

    def run_c(home_dir, transcript, cap=None, budget_=None, session="compact-session", manual=None):
        env = clean_env(home_dir)
        if cap is not None:
            env["CLAUDE_PLUGIN_OPTION_MAX_COMPACTIONS"] = str(cap)
        if manual is not None:
            env["CLAUDE_PLUGIN_OPTION_MANUAL_COMPACTIONS"] = str(manual)
        if budget_ is not None:
            env["GNOMONKIT_CONTEXT_BUDGET"] = str(budget_)
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": "next",
                   "transcript_path": transcript}
        r = subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True,
                           text=True, env=env)
        return r.returncode, r.stdout.strip()

    ch = os.path.join(root, "gk-compact")
    ct = os.path.join(root, "compact.jsonl")
    small = turn(5, 40_000, 0)
    write_transcript(ct, [user, small])
    code, out = run_c(ch, ct)
    check("no compaction: quiet", code == 0 and out == "")

    write_transcript(ct, [user, small, boundary(), summary(), user, small])
    code, out = run_c(ch, ct)
    check("one compaction (boundary + summary counted once): quiet", code == 0 and out == "")

    with open(ct, "a", encoding="utf-8") as fh:
        fh.write("\n".join([boundary(), summary(), user, small]) + "\n")
    code, out = run_c(ch, ct)
    check("second compaction reaches the default cap and speaks", code == 0 and out != "")
    if out:
        data = json.loads(out)
        ctx = data["hookSpecificOutput"]["additionalContext"]
        check("agent is told to write the handoff via session-close",
              "compacted 2 times" in ctx and "core:session-close" in ctx)
        check("and to hand off itself with --retire", "--retire compact-session" in ctx)
        sm = data.get("systemMessage", "")
        check("user is told Claude hands off itself, not offered /compact",
              "compacted 2 times" in sm and "itself" in sm and "/compact" not in sm)
        check("no compaction text asks the owner to compact or start a session",
              not asks_owner(ctx) and not asks_owner(sm))
    code, out = run_c(ch, ct)
    check("same count speaks only once", code == 0 and out == "")

    with open(ct, "a", encoding="utf-8") as fh:
        fh.write("\n".join([boundary(), summary(), user, small]) + "\n")
    code, out = run_c(ch, ct)
    check("third compaction speaks again", code == 0 and "compacted 3 times" in out)
    st_file = os.path.join(ch, "context-watch", "compact-session.json")
    st = json.load(open(st_file, encoding="utf-8"))
    check("state keeps a byte offset (incremental scan)", st.get("offset") == os.path.getsize(ct))

    code, out = run_c(os.path.join(root, "gk-c-off"), ct, cap=0)
    check("max_compactions 0 turns the count off", code == 0 and out == "")
    code, out = run_c(os.path.join(root, "gk-c-3"), ct, cap=3)
    check("max_compactions option is read", code == 0 and "compacted 3 times" in out)
    code, out = run_c(os.path.join(root, "gk-c-4"), ct, cap=4)
    check("under a higher cap: quiet", code == 0 and out == "")
    os.makedirs(os.path.join(root, "gk-c-profile"))
    with open(os.path.join(root, "gk-c-profile", "personal.toml"), "w", encoding="utf-8") as fh:
        fh.write("[context]\nmax_compactions = 3\n")
    code, out = run_c(os.path.join(root, "gk-c-profile"), ct)
    check("the profile's max_compactions applies when no option is set", code == 0 and "compacted 3 times" in out)
    env_alt = os.path.join(root, "gk-c-env")
    e = clean_env(env_alt, GNOMONKIT_MAX_COMPACTIONS="1")
    r = subprocess.run([sys.executable, HOOK], capture_output=True, text=True, env=e,
                       input=json.dumps({"session_id": "s", "transcript_path": ct}))
    check("GNOMONKIT_MAX_COMPACTIONS is read too", r.returncode == 0 and "compacted 3 times" in r.stdout)

    code, out = run_c(os.path.join(root, "gk-c-m0"), ct, manual=0)
    check("no manual allowance: speaks, with the self-handoff",
          "compacted 3 times" in out and "--retire" in out)

    # Manual compactions count against their own allowance, not against the automatic cap.
    mt = os.path.join(root, "manual.jsonl")
    write_transcript(mt, [user, boundary(), boundary(trigger="manual"), small])
    code, out = run_c(os.path.join(root, "gk-c-man1"), mt)
    check("one automatic and one manual: quiet", code == 0 and out == "")
    mh = os.path.join(root, "gk-c-man2")
    write_transcript(mt, [user, boundary(), boundary(), small])
    code, out = run_c(mh, mt)
    check("two automatic: speaks, and the user is not offered a /compact",
          "compacted 2 times" in out and "/compact (" not in out)
    with open(mt, "a", encoding="utf-8") as fh:
        fh.write("\n".join([boundary(trigger="manual"), small]) + "\n")
    code, out = run_c(mh, mt)
    check("after the manual one: speaks again", "compacted 3 times" in out and "--retire" in out)
    write_transcript(mt, [user, boundary(trigger="manual"), boundary(trigger="manual"), small])
    code, out = run_c(os.path.join(root, "gk-c-man3"), mt)
    check("manual compactions past the allowance speak", "compacted 2 times" in out and "--retire" in out)

    code, out = run_c(os.path.join(root, "gk-c-b0"), ct, budget_=0)
    check("budget 0 leaves the compaction count on", code == 0 and "compacted 3 times" in out)

    side = os.path.join(root, "side.jsonl")
    write_transcript(side, [user, boundary(sidechain=True), boundary(sidechain=True), small])
    code, out = run_c(os.path.join(root, "gk-c-side"), side)
    check("subagent compactions are not counted", code == 0 and out == "")

    only_sum = os.path.join(root, "summaries.jsonl")
    write_transcript(only_sum, [user, summary(), small, summary(), small])
    code, out = run_c(os.path.join(root, "gk-c-sum"), only_sum)
    check("summaries alone are counted when there are no boundaries",
          code == 0 and "compacted 2 times" in out)

    both = os.path.join(root, "both.jsonl")
    write_transcript(both, [user, turn(10, 60_000, 0)])
    bh = os.path.join(root, "gk-c-both")
    run_c(bh, both)
    with open(both, "a", encoding="utf-8") as fh:  # transcripts only grow
        fh.write("\n".join([boundary(), small, boundary(), turn(10, 255_000, 0)]) + "\n")
    code, out = run_c(bh, both)
    check("budget and compaction speak in one message",
          code == 0 and "255k" in out and "compacted 2 times" in out)

    # A replaced (shorter) transcript restarts the count instead of trusting a stale offset.
    rh = os.path.join(root, "gk-c-reset")
    write_transcript(ct, [user, boundary(), boundary(), small] + [user] * 50)
    run_c(rh, ct)
    write_transcript(ct, [user, small])
    code, out = run_c(rh, ct)
    check("a shorter transcript resets: quiet", code == 0 and out == "")
    with open(ct, "a", encoding="utf-8") as fh:
        fh.write("\n".join([boundary(), boundary(), small]) + "\n")
    code, out = run_c(rh, ct)
    check("after a reset, the cap speaks again", code == 0 and "compacted 2 times" in out)

    # A line still being written (no newline yet) is not counted until it is complete.
    part = os.path.join(root, "partial.jsonl")
    with open(part, "w", encoding="utf-8") as fh:
        fh.write(user + "\n" + boundary() + "\n" + boundary())
    off, b, s, m = cw.scan_compactions(part)
    check("an incomplete last line waits", b == 1 and off < os.path.getsize(part))
    with open(part, "a", encoding="utf-8") as fh:
        fh.write("\n")
    off, b, s, m = cw.scan_compactions(part, off, b, s, m)
    check("and is counted once complete", b == 2 and off == os.path.getsize(part))

    # Incremental: a large transcript with no markers is scanned quickly, and the next scan reads nothing.
    t0 = time.perf_counter()
    off, b, s, m = cw.scan_compactions(big)
    took = time.perf_counter() - t0
    check("a marker-free 6 MB transcript scans fast", b == 0 and s == 0 and took < 0.5)
    check("a rescan from the saved offset reads nothing new", cw.scan_compactions(big, off) == (off, 0, 0, 0))

    # Prompt cache: over budget and the cache expired since the last turn -> suggest the hand-off, once per turn.
    def stamped(read, ago, h1=0, create=0):
        ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - ago))
        e = json.loads(turn(0, read, create))
        e["timestamp"] = ts
        e["message"]["usage"]["cache_creation"] = {"ephemeral_1h_input_tokens": h1}
        return json.dumps(e)

    ch = os.path.join(root, "cachehome")
    ct2 = os.path.join(root, "cache.jsonl")
    write_transcript(ct2, [user, stamped(270_000, 60)])
    code, out = run(ch, ct2, session="cache-a")                      # crossing: the budget message
    check("crossing speaks the budget message, not the cache one", "prompt cache" not in out and "--retire" in out)
    write_transcript(ct2, [user, stamped(270_000, 60), stamped(271_000, 600)])
    code, out = run(ch, ct2, session="cache-a")                      # same level, last turn 10 minutes old
    check("over budget with an expired 5-minute cache: suggests the hand-off",
          code == 0 and "prompt cache has expired" in out and "cheapest moment" in out and "--retire" in out)
    check("the cache message never asks the owner to compact or open a session", not asks_owner(out))
    code, out = run(ch, ct2, session="cache-a")
    check("and only once per last turn", code == 0 and out == "")
    write_transcript(ct2, [user, stamped(271_000, 600), stamped(272_000, 900)])
    code, out = run(ch, ct2, session="cache-a")
    check("a later expired turn speaks again", "prompt cache has expired" in out)
    write_transcript(ct2, [user, stamped(270_000, 240)])
    code, out = run(ch, ct2, session="cache-b")
    check("a warm cache (4 minutes) is quiet after the crossing", "prompt cache" not in run(ch, ct2, session="cache-b")[1])
    write_transcript(ct2, [user, stamped(270_000, 1800, h1=5000, create=5000)])
    run(ch, ct2, session="cache-c")
    write_transcript(ct2, [user, stamped(271_000, 1800, h1=5000, create=5000)])
    code, out = run(ch, ct2, session="cache-c")
    check("a 1-hour cache is still warm after 30 minutes", code == 0 and out == "")
    write_transcript(ct2, [user, stamped(270_000, 4000, h1=5000, create=5000)])
    code, out = run(ch, ct2, session="cache-d")
    write_transcript(ct2, [user, stamped(271_000, 4000, h1=5000, create=5000)])
    code, out = run(ch, ct2, session="cache-d")
    check("a 1-hour cache has expired after more than an hour", "prompt cache has expired" in out)
    write_transcript(ct2, [user, stamped(100_000, 4000)])
    code, out = run(ch, ct2, session="cache-e")
    check("under budget: quiet whatever the cache", code == 0 and out == "")
    write_transcript(ct2, [user, turn(0, 270_000, 0), turn(0, 271_000, 0)])
    run(ch, ct2, session="cache-f")
    code, out = run(ch, ct2, session="cache-f")
    check("a transcript with no timestamps is unchanged", code == 0 and out == "")

    # The hand-off is checked, not trusted: a refused call, no call at all, or one that started a session.
    def call(tid, cmd):
        return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": "Bash", "input": {"command": cmd}}]}})

    def result(tid, text, error):
        return json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tid, "is_error": error, "content": text}]}})

    hcmd = '"py" "x/dispatch.py" handoff "demo" --task "next" --file "notes/handoff-demo.md" --retire s1'
    big_turn = turn(10, 260_000, 0)
    hh = os.path.join(root, "handoffhome")
    ht = os.path.join(root, "handoff.jsonl")
    write_transcript(ht, [user, big_turn])
    code, out = run(hh, ht, session="ho-refused")
    check("the budget message asks for the hand-off", "--retire ho-refused" in out)
    check("the handoff names at most one or two files to read", "at most one or two files" in out)
    write_transcript(ht, [user, big_turn, call("tu1", hcmd),
                          result("tu1", "Permission to use Bash has been denied by the synthetic rule.", True)])
    code, out = run(hh, ht, session="ho-refused")
    data = json.loads(out) if out else {}
    sm = data.get("systemMessage", "")
    ctx = data.get("hookSpecificOutput", {}).get("additionalContext", "")
    check("a refused hand-off is said at the next prompt", "did not happen" in sm and "was refused" in sm)
    check("the note carries the refusal reason", "denied by the synthetic rule" in sm)
    check("the note names the handoff file", "notes/handoff-demo.md" in sm)
    check("the note gives /clear and the terminal command",
          "/clear" in sm and "handoff-demo.md and continue" in sm and "handoff \"" in sm
          and "--retire ho-refused" in sm)
    u, _ = cw.refused_notice({"file": "notes/h.md", "result": "refused", "reason": "r"}, 1, "s", root, "d.py")
    check("a relative handoff file is made absolute against the session folder", os.path.join(root, "notes/h.md") in u)
    check("the agent is told not to promise or retry", "Do not promise the hand-off again" in ctx)
    write_transcript(ht, [user, big_turn, call("tu1", hcmd), result("tu1", "denied", True), user,
                          turn(10, 370_000, 0)])
    code, out = run(hh, ht, session="ho-refused")
    check("said once; later messages stop promising",
          "did not happen" not in out and "370k" in out and "hand the work to a fresh session itself" not in out
          and "--retire" not in out)

    # Dispatch refused it (non-zero exit, the result text is its reason).
    write_transcript(ht, [user, big_turn])
    run(hh, ht, session="ho-dispatch")
    write_transcript(ht, [user, big_turn, call("tu2", hcmd),
                          result("tu2", [{"type": "text", "text": "Exit code 2\nrefused: synthetic primary running"}],
                                 True)])
    code, out = run(hh, ht, session="ho-dispatch")
    check("a dispatch refusal (list content) is read", "synthetic primary running" in out)

    # Only a command that runs it counts, not one that mentions it.
    for cmd, want in [(hcmd, True), ("python dispatch.py handoff demo --file h.md", True),
                      ("cd x && /usr/bin/python3 'a b/dispatch.py' handoff demo", True),
                      ('& "C:/Py/python.exe" "C:/x y/dispatch.py" handoff demo', True),
                      ('grep -n "dispatch.py handoff" notes.md', False),
                      ("git commit -m 'run dispatch.py handoff later'", False),
                      ("python dispatch.py handoff-status", False)]:
        check(f"handoff call match: {cmd[:40]}", bool(cw.HANDOFF_CALL.search(cmd)) == want)

    # It ran: nothing to say, however many prompts follow.
    write_transcript(ht, [user, big_turn])
    run(hh, ht, session="ho-ran")
    write_transcript(ht, [user, big_turn, call("tu3", hcmd), result("tu3", "started", False)])
    outs = [run(hh, ht, session="ho-ran")[1] for _ in range(4)]
    check("a hand-off that ran is never reported as missing", all("did not happen" not in o for o in outs))

    # No call at all: said once at the third prompt; roles.json showing a started successor keeps it quiet.
    write_transcript(ht, [user, big_turn])
    run(hh, ht, session="ho-none")
    outs = [run(hh, ht, session="ho-none")[1] for _ in range(4)]
    check("no hand-off after three prompts: said once",
          ["did not happen" in o for o in outs] == [False, False, True, False])
    check("no call: the note says none started and asks for the file",
          "no new session has started 3 prompts" in outs[2] and "No handoff file was named" in outs[2])
    write_transcript(ht, [user, big_turn])
    run(hh, ht, session="ho-roles")
    os.makedirs(os.path.join(hh, "dispatch"), exist_ok=True)
    with open(os.path.join(hh, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
        json.dump({"new-id": {"via": "handoff", "parent_id": "ho-roles", "role": "primary"}}, fh)
    outs = [run(hh, ht, session="ho-roles")[1] for _ in range(4)]
    check("a successor in roles.json counts as started", all("did not happen" not in o for o in outs))
    with open(os.path.join(hh, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
        json.dump({"ho-x": {"retired": "2026-01-01T00:00:00Z"}, "y": {"via": "spawn", "parent_id": "ho-y"}}, fh)
    os.environ["GNOMONKIT_HOME"], saved = hh, os.environ.get("GNOMONKIT_HOME")
    try:
        check("handoff_started: a retired record counts", cw.handoff_started("ho-x"))
        check("handoff_started: a spawn does not", not cw.handoff_started("ho-y"))
    finally:
        if saved is None:
            os.environ.pop("GNOMONKIT_HOME", None)
        else:
            os.environ["GNOMONKIT_HOME"] = saved

    # The handoff line names the project folder, not the worktree the session runs in.
    main_co = os.path.join(root, "proj-main")
    wt = os.path.join(root, "proj-wt")
    os.makedirs(os.path.join(main_co, ".git", "worktrees", "wt1"))
    os.makedirs(os.path.join(wt, "sub"))
    with open(os.path.join(wt, ".git"), "w", encoding="utf-8") as fh:
        fh.write("gitdir: " + os.path.join(main_co, ".git", "worktrees", "wt1") + "\n")
    check("a worktree resolves to its main checkout", cw.project_folder(os.path.join(wt, "sub")) == main_co)
    check("the main checkout stays itself", cw.project_folder(main_co) == main_co)
    plain = os.path.join(root, "no-git-here")
    check("a folder outside git stays itself", cw.project_folder(plain) == plain)
    write_transcript(ht, [user, big_turn])
    code, out = run(os.path.join(root, "wthome"), ht, session="ho-wt", cwd=os.path.join(wt, "sub"))
    check("the self-handoff targets the project folder", json.dumps(main_co)[1:-1] in out and "proj-wt" not in out)

    # ---- the automatic hand-off: a primary that does not hand off is replaced by dispatch -----------------
    fake_auto = os.path.join(root, "fake-auto", "dispatch.py")
    os.makedirs(os.path.dirname(fake_auto))
    with open(fake_auto, "w", encoding="utf-8") as fh:
        fh.write(
            "import json, os, sys\n"
            "home = os.environ['GNOMONKIT_HOME']\n"
            "rec = {'argv': sys.argv[1:], 'claudecode': os.environ.get('CLAUDECODE'),\n"
            "       'sid': os.environ.get('CLAUDE_CODE_SESSION_ID')}\n"
            "with open(os.path.join(home, 'fake-call.json'), 'w', encoding='utf-8') as f:\n"
            "    json.dump(rec, f)\n"
            "if os.environ.get('FAKE_DISPATCH_MODE') == 'refuse':\n"
            "    print('refused: no synthetic grant for this handoff', file=sys.stderr)\n"
            "    sys.exit(2)\n"
            "path = os.path.join(home, 'dispatch', 'roles.json')\n"
            "os.makedirs(os.path.dirname(path), exist_ok=True)\n"
            "store = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}\n"
            "store['succ'] = {'via': 'handoff', 'role': 'primary', 'name': 'demo:main-v2',\n"
            "                 'parent_id': os.environ['CLAUDE_CODE_SESSION_ID']}\n"
            "json.dump(store, open(path, 'w', encoding='utf-8'))\n"
            "print('handoff demo:main-v2 started')\n")

    def write_call(tid, path):
        return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tid, "name": "Write", "input": {"file_path": path, "content": "x"}}]}})

    def finished(home_, session_, wait=30):
        rc = cw._state_path(session_)[:-len(".json")] + ".auto.rc"
        end = time.time() + wait
        while time.time() < end and not os.path.exists(rc):
            time.sleep(0.2)
        return os.path.exists(rc)

    def auto_case(name, mode="", write=True, pre_roles=None, setting=None):
        """A primary seen under its budget, then over it, asked to hand off, then three prompts without one."""
        h = os.path.join(root, "auto-" + name)
        t = os.path.join(root, "auto-" + name + ".jsonl")
        os.makedirs(h, exist_ok=True)
        if pre_roles:
            os.makedirs(os.path.join(h, "dispatch"), exist_ok=True)
            with open(os.path.join(h, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
                json.dump(pre_roles, fh)
        extra = {"FAKE_DISPATCH_MODE": mode, "CLAUDECODE": None}
        if setting is not None:
            extra["GNOMONKIT_AUTO_HANDOFF"] = setting
        go = lambda: run(h, t, session="auto-" + name, dispatch=fake_auto, cwd=root, extra=extra)[1]  # noqa: E731
        write_transcript(t, [user, turn(5, 100_000, 0)])
        go()                                                     # under its budget
        write_transcript(t, [user, turn(5, 100_000, 0), user, big_turn])
        asked = go()                                             # over it: asked to hand off
        hf = os.path.join(root, "notes-" + name, "handoff-" + name + ".md")
        lines = [user, turn(5, 100_000, 0), user, big_turn]
        if write:
            os.makedirs(os.path.dirname(hf), exist_ok=True)
            with open(hf, "w", encoding="utf-8") as fh:
                fh.write("## State\nsynthetic\n")
            lines.append(write_call("w1", hf))
        write_transcript(t, lines)
        outs = [go() for _ in range(3)]
        return h, t, hf, asked, outs, go, lines

    os.environ["GNOMONKIT_HOME"], saved = os.path.join(root, "auto-ok"), os.environ.get("GNOMONKIT_HOME")
    try:
        h, t, hf, asked, outs, go, _ = auto_case("ok")
        check("auto: the budget notice says dispatch starts the successor if Claude does not",
              "dispatch starts your successor itself" in asked)
        check("auto: quiet for two prompts, then dispatch starts it",
              [("dispatch is starting its successor" in o) for o in outs] == [False, False, True])
        check("auto: the agent is told not to run it itself", "Do not run the hand-off yourself" in outs[2])
        check("auto: the run finished", finished(h, "auto-ok"))
        call_rec = json.load(open(os.path.join(h, "fake-call.json"), encoding="utf-8"))
        argv = call_rec["argv"]
        check("auto: dispatch handoff --auto with the file and the session retired",
              argv[0] == "handoff" and "--auto" in argv and argv[argv.index("--file") + 1] == hf
              and argv[argv.index("--retire") + 1] == "auto-ok" and "--since" in argv)
        check("auto: run as this session, with the grants applying",
              call_rec["sid"] == "auto-ok" and call_rec["claudecode"] == "1")
        after = go()
        check("auto: the next prompt tells the retiring session its successor",
              "Dispatch started your successor demo:main-v2" in after and "Then stop" in after)
        write_transcript(t, [user, turn(5, 100_000, 0), user, turn(10, 380_000, 0)])
        later = [go() for _ in range(4)]
        check("auto: once retired, no more nudges or hand-off lines", all(o == "" for o in later))
    finally:
        if saved is None:
            os.environ.pop("GNOMONKIT_HOME", None)
        else:
            os.environ["GNOMONKIT_HOME"] = saved

    os.environ["GNOMONKIT_HOME"], saved = os.path.join(root, "auto-refuse"), os.environ.get("GNOMONKIT_HOME")
    try:
        h, t, hf, asked, outs, go, _ = auto_case("refuse", mode="refuse")
        check("auto refused: started", "dispatch is starting its successor" in outs[2] and finished(h, "auto-refuse"))
        after = go()
        check("auto refused: said plainly with dispatch's reason, the file and the ways on",
              "did not happen" in after and "no synthetic grant" in after and json.dumps(hf)[1:-1] in after
              and "/clear" in after)
        check("auto refused: not tried again", go() == "")
    finally:
        if saved is None:
            os.environ.pop("GNOMONKIT_HOME", None)
        else:
            os.environ["GNOMONKIT_HOME"] = saved

    os.environ["GNOMONKIT_HOME"], saved = os.path.join(root, "auto-missing"), os.environ.get("GNOMONKIT_HOME")
    try:
        h, t, hf, asked, outs, go, lines = auto_case("missing", write=False)
        check("auto, no handoff file: said once, no successor started",
              "no current handoff file" in outs[2] and not os.path.exists(os.path.join(h, "fake-call.json")))
        check("auto, no handoff file: not repeated", go() == "")
        os.makedirs(os.path.dirname(hf), exist_ok=True)
        with open(hf, "w", encoding="utf-8") as fh:
            fh.write("## State\nsynthetic\n")
        write_transcript(t, lines + [write_call("w2", hf)])
        out = go()
        check("auto, file written later: dispatch starts it then",
              "dispatch is starting its successor" in out and finished(h, "auto-missing"))
    finally:
        if saved is None:
            os.environ.pop("GNOMONKIT_HOME", None)
        else:
            os.environ["GNOMONKIT_HOME"] = saved

    for name, kw in [("sub", {"pre_roles": {"auto-sub": {"role": "sub", "sessionId": "auto-sub"}}}),
                     ("off", {"setting": "off"})]:
        h, t, hf, asked, outs, go, _ = auto_case(name, **kw)
        check(f"auto never for a {name}: the plain note instead",
              "did not happen" in outs[2] and "dispatch is starting" not in outs[2]
              and not os.path.exists(os.path.join(h, "fake-call.json")))
    check("auto: a sub's notice does not promise it", "dispatch starts your successor itself" not in
          auto_case("sub2", pre_roles={"auto-sub2": {"role": "sub", "sessionId": "auto-sub2"}})[3])

    # Only a current handoff file: present, with text, written at or after the ask.
    cur = os.path.join(root, "cur-handoff.md")
    with open(cur, "w", encoding="utf-8") as fh:
        fh.write("state\n")
    now = time.time()
    check("current_handoff: a fresh file counts", cw.current_handoff(cur, now - 60) == cur)
    os.utime(cur, (now - 3600, now - 3600))
    check("current_handoff: one written before the ask does not", cw.current_handoff(cur, now - 60) is None)
    open(cur, "w").close()
    check("current_handoff: an empty one does not", cw.current_handoff(cur, now - 60) is None)
    check("current_handoff: a missing one does not", cw.current_handoff(cur + ".gone", 0) is None)
    check("current_handoff: a relative one is read against the session folder",
          cw.current_handoff("cur-handoff.md", 0, root) is None and cw.current_handoff("", 0) is None)

    # ---- a primary: the budget is a warn line, the hard line forces the hand-off ------------------------
    check("auto hard line: 30% over the budget", cw.auto_hard_line(250_000) == 325_000)
    check("auto hard line: kept a margin under a known compaction line",
          cw.auto_hard_line(250_000, 340_000) == 340_000 - 34_000)
    check("auto hard line: never under the budget", cw.auto_hard_line(250_000, 260_000) == 250_000)
    saved_env = {k: os.environ.get(k) for k in ("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE",
                                                "GNOMONKIT_HARD_LINE")}
    try:
        for k in saved_env:
            os.environ.pop(k, None)
        check("compaction line: unknown when the window is not set", cw.compaction_line() is None)
        os.environ["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "400000"
        os.environ["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = "75"
        check("compaction line: the window scaled by the percentage", cw.compaction_line() == 300_000)
        check("hard line: automatic reads the compaction line", cw.hard_line(250_000) == 270_000)
        os.environ["GNOMONKIT_HARD_LINE"] = "400_000"
        check("hard line: the setting wins", cw.hard_line(250_000) == 400_000)
        os.environ["GNOMONKIT_HARD_LINE"] = "100000"
        check("hard line: a setting under the budget means none (hand off at the budget)",
              cw.hard_line(250_000) == 250_000)
        os.environ["GNOMONKIT_HARD_LINE"] = "400k"
        check("hard line: a k suffix is read", cw.hard_line(250_000) == 400_000)
        os.environ["GNOMONKIT_HARD_LINE"] = "inf"
        check("hard line: 'inf' is invalid, so automatic (no crash)", cw.hard_line(250_000) == 270_000)
        os.environ["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "1M"
        os.environ.pop("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", None)
        check("compaction line: an M suffix is read", cw.compaction_line() == 1_000_000)
        os.environ["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "inf"
        check("compaction line: 'inf' is unknown, not a crash", cw.compaction_line() is None)
        check("numbers: plain, separators, suffixes; junk, inf and nan are None",
              [cw._number(x) for x in ("150000", "150_000", "150,000", "150k", "1.5M", "junk", "inf", "nan", "k")]
              == [150_000] * 4 + [1_500_000, None, None, None, None])
    finally:
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def primary_case(name, roles=True, extra_env=None):
        h = os.path.join(root, "prim-" + name)
        t = os.path.join(root, "prim-" + name + ".jsonl")
        sid = "prim-" + name
        os.makedirs(os.path.join(h, "dispatch"), exist_ok=True)
        if roles:
            with open(os.path.join(h, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
                json.dump({sid: {"role": "primary", "sessionId": sid, "project": root}}, fh)
        extra = {"FAKE_DISPATCH_MODE": "", "CLAUDECODE": None}
        extra.update(extra_env or {})
        return h, t, sid, (lambda: run(h, t, session=sid, dispatch=fake_auto, cwd=root, extra=extra)[1])

    os.environ["GNOMONKIT_HOME"], saved = os.path.join(root, "prim-warn"), os.environ.get("GNOMONKIT_HOME")
    try:
        h, t, sid, go = primary_case("warn")
        write_transcript(t, [user, turn(5, 100_000, 0)])
        check("primary: quiet under its budget", go() == "")
        write_transcript(t, [user, turn(5, 100_000, 0), user, turn(5, 255_000, 0)])
        warn = go()
        check("primary: the budget is a warn line, hand off at the next task boundary",
              "warn line" in warn and "next task boundary" in warn and "not mid-task" in warn)
        check("primary: the warn names the hard line (automatic: 325k)", "At 325k (the hard line)" in warn)
        check("primary: the warn keeps the primary's context lean (no source reading or fixes)",
              "no source reading or fixes here" in warn and "one-line verdict" in warn)
        check("primary: the warn gives the self-handoff line", "--retire " + sid in warn)
        check("primary: the warn promises no automatic hand-off yet", "dispatch starts your successor itself" not in warn)
        check("primary: the warn never asks the owner to compact or start a session", not asks_owner(warn))
        later = [go() for _ in range(4)]
        check("primary: below the hard line nothing is forced, however many prompts pass", later == [""] * 4)
        write_transcript(t, [user, turn(5, 100_000, 0), user, turn(5, 255_000, 0), user, turn(5, 330_000, 0)])
        hard = go()
        check("primary: past the hard line the hand-off is forced",
              "hard line (325k)" in hard and "Stop now" in hard and "forced" in hard)
        check("primary: the hard line says dispatch follows by the next prompt",
              "If no hand-off has started by your next prompt" in hard)
        hf = os.path.join(root, "notes-prim", "handoff-prim.md")
        os.makedirs(os.path.dirname(hf), exist_ok=True)
        with open(hf, "w", encoding="utf-8") as fh:
            fh.write("## State\nsynthetic\n")
        write_transcript(t, [user, turn(5, 100_000, 0), user, turn(5, 255_000, 0), user, turn(5, 330_000, 0),
                             write_call("wp", hf)])
        nxt = go()
        check("primary: one prompt after the hard line, dispatch starts the successor",
              "dispatch is starting its successor" in nxt)
        check("primary: the forced run finished", finished(h, sid))

        h2, t2, sid2, go2 = primary_case("env", roles=False, extra_env={"GNOMONKIT_DISPATCH_ROLE": "primary"})
        write_transcript(t2, [user, turn(5, 255_000, 0)])
        check("primary: GNOMONKIT_DISPATCH_ROLE=primary counts before the record has the id", "warn line" in go2())

        h3, t3, sid3, go3 = primary_case("nohard", extra_env={"GNOMONKIT_HARD_LINE": "1"})
        write_transcript(t3, [user, turn(5, 255_000, 0)])
        out3 = go3()
        check("primary: a hard line at or under the budget hands off at the budget, as before",
              "warn line" not in out3 and "Finish the current step" in out3)

        h4, t4, sid4, go4 = primary_case("sub", roles=False)
        with open(os.path.join(h4, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
            json.dump({sid4: {"role": "sub", "sessionId": sid4}}, fh)
        write_transcript(t4, [user, turn(5, 255_000, 0)])
        check("a sub keeps the single line: hand off at the budget", "warn line" not in go4())

        # The orchestrator's own budget (GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET), for an orchestrating primary only.
        pa, pb = os.path.join(root, "proj-a"), os.path.join(root, "proj-b")
        for d in (pa, pb):
            os.makedirs(d, exist_ok=True)
        orch_store = {
            "v1": {"role": "primary", "project": pa, "sessionId": "v1", "name": "a:main-v1"},
            "v2": {"role": "primary", "project": pa, "sessionId": "v2", "name": "a:main-v2", "via": "handoff",
                   "parent_id": "v1"},
            "v3": {"role": "primary", "project": pa, "sessionId": "v3", "name": "a:main-v3", "via": "handoff",
                   "parent_id": "v2"},
            "b1": {"role": "primary", "project": pb, "sessionId": "b1", "orchestrator_id": "v1"},
        }
        check("orchestrating: another project's primary names it by id", cw.is_orchestrating("v1", orch_store))
        check("orchestrating: its successors count as it", cw.is_orchestrating("v3", orch_store))
        check("orchestrating: by name too", cw.is_orchestrating("v2", {
            "v2": dict(orch_store["v2"], via=None), "b1": {"role": "primary", "project": pb, "orchestrator": "a:main-v2"}}))
        check("orchestrating: its predecessor counts as it",
              cw.is_orchestrating("v1", dict(orch_store, b1={"role": "sub", "project": pb, "parent_id": "v3"})))
        check("orchestrating: a session it started in another project",
              cw.is_orchestrating("v2", {k: v for k, v in orch_store.items() if k != "b1"}
                                  | {"s9": {"role": "sub", "project": pb, "parent_id": "v2"}}))
        check("not orchestrating: only its own project's sessions",
              not cw.is_orchestrating("v2", {k: v for k, v in orch_store.items() if k != "b1"}
                                      | {"s9": {"role": "sub", "project": pa, "parent_id": "v2"}}))
        check("not orchestrating: the other project's primary", not cw.is_orchestrating("b1", orch_store))

        ho = os.path.join(root, "orch-budget")
        os.makedirs(os.path.join(ho, "dispatch"), exist_ok=True)
        with open(os.path.join(ho, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
            json.dump(orch_store, fh)
        to = os.path.join(root, "orch-budget.jsonl")
        write_transcript(to, [user, turn(5, 300_000, 0)])

        def ob(sid, val, h=ho):
            extra = {"FAKE_DISPATCH_MODE": "", "CLAUDECODE": None}
            if val is not None:
                extra["GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET"] = val
            return run(h, to, session=sid, dispatch=fake_auto, cwd=pa, extra=extra)[1]
        o1 = ob("v3", "400000")
        check("orchestrator budget: read first for an orchestrating primary", o1 == "")
        o2 = ob("b1", "400000")
        check("orchestrator budget: not for a primary that orchestrates nothing", "budget (250k)" in o2)
        for bad in ("", "junk", "0"):
            h5 = os.path.join(root, "orch-bad-" + (bad or "unset"))
            os.makedirs(os.path.join(h5, "dispatch"), exist_ok=True)
            with open(os.path.join(h5, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
                json.dump(orch_store, fh)
            # unset, junk or 0 in the project: the profile's context.orchestrator_budget (default 150k) holds
            check(f"orchestrator budget {bad or 'unset'!r}: falls back to the profile's orchestrator budget",
                  "hard line (195k)" in ob("v3", bad or None, h5))      # 150k, its hard line 30% over
        h6 = os.path.join(root, "orch-lines")
        os.makedirs(os.path.join(h6, "dispatch"), exist_ok=True)
        with open(os.path.join(h6, "dispatch", "roles.json"), "w", encoding="utf-8") as fh:
            json.dump(orch_store, fh)
        write_transcript(to, [user, turn(5, 210_000, 0)])
        o3 = ob("v3", "200000", h6)
        check("orchestrator budget: the warn and hard lines sit on top of it",
              "past this primary's budget (200k)" in o3 and "At 260k (the hard line)" in o3)

        # A budget of 0 is the user turning the watch off: the orchestrator's budget does not turn it back on.
        os.environ["GNOMONKIT_HOME"] = ho
        os.environ["GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET"] = "400k"
        try:
            check("orchestrator budget: an ordinary budget of 0 stays off", cw.orchestrator_budget("v3", 0) == 0)
            check("orchestrator budget: read with a k suffix too", cw.orchestrator_budget("v3", 250_000) == 400_000)
        finally:
            os.environ.pop("GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET", None)
            os.environ["GNOMONKIT_HOME"] = os.path.join(root, "prim-warn")

        # Back under the hard line (a compaction) re-arms it: a later crossing forces the hand-off again.
        h7, t7, sid7, go7 = primary_case("rearm", extra_env={"FAKE_DISPATCH_MODE": "refuse"})
        seq = [user, turn(5, 100_000, 0)]
        for ctx_now in (330_000, 330_000, 280_000):
            seq += [user, turn(5, ctx_now, 0)]
            write_transcript(t7, seq)
            go7()
        seq += [user, turn(5, 340_000, 0)]
        write_transcript(t7, seq)
        again = go7()
        check("primary: after dropping under the hard line, the next crossing forces again",
              "hard line (325k)" in again and "Stop now" in again)
    finally:
        if saved is None:
            os.environ.pop("GNOMONKIT_HOME", None)
        else:
            os.environ["GNOMONKIT_HOME"] = saved

print("FAILED: %d" % len(FAILS) if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
