"""Every check Gnomonkit adds on top of Claude Code that can stop an action, in one list.

A "block" is a hook or script that refuses a tool call, a prompt or a session command, or holds a turn. This
module is the single source of truth for them: `gnomonkit setup blocks` lists them in plain words, the READMEs'
"only these ever block" lists are tested against it (tests/test_blocks.py), and every hook that blocks asks
level(id) whether the user kept it, loosened it or turned it off, and ends its message with footer(id), so a
refusal always says who refused and how to switch it off.

Levels: "keep" (the default: it blocks), "warn" (loosened: it tells Claude but does not block) and "off".
A block that guards the user's own permissions has no switch (levels == ("keep",)): an agent that could be
talked out of it would defeat it. The user changes the grants themselves with `gnomonkit setup security`.

Where a choice lives, first match wins: an environment variable that says off, then the personal profile's
[blocks] table (or the existing key the block already had), then the default. Fails open for a switch: a
profile that can't be read leaves the block on.

This file is copied byte for byte into core/hooks and interjector/hooks (a plugin can't import the other's
files); a test keeps the two equal. Stdlib only.
"""
from __future__ import annotations

import os

OFF_WORDS = ("off", "0", "false", "no")

# id, name, what it stops, why, how to switch it off (a command or setting, for the footer), levels, default,
# env: ((variable, value-that-means-off-or-"*" for any of OFF_WORDS), ...), key: profile key, plugin that owns it.
# "format": True marks a format rule: it refuses a way of writing a command, not the work itself, and the
# agent recovers in one step by writing the same thing another way. The block log and the session list
# count those apart from a protective guard's refusals (see alerts()).
BLOCKS = (
    {"id": "grants", "name": "orchestration grants",
     "what": "starting (`claude --bg`), handing off to, messaging (SendMessage) or stopping a session in a project "
             "your grants don't cover, or in a folder you set to the never trust level",
     "why": "an agent should not reach into projects you have not allowed",
     "off": "there is no off switch, so an agent can't be talked out of it; to allow more, add a grant "
            "on the board (Switches: grants, on the phone)",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "protected_files", "name": "protected-file guard",
     "what": "an agent changing the grants, the folder-trust records, the usage allocation, the week's picks or "
             "Claude Code's trust record (~/.claude.json), or running the commands that change them; any shell "
             "command naming one of those files is refused, a read-only one too",
     "why": "an agent must not widen its own permissions, and a shell command can't be told apart as a read or a "
            "write, so reads go through the Read tool, which stays allowed",
     "off": "there is no switch, because an agent could switch it off for itself: you change them on the "
            "board (Switches, on the phone), and the agent reads them with the Read tool",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "fail_closed", "name": "grants-guard fail-safe",
     "what": "a session command, a SendMessage or a call naming a protected file when the grants guard itself "
             "fails while checking it (any other call goes through on a failure)",
     "why": "an error inside the guard must not become a way past it",
     "off": "there is no switch, for the same reason as the guard; the message names the failure, so update or "
            "reinstall the core plugin, or report it",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "sync_guard", "name": "sync guard",
     "what": "an agent approving a sync-gate update to your overlay for you",
     "why": "that approval is yours to give",
     "off": "there is no switch: you merge sync pull requests yourself",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "checker_write", "name": "checker write guard",
     "what": "the checker subagent writing or editing any file except its findings file under "
             "~/.gnomonkit/reviews",
     "why": "a reviewer must not change the code it reviews",
     "off": "there is no switch, because a reviewer that could switch it off could edit the code it reviews",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "interlock", "name": "destructive-command interlock",
     "what": "irreversible commands (wipes, drops, force pushes, hard resets, recursive deletes) until the target "
             "has been listed",
     "why": "a deleted thing is gone, so looking first is cheap",
     "off": "add `# interlock-ok: <what you enumerated>` to one command, or set it on the board (Switches: guard switches, on the phone)",
     "levels": ("keep", "warn", "off"), "default": "keep",
     "env": (("GNOMONKIT_INTERLOCK", "*"),), "key": "blocks.interlock", "plugin": "core"},
    {"id": "heredoc", "name": "heredoc guard",
     "what": "a Bash heredoc whose text holds a backslash or triple quotes",
     "why": "escapes do not survive the tool-call-to-shell path, so the result is a syntax error that is not in "
            "your code",
     "off": "add `# heredoc-ok: <reason>` to one command, or set it on the board (Switches: guard switches, on the phone)",
     "levels": ("keep", "warn", "off"), "default": "keep", "format": True,
     "env": (("GNOMONKIT_HEREDOC_GUARD", "*"),), "key": "blocks.heredoc", "plugin": "core"},
    {"id": "game_mode", "name": "game-mode window guard",
     "what": "a command that opens a window or takes focus (an app test drive, an emulator, a desktop app run, a "
             "headed browser) started outside the heavy-job queue while you play a game",
     "why": "a window that takes focus in the middle of a game interrupts it; through the queue it waits until "
            "play ends",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_GAME_GUARD=off)",
     "levels": ("keep", "warn", "off"), "default": "keep",
     "env": (("GNOMONKIT_GAME_GUARD", "*"),), "key": "blocks.game_mode", "plugin": "core"},
    {"id": "history_check", "name": "history check",
     "what": "asking you a question (AskUserQuestion) that your history already answers",
     "why": "you should not be asked what you have already said",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_HISTORY_SEARCH=off)",
     "levels": ("keep", "warn", "off"), "default": "keep",
     "env": (("GNOMONKIT_HISTORY_SEARCH", "off"),), "key": "blocks.history_check", "plugin": "interjector"},
    {"id": "reply_check", "name": "reply check",
     "what": "ending a turn on a list of decisions, or on a question that did not need you",
     "why": "an unattended session that stops to ask stalls until you come back",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_REPLY_CHECK=off)",
     "levels": ("keep", "off"), "default": "keep",
     "env": (("GNOMONKIT_REPLY_CHECK", "*"),), "key": "blocks.reply_check", "plugin": "interjector"},
    {"id": "approval_watch", "name": "approval watch",
     "what": "ending a turn that deferred something without filing it as a work item (once; the second stop goes "
             "through)",
     "why": "a deferred item nobody filed is forgotten",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_APPROVAL_WATCH=off)",
     "levels": ("keep", "warn", "off"), "default": "keep",
     "env": (("GNOMONKIT_APPROVAL_WATCH", "*"),), "key": "work.approval_watch", "plugin": "core"},
    {"id": "turn_end_nudge", "name": "dispatch turn-end nudge",
     "what": "a background primary ending its turn while subs it started still run (once per turn)",
     "why": "nothing would prompt that session again, so its queue stalls",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_DISPATCH_TURN_END_NUDGE=off)",
     "levels": ("keep", "off"), "default": "keep",
     "env": (("GNOMONKIT_DISPATCH_TURN_END_NUDGE", "*"),), "key": "blocks.turn_end_nudge", "plugin": "interjector"},
    {"id": "worktree_guard", "name": "dispatched-session worktree guard",
     "what": "EnterWorktree in a session that session dispatch started",
     "why": "it would move the session out of its project's list, where you open it",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_WORKTREE_GUARD=off)",
     "levels": ("keep", "off"), "default": "keep",
     "env": (("GNOMONKIT_WORKTREE_GUARD", "*"),), "key": "blocks.worktree_guard", "plugin": "interjector"},
    {"id": "retired_forward", "name": "retired-primary forward",
     "what": "a prompt typed into a primary a handoff retired: it is sent word for word to the project's current "
             "primary instead of being worked there",
     "why": "the retired session's context is past its budget, and the work continues in its successor",
     "off": "set it on the board (Switches: guard switches, on the phone) (or set GNOMONKIT_RETIRED_FORWARD=off)",
     "levels": ("keep", "off"), "default": "keep",
     "env": (("GNOMONKIT_RETIRED_FORWARD", "*"),), "key": "blocks.retired_forward", "plugin": "interjector"},
    {"id": "dispatch_cap", "name": "dispatch session cap",
     "what": "session dispatch starting another background session while its cap of unattended ones run "
             "(8 by default)",
     "why": "each background session uses memory and plan usage while nobody watches it",
     "off": "the cap is the interjector option max_sessions, which has no board form yet: the agent files the "
            "change with session-dispatch's `dispatch.py needs-owner --title \"...\"`, and the owner sees it on the board",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "interjector"},
    {"id": "usage_allocation", "name": "usage allocation",
     "what": "a prompt in a project that has used its whole share of the weekly usage budget",
     "why": "the share is a limit you set yourself",
     "off": "lift it until the week ends, or remove the project's share, on the board's Usage limits form (on the "
            "phone); the orchestrator session makes the same change on the owner's quoted order",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "ci_runners", "name": "CI-runner guard",
     "what": "adding or keeping a CI job that needs a runner, registering or starting a runner, or starting or "
             "re-running a workflow, in a project not on your CI-runner list (delivery.ci_runner_projects) or "
             "approved by you (`gnomonkit ci allow`); and an agent changing either list",
     "why": "most checks run on the machine in seconds, while a runner job costs runner time and holds a merge "
            "whenever the runner is down",
     "off": "it is off while delivery.ci_runner_projects is empty, and that list is the owner's to change (it has "
            "no board form yet: the agent files the change with session-dispatch's `dispatch.py needs-owner`); an "
            "agent that needs a runner files `gnomonkit ci request`, and the owner answers it on the board "
            "(Switches: CI runners, on the phone)",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
    {"id": "op_token", "name": "1Password token guard",
     "what": "an `op` call in a session whose environment lacks the 1Password service account token, which would "
             "otherwise open the desktop app's approval prompt for you",
     "why": "nobody is at the desktop to approve a prompt from an unattended session, and every call asks again",
     "off": "it is off until you name the variable on the board (Switches: token access, on the phone), "
            "and setting it to none there turns it off again; the refusal names the command that loads the "
            "token for one call",
     "levels": ("keep",), "default": "keep", "env": (), "key": None, "plugin": "core"},
)
BY_ID = {b["id"]: b for b in BLOCKS}


