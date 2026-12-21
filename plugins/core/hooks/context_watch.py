#!/usr/bin/env python3
"""UserPromptSubmit: say when the main session's context has passed its budget, or was compacted too often.

Every turn re-reads the whole context, so a session that keeps running at a large context pays for
it on every message. This reads the last assistant turn's `usage` from the session transcript and,
when input + cache_read + cache_creation reaches the budget, tells the agent (additionalContext) to
finish the step, write the handoff and hand the work off itself, and the user (systemMessage) that it
will. "Hand off itself" means the interjector's session-dispatch: the agent is given the exact
`dispatch.py handoff <this folder> --file <handoff> --retire <its own session id>` line, so it never
asks the user to /compact or to start or open a session. The same text says
running subs are no reason to wait: the handoff moves them to the new session. Without
the interjector (no dispatch.py beside this plugin, or GNOMONKIT_DISPATCH_SCRIPT=off) the agent can't
start a session, so it tells the user where the handoff is instead. GNOMONKIT_DISPATCH_SCRIPT may also
name the script's path.

Budget: the core plugin's `context_budget` option (CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET, or
GNOMONKIT_CONTEXT_BUDGET), else the personal profile's `context.context_budget`, default 250000
tokens; 0 turns the budget off. It speaks once per crossing
and again every further 100k, tracked per session under ~/.gnomonkit/context-watch (GNOMONKIT_HOME
overrides the folder). When the context drops back under the budget (after /compact) the state
resets, so the next crossing speaks again.

Compactions: auto-compaction is allowed to happen, and a single compaction gets no remark. Each one
leaves a `system` entry with subtype `compact_boundary` (or a user entry with `isCompactSummary` true),
and each one drops detail. When the count reaches the core plugin's `max_compactions` option
(CLAUDE_PLUGIN_OPTION_MAX_COMPACTIONS, or GNOMONKIT_MAX_COMPACTIONS), else the personal profile's
`context.max_compactions`, default 2, 0 = off, the agent is
told to write the session handoff (core:session-close) and hand off itself, as above. That cap counts
automatic compactions; the user's own /compact runs (boundary trigger "manual") count against a
separate allowance, the `manual_compactions` option (CLAUDE_PLUGIN_OPTION_MANUAL_COMPACTIONS, or
GNOMONKIT_MANUAL_COMPACTIONS), else the profile's `context.manual_compactions`, default 1, and speak
once a manual compaction goes past it. It speaks once per count, so a further compaction speaks again.

Prompt cache: the cache lives 5 minutes after its last use, or an hour when the newest turn that wrote
to it wrote the 1-hour kind. When the context is over budget, the budget message was already given for
this level, and the last turn is older than that, the next turn re-reads everything at full price
anyway, so the watch suggests the hand-off then too (once per last turn): the cheapest moment to start
fresh.

Did the hand-off happen? Once the watch has told the agent to hand off itself, it stops taking that on
trust. The same incremental read notes each `dispatch.py ... handoff` call the session makes (its
`--file`) and that call's result, and $GNOMONKIT_HOME/dispatch/roles.json says whether a session was
started from this one (a record with via "handoff" and this session as parent_id) or this one was
retired. When the call was refused (the permission layer said no, or dispatch refused and exited non-zero)
or no hand-off has started HANDOFF_PROMPTS prompts after it was asked for, the watch stops promising and
tells the user once, plainly: the hand-off did not happen and why (the refusal text), where the handoff
file is, and the two ways out (/clear, then one line pointing at the file; or the dispatch command to run
from a terminal). From then on its messages say Claude writes the handoff, not that it hands off itself.

Automatic hand-off: when the session was told to hand off and HANDOFF_PROMPTS prompts later none has started
(and its own hand-off call was not refused: a refusal, a grant's or the user's, is reported, never worked
round), the watch starts it: `dispatch.py handoff <project> --file <file> --retire <this session> --auto`,
in the background so the prompt is not held up, as this session (CLAUDECODE set, its session id), so the
level, the grants and folder trust decide as for a typed one. Only from a current handoff file: one with
"handoff" in its name that this session wrote or edited after it was asked to hand off, and that holds text;
with none, the user and the agent are told so once and the watch starts it once such a file exists. Never for
a session dispatch recorded as a sub, never for one never seen under its budget (no loop when a successor
starts over it), and once per session: dispatch refuses a second. The next prompt says whether it started:
the retiring session is told its successor's name and to stop, or the user gets the refusal and the two
ways to continue. dispatch tells the other projects' primaries and this session's subs. The
`context.auto_handoff` setting (GNOMONKIT_AUTO_HANDOFF wins) turns it off.

A primary gets two lines. For a session dispatch records as a project's primary (roles.json role
"primary", or GNOMONKIT_DISPATCH_ROLE=primary in its environment), the budget is a warn line: the agent is
told to finish the task in hand and hand off at the next task boundary (when that task is merged, reported or
given to a sub), so its successor does not relearn work that was mid-flight; nothing is tracked or started
yet. The hard line, higher up, forces it: the agent is told to stop and hand off now, and the automatic
hand-off follows from the next prompt (HARD_PROMPTS) instead of the third. The hard line is the
`context.hard_line` setting (GNOMONKIT_HARD_LINE wins), in tokens; 0, the default, means automatic: 30% over
the budget, kept a margin under the compaction line when Claude Code's compaction window is known
(CLAUDE_CODE_AUTO_COMPACT_WINDOW, scaled by CLAUDE_AUTOCOMPACT_PCT_OVERRIDE), and never under the budget. A
value at or under the budget means no warn phase: the primary hands off at the budget, as any other session.
The watch only reads these numbers; it never changes the budget or the compaction window. An orchestrating
primary (gk_orchestrator's rule, shared with the health check and the tuner: another project's primary names
it as orchestrator, or it started a session in another project; every primary of its project counts with it)
reads GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET first, the budget the tuner recommends for that role; unset, invalid or 0 falls back to the ordinary budget.

The handoff line names the project folder, not a worktree: when the session runs in a git worktree, the
main checkout it belongs to (read from the worktree's `.git` file). A handoff written under context
pressure is told to name at most one or two files to read, because files read just before a compaction
are re-attached after it and a long reading list refills the window.

No hard stop: a prompt hook can only add text or block the user's own prompt (losing what they typed),
which would not stop an agent that is mid-turn anyway, so the once-only note is the way out it gives.

For the token count only the tail of the transcript is read (it seeks near the end). The compaction
count reads only the bytes added since the previous prompt (the offset lives in the state file), so a
long session is read once in total, not once per prompt. Suggest only: never blocks, no network,
exit 0 always, and any failure is silent.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time

DEFAULT_BUDGET = 250_000
ORCHESTRATOR_BUDGET = 150_000   # context.orchestrator_budget's default: an orchestrating primary hands off sooner
CACHE_TTL_SHORT = 300     # the prompt cache lives 5 minutes after its last use ...
CACHE_TTL_LONG = 3600     # ... or an hour when the turn wrote the 1-hour kind
DEFAULT_MAX_COMPACTIONS = 2
DEFAULT_MANUAL_COMPACTIONS = 1
STEP = 100_000
TAIL_SIZES = (64 * 1024, 1024 * 1024)  # try a small tail first; one large line can need more
CHUNK = 4 * 1024 * 1024
MARKERS = (b"compact_boundary", b"isCompactSummary")
HANDOFF_PROMPTS = 3       # prompts after the hand-off was asked for with no session started: say so
HARD_PROMPTS = 1          # ... after a primary passed its hard line: the hand-off is forced at the next prompt
HARD_OVER = 0.3           # the automatic hard line: this far over the budget ...
HARD_MARGIN = 0.1         # ... and at least this share of the compaction line under it, when that is known
HARD_MARGIN_MIN = 20_000
REASON_CHARS = 300
# A command that runs dispatch.py handoff (optionally through one interpreter word) at the start of a
# command or after ; & | or a newline, not one that only mentions it (grep, echo, a commit message).
HANDOFF_CALL = re.compile(
    r"""(?:^|[;&|\n])\s*(?:&\s*)?(?:(?:"[^"\n]*"|'[^'\n]*'|[^\s"';&|]+)\s+)?"""
    r"""(?:"[^"\n]*dispatch\.py"|'[^'\n]*dispatch\.py'|[^\s"';&|]*dispatch\.py)\s+handoff(?=\s|$)""", re.I)
