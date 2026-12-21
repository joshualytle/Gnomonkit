"""Test-only stand-in for gk_grants.who(): the identity the environment names, as every test written before
caller() existed assumed. Production code never reads this file or any GKTEST_* variable; the tests that
exercise the real process-ancestry caller mark themselves `real_caller` and are left alone.

A session id in CLAUDE_CODE_SESSION_ID is an agent with that session (role and project from the roles
record); with no session id, no CLAUDECODE and a terminal, the owner; with neither, an anonymous process.
"""
import os


def emulated_who(G):
    def who():
        env = os.environ
        if G.board_proven():
            return {"session": "", "role": "", "project": "", "via": "board", "problem": "", "folder": "",
                    "anonymous": False}
        sid = (env.get("CLAUDE_CODE_SESSION_ID") or "").strip()
        if sid and not G.in_claude_code():       # a test that put itself at a terminal: a person, whatever this
            sid = ""                              # machine's own session variable says
        out = {"session": sid, "role": "", "project": "", "via": "agent", "problem": "", "folder": "",
               "anonymous": False}
        if not sid:
            if "CLAUDECODE" in env or env.get("GKTEST_ANONYMOUS"):      # a test names a detached child
                out["anonymous"] = True
            else:
                out["via"] = "terminal"
            return out
        rec = G._record_of(G.roles_store(), [sid])
        if rec is not None:
            out["role"] = "retired" if rec.get("retired") else str(rec.get("role") or "")
            out["project"] = str(rec.get("project") or "")
        return out
    return who


def install(G):
    """Patch `G` (a loaded gk_grants module) to use the environment identity."""
    if getattr(G, "_gk_emulated", False):
        return
    G.who = emulated_who(G)
    G._gk_emulated = True