def _home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.expanduser(raw) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def _profile_table() -> dict:
    """The personal profile as a dict, or {} when it can't be read."""
    try:
        import gk_grants as GR
        with open(GR._personal_profile(), encoding="utf-8-sig") as fh:
            data = GR.parse_toml(fh.read())
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - no profile, or one that can't be read: the default stands
        return {}


def _norm(block: dict, raw) -> str | None:
    """A profile or environment value as one of the block's levels, or None."""
    if isinstance(raw, bool):
        raw = "keep" if raw else "off"
    v = str(raw).strip().lower()
    if v in ("on", "true", "yes", "1", "block"):
        v = "keep"
    elif v in ("remind", "loosen", "loosened"):
        v = "warn"
    elif v in OFF_WORDS:
        v = "off"
    return v if v in block["levels"] else None


def level(block_id: str) -> str:
    """"keep", "warn" or "off" for this block now. Unknown ids and blocks without a switch are "keep"."""
    b = BY_ID.get(block_id)
    if b is None or len(b["levels"]) < 2:
        return "keep"
    for var, off in b["env"]:
        raw = (os.environ.get(var) or "").strip().lower()
        if raw and (raw in OFF_WORDS if off == "*" else raw == off):
            return "off"
    if b["key"]:
        table, _, name = b["key"].partition(".")
        t = _profile_table().get(table)
        v = _norm(b, t.get(name)) if isinstance(t, dict) and name in t else None
        if v:
            return v
    return b["default"]