FILE_ARG = re.compile(r"""--file[\s=]+(?:"([^"]+)"|'([^']+)'|(\S+))""")
EDIT_TOOLS = ("Write", "Edit", "MultiEdit")
HANDOFF_NAME = re.compile(r"handoff", re.I)    # session-close: "Name the file with 'handoff' in it"
AUTO_WAIT = 15 * 60       # seconds an automatic hand-off may take to show up before the watch says it did not


def _profile(key: str):
    """The personal profile's value for `key` (checked against its schema), or None. Never raises."""
    try:
        core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if core not in sys.path:
            sys.path.append(core)
        from gnomonkit_cmds import _common
        return _common.checked_profile_value(key)
    except Exception:  # noqa: BLE001 - the profile is optional
        return None


def _number(raw: str) -> int | None:
    """A token count as typed: plain ("150000", "150_000", "150,000") or with a k or M suffix ("150k", "1M").
    None for anything else, "inf" and "nan" included."""
    raw = (raw or "").strip().replace("_", "").replace(",", "")
    scale = 1
    if raw[-1:].lower() in ("k", "m"):
        scale = 1000 if raw[-1].lower() == "k" else 1_000_000
        raw = raw[:-1].strip()
    if not raw:
        return None
    try:
        return int(float(raw) * scale)
    except (ValueError, OverflowError):
        return None


def _option(names: tuple[str, ...], default: int, profile_key: str | None = None) -> int:
    """The plugin option, else the personal profile, else `default`."""
    raw = ""
    for name in names:
        raw = (os.environ.get(name) or "").strip()
        if raw:
            break
    if not raw.replace("_", "").replace(",", ""):
        v = _profile(profile_key) if profile_key else None
        return v if isinstance(v, int) else default
    v = _number(raw)
    return default if v is None else max(0, v)


def budget() -> int:
    return _option(("CLAUDE_PLUGIN_OPTION_CONTEXT_BUDGET", "GNOMONKIT_CONTEXT_BUDGET"), DEFAULT_BUDGET,
                   "context.context_budget")


def max_compactions() -> int:
    return _option(("CLAUDE_PLUGIN_OPTION_MAX_COMPACTIONS", "GNOMONKIT_MAX_COMPACTIONS"), DEFAULT_MAX_COMPACTIONS,
                   "context.max_compactions")


def manual_compactions() -> int:
    return _option(("CLAUDE_PLUGIN_OPTION_MANUAL_COMPACTIONS", "GNOMONKIT_MANUAL_COMPACTIONS"),
                   DEFAULT_MANUAL_COMPACTIONS, "context.manual_compactions")


def _env_int(name: str) -> int | None:
    return _number(os.environ.get(name) or "")


def compaction_line() -> int | None:
    """The context size at which Claude Code compacts, when its environment says: the auto-compact window
    (CLAUDE_CODE_AUTO_COMPACT_WINDOW, tokens), scaled by CLAUDE_AUTOCOMPACT_PCT_OVERRIDE when that is set.
    None when the window is not set here (the harness's own default is not guessed)."""
    window = _env_int("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
    if not window or window <= 0:
        return None
    pct = _env_int("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
    return window * pct // 100 if pct and 0 < pct < 100 else window


def auto_hard_line(limit: int, compact: int | None = None) -> int:
    """The automatic hard line for budget `limit`: HARD_OVER over it, and, with the compaction line known,
    a margin under that; never under the budget (then the primary hands off at the budget)."""
    hard = int(limit * (1 + HARD_OVER))
    if compact:
        hard = min(hard, compact - max(HARD_MARGIN_MIN, int(compact * HARD_MARGIN)))
    return max(limit, hard)


def hard_line(limit: int) -> int:
    """The primary's hard line: the context.hard_line setting (GNOMONKIT_HARD_LINE wins), 0 = automatic."""
    v = _env_int("GNOMONKIT_HARD_LINE")
    if v is None:
        p = _profile("context.hard_line")
        v = p if isinstance(p, int) else 0
    if v <= 0:
        return auto_hard_line(limit, compaction_line())
    return max(limit, v)


def is_primary(session: str) -> bool:
    """dispatch recorded this session as a project's primary (roles.json), or started it as one
    (GNOMONKIT_DISPATCH_ROLE in its environment, for a record that does not carry its session id yet)."""
    for key, rec in _roles().items():
        if isinstance(rec, dict) and session and (key == session or rec.get("sessionId") == session):
            return rec.get("role") == "primary" and not rec.get("retired")
    return (os.environ.get("GNOMONKIT_DISPATCH_ROLE") or "").strip().lower() == "primary"


def is_orchestrating(session: str, store: dict | None = None) -> bool:
    """This primary orchestrates, by the one rule the health check and the budget tuner use too
    (gk_orchestrator.is_orchestrating): another project's primary names it as orchestrator, or it started a
    session in another project, and every primary of its project counts with it, so the role survives a hand-off.

    Not the same question as gk_start.is_orchestrator, which asks whether this is a primary of the configured
    orchestrator project (gk_grants.orchestrator_project): this one asks whether the primary has actually reached
    into other projects. An ended record counts too: a project that orchestrated once keeps the larger budget.
    Any error reads as not orchestrating, so the ordinary budget holds."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import gk_orchestrator as O
        return O.is_orchestrating(session, store)
    except Exception:  # noqa: BLE001 - the ordinary budget
        return False


def orchestrator_budget(session: str, limit: int) -> int:
    """GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET for an orchestrating primary, when it holds a positive number; else the
    profile's context.orchestrator_budget (default ORCHESTRATOR_BUDGET: an orchestrator works from a small context,
    so it hands off sooner); 0 there, or neither usable, falls back to `limit`. The warn and hard lines sit on top.
    An ordinary budget of 0 (the user turned the watch off) stays off for the orchestrator too."""
    if limit <= 0:
        return limit
    v = _env_int("GNOMONKIT_ORCHESTRATOR_CONTEXT_BUDGET")
    if not v or v <= 0:
        p = _profile("context.orchestrator_budget")
        v = p if isinstance(p, int) and not isinstance(p, bool) else ORCHESTRATOR_BUDGET
        v = min(v, limit)                # the profile's value only ever lowers the ordinary budget
    if not v or v <= 0:
        return limit
    return v if is_primary(session) and is_orchestrating(session) else limit


def _usage_context(entry: dict) -> int | None:
    if entry.get("type") != "assistant" or entry.get("isSidechain"):
        return None
    msg = entry.get("message")
    usage = msg.get("usage") if isinstance(msg, dict) else None
    if not isinstance(usage, dict):
        return None
    total = 0
    for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        val = usage.get(key)
        if isinstance(val, (int, float)):
            total += int(val)
    return total if total > 0 else None


def _entry_time(entry: dict) -> float | None:
    """The entry's timestamp as epoch seconds, or None."""
    raw = entry.get("timestamp")
    if not isinstance(raw, str):
        return None
    try:
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _one_hour_cache(entry: dict) -> bool | None:
    """True when this turn wrote the 1-hour cache, False for only the 5-minute one, None when it wrote none."""
    msg = entry.get("message")
    usage = msg.get("usage") if isinstance(msg, dict) else None
    if not isinstance(usage, dict) or not usage.get("cache_creation_input_tokens"):
        return None
    cc = usage.get("cache_creation")
    h1 = cc.get("ephemeral_1h_input_tokens") if isinstance(cc, dict) else 0
    return isinstance(h1, (int, float)) and h1 > 0


def last_turn(path: str) -> tuple[int, float | None, int] | None:
    """(context size, timestamp, cache lifetime in seconds) of the last main-session assistant turn.

    Read from the tail of the transcript. The lifetime is 1 hour when the newest turn that wrote to the
    cache wrote the 1-hour kind, else 5 minutes."""
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        for tail in TAIL_SIZES:
            start = max(0, size - tail)
            fh.seek(start)
            chunk = fh.read(size - start)
            lines = chunk.split(b"\n")
            if start > 0:
                lines = lines[1:]  # the first line is probably cut in half
            found = None
            for line in reversed(lines):
                line = line.strip()
                if not line or b'"usage"' not in line:
                    continue
                try:
                    entry = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(entry, dict):
                    continue
                ctx = _usage_context(entry)
                if ctx is None:
                    continue
                if found is None:
                    found = (ctx, _entry_time(entry))
                kind = _one_hour_cache(entry)
                if kind is not None:
                    return found[0], found[1], CACHE_TTL_LONG if kind else CACHE_TTL_SHORT
            if found is not None:
                return found[0], found[1], CACHE_TTL_SHORT
            if start == 0:
                break
    return None


def last_context(path: str) -> int | None:
    """Context size of the last main-session assistant turn, from the tail of the transcript."""
    turn = last_turn(path)
    return turn[0] if turn else None


def _compaction_kind(line: bytes) -> tuple[int, int, int]:
    """(boundary, summary, manual): which compaction marker this main-session line is, if any."""
    try:
        entry = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return 0, 0, 0
    if not isinstance(entry, dict) or entry.get("isSidechain"):
        return 0, 0, 0
    if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
        meta = entry.get("compactMetadata")
        return 1, 0, int(isinstance(meta, dict) and meta.get("trigger") == "manual")
    if entry.get("isCompactSummary") is True:
        return 0, 1, 0
    return 0, 0, 0


def _result_text(content) -> str:
    """A tool result's text, on one line and cut to REASON_CHARS."""
    if isinstance(content, list):
        content = " ".join(c.get("text", "") for c in content if isinstance(c, dict) and isinstance(c.get("text"), str))
    text = re.sub(r"\s+", " ", content if isinstance(content, str) else "").strip()
    return text[:REASON_CHARS - 1] + "…" if len(text) > REASON_CHARS else text


def _handoff_line(line: bytes, track: dict) -> None:
    """Note in `track` a main-session `dispatch.py handoff` call (its tool-use id and --file) or its result.

    track["pending"] maps the ids of calls still waiting for their result to their --file; track["last"] is
    the latest call that has one: {"file", "result": "ran" | "refused", "reason"}. track["written"] is the last
    file with "handoff" in its name the session wrote or edited (Write, Edit, MultiEdit)."""
    try:
        entry = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return
    msg = entry.get("message") if isinstance(entry, dict) and not entry.get("isSidechain") else None
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return
    pending = track.setdefault("pending", {})
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "tool_use" and entry.get("type") == "assistant":
            inp = item.get("input")
            cmd = inp.get("command") if isinstance(inp, dict) else None
            if isinstance(cmd, str) and HANDOFF_CALL.search(cmd) and isinstance(item.get("id"), str):
                m = FILE_ARG.search(cmd)
                pending[item["id"]] = next((g for g in m.groups() if g), "") if m else ""
            elif (item.get("name") in EDIT_TOOLS and isinstance(inp, dict)
                  and isinstance(inp.get("file_path"), str) and HANDOFF_NAME.search(os.path.basename(inp["file_path"]))):
                track["written"] = inp["file_path"]     # the handoff file this session wrote, for an automatic one
        elif item.get("type") == "tool_result" and item.get("tool_use_id") in pending:
            refused = item.get("is_error") is True
            track["last"] = {"file": pending.pop(item["tool_use_id"]), "result": "refused" if refused else "ran",
                             "reason": _result_text(item.get("content")) if refused else ""}


def scan_compactions(path: str, offset: int = 0, boundaries: int = 0,
                     summaries: int = 0, manual: int = 0, track: dict | None = None) -> tuple[int, int, int, int]:
    """Count compaction markers from `offset` up to the last complete line.

    Returns (new offset, boundaries, summaries, manual boundaries). A file shorter than `offset` was
    replaced, so the count starts over from the beginning. A trailing line without its newline is left
    for next time. With `track` (a dict), the session's own `dispatch.py handoff` calls and their results
    are noted in it too (_handoff_line)."""
    size = os.path.getsize(path)
    if offset < 0 or offset > size:
        offset, boundaries, summaries, manual = 0, 0, 0, 0
    with open(path, "rb") as fh:
        fh.seek(offset)
        carry = b""
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            buf = carry + chunk
            cut = buf.rfind(b"\n")
            if cut < 0:
                carry = buf
                continue
            done, carry = buf[:cut + 1], buf[cut + 1:]
            offset += len(done)
            ids = [i.encode() for i in (track or {}).get("pending", {})]
            calls = track is not None and b"handoff" in done
            if not (any(m in done for m in MARKERS) or calls or any(i in done for i in ids)):
                continue
            for line in done.split(b"\n"):
                if any(m in line for m in MARKERS):
                    b, s, m = _compaction_kind(line)
                    boundaries += b
                    summaries += s
                    manual += m
                if track is not None and ((calls and b"handoff" in line) or any(i in line for i in ids)):
                    _handoff_line(line, track)
                    ids = [i.encode() for i in track.get("pending", {})]
    return offset, boundaries, summaries, manual


def compactions(boundaries: int, summaries: int) -> int:
    """A compaction writes a boundary and a summary: count boundaries, or summaries when there are none."""
    return boundaries if boundaries else summaries


def _state_path(session: str) -> str:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:120] or "default"
    return os.path.join(base, "context-watch", safe + ".json")