def warn_json(text: str, event: str = "PreToolUse") -> str:
    """What a hook prints, with exit 0, to tell Claude something without blocking (a loosened block)."""
    import json
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def footer(block_id: str, off: str = "") -> str:
    """The sentence every block message ends with: who refused, how to switch it off (`off` replaces the
    block's own sentence for a rule whose owner route differs), and (for a refusal, not a hold) to report it
    when it looks wrong."""
    b = BY_ID[block_id]
    text = "(This is Gnomonkit's %s, not Claude Code. To switch it off: %s.)" % (b["name"], off or b["off"])
    if block_id in HOLDS:
        return text
    return text + " " + (REPORT_FORMAT if b.get("format") else REPORT)


# ---- the block log -----------------------------------------------------------------------------------
# Every refusal a block makes is one line in ~/.gnomonkit/guard-blocks.jsonl (GNOMONKIT_BLOCK_LOG moves it,
# or "off" stops it): when, which block and rule, the session refused and what kind of call it was, plus a
# short "summary" of the refused call (summarize(): the tool, and the command line or the target path or name,
# secret-scrubbed, long literals removed, capped at SUMMARY_MAX). A summary that cannot be scrubbed is not
# written at all. Summaries stay on this machine: they are shown only by `dispatch.py list` (alert_lines()) and
# the local health report, never put in a health finding or anything the board server serves. Rows written
# before the field existed have no summary and read the same everywhere. A block that keeps refusing in several
# sessions is most likely wrong, and without the log nobody sees it: `dispatch.py list` prints alert_lines().
# Holds that keep a turn going (they refuse nothing a session asked for) are not logged.
HOLDS = ("reply_check", "approval_watch", "turn_end_nudge")
LOG_NAME = "guard-blocks.jsonl"
LOG_MAX_BYTES = 256 * 1024
ALERT_WINDOW_S = 3600
ALERT_SESSIONS = 2      # the same rule refusing in this many sessions within the window ...
ALERT_COUNT = 3         # ... or this many times within it
# A format rule (BLOCKS "format": True) is not a probable bug when it repeats: the agent recovers by writing
# the same thing another way. It is flagged only when a session is refused this many times in a row with no
# successful call between (stuck), or when the refusals across sessions add up to this many wasted retries.
FORMAT_STUCK_COUNT = 3
FORMAT_RETRY_COUNT = 10
# Refusals the guard should make, whose message names the way out: a message to an address no running session
# matches (an ended, archived or mistyped session) and a dispatch call whose caller cannot be identified (a call
# that lost its Claude parent). They stay in the log, but repeats of them are not a probable guard bug, so neither
# alerts() nor the health check's guard-repeats finding counts them. Matched as (block, rule), never by rule alone.
CORRECT_REFUSALS = frozenset({("grants", "unlisted-address"), ("grants", "dispatch-unidentified")})
REPORT_FORMAT = ("This is a format rule, not a fault: write the text to a file and pass the file, as the "
                 "message says.")
REPORT = ("If this block looks wrong, tell your primary session (or the user, if you are the primary) that it is "
          "probably a guard bug, naming the check and the rule.")


def log_path() -> str | None:
    raw = (os.environ.get("GNOMONKIT_BLOCK_LOG") or "").strip()
    if raw.lower() in OFF_WORDS:
        return None
    return os.path.expanduser(raw) if raw else os.path.join(_home(), LOG_NAME)


def _label(v, n: int = 48) -> str:
    """A rule, kind or id as a short label: lower case letters, digits and - _ : only."""
    import re
    return re.sub(r"[^a-z0-9_:-]+", "-", str(v or "").strip().lower()).strip("-")[:n]


def _session_id(session) -> str:
    sid = session if isinstance(session, str) and session else os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    return _label(sid, 64)


def _pending_dir(path: str) -> str:
    return path + ".pending"


def _prune_pending(path: str) -> None:
    """Remove pending marks older than the alert window: a session that never recovers (it ended, or was
    stopped) would otherwise leave its mark for good. Never raises."""
    try:
        import time
        folder = _pending_dir(path)
        cutoff = time.time() - ALERT_WINDOW_S
        for name in os.listdir(folder):
            mark = os.path.join(folder, name)
            try:
                if os.path.getmtime(mark) < cutoff:
                    os.remove(mark)
            except OSError:
                pass
    except OSError:
        pass


SUMMARY_MAX = 160       # characters of a refused call's summary, tool label included
ACKNOWLEDGED = "acknowledged"   # the outcome of a row logging a block's acknowledged re-issue (no refusal)
EXAMPLES_SHOWN = 3      # summaries a repeated-block report shows for its rule, newest first
LITERAL_MIN = 40        # a quoted string or an unbroken run of token characters this long is a long literal
SHELL_TOOLS = ("Bash", "PowerShell")
TARGET_KEYS = ("file_path", "notebook_path", "path", "to", "name", "url", "subagent_type")


SECRET_RUN = 20         # a run this long with upper case, lower case and digits mixed is treated as a secret


def _mixed(part: str) -> bool:
    return (len(part) >= SECRET_RUN and any(c.isupper() for c in part) and any(c.islower() for c in part)
            and any(c.isdigit() for c in part))