def _read_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 -- missing or garbage state means "not notified yet"
        return {}


def _int(state: dict, key: str, default: int) -> int:
    try:
        return int(state.get(key, default))
    except (TypeError, ValueError):
        return default


def _write_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh)


def dispatch_script() -> str | None:
    """The interjector's dispatch.py when it is installed beside this plugin, else None.

    GNOMONKIT_DISPATCH_SCRIPT wins: a path to the script, or off/none/0 for "not installed". Otherwise
    the source layout (plugins/core beside plugins/interjector) and the plugin cache layout
    (<marketplace>/core/<version> beside <marketplace>/interjector/<version>, the newest version) are
    looked at."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_SCRIPT") or "").strip()
    if raw.lower() in ("off", "none", "0", "no", "false"):
        return None
    if raw:
        return raw if os.path.isfile(raw) else None
    tail = ("skills", "session-dispatch", "dispatch.py")
    core = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    beside = os.path.join(os.path.dirname(core), "interjector", *tail)
    if os.path.isfile(beside):
        return beside
    cache = os.path.join(os.path.dirname(os.path.dirname(core)), "interjector")
    try:
        versions = [v for v in os.listdir(cache) if os.path.isfile(os.path.join(cache, v, *tail))]
    except OSError:
        return None

    def key(v: str):
        return tuple(int(x) if x.isdigit() else -1 for x in re.split(r"[.+-]", v))
    return os.path.join(cache, max(versions, key=key), *tail) if versions else None


def project_folder(cwd: str) -> str:
    """The main checkout when `cwd` is in a git worktree (its `.git` is a file naming .../.git/worktrees/<n>),
    else `cwd`. A hand-off goes to the project, not to a worktree that may be removed. Never raises."""
    try:
        d = os.path.abspath(cwd)
        while True:
            dot = os.path.join(d, ".git")
            if os.path.isdir(dot):
                return cwd
            if os.path.isfile(dot):
                with open(dot, encoding="utf-8") as fh:
                    m = re.match(r"gitdir:\s*(.+)", fh.read().strip())
                gitdir = os.path.normpath(os.path.join(d, m.group(1).strip())) if m else ""
                parts = gitdir.replace("\\", "/").split("/")
                if len(parts) > 3 and parts[-2] == "worktrees" and parts[-3] == ".git":
                    main = os.path.dirname(os.path.dirname(os.path.dirname(gitdir)))
                    return main if os.path.isdir(main) else cwd
                return cwd
            up = os.path.dirname(d)
            if up == d:
                return cwd
            d = up
    except (OSError, ValueError):
        return cwd


def handoff_started(session: str) -> bool:
    """roles.json says a session was started from this one by a hand-off, or this one was retired."""
    if not session:
        return False
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    try:
        with open(os.path.join(base, "dispatch", "roles.json"), encoding="utf-8") as fh:
            store = json.load(fh)
    except Exception:  # noqa: BLE001 -- no file or garbage: nothing recorded
        return False
    if not isinstance(store, dict):
        return False
    for key, rec in store.items():
        if not isinstance(rec, dict):
            continue
        if rec.get("via") == "handoff" and rec.get("parent_id") == session:
            return True
        if (key == session or rec.get("sessionId") == session) and (
                rec.get("retired") or rec.get("stopped_by") == "retire"):
            return True
    return False


WRITE = ("write the handoff (core:session-close: a written brief with state, decisions and next step, on disk; "
         "name at most one or two files in it to read, since files read just before a compaction are re-attached "
         "after it and a long reading list refills the window), ")

EXCEPTION = ("Running subs are no reason to wait: the handoff moves them to the new session and tells "
             "each one where to report.")


def auto_note(prompts: int = HANDOFF_PROMPTS) -> str:
    when = "by your next prompt" if prompts == 1 else f"{prompts} prompts from now"
    return (f" If no hand-off has started {when}, dispatch starts your successor itself "
            "from the handoff file you wrote (with \"handoff\" in its name, written after this notice), and tells "
            "the other projects' primaries and your subs its name.")


AUTO_NOTE = auto_note()

REFUSED = "refused"   # the `script` value once the hand-off was refused or never started: no more promises


def hand_off(session: str, cwd: str, script: str | None, prompts: int = HANDOFF_PROMPTS) -> str:
    """What the agent does once the handoff is written: start the fresh session itself."""
    if script == REFUSED:
        return ("then tell the user the handoff is written and where it is. Your own hand-off did not start "
                "(the user has been told why and how to continue), so do not promise or retry it unless the "
                "user asks.")
    if not script:
        return ("then tell the user the handoff is written and where it is. Session-dispatch (the interjector "
                "plugin) is not installed, so you cannot start the fresh session yourself.")
    folder = project_folder(cwd) if cwd else "<this project's folder>"
    sid = session or "<your session id>"
    cmd = (f'"{sys.executable}" "{script}" handoff "{folder}" --task "<the next step>" '
           f"--file <the handoff file> --retire {sid}")
    return ("then hand the work off yourself, as the last thing you do: " + cmd + " . It starts the fresh "
            "session and stops this one once that has started, so say first what the user needs to know, "
            "including the new session's name and where to reach it. Never ask the user to /compact, or to "
            "start or open a session: that is your job. " + EXCEPTION
            + (auto_note(prompts) if prompts and auto_handoff() and not is_sub(session) else ""))


def _will(script: str | None) -> str:
    """What the user notices promise Claude will do after writing the handoff."""
    if script == REFUSED:
        return "Claude will write the handoff; its own hand-off did not start, so continue as the hand-off note said."
    if script:
        return "Claude will write the handoff and hand the work to a fresh session itself."
    return "Claude will write the handoff; start a fresh session from it."


def message(ctx: int, limit: int, session: str = "", cwd: str = "", script: str | None = None) -> str:
    return (f"Context is at {ctx // 1000}k tokens (budget {limit // 1000}k), and every turn re-reads all of it. "
            "Finish the current step, then start no new work: " + WRITE + hand_off(session, cwd, script)
            + " This is a nudge, not a block.")


def warn_message(ctx: int, limit: int, hard: int, session: str = "", cwd: str = "", script: str | None = None) -> str:
    """A primary at its warn line: hand off at the next task boundary, not mid-task."""
    return (f"Context is at {ctx // 1000}k tokens: past this primary's budget ({limit // 1000}k), which is its warn "
            f"line. Hand off at the next task boundary, not mid-task: finish the task in hand (merged, reported, or "
            "given to a sub), start no new one, then " + WRITE + hand_off(session, cwd, script, 0).replace(
                "then hand the work off yourself", "and hand the work off yourself", 1)
            + f" At {hard // 1000}k (the hard line) the hand-off is forced, wherever the work is. Until then keep "
            "this context lean: no source reading or fixes here; a check or fix goes to a sub, whose findings "
            "come back as a file and a one-line verdict.")


def warn_notice(ctx: int, limit: int, hard: int, script: str | None = None) -> str:
    if script and script != REFUSED:
        return (f"Context is at {ctx // 1000}k tokens, past this primary's budget ({limit // 1000}k). Claude "
                f"finishes the task in hand, then hands the work to a fresh session itself; at {hard // 1000}k "
                "the hand-off is forced.")
    return (f"Context is at {ctx // 1000}k tokens, past this primary's budget ({limit // 1000}k). Claude finishes "
            f"the task in hand, then writes the handoff; at {hard // 1000}k it must stop. " + _will(script))


def hard_message(ctx: int, hard: int, session: str = "", cwd: str = "", script: str | None = None) -> str:
    return (f"Context is at {ctx // 1000}k tokens: past this primary's hard line ({hard // 1000}k). Stop now, "
            "wherever the work is: say in the handoff what is mid-flight, " + WRITE
            + hand_off(session, cwd, script, HARD_PROMPTS) + " This is the forced hand-off, not a nudge.")


def hard_notice(ctx: int, hard: int, script: str | None = None) -> str:
    return (f"Context is at {ctx // 1000}k tokens, past this primary's hard line ({hard // 1000}k), so the "
            "hand-off is forced now. " + _will(script))


def cache_message(ctx: int, limit: int, idle: int, session: str = "", cwd: str = "", script: str | None = None) -> str:
    return (f"Context is at {ctx // 1000}k tokens (budget {limit // 1000}k) and the prompt cache has expired: "
            f"{idle // 60} minutes passed since your last turn. This turn re-reads all of it at full price "
            "anyway, so it is the cheapest moment to hand off. Finish the current step, then start no new "
            "work: " + WRITE + hand_off(session, cwd, script) + " This is a nudge, not a block.")


def cache_notice(ctx: int, limit: int, idle: int, script: str | None = None) -> str:
    return (f"Context is at {ctx // 1000}k tokens (budget {limit // 1000}k) and the prompt cache expired "
            f"({idle // 60} minutes since the last turn), so this turn re-reads it all at full price: the "
            "cheapest moment to hand off. " + _will(script))


def notice(ctx: int, limit: int, script: str | None = None) -> str:
    head = f"Context is at {ctx // 1000}k tokens (budget {limit // 1000}k), and every turn re-reads all of it. "
    if script == REFUSED:
        return head + "Claude will finish the current step and " + _will(script)[len("Claude will "):]
    if script:
        return head + ("Claude will finish the current step, write the handoff and hand the work to a fresh "
                       "session itself.")
    return head + ("Claude will finish the current step and write the handoff; start a fresh session from it "
                   "(the interjector plugin would let Claude do that itself).")


def compaction_context(n: int, session: str = "", cwd: str = "", script: str | None = None) -> str:
    return (f"This session has been compacted {n} times, and each compaction drops detail. Before more "
            "work, " + WRITE.replace("the handoff", "the session handoff", 1) + hand_off(session, cwd, script))


def compaction_notice(n: int, script: str | None = None) -> str:
    if script == REFUSED:
        return f"This session has been compacted {n} times. " + _will(script)
    if script:
        return (f"This session has been compacted {n} times. Claude is writing the handoff and will hand the "
                "work to a fresh session itself.")
    return (f"This session has been compacted {n} times. A fresh session started from the handoff Claude "
            "is writing is recommended; do the same whenever you notice it forgetting things.")


def refused_notice(last: dict | None, prompts: int, session: str, cwd: str, script: str) -> tuple[str, str]:
    """(user note, agent text) for a hand-off that was refused or never started: said once, plainly."""
    last = last or {}
    why = (f"the hand-off command was refused: {last.get('reason') or 'no reason given'}"
           if last.get("result") == "refused" else
           f"no new session has started {prompts} prompts after the hand-off was asked for (a primary waiting "
           "for its subs to report may still hand off once they have)")
    path = last.get("file") or ""
    if path and cwd and not os.path.isabs(os.path.expanduser(path)):
        path = os.path.join(cwd, path)   # the terminal the user runs it from is somewhere else
    where = (f"The handoff file: {path}" if path else
             "No handoff file was named; ask Claude to write one and say where it is")
    target = path or "<the handoff file>"
    folder = project_folder(cwd) if cwd else "<the project folder>"
    cmd = (f'"{sys.executable}" "{script}" handoff "{folder}" --file "{target}"'
           + (f" --retire {session}" if session else ""))
    user = (f"The hand-off to a fresh session did not happen: {why}. {where}. Two ways to continue: "
            f"(1) type /clear, then one line: Read {target} and continue from it. "
            f"(2) from a terminal: {cmd}")
    agent = (f"Your hand-off to a fresh session did not happen: {why}. The user has been told, with the handoff "
             "file and the two ways to continue. Do not promise the hand-off again or retry it unless the user "
             "asks. Make sure the handoff file exists and is complete, say where it is, and keep its reading "
             "list to one or two files.")
    return user, agent


# ---- the automatic hand-off ----------------------------------------------------------------------
def auto_handoff() -> bool:
    """The context.auto_handoff setting (GNOMONKIT_AUTO_HANDOFF wins), default on."""
    raw = (os.environ.get("GNOMONKIT_AUTO_HANDOFF") or "").strip().lower()
    if raw:
        return raw not in ("0", "off", "false", "no", "none")
    v = _profile("context.auto_handoff")
    return v if isinstance(v, bool) else True


def _roles() -> dict:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    try:
        with open(os.path.join(base, "dispatch", "roles.json"), encoding="utf-8") as fh:
            store = json.load(fh)
    except Exception:  # noqa: BLE001 -- no file or garbage: nothing recorded
        return {}
    return store if isinstance(store, dict) else {}


def is_sub(session: str) -> bool:
    """dispatch recorded this session as a sub: it hands off itself, never automatically."""
    for key, rec in _roles().items():
        if isinstance(rec, dict) and session and (key == session or rec.get("sessionId") == session):
            return rec.get("role") == "sub"
    return False


def successor_name(session: str) -> str:
    """The name of the session a hand-off started from this one, or ""."""
    for key, rec in _roles().items():
        if isinstance(rec, dict) and rec.get("via") == "handoff" and session and rec.get("parent_id") == session:
            return str(rec.get("name") or rec.get("sessionId") or key)
    return ""


def current_handoff(path: str, since: float, cwd: str = "") -> str | None:
    """`path` (made absolute against `cwd`) when it is a current handoff file: it exists, holds text, and was
    written at or after `since` (when the hand-off was asked for). Else None: a missing, empty or older file
    does not say where the work is now, so no successor is started from it."""
    if not path:
        return None
    full = os.path.expanduser(path)
    if not os.path.isabs(full) and cwd:
        full = os.path.join(cwd, full)
    try:
        st = os.stat(full)
        with open(full, encoding="utf-8") as fh:
            text = fh.read().strip()
    except (OSError, UnicodeDecodeError):
        return None
    return full if text and st.st_mtime + 1 >= since else None


def _auto_paths(session: str) -> tuple[str, str]:
    base = _state_path(session or "default")[:-len(".json")]
    return base + ".auto.log", base + ".auto.rc"


def auto_command(session: str, cwd: str, script: str, path: str, since: float) -> list:
    folder = project_folder(cwd) if cwd else os.getcwd()
    return [sys.executable, script, "handoff", folder, "--file", path, "--retire", session, "--auto",
            "--since", str(int(since)), "--task", "continue from the handoff"]


def start_auto(session: str, cwd: str, script: str, path: str, since: float) -> None:
    """Run dispatch's automatic hand-off for this session in the background, so the prompt is not held up.
    It runs as this session would: CLAUDECODE set, so the grants are asked, and this session's id as the
    asker, so the successor's record names it. Its output and exit code go beside the watch's state."""
    log, rc = _auto_paths(session)
    for p in (log, rc):
        try:
            os.remove(p)
        except OSError:
            pass
    env = dict(os.environ, CLAUDE_CODE_SESSION_ID=session)
    env.setdefault("CLAUDECODE", "1")      # the grants always apply to a hand-off a hook starts
    argv = [sys.executable, os.path.abspath(__file__), "--auto-run", log, rc, "--"]
    argv += auto_command(session, cwd, script, path, since)
    flags = 0
    if os.name == "nt":
        # A hidden console, not DETACHED_PROCESS: with no console at all, every claude it runs opens a window.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, creationflags=flags, start_new_session=(os.name != "nt"), env=env,
                     cwd=project_folder(cwd) if cwd else None)


def auto_run(argv: list) -> int:
    """`context_watch.py --auto-run LOG RC -- <command>`: run the command, its output to LOG, its exit code
    to RC (written last, so RC existing means it finished)."""
    log, rc, cmd = argv[0], argv[1], argv[3:]
    code = 1
    try:
        with open(log, "w", encoding="utf-8") as out:
            code = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    except Exception as exc:  # noqa: BLE001 -- said in the log, read by the next prompt
        try:
            with open(log, "a", encoding="utf-8") as out:
                out.write(f"could not run the hand-off: {exc}\n")
        except OSError:
            pass
    with open(rc, "w", encoding="utf-8") as fh:
        fh.write(str(code))
    return 0


def auto_result(session: str) -> tuple[int | None, str]:
    """(exit code, or None while it runs; the last lines of its output, on one line)."""
    log, rc = _auto_paths(session)
    try:
        with open(rc, encoding="utf-8") as fh:
            code = int(fh.read().strip() or "1")
    except (OSError, ValueError):
        return None, ""
    try:
        with open(log, encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.read().splitlines() if ln.strip()]
    except OSError:
        lines = []
    refusal = [ln for ln in lines if ln.lower().startswith(("refused", "not started", "error"))]
    return code, _result_text(" ".join(refusal or lines[-3:]))


def auto_started(n: int, path: str) -> tuple[str, str]:
    """(user note, agent text) when dispatch is starting the successor."""
    user = (f"This session passed its context budget and did not hand off, so dispatch is starting its successor "
            f"from the handoff file {path}. The other projects' primaries and this session's subs will be told the "
            "new session's name.")
    agent = (f"You were told to hand off {n} prompts ago and have not, so dispatch is now starting your successor "
             f"from your handoff file {path} (an automatic hand-off). Answer this prompt briefly and start no new "
             "work. Do not run the hand-off yourself. Your next turn says whether the successor started.")
    return user, agent


def auto_done(name: str) -> tuple[str, str]:
    """(user note, agent text) once dispatch has started the successor."""
    user = (f"The work continues in {name}, which dispatch started from this session's handoff. This session is "
            "retired and stops once it is idle.")
    agent = (f"Dispatch started your successor {name} from your handoff file, and this session is retired. Start no "
             f"new work and change nothing. Reply in one or two lines: the work continues in {name}, and anything "
             "meant for this session goes there. Then stop.")
    return user, agent


def auto_missing(n: int) -> tuple[str, str]:
    """(user note, agent text) when no current handoff file exists for an automatic hand-off: said once."""
    user = ("This session passed its context budget and has not handed off, and it has written no current handoff "
            "file (one with \"handoff\" in its name, written since the hand-off was asked for), so dispatch has not "
            "started a successor. Claude has been asked to write it; dispatch starts the successor once it exists.")
    agent = (f"You were told to hand off {n} prompts ago and have not, and there is no current handoff file, so "
             "dispatch could not start your successor. Finish this step, then " + WRITE + "with \"handoff\" in the "
             "file's name. Then run the hand-off line you were given; if you do not, dispatch starts your "
             "successor from that file at the next prompt.")
    return user, agent


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "--auto-run":
        return auto_run(sys.argv[2:])
    try:
        limit = budget()
        cap = max_compactions()
        data = json.loads(sys.stdin.read() or "{}")
        if not isinstance(data, dict):
            return 0
        limit = orchestrator_budget(str(data.get("session_id") or ""), limit)
        if limit <= 0 and cap <= 0:
            return 0
        path = data.get("transcript_path")
        if not isinstance(path, str) or not os.path.isfile(path):
            return 0
        state_path = _state_path(str(data.get("session_id") or "default"))
        state = _read_state(state_path)
        before = dict(state)
        to_agent, to_user = [], []
        session = str(data.get("session_id") or "")
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
        script = dispatch_script()
        # A hand-off asked for earlier and not seen yet: read what the session did about it.
        waiting = bool(script and state.get("ask") and not state.get("told"))
        track = state.get("handoff") if isinstance(state.get("handoff"), dict) else {}
        if cap > 0 or waiting:
            old = _int(state, "offset", 0)
            offset, bnd, summ, man = scan_compactions(path, old, _int(state, "boundaries", 0),
                                                      _int(state, "summaries", 0), _int(state, "manual", 0),
                                                      track=track if waiting else None)
            if offset < old:
                state["said"] = 0  # the transcript was replaced: the count started over
            state.update(offset=offset, boundaries=bnd, summaries=summ, manual=man)
            if compactions(bnd, summ) > 0:
                state["under"] = True    # a compaction brought it back under: it did not start over its budget
        auto = state.get("auto") if isinstance(state.get("auto"), dict) else None
        if waiting:
            state["prompts"] = _int(state, "prompts", 0) + 1
            state["handoff"] = track
            last = track.get("last") if isinstance(track.get("last"), dict) else None
            if auto:
                # dispatch is starting the successor (start_auto): did it?
                name = successor_name(session)
                code, out = auto_result(session)
                if name:
                    state["ask"] = False
                    auto["done"] = name
                    user_note, agent_note = auto_done(name)
                    to_user.append(user_note)
                    to_agent.append(agent_note)
                elif code is not None or time.time() - float(auto.get("at") or 0) > AUTO_WAIT:
                    state["told"] = True
                    reason = out or ("it exited " + str(code) if code is not None else "no session started")
                    user_note, agent_note = refused_notice(
                        {"result": "refused", "reason": "the automatic hand-off: " + reason, "file": auto.get("file")},
                        state["prompts"], session, cwd, script)
                    to_user.append(user_note)
                    to_agent.append(agent_note)
            elif (last or {}).get("result") == "ran" or handoff_started(session):
                state["ask"] = False          # it happened: nothing to say
            elif (last or {}).get("result") == "refused":
                # Refused (a grant, or the user declined the call): reported, never worked round automatically.
                state["told"] = True
                user_note, agent_note = refused_notice(last, state["prompts"], session, cwd, script)
                to_user.append(user_note)
                to_agent.append(agent_note)
            elif state["prompts"] >= _int(state, "need", HANDOFF_PROMPTS):
                since = float(state.get("asked_at") or 0)
                if auto_handoff() and state.get("under") and since and not is_sub(session):
                    found = current_handoff(str(track.get("written") or ""), since, cwd)
                    if found:
                        start_auto(session, cwd, script, found, since)
                        auto = state["auto"] = {"file": found, "at": time.time()}
                        user_note, agent_note = auto_started(state["prompts"], found)
                    elif not state.get("missing_said"):
                        state["missing_said"] = True
                        user_note, agent_note = auto_missing(state["prompts"])
                    else:
                        user_note = agent_note = ""
                else:
                    state["told"] = True
                    user_note, agent_note = refused_notice(last, state["prompts"], session, cwd, script)
                if agent_note:
                    to_user.append(user_note)
                    to_agent.append(agent_note)
        if script and state.get("told"):
            script = REFUSED
        retiring = bool(auto) and not state.get("told")   # its successor is starting or started: no more nudges

        if limit <= 0:
            state["under"] = True    # no budget: only the compaction cap asks, and a fresh session has none
        forcing = False      # a text that tells the agent to hand off now: from the next prompt on, check it did
        need = HANDOFF_PROMPTS
        if limit > 0 and not retiring:
            turn = last_turn(path)
            ctx = turn[0] if turn else None
            if ctx is not None:
                primary = is_primary(session)
                hard = hard_line(limit) if primary else limit
                if ctx < limit:
                    state["under"] = True    # seen under its budget: a successor over it from the start never is
                    if _int(state, "level", -1) >= 0 or state.get("hard_said"):
                        state["level"] = -1  # back under budget: the next crossing speaks again
                        state["hard_said"] = False
                elif hard > limit and ctx < hard:
                    # A primary between its warn line and its hard line: once per crossing, nothing tracked yet.
                    # Back under the hard line (a compaction) re-arms it, so a later crossing forces again.
                    state["hard_said"] = False
                    if _int(state, "level", -1) < 0:
                        state["level"] = 0
                        to_agent.append(warn_message(ctx, limit, hard, session, cwd, script))
                        to_user.append(warn_notice(ctx, limit, hard, script))
                elif hard > limit:
                    # A primary past its hard line: the hand-off is forced, and dispatch's follows at the next prompt.
                    if not state.get("hard_said"):
                        state["hard_said"] = True
                        state["level"] = max(0, _int(state, "level", -1))
                        to_agent.append(hard_message(ctx, hard, session, cwd, script))
                        to_user.append(hard_notice(ctx, hard, script))
                        forcing, need = True, HARD_PROMPTS
                        if state.get("ask"):     # already waiting on an earlier ask: the hard line shortens it
                            state["need"] = min(_int(state, "need", HANDOFF_PROMPTS),
                                                _int(state, "prompts", 0) + HARD_PROMPTS)
                else:
                    forcing = True
                    level = (ctx - limit) // STEP
                    if level > _int(state, "level", -1):
                        state["level"] = level
                        to_agent.append(message(ctx, limit, session, cwd, script))
                        to_user.append(notice(ctx, limit, script))
                    elif turn[1] is not None and turn[1] != state.get("cache_turn"):
                        idle = int(time.time() - turn[1])
                        if idle > turn[2]:   # over budget, and the cache expired since the last turn: say so once
                            state["cache_turn"] = turn[1]
                            to_agent.append(cache_message(ctx, limit, idle, session, cwd, script))
                            to_user.append(cache_notice(ctx, limit, idle, script))

        if cap > 0 and not retiring:
            bnd, summ, man = _int(state, "boundaries", 0), _int(state, "summaries", 0), _int(state, "manual", 0)
            n = compactions(bnd, summ)
            allowance = manual_compactions()
            autos = n - min(man, n)
            if (autos >= cap or man > allowance) and n > _int(state, "said", 0):
                state["said"] = n
                forcing = True
                to_agent.append(compaction_context(n, session, cwd, script))
                to_user.append(compaction_notice(n, script))

        if forcing and to_agent and script not in (None, REFUSED) and not state.get("ask") and not retiring:
            # Claude was just told to hand off itself: from the next prompt on, check that it did.
            state.update(ask=True, prompts=0, handoff={}, asked_at=time.time(), need=need)
            if cap <= 0:   # not scanned for compactions: start the read here, not at an old hand-off call
                state["offset"] = os.path.getsize(path)
        if state != before:
            _write_state(state_path, state)
        if not to_agent:
            return 0
        print(json.dumps({"systemMessage": "GNOMONKIT: " + " ".join(to_user),
                          "hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                 "additionalContext": "GNOMONKIT: " + " ".join(to_agent)}}))
    except Exception:  # noqa: BLE001 -- a hook must never break the session
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