def _scrub_text(s: str) -> str:
    """`s` with credentials masked, by the project's own log scrubbing (gk_prefs.mask_text). Raises when that
    cannot run: summarize() then writes no summary rather than unscrubbed text."""
    import gk_prefs
    out = gk_prefs.mask_text(s)
    if not isinstance(out, str):
        raise ValueError("scrubbing returned no text")
    return out


def _id_key(path: str) -> bytes | None:
    """The block log's own random key for command fingerprints (`<log>.key`, made on first use), so a copied
    log cannot be checked against guessed commands. None when it cannot be read or made."""
    try:
        kp = path + ".key"
        if not os.path.exists(kp):
            os.makedirs(os.path.dirname(kp) or ".", exist_ok=True)
            fd = os.open(kp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(os.urandom(32))
        with open(kp, "rb") as fh:
            key = fh.read()
        return key if len(key) >= 16 else None
    except OSError:
        return None


def command_id(command: str, cwd: str = "", path: str | None = None) -> str | None:
    """A keyed fingerprint of the whole refused command (whitespace collapsed) and its folder: a refusal and its
    acknowledged re-issue match on it (#902). Only the fingerprint is stored, never the text. None without a
    key (the row is then never answered)."""
    import hashlib
    import hmac
    path = path or log_path()
    key = _id_key(path) if path else None
    if not key:
        return None
    text = str(cwd or "") + chr(0) + " ".join(str(command or "").split())
    return hmac.new(key, text.encode("utf-8", "replace"), hashlib.sha256).hexdigest()[:32]


def summarize(payload) -> str | None:
    """A short, secret-scrubbed summary of a refused tool call, or None: the tool, then for a shell call the
    command line and for any other call its target path or name. Scrubbed first, then long literals replaced,
    whitespace collapsed and the whole capped at SUMMARY_MAX. Never raises; any failure gives None, never the
    raw text."""
    try:
        import re
        if not isinstance(payload, dict):
            return None
        tool = str(payload.get("tool_name") or "").strip()
        ti = payload.get("tool_input")
        ti = ti if isinstance(ti, dict) else {}
        what = ""
        if tool in SHELL_TOOLS:
            what = str(ti.get("command") or "")
        else:
            for k in TARGET_KEYS:
                v = ti.get(k)
                if isinstance(v, str) and v.strip():
                    what = v
                    break
        text = (tool + ": " + what) if tool and what else (tool or what)
        if not text.strip():
            return None
        text = _scrub_text(text)
        # Beyond the shared scrubbing: a value named like a secret (DB_PASS=..., an `*_key <value>` argument)
        # and a mixed-case run with digits of SECRET_RUN or more characters, slashes allowed inside it.
        text = re.sub(r"(?i)\b(\w*(?:pass|passwd|password|secret|token|key|credentials?))(\s*=\s*)\S+",
                      r"\1\2[hidden]", text)
        text = re.sub(r"(?i)\b(\w*(?:secret|passwd|password|token|_key))(\s+)(?!-)\S{8,}", r"\1\2[hidden]", text)
        text = re.sub(r"[A-Za-z0-9+/=]{%d,}" % SECRET_RUN,
                      lambda m: "[long literal]" if any(_mixed(p) for p in m.group(0).split("/")) else m.group(0),
                      text)
        # Quotes are paired left to right, so a short quoted string never pairs with the next one's opening.
        text = re.sub(r"([\"'])((?:(?!\1).)*)\1",
                      lambda m: "[literal]" if len(m.group(2)) >= LITERAL_MIN else m.group(0), text, flags=re.S)
        # A path's separators break a run, so a long path keeps its short parts and loses only a long one.
        text = re.sub(r"[A-Za-z0-9_+=.\-]{%d,}" % LITERAL_MIN, "[long literal]", text)
        text = " ".join(text.split())
        if len(text) > SUMMARY_MAX:
            text = text[:SUMMARY_MAX - 3].rstrip() + "..."
        return text or None
    except Exception:  # noqa: BLE001 - no summary is better than an unscrubbed one, and the block must stand
        return None


def record(block_id: str, rule: str = "", session: str | None = None, target: str = "",
           now: float | None = None, payload=None, outcome: str = "", command=None, cwd: str = "",
           unreadable=None) -> bool:
    """Append one refusal to the block log. Never raises; False when nothing was written. A format rule's
    refusal also leaves a pending mark for its session, which settle() clears on the session's next call.
    `payload` is the refused hook call: its scrubbed summary (summarize()) goes in the row when there is one.
    `command` is the whole command as run (with `cwd`, its folder): only its keyed fingerprint (command_id())
    goes in the row. `unreadable` is the error that made the payload unreadable: only its kind is logged.
    `outcome` ACKNOWLEDGED logs a call the block let through on its acknowledgement instead of a refusal: it
    answers an earlier refusal of the same rule, session and command (acknowledged())."""
    try:
        import json
        import time
        path = log_path()
        if not path or block_id in HOLDS:
            return False
        sid = _session_id(session)
        row = {"ts": round(time.time() if now is None else now, 3), "block": _label(block_id),
               "rule": _label(rule) or _label(block_id), "session": sid, "target": _label(target)}
        if outcome == ACKNOWLEDGED:
            row["outcome"] = ACKNOWLEDGED
        summary = summarize(payload) if payload is not None else None
        if summary:
            row["summary"] = summary
        cid = command_id(command, cwd, path) if command else None
        if cid:
            row["command_id"] = cid
        if unreadable is not None:
            row["unreadable"] = _label(type(unreadable).__name__)
        if outcome != ACKNOWLEDGED and (BY_ID.get(block_id) or {}).get("format"):
            row["kind"] = "format"
            if sid:
                _prune_pending(path)
                os.makedirs(_pending_dir(path), exist_ok=True)
                with open(os.path.join(_pending_dir(path), sid), "w", encoding="utf-8") as fh:
                    fh.write(row["rule"])
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        try:
            if os.path.getsize(path) > LOG_MAX_BYTES:       # keep the newer half
                with open(path, "rb") as fh:
                    data = fh.read()
                keep = data[len(data) // 2:]
                with open(path, "wb") as fh:
                    fh.write(keep[keep.find(b"\n") + 1:])
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
        return True
    except Exception:  # noqa: BLE001 - the log must never break the block it records
        return False


def settle(block_id: str, session: str | None = None, now: float | None = None) -> bool:
    """A call from this session went through (the block did not refuse it). When the session's last refusal
    by this format rule is still pending, this call is its recovery: write one "recovered" row and clear the
    mark. Costs one failed open on every other call. Never raises; True when a recovery was written."""
    try:
        import json
        import time
        path = log_path()
        sid = _session_id(session)
        if not path or not sid:
            return False
        _prune_pending(path)
        mark = os.path.join(_pending_dir(path), sid)
        try:
            with open(mark, encoding="utf-8") as fh:
                rule = fh.read().strip()
            os.remove(mark)
        except OSError:
            return False
        row = {"ts": round(time.time() if now is None else now, 3), "block": _label(block_id),
               "rule": _label(rule) or _label(block_id), "session": sid, "target": "", "kind": "format",
               "outcome": "recovered"}
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
        return True
    except Exception:  # noqa: BLE001 - the log must never break the call it watches
        return False


def recent(now: float | None = None, window: float = ALERT_WINDOW_S) -> list:
    """The logged refusals of the last `window` seconds, oldest first."""
    import json
    import time
    path = log_path()
    now = time.time() if now is None else now
    rows = []
    if not path:
        return rows
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                ts = r.get("ts") if isinstance(r, dict) else None
                if isinstance(ts, (int, float)) and now - window <= ts <= now:
                    rows.append(r)
    except OSError:
        return []
    return rows


def _format_alerts(rows: list) -> list:
    """Alerts for the format-rule rows (oldest first): a session refused FORMAT_STUCK_COUNT times in a row with
    no recovered call between is stuck; the other refusals count as wasted retries and alert at
    FORMAT_RETRY_COUNT. A refusal the session recovered from never alerts on its own."""
    streak: dict = {}                          # (block, rule, session) -> refusals since its last recovery
    for r in rows:
        if not r.get("session"):               # no session id: rows cannot be told apart, so no shared streak
            continue
        key = (str(r.get("block") or ""), str(r.get("rule") or ""), str(r.get("session") or ""))
        streak[key] = 0 if r.get("outcome") == "recovered" else streak.get(key, 0) + 1
    retries: dict = {}
    for r in rows:
        if r.get("outcome") == "recovered":
            continue
        g = retries.setdefault((str(r.get("block") or ""), str(r.get("rule") or "")), [0, set()])
        g[0] += 1
        g[1].add(str(r.get("session") or ""))
    stuck: dict = {}
    for (b, rule, sess), n in streak.items():
        if n >= FORMAT_STUCK_COUNT:
            g = stuck.setdefault((b, rule), [0, []])
            g[0] += n
            g[1].append(sess)
    out = []
    for (b, rule), (n, sessions) in stuck.items():
        out.append({"block": b, "rule": rule, "count": n, "sessions": len(sessions), "kind": "stuck",
                    "ids": sorted(sessions)})
        retries[(b, rule)][0] -= n             # reported as stuck, not again as retries
    for (b, rule), (n, sessions) in retries.items():
        if n >= FORMAT_RETRY_COUNT:
            out.append({"block": b, "rule": rule, "count": n, "sessions": len(sessions), "kind": "retries"})
    return out


def acknowledged(rows) -> set:
    """The positions in `rows` (oldest first) of refusals a later ACKNOWLEDGED row of the same block, rule,
    session and command (command_id()) answers: the session listed what that command touches and re-issued
    it, so the refusal did its job and is not a repeat that points at a guard bug. An acknowledgement of another
    command answers nothing. One acknowledgement answers one refusal, the latest one before it not yet
    answered. Rows without a session or a command fingerprint are never answered."""
    open_: dict = {}
    out = set()
    for i, r in enumerate(rows or ()):
        if not isinstance(r, dict) or not r.get("session") or not r.get("command_id"):
            continue
        key = (str(r.get("block") or ""), str(r.get("rule") or ""), str(r["session"]), str(r["command_id"]))
        if r.get("outcome") == ACKNOWLEDGED:
            if open_.get(key):
                out.add(open_[key].pop())
        elif not r.get("outcome"):
            open_.setdefault(key, []).append(i)
    return out


def alerts(now: float | None = None, window: float = ALERT_WINDOW_S) -> list:
    """Rules refusing often enough to be a likely bug: [{block, rule, count, sessions}], widest first. A format
    rule (BLOCKS "format") is judged apart and its alerts carry a "kind" of "stuck" or "retries". A refusal the
    session answered with the acknowledged re-issue (acknowledged()) is not counted."""
    groups: dict = {}
    fmt = []
    rows = recent(now, window)        # one read: the counts and the examples come from the same rows
    answered = acknowledged(rows)
    for i, r in enumerate(rows):
        if i in answered or r.get("outcome") == ACKNOWLEDGED:
            continue
        # What a format rule is comes from the guard's own definition, never from a field in the log row: a
        # row that merely says "format" for a protective guard is still a protective refusal, and an old
        # heredoc row written before the field existed is a format rule.
        if (BY_ID.get(str(r.get("block") or "")) or {}).get("format"):
            fmt.append(r)
            continue
        if r.get("outcome") == "recovered":          # only a format rule can recover; the row means nothing here
            continue
        if (str(r.get("block") or ""), str(r.get("rule") or "")) in CORRECT_REFUSALS:
            continue
        g = groups.setdefault((str(r.get("block") or ""), str(r.get("rule") or "")), [0, set()])
        g[0] += 1
        if r.get("session"):
            g[1].add(str(r["session"]))
    out = [{"block": b, "rule": rule, "count": n, "sessions": len(s)}
           for (b, rule), (n, s) in groups.items() if n >= ALERT_COUNT or len(s) >= ALERT_SESSIONS]
    out += _format_alerts(fmt)
    for a in out:                     # "recent" only when the rule's rows carry summaries (older rows do not)
        ex = examples(rows, a["block"], a["rule"])
        if ex:
            a["recent"] = ex
    return sorted(out, key=lambda a: (-a["sessions"], -a["count"], a["block"], a["rule"]))


def examples(rows, block: str, rule: str, n: int = EXAMPLES_SHOWN) -> list:
    """The summaries of the `n` most recent refusals by (block, rule) among `rows`, newest first. Rows without
    a summary (written before the field existed, or whose summary could not be scrubbed) are skipped."""
    out = []
    for r in reversed(list(rows or ())):
        if not isinstance(r, dict) or r.get("outcome") in ("recovered", ACKNOWLEDGED):
            continue
        if str(r.get("block") or "") != str(block or "") or str(r.get("rule") or "") != str(rule or ""):
            continue
        s = r.get("summary")
        if isinstance(s, str) and s.strip():
            out.append(s.strip()[:SUMMARY_MAX])
            if len(out) >= n:
                break
    return out


def examples_text(summaries) -> str:
    """Summaries as one short clause for a report line, or "" when there are none."""
    shown = [str(s).replace("`", "'") for s in (summaries or ()) if s]
    return ("recent: " + " | ".join("`%s`" % s for s in shown)) if shown else ""


def alert_lines(now: float | None = None) -> list:
    """One "guard is blocking" line per alert, for `dispatch.py list` and the primary's tick. A protective
    guard repeating is a probable bug; a format rule is never called one: the session is stuck, or agents keep
    wasting retries. A line ends with the rule's most recent refused-call summaries when the log has them."""
    out = []
    for a in alerts(now):
        name = BY_ID[a["block"]]["name"] if a["block"] in BY_ID else a["block"]
        rule = "" if a["rule"] == a["block"] else " (rule %s)" % a["rule"]
        plural = "" if a["sessions"] == 1 else "s"
        times = "" if a["count"] == 1 else "s"
        if a.get("kind") == "stuck":
            ids = ", ".join(i[:12] for i in a.get("ids", [])[:3] if i)
            out.append("agent stuck on a format rule: Gnomonkit's %s%s refused %d time%s in a row with no "
                       "successful call between, in %d session%s%s; the rule works as designed: tell the "
                       "session to write the text to a file and pass the file (log: %s)"
                       % (name, rule, a["count"], times, a["sessions"], plural,
                          " (" + ids + ")" if ids else "", log_path()))
        elif a.get("kind") == "retries":
            out.append("wasted retries: agents keep writing text the Gnomonkit %s%s refuses (a backslash or "
                       "triple quotes in a heredoc); %d retries in %d session%s in the last hour, each one "
                       "recovered. Not a guard fault: check that briefs and start-of-work context carry the "
                       "rule (log: %s)" % (name, rule, a["count"], a["sessions"], plural, log_path()))
        else:
            out.append("guard is blocking: Gnomonkit's %s%s refused %d time%s in %d session%s in the last hour, "
                       "probably a guard bug: find out why and fix it (log: %s)"
                       % (name, rule, a["count"], times, a["sessions"], plural, log_path()))
        ex = examples_text(a.get("recent"))     # the newest refused calls: one call retried, or several
        if ex:
            out[-1] += "; " + ex
    return out


# ---- CI-runner justifications, from before the request process ----------------------------------------
# Until core 1.57.0 a `ci-justification:` line let one call through and was logged to
# ~/.gnomonkit/ci-justifications.jsonl (GNOMONKIT_CI_JUSTIFICATION_LOG moves it). The line no longer lets
# anything through; `gnomonkit ci request --from-log` turns each project in that log into a request for the
# user to answer, then renames the log. Until then `dispatch.py list` says how many projects are waiting.
JUSTIFICATION_NAME = "ci-justifications.jsonl"


def justification_path() -> str:
    raw = (os.environ.get("GNOMONKIT_CI_JUSTIFICATION_LOG") or "").strip()
    return os.path.expanduser(raw) if raw else os.path.join(_home(), JUSTIFICATION_NAME)


def old_justifications() -> list:
    """[{project, rule, reason, session, ts}] from the old log, one per distinct (project, reason). Never raises."""
    import json
    try:
        with open(justification_path(), encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    seen, out = set(), []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or not str(r.get("project") or "").strip():
            continue
        key = (str(r.get("project")), str(r.get("reason")))
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def justification_lines(mark: bool = True) -> list:
    """One line while the old justification log still holds projects not yet turned into requests."""
    projects = sorted({str(r.get("project")) for r in old_justifications()})
    if not projects:
        return []
    return ["CI runner: %d project%s justified a runner before the request process (%s): run "
            "`gnomonkit ci request --from-log` to turn them into requests for you to answer"
            % (len(projects), "" if len(projects) == 1 else "s", ", ".join(projects[:5]))]
