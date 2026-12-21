"""Session roles for session-dispatch: which session is a project's primary, which are subs, and when a sub
is finished.

- **primary**: the session the user talks to; at most one open (running) per project.
- **sub**: started by another session for one task, named by the naming scheme's sub template
  (`sub:<parent>/<task>` by default; ij_naming.scheme()); it reports back and is done.

Dispatch records every session it starts in $GNOMONKIT_HOME/dispatch/roles.json, keyed by the id
`claude --bg` printed (or `name:<title>` until that id is known): role, project, task, name, parent (the
requesting session's title, when known), parent_id (the requesting session's id, which lets the spawn
grant cover messaging and stopping it), started, pr (its URL when gh could give one), done, merged,
stopped, bg (started with --bg) and client. A background primary the user has opened is re-recorded by
sync_opened as client "tab", bg false, with opened (when) and opened_how; one the user only typed into
(Remote Control) stays a background record and gets typed_at. A session dispatch didn't start has no
record, has no role, and is
never stopped automatically. A file that can't be parsed is kept aside as roles.json.bad-<time>, never
written over.

A sub is finished when it ran `dispatch.py done` (or its recorded pull request merged, read with
`gh pr view <pr> --json state`) and it is idle, not busy, not waiting on the user, nothing new has reached
it since its last reply, and that reply asks the user nothing (ij_history.asks_user). Work that reaches a
sub after it reported done (a prompt, or a message from another session) takes `done` back. Only a sub
dispatch started with --bg, still listed as a background session, ever qualifies: never an interactive
session, a primary, or an unknown one. The stop itself is dispatch's own `stop` path (`claude stop <id>`,
after the grants check); this module decides, it never stops or deletes anything.

An empty session is an interactive one in the list, idle, whose transcript (<Claude config folder>/projects/<slug>/
<session id>.jsonl) is missing or holds neither a user prompt nor a reply: usually an IDE tab opened and
left. `list` and the board hide them behind a one-line count.

Settings, read from the environment, else the `[dispatch]` table of the personal profile, else the
default: auto_stop (GNOMONKIT_DISPATCH_AUTO_STOP, default true), orphan_grace_minutes
(GNOMONKIT_DISPATCH_ORPHAN_GRACE_MINUTES, default 60: how long an orphaned sub must be quiet before
stop_reason says stop), stop_timeout_minutes
(GNOMONKIT_DISPATCH_STOP_TIMEOUT_MINUTES, default 15, at most 1440), primary_client
(GNOMONKIT_DISPATCH_PRIMARY_CLIENT, "any", "terminal" or "vscode", default "any"), and the model and
effort a session of each role starts with: primary_model (default "", the user's own default model),
primary_effort (default "medium"), sub_model (default "sonnet"), sub_effort (default "medium"). A model
is a Claude Code alias or model id; "" leaves the choice to the user's settings, and so does an effort of
"". Without them every dispatched session, however small its task, inherits the user's default model
at the user's default effort.

A primary opened as a VS Code tab has no id until the user sends its first prompt, so its record stays
under `name:<title>` (client "vscode", bg false) and is matched to the tab by that title, which the
naming hook gives it from the record's brief. A tab a handoff retired (`retired`) is no longer its
project's primary and no longer holds its title.

Session state comes from `claude agents --json --all` only, never the CLI's own session files. Standard
library only; nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402
import ij_history as H  # noqa: E402
import ij_naming as N  # noqa: E402

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PRIMARY, SUB = "primary", "sub"
ROLES = (PRIMARY, SUB)
PENDING = "name:"                     # a record whose id `claude --bg` did not print in a form we could read
GH_TIMEOUT_S = 15
SCAN_BYTES = 2_000_000                # how far into a transcript the empty check reads before giving up
TAIL_BYTES = 512_000                  # how much of a transcript's end is read for its last reply
DEFAULTS = {"auto_stop": True, "revive": True, "turn_end_nudge": True, "stop_timeout_minutes": 15, "primary_client": "any", "tab_seconds": 20,
            "primary_model": "", "primary_effort": "medium", "sub_model": "sonnet", "sub_effort": "medium",
            "cleanup": "safe", "cleanup_threshold": 3, "orphan_grace_minutes": 60, "restart_window_minutes": 10, "worktrees_root": "", "archive_after_days": 0,
            "board_token": "",
            "plan_cap": 3, "plan_projects": "", "limit_hold_margin": 10, "limit_hold_rate": 2,
            "limit_resume": True, "limit_resume_stagger_minutes": 10, "limit_resume_ceiling_pct": 80,
            "limit_resume_every_minutes": 5, "paused_projects": "",
            "keep_branches": "main,master,dev,develop,test,staging,beta,release",
            # How many branches a project may hold (local or on origin) before reconcile names it; 0: never (#996).
            "branch_limit": 30,
            # The owner's answers (dispatch answers): when a batch goes through one ingestion session instead of
            # straight to each session, and how that session is started.
            "answers_ingest_count": 8, "answers_ingest_sessions": 4, "answers_ingest_unclear": True,
            "answers_ingest_dependent": True, "answers_ingest_start": "over", "answers_ingest_model": "",
            # The health check (interjector/health.py): how often it runs, how many replacements of a project's
            # primary in a day are too many, and whether the poll registers its timer.
            "health_every_hours": 4, "health_max_replacements": 4, "budget_auto_raise_cap": 0, "health_timer": True, "usage_watch_timer": True,
            # Stop enforcement (interjector/stopenforce.py): on, the re-check interval after the finish-up
            # message, and how long an exemption lasts when --hours is not given.
            "stop_enforce": True, "stop_enforce_recheck_minutes": 10, "stop_enforce_exempt_hours": 4,
            # The folder permissions monitor (hooks/gk_trustwatch.py): the poll runs it every poll while on.
            "trust_monitor": True,
            # A primary starts with Claude Code's switch that keeps its background commands (the poll, its
            # waits) when memory runs critically low (dispatch.py keep_bg_env); subs never do.
            "primary_keeps_background_commands": True,
            # The sign-in watch (hooks/gk_loginwatch.py): on, and how many days before the login's earlier end
            # date it warns (daily) and calls it urgent.
            "login_watch": True, "login_warn_days": 7, "login_urgent_days": 2,
            # The poll's wake digest (interjector/wakedigest.py): the local agent command that sorts a wake's
            # findings ("auto" = the local agent command `ask-local` when it is on PATH, else off; "" or "off" = off),
            # and how many findings a wake needs before it is handed over.
            "wake_digest_command": "auto", "wake_digest_min": 3,
            # The cheaper handler the poll gives its route findings to (interjector/routine.py); "" = none, they wake.
            "route_command": "",
            # Which finding classes wake the poll and are messaged by the detached watcher (interjector/routine.py:
            # decide, route, bookkeeping, info, unsure, heartbeat; "all"; "none"); a work-log line of the
            # orchestrator's wakes only once overdue this many hours; the watcher sends a finding it delivered again
            # after this many hours while it stands; the watcher asks the local agent about unsure findings (off:
            # rules alone decide); and the watcher's own timer is registered once an orchestrator is set.
            "wake_classes": "decide,route,unsure", "orchlog_wake_hours": 4.0, "watch_resend_hours": 24.0,
            "watch_judge": False, "watch_timer": True,
            # The watcher's secretary (interjector/secretary.py): which route judges unsure findings (auto: the API
            # with a key command, else rules alone; headless is an explicit opt-in on the plan's own login), the
            # model, the command that prints the API key at call time (never an environment variable), and the
            # call caps per pass and per day (past a cap a finding is told unjudged).
            "watch_judge_route": "auto", "watch_judge_model": "claude-haiku-5-5", "watch_judge_key_command": "",
            "watch_judge_pass_cap": 10, "watch_judge_day_cap": 200,
            # Whether the subs dispatch starts get Remote Control, and so an entry in the Claude app's list:
            # "follow" (Claude Code's remoteControlAtStartup decides, as for any session) or "off". Primaries
            # are not affected.
            "sub_remote_control": "follow",
            # Scripted orchestration (interjector/routine.py, digest.py, drain.py): the poll settles routine
            # findings itself; session reports wait in a digest read once per interval (0 = at the next real
            # turn only); the host (from the hosts list, "" = this machine) and the model the routine model step
            # runs on; the owner page's saved HTML and artifact; the relay command the drain runs; and the
            # headings an orchestrator's handoff moves out of the brief into its standing file.
            "routine_settle": True, "digest_every_minutes": 0, "routine_host": "", "routine_model": "haiku",
            "routine_runner": "session",
            "owner_page_html": "", "owner_page_artifact": "", "drain_relay": "",
            "standing_headings": "standing,always,owner's orders,rules",
            # Keep working (interjector/keepgoing.py): the tick prompts an idle primary that has startable work and
            # nudges an idle sub once; how long each must have been idle first.
            "keep_working": True, "keep_working_idle_minutes": 15, "keep_working_sub_idle_minutes": 30,
            # The turn-end nudge (hooks/ij_turn_end.py): how often, at most, it leaves its non-blocking reminder.
            "turn_end_remind_minutes": 60,
            # The start pass (interjector/startpass.py): the user's rule file over the shipped rules, and the
            # judge asked when a rule decides ask-judge (off, local: a loopback Ollama model, api: an API call).
            "start_rules": "", "judge": "off", "judge_model": ""}
JUDGES = ("off", "local", "api")              # dispatch.judge
INGEST_STARTS = ("over", "always", "never")   # dispatch.answers_ingest_start
WATCH_JUDGE_ROUTES = ("auto", "api", "headless", "local", "off")   # dispatch.watch_judge_route (secretary.ROUTES)
MAX_PLAN_CAP = 20
MAX_TIMEOUT_MINUTES = 24 * 60
MAX_TAB_SECONDS = 300
MAX_ARCHIVE_DAYS = 3650
CLIENTS = ("any", "terminal", "vscode")
SUB_REMOTE_MODES = ("follow", "off")     # dispatch.sub_remote_control
CLEANUP_MODES = ("off", "safe", "ask")    # dispatch.cleanup: report only, act on SAFE leftovers, ask for each
EFFORTS = ("low", "medium", "high", "xhigh", "max")
_MODEL = re.compile(r"[a-z0-9][a-z0-9.\[\]-]{0,63}$")   # an alias or an id; nothing a shell would re-read
_TRUE, _FALSE = ("true", "yes", "on", "1"), ("false", "no", "off", "0")
_SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{3,79}$")
_PR = re.compile(r"(#?\d{1,7}|https://[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d{1,7})/?$")
_ISO = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z?$")
# Text the CLI writes into a user turn on its own: command echoes and their output, reminders, the notice
# that a background task ended.
_SYSTEM_TEXT = ("<local-command-", "<command-", "<system-reminder>", "<task-notification")


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def now_iso_ms() -> str:
    t = time.time()
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%03dZ" % (int(t * 1000) % 1000)


def epoch(iso) -> float | None:
    """Seconds since 1970 for an ISO time in UTC (`...Z`, with or without a fraction), else None."""
    m = _ISO.match(str(iso or "").strip())
    if not m:
        return None
    import calendar
    return calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")) + float(m.group(2) or 0)


# ---- the store ---------------------------------------------------------------------------------
def roles_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "roles.json"


def _set_aside(path: Path) -> bool:
    """Keep a file that can't be parsed as <name>.bad-<time>, so the next write doesn't lose it."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest, n = path.with_name(f"{path.name}.bad-{stamp}"), 1
    while dest.exists():
        n += 1
        dest = path.with_name(f"{path.name}.bad-{stamp}-{n}")
    try:
        os.replace(path, dest)
    except OSError:
        return False
    print(f"session-dispatch: {path} could not be read, so it was kept as {dest.name} and a new one started",
          file=sys.stderr)
    return True


def _read(strict: bool) -> dict:
    """{key: record}. A missing file is {}. One that can't be parsed is set aside and is {}. One that can't
    be read (locked for a moment on Windows, after retries) is {} for a reader and an OSError for a writer,
    so a write never replaces records it could not see."""
    path = roles_path()
    text = None
    for attempt in range(6):
        try:
            text = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return {}
        except OSError:
            if attempt == 5:
                if strict:
                    raise
                return {}
            time.sleep(0.05 * (attempt + 1))
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        if not _set_aside(path) and strict:
            raise OSError(f"{path} can't be parsed and couldn't be set aside")
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def load() -> dict:
    """{key: record}. {} when there is no file or it can't be read."""
    return _read(strict=False)


def session_name(sid: str | None) -> str | None:
    """The name the roles record holds for session `sid` (by key or session id), None when it has none."""
    sid = str(sid or "").strip()
    if not sid:
        return None
    try:
        store = load()
    except Exception:  # noqa: BLE001 - a label falls back to the id
        return None
    rec = store.get(sid) or next((r for r in store.values() if str(r.get("sessionId") or "") == sid), None)
    return str((rec or {}).get("name") or "") or None


def _save(data: dict) -> None:
    path = roles_path()
    GR._private_dir(str(path.parent))
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".roles-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.write("\n")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:            # Windows: a reader has the file open for a moment
            if attempt == 5:
                os.unlink(tmp)
                raise
            time.sleep(0.05 * (attempt + 1))


def update(key: str, **fields) -> dict:
    """Merge `fields` into one record (created when absent), re-reading the file just before writing.
    Raises OSError when the file can't be read or written."""
    data = _read(strict=True)
    rec = dict(data.get(key) or {})
    rec.update(fields)
    data[key] = rec
    _save(data)
    return rec


def rekey(old: str, new: str) -> None:
    data = _read(strict=True)
    if old in data and new and new != old:
        data[new] = dict(data.pop(old), **data.get(new, {}))
        _save(data)


def new_record(role: str, project, task: str, name: str | None, parent: str | None, via: str,
               session_id: str | None = None, parent_id: str | None = None) -> dict:
    """`parent_id`: the session id of the session that asked for this one (CLAUDE_CODE_SESSION_ID), which
    the grants read: inside one project, a spawn grant lets that session message and stop it."""
    return {"role": role, "project": str(project), "task": task, "name": name, "parent": parent,
            "parent_id": parent_id, "started": now_iso(), "pr": None, "done": None, "merged": None, "stopped": None,
            "bg": True, "via": via, "sessionId": session_id}


def record_for(store: dict, entry) -> tuple:
    """(key, record) for a session-list entry, or (None, None)."""
    if not isinstance(entry, dict):
        return None, None
    ids = [str(entry.get(k) or "") for k in ("id", "sessionId")]
    for k in ids:
        if k and k in store:
            return k, store[k]
    sid = ids[1]
    if sid:
        for k, r in store.items():
            if r.get("sessionId") == sid:
                return k, r
    name = entry.get("name")
    pending = store.get(PENDING + name) if name else None
    if pending is not None and (entry.get("kind") == "background" or pending.get("client") == "vscode"):
        return PENDING + name, pending
    return None, None


def entry_for(entries, key: str, rec: dict | None):
    """The session-list entry a record belongs to, or None."""
    e = GR.session_entry(entries, key) if not key.startswith(PENDING) else None
    if e is None and rec and rec.get("sessionId"):
        e = GR.session_entry(entries, rec["sessionId"])
    if e is None and key.startswith(PENDING):
        hits = [x for x in entries or () if isinstance(x, dict) and x.get("kind") == "background"
                and x.get("name") == key[len(PENDING):]]
        hits.sort(key=lambda x: x.get("startedAt") or 0)
        e = hits[-1] if hits else None
    return e


def role_of(entry, rec) -> str:
    """The recorded role; a session dispatch didn't start has none, unless its title reads as a sub."""
    if rec and rec.get("role") in ROLES:
        return rec["role"]
    return SUB if (N.read((entry or {}).get("name")) or {}).get("role") == SUB else ""


def _state(entry) -> str:
    from interjector import board as B
    return B._state(entry) if isinstance(entry, dict) else "ended"


def is_archived(rec, state: str) -> bool:
    """A sub that finished (reported done, or was stopped because its pull request merged) and has stopped:
    hidden by default, and its name is free again."""
    return (bool(rec) and rec.get("role") == SUB and bool(rec.get("done") or rec.get("merged"))
            and state == "ended")


# ---- names -------------------------------------------------------------------------------------
# The phone title: what Remote Control lists a session as. The Claude mobile app shows nothing but this
# title, so it leads with the role: `★ <project>` for the primary, `<project> › <task>` for a sub. Session
# names (--name) keep the naming scheme, which the rest of dispatch reads.
PRIMARY_MARK = "★"
SUB_SEP = " › "
RETIRED_MARK = "(retired)"


def primary_version(name) -> str:
    """The `<N>` of a primary named `<repo>:main-v<N>` (by the naming scheme), "" for any other name."""
    m = re.fullmatch(r"main-v(\d+)", task_part(name)) if name else None
    return m.group(1) if m else ""


def phone_title(role: str, project, task: str = "", name=None) -> str:
    """`★ <repo> v<N>` for a primary named `<repo>:main-v<N>` (so the newest number is the current primary),
    `★ <repo>` for any other primary, `<repo> › <task>` for a sub."""
    repo = N.repo_label(str(project or "")) or "session"
    if role == PRIMARY:
        v = primary_version(name)
        return f"{PRIMARY_MARK} {repo} v{v}" if v else f"{PRIMARY_MARK} {repo}"
    t = N.slug(task or "") or "task"
    return f"{repo}{SUB_SEP}{t}"


def old_title(title) -> str:
    """What a retired primary's title is renamed to: no ★, `(retired)` after it (`★ demo v1` -> `demo v1 (retired)`).
    Already renamed (`(retired)`, or the earlier `(old)`) stays as it is."""
    t = str(title or "").removeprefix(PRIMARY_MARK).strip()
    if t.endswith((RETIRED_MARK, " (old)")):
        return t
    return f"{t} {RETIRED_MARK}" if t else RETIRED_MARK


def has_mark(title) -> bool:
    return str(title or "").startswith(PRIMARY_MARK)


def task_part(name) -> str:
    """The `{task}` of a title, read with the naming scheme (`demo-repo:release` -> `release`,
    `sub:release/review` -> `review` by default); a title the scheme doesn't make, as it is."""
    n = str(name or "").strip()
    return (N.read(n) or {}).get("task") or n


def sub_parent_label(name) -> str:
    """The `{parent}` of a sub's title (`sub:release/review` -> `release` by default); "" for anything else."""
    r = N.read(name) or {}
    return (r.get("parent") or "") if r.get("role") == SUB else ""


def sub_name(parent_label: str, task_slug: str, repo: str = "") -> str:
    """A sub's title by the naming scheme's `sub` template."""
    return N.scheme().render(SUB, task_slug, repo=repo, parent=parent_label)


def requester_entry(entries):
    """The session running this command, from the session list: the session process ancestry finds
    (gk_grants.who), never an environment variable a script can set."""
    sid = str(GR.who().get("session") or "")
    return GR.session_entry(entries, sid) if sid else None


def same_project(a, b) -> bool:
    """Whether two recorded project folders are one project, a worktree path counting as its project."""
    return GR.norm(GR.worktree_home(GR.resolve(a))) == GR.norm(GR.worktree_home(GR.resolve(b)))


def _in_project(entry, rec, project) -> bool:
    """Whether a session belongs to `project`: its recorded project, else its folder is the project, inside
    it, or in the same repository."""
    if rec and rec.get("project"):
        return same_project(rec["project"], project)
    cwd = str((entry or {}).get("cwd") or "")
    if not cwd:
        return False
    c, p = GR.norm(cwd), GR.norm(project)
    if c == p or GR._under(c, p):
        return True
    return os.path.isdir(cwd) and GR.norm(GR.repo_root(cwd)) == GR.norm(GR.repo_root(project))


def name_in_use(entries, store, name: str | None, project, exclude=()) -> dict:
    """Sessions of `project` holding `name`: {"running": [...], "stopped": [...]}, newest first. A session
    elsewhere with the same title doesn't hold it (folders in different places can share a name), nor does
    an archived sub."""
    out = {"running": [], "stopped": []}
    if not name:
        return out
    skip = {str(x) for x in exclude if x}
    for e in entries or ():
        if not isinstance(e, dict) or str(e.get("name") or "").strip() != name:
            continue
        if skip & {str(e.get("id") or ""), str(e.get("sessionId") or "")}:
            continue
        _, rec = record_for(store, e)
        st = _state(e)
        if not _in_project(e, rec, project):
            continue
        if is_archived(rec, st) or (rec or {}).get("retired"):
            continue
        out["stopped" if st == "ended" else "running"].append(e)
    for k in out:
        out[k].sort(key=lambda x: x.get("startedAt") or 0, reverse=True)
    return out


def open_primaries(entries, store, project, exclude=(), live=None) -> list:
    """Running sessions recorded as the primary of `project`, except tabs a handoff retired. `live(entry, rec)`
    is the caller's liveness test (dispatch passes the one `list` uses); without it the listed state decides."""
    skip = {str(x) for x in exclude if x}
    out = []
    for e in entries or ():
        key, rec = record_for(store, e)
        if not rec or rec.get("role") != PRIMARY or rec.get("retired") or not _in_project(e, rec, project):
            continue
        if skip & {str(key), str(e.get("id") or ""), str(e.get("sessionId") or "")}:
            continue
        if (live(e, rec) if live else _state(e) != "ended"):
            out.append(e)
    return out


def ended_primaries(entries, store, project, exclude=(), live=None) -> list:
    """Ended sessions recorded as the primary of `project` (not retired by a handoff), newest first: the
    records a new primary leaves behind."""
    skip = {str(x) for x in exclude if x}
    out = []
    for e in entries or ():
        key, rec = record_for(store, e)
        if not rec or rec.get("role") != PRIMARY or rec.get("retired") or not _in_project(e, rec, project):
            continue
        if skip & {str(key), str(e.get("id") or ""), str(e.get("sessionId") or "")}:
            continue
        if not (live(e, rec) if live else _state(e) != "ended"):
            out.append(e)
    out.sort(key=lambda x: x.get("startedAt") or 0, reverse=True)
    return out


def newest_primary(entries, store, project) -> dict | None:
    """The newest session recorded as the primary of `project` (any state, not retired), else None."""
    rows = []
    for e in entries or ():
        _, rec = record_for(store, e)
        if rec and rec.get("role") == PRIMARY and not rec.get("retired") and _in_project(e, rec, project):
            rows.append(e)
    rows.sort(key=lambda x: x.get("startedAt") or 0, reverse=True)
    return rows[0] if rows else None


# ---- a primary the user opened -----------------------------------------------------------------
# The first prompt dispatch gives a session it starts or resumes (dispatch.FIRST_PROMPT, RESUME_PROMPT): a
# prompt that begins otherwise was typed by someone. The worktree guard hook reads the same prefixes.
BRIEF_POINTERS = ("Your task brief is in ", "A new brief for this session is in ")


def _prompt_text(rec) -> str:
    return "\n".join(t for t in _texts(rec) if _real_text(t)).strip()


def typed_prompt(entry, after: int = 0) -> bool:
    """True when the session's transcript, past byte `after` (its size when dispatch started or resumed it),
    holds a prompt someone typed: a user prompt after the first one there (dispatch's own) that is not one of
    dispatch's brief pointers. A peer message or a task notice is not a prompt. Reads at most SCAN_BYTES."""
    p = _transcript(entry)
    if not p:
        return False
    read, first = 0, True
    try:
        with open(p, "rb") as fh:
            if after > 0:
                fh.seek(after)
            for raw in fh:
                read += len(raw)
                if read > SCAN_BYTES:
                    return False
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not is_prompt(rec):
                    continue
                if first:
                    first = False
                elif not _prompt_text(rec).startswith(BRIEF_POINTERS):
                    return True
    except OSError:
        return False
    return False


OPENED_AS_TAB = "listed as an open tab"
TYPED_INTO = "someone typed into it"     # an older release recorded this as opened; it is not (typed_only)


def typed_only(rec) -> bool:
    """A record an older release marked as a tab only because someone typed into the session (a background
    session the user talks to through Remote Control). Typing into a background session doesn't open it:
    sync_kinds puts such a record back to background when the session list agrees, and revive treats it as
    a background session even before that has run."""
    return bool(rec) and rec.get("opened_how") == TYPED_INTO


def is_opened(rec) -> bool:
    """A primary dispatch started that the user has since opened in a tab (recorded by sync_opened)."""
    return bool(rec) and rec.get("client") == "tab" and not typed_only(rec)


def user_touched(rec) -> bool:
    """A primary the user has opened in a tab or typed into (Remote Control, `claude attach`): it is theirs
    now, so it takes no background slot, a handoff retires it without stopping it, and the stop-when-idle
    watcher leaves it running. Typing alone leaves it a background session: revive still resumes it."""
    return bool(rec) and (rec.get("client") == "tab" or bool(rec.get("typed_at")))


def _tab_row(entries, sid: str, live_only: bool = True) -> bool:
    """Whether the session list shows this session id as a session that is not a background one."""
    return bool(sid) and any(isinstance(x, dict) and str(x.get("sessionId") or "") == sid
                             and x.get("kind") != "background" and (not live_only or _state(x) != "ended")
                             for x in entries or ())


def _opened_now(entries, key: str, rec: dict) -> str | None:
    """Why a background primary dispatch started counts as opened or typed into by the user now, else None:
    the session list shows its session id as a session that is not a background one (OPENED_AS_TAB), or
    someone typed into it (TYPED_INTO; not checked again once typed_at is recorded)."""
    e = entry_for(entries, key, rec)
    sid = str((e or {}).get("sessionId") or rec.get("sessionId") or "")
    if _tab_row(entries, sid):
        return OPENED_AS_TAB
    if e is not None and not rec.get("typed_at") and typed_prompt(e, int(rec.get("typed_after") or 0)):
        return TYPED_INTO
    return None


def sync_opened(entries, store: dict | None = None) -> dict:
    """Record every background primary dispatch started that the user has opened in a tab (client "tab", bg
    false, opened <time>) or typed into (typed_at <time>, nothing else: typing through Remote Control doesn't
    make a background session a tab, and a restart must still resume it). Either way it is user_touched from
    then on. Returns the store, re-read when anything changed (and corrected by sync_kinds). Never raises."""
    store = load() if store is None else store
    changed = False
    for key, rec in list(store.items()):
        if rec.get("role") != PRIMARY or is_opened(rec) or rec.get("client") == "vscode" or rec.get("retired"):
            continue
        try:
            why = _opened_now(entries, key, rec)
            if why == OPENED_AS_TAB:
                update(key, client="tab", bg=False, opened=now_iso(), opened_how=why)
                changed = True
            elif why == TYPED_INTO:
                update(key, typed_at=now_iso())
                changed = True
        except Exception:  # noqa: BLE001 - bookkeeping never fails the command around it
            continue
    store = load() if changed else store
    return sync_kinds(entries, store)


def turn_ended(entry, rec) -> bool:
    """A background session whose turn ended but which still runs: the agent list says `done` with a live
    process, and dispatch's record is of a primary that is not retired, stopped, done or merged. It
    was not killed and it is not finished; it only has no prompt. It keeps its slot, and a message wakes it."""
    if not isinstance(entry, dict) or entry.get("kind") != "background" or not rec:
        return False
    if str(entry.get("state") or "").lower() != "done" or not (entry.get("status") or entry.get("pid")):
        return False
    return (rec.get("role") == PRIMARY and not (rec.get("done") or rec.get("merged") or rec.get("stopped")
                                              or rec.get("retired")) and not is_opened(rec))


def sync_kinds(entries, store: dict | None = None) -> dict:
    """Correct a record whose `client`/`bg` came from the handoff's default, not from how the session runs:
    when the session list shows the session only as a background session (no tab row with its id, never
    opened by the user in a tab), the record is bg true and client "background". That includes a record an
    older release marked as a tab only because someone typed into it (typed_only): it becomes a background
    record again, with typed_at kept from when it was marked. The reverse (a tab) is sync_opened's. Returns
    the store, re-read when anything changed. Never raises."""
    store = load() if store is None else store
    changed = False
    for key, rec in list(store.items()):
        try:
            typed = typed_only(rec)
            if rec.get("role") not in ROLES or rec.get("retired") or (rec.get("opened") and not typed) \
                    or key.startswith(PENDING):
                continue
            if rec.get("bg") and rec.get("client") not in ("tab", "vscode"):
                continue
            e = entry_for(entries, key, rec)
            sid = str((e or {}).get("sessionId") or rec.get("sessionId") or "")
            if e is None or e.get("kind") != "background" or not sid:
                continue
            if _tab_row(entries, sid, live_only=False):
                continue
            fields = {"client": "background", "bg": True, "kind_corrected": now_iso(),
                      "kind_was": f"{rec.get('client') or '?'}/{'bg' if rec.get('bg') else 'not bg'}"}
            if typed:
                fields.update(opened=None, opened_how=None, typed_at=rec.get("typed_at") or rec.get("opened"))
            update(key, **fields)
            changed = True
        except Exception:  # noqa: BLE001 - bookkeeping never fails the command around it
            continue
    return load() if changed else store


def unattended(entries, store: dict, exclude=()) -> list:
    """The running background sessions the cap counts: ones dispatch started (a record), not a primary the
    user opened or typed into (user_touched), never the session asking (requester_entry) or one in `exclude` (ids about to stop). A
    background session dispatch didn't start is the user's own and doesn't count."""
    me = requester_entry(entries)
    skip = {str(x) for x in exclude if x} | ({str(me.get(k) or "") for k in ("id", "sessionId")} - {""} if me else set())
    out = []
    for e in entries or ():
        if not isinstance(e, dict) or e.get("kind") != "background" or _state(e) == "ended":
            continue
        if skip & {str(e.get("id") or ""), str(e.get("sessionId") or "")}:
            continue
        _, rec = record_for(store, e)
        if rec is None or user_touched(rec):
            continue
        out.append(e)
    return out


def started_id(output: str, name: str | None, before, fetch=None) -> tuple:
    """(id, sessionId) of a session `claude --bg` just started. Its output is the id; failing that, an id
    the session list shows that appears in the output, else the newest background session with this title
    that wasn't listed before. (None, None) when it can't be told."""
    out = (output or "").strip()
    if _SID.match(out):
        return out, None
    entries = []
    if fetch is not None:
        entries, _error = fetch()
    tokens = set(re.findall(r"[A-Za-z0-9_-]{4,80}", out))
    for e in entries:
        if str(e.get("id") or "") in tokens or str(e.get("sessionId") or "") in tokens:
            return str(e.get("id") or e.get("sessionId")), e.get("sessionId")
    known = {str(x.get("id") or x.get("sessionId") or "") for x in before or ()}
    hits = [e for e in entries if e.get("kind") == "background" and name and e.get("name") == name
            and str(e.get("id") or e.get("sessionId") or "") not in known]
    hits.sort(key=lambda e: e.get("startedAt") or 0)
    if hits:
        return str(hits[-1].get("id") or hits[-1].get("sessionId")), hits[-1].get("sessionId")
    return None, None


# ---- settings ----------------------------------------------------------------------------------
personal_profile_path = N.personal_profile_path


def _profile_table() -> dict:
    return N.profile_table("dispatch")


def _valid(name: str, v):
    if name in ("answers_ingest_count", "answers_ingest_sessions"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 1
        return min(int(v), 1000) if ok else None
    if name == "answers_ingest_start":
        return v.lower() if isinstance(v, str) and v.lower() in INGEST_STARTS else None
    if name == "judge":
        return v.lower() if isinstance(v, str) and v.lower() in JUDGES else None
    if name in ("start_rules", "judge_model"):
        return v.strip() if isinstance(v, str) else None
    if name in ("routine_host", "owner_page_html", "owner_page_artifact"):
        return v.strip() if isinstance(v, str) else None
    if name == "routine_runner":
        return v.lower() if isinstance(v, str) and v.lower() in ("session", "print") else None
    if name == "digest_every_minutes":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(float(v), 7 * 24 * 60.0) if ok else None
    if name == "drain_relay":        # one program, or a list: the program and its first arguments
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            return [x for x in v if x.strip()]
        return v.strip() if isinstance(v, str) else None
    if name == "standing_headings":
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            return ",".join(x.strip() for x in v if x.strip())
        return v.strip() if isinstance(v, str) else None
    if name in ("auto_stop", "revive", "turn_end_nudge", "limit_resume", "answers_ingest_unclear",
                "answers_ingest_dependent", "health_timer", "usage_watch_timer", "stop_enforce", "keep_working",
                "trust_monitor", "login_watch", "routine_settle", "watch_judge", "watch_timer",
                "primary_keeps_background_commands"):
        return v if isinstance(v, bool) else None
    if name in ("login_warn_days", "login_urgent_days"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and (v > 0 if name == "login_warn_days" else v >= 0)
        return min(float(v), 60.0) if ok else None
    if name in ("keep_working_idle_minutes", "keep_working_sub_idle_minutes", "turn_end_remind_minutes"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        return min(float(v), MAX_TIMEOUT_MINUTES) if ok else None
    if name == "health_every_hours":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        return min(max(float(v), 0.25), 168.0) if ok else None
    if name in ("stop_enforce_recheck_minutes", "stop_enforce_exempt_hours"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        return min(float(v), MAX_TIMEOUT_MINUTES if name.endswith("minutes") else 168.0) if ok else None
    if name in ("wake_digest_command", "route_command"):   # one program, or a list: the program and its first arguments
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            return [x for x in v if x.strip()]
        return v.strip() if isinstance(v, str) else None
    if name == "wake_classes":            # text, read as core's profile reader reads it; the names are checked where
        return v.strip() if isinstance(v, str) else None    # it is used (dispatch._wake_classes: unknown -> default)
    if name in ("orchlog_wake_hours", "watch_resend_hours"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(float(v), 24.0 * 14) if ok else None
    if name == "watch_judge_route":
        return v.strip().lower() if isinstance(v, str) and v.strip().lower() in WATCH_JUDGE_ROUTES else None
    if name == "watch_judge_model":
        return v.strip() if isinstance(v, str) and v.strip() else None
    if name == "watch_judge_key_command":   # one command line, or a list: the program and its arguments
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            return [x for x in v if x.strip()]
        return v.strip() if isinstance(v, str) else None
    if name in ("watch_judge_pass_cap", "watch_judge_day_cap"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(int(v), 100 if name == "watch_judge_pass_cap" else 10000) if ok else None
    if name == "wake_digest_min":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 2
        return min(int(v), 1000) if ok else None
    if name == "health_max_replacements":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 1
        return min(int(v), 100) if ok else None
    if name == "budget_auto_raise_cap":      # tokens; 0 is off
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(int(v), 100_000_000) if ok else None
    if name in ("paused_projects", "keep_branches"):     # a list of folder names or paths, or one comma-separated string
        if isinstance(v, list) and all(isinstance(x, str) for x in v):
            return ",".join(x.strip() for x in v if x.strip())
        return v.strip() if isinstance(v, str) else None
    if name in ("limit_resume_stagger_minutes", "limit_resume_every_minutes"):
        least = 1 if name == "limit_resume_every_minutes" else 0
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= least
        return min(v, MAX_TIMEOUT_MINUTES) if ok else None
    if name == "limit_resume_ceiling_pct":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100
        return float(v) if ok else None
    if name == "stop_timeout_minutes":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        return min(v, MAX_TIMEOUT_MINUTES) if ok else None
    if name == "restart_window_minutes":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 120
        return float(v) if ok else None
    if name == "orphan_grace_minutes":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(v, MAX_TIMEOUT_MINUTES) if ok else None
    if name == "tab_seconds":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(v, MAX_TAB_SECONDS) if ok else None
    if name == "primary_client":
        return v.lower() if isinstance(v, str) and v.lower() in CLIENTS else None
    if name == "cleanup":
        return v.lower() if isinstance(v, str) and v.lower() in CLEANUP_MODES else None
    if name == "sub_remote_control":
        return v.strip().lower() if isinstance(v, str) and v.strip().lower() in SUB_REMOTE_MODES else None
    if name in ("cleanup_threshold", "branch_limit"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return int(v) if ok else None
    if name == "archive_after_days":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0
        return min(v, MAX_ARCHIVE_DAYS) if ok else None
    if name == "board_token":     # a usable length, and nothing a header or a URL would mangle
        return v.strip() if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,200}", v.strip()) else None
    if name in ("worktrees_root", "plan_projects"):
        return v.strip() if isinstance(v, str) else None
    if name in ("limit_hold_margin", "limit_hold_rate"):
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100
        return float(v) if ok else None
    if name == "plan_cap":
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 1
        return min(int(v), MAX_PLAN_CAP) if ok else None
    if name.endswith("_model"):
        return valid_model(v)
    if name.endswith("_effort"):
        return valid_effort(v)
    return None


def valid_model(v):
    """A model alias or id, lower-cased; "" for the user's own default; None when it doesn't fit."""
    if not isinstance(v, str):
        return None
    s = v.strip().lower()
    return s if s == "" or _MODEL.match(s) else None


def valid_effort(v):
    """An effort level; "" for the user's own default; None when it doesn't fit."""
    if not isinstance(v, str):
        return None
    s = v.strip().lower()
    return s if s == "" or s in EFFORTS else None


def _from_text(name: str, raw: str):
    s = raw.strip().lower()
    if name in ("auto_stop", "revive", "turn_end_nudge", "limit_resume", "answers_ingest_unclear",
                "answers_ingest_dependent", "health_timer", "usage_watch_timer", "stop_enforce", "keep_working",
                "trust_monitor", "login_watch", "routine_settle", "watch_judge", "watch_timer",
                "primary_keeps_background_commands"):
        return True if s in _TRUE else False if s in _FALSE else None
    if name in ("answers_ingest_count", "answers_ingest_sessions", "health_every_hours", "health_max_replacements",
                "budget_auto_raise_cap", "wake_digest_min", "digest_every_minutes", "orchlog_wake_hours",
                "watch_resend_hours", "watch_judge_pass_cap", "watch_judge_day_cap"):
        try:
            return _valid(name, float(s))
        except ValueError:
            return None
    if name in ("worktrees_root", "plan_projects", "paused_projects", "keep_branches", "wake_digest_command", "route_command",
                "start_rules", "judge_model", "routine_host", "owner_page_html", "owner_page_artifact",
                "drain_relay", "standing_headings"):
        return raw.strip()
    if name == "wake_classes":
        return _valid(name, raw.strip())
    if name in ("watch_judge_route", "watch_judge_model", "watch_judge_key_command"):
        return _valid(name, raw.strip())
    if name in ("board_token", "routine_runner"):
        return _valid(name, raw.strip())
    if name in ("stop_timeout_minutes", "orphan_grace_minutes", "restart_window_minutes", "tab_seconds", "cleanup_threshold", "archive_after_days", "plan_cap",
                "branch_limit", "limit_hold_margin", "limit_hold_rate", "limit_resume_stagger_minutes", "limit_resume_every_minutes",
                "limit_resume_ceiling_pct", "stop_enforce_recheck_minutes", "stop_enforce_exempt_hours",
                "keep_working_idle_minutes", "keep_working_sub_idle_minutes", "turn_end_remind_minutes",
                "login_warn_days", "login_urgent_days"):
        try:
            return _valid(name, float(s))
        except ValueError:
            return None
    return _valid(name, s)


def setting(name: str):
    """A dispatch setting: GNOMONKIT_DISPATCH_<NAME>, else the profile's [dispatch] table, else the default.
    A value that doesn't fit is ignored."""
    raw = (os.environ.get("GNOMONKIT_DISPATCH_" + name.upper()) or "").strip()
    if raw:
        v = _from_text(name, raw)
        if v is not None:
            return v
    v = _valid(name, _profile_table().get(name))
    return DEFAULTS[name] if v is None else v


# ---- transcripts -------------------------------------------------------------------------------
def config_dir() -> Path:
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".claude"


def project_slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd or ""))


def transcript_path(session_id, cwd=None) -> Path | None:
    """<config>/projects/<slug of cwd>/<session id>.jsonl, else that file in any project folder there."""
    sid = str(session_id or "").strip()
    if not _SID.match(sid):
        return None
    base = config_dir() / "projects"
    if cwd:
        p = base / project_slug(str(cwd)) / f"{sid}.jsonl"
        if p.is_file():
            return p
    try:
        for d in base.iterdir():
            p = d / f"{sid}.jsonl"
            if p.is_file():
                return p
    except OSError:
        pass
    return None


def _real_text(t) -> bool:
    t = str(t or "").strip()
    return bool(t) and not t.startswith(_SYSTEM_TEXT)


def is_prompt(rec) -> bool:
    """A transcript line that is something the user typed (not a tool result, not the CLI's own text)."""
    if not isinstance(rec, dict) or rec.get("type") != "user" or rec.get("isMeta"):
        return False
    c = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
    if isinstance(c, str):
        return _real_text(c)
    if isinstance(c, list):
        return any(isinstance(b, dict) and b.get("type") == "text" and _real_text(b.get("text")) for b in c)
    return False


def has_conversation(path) -> bool | None:
    """True when the transcript holds a user prompt or a reply, False when it holds neither, None when it
    can't be told (unreadable, or no answer in the first SCAN_BYTES)."""
    read = 0
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                read += len(raw)
                if read > SCAN_BYTES:
                    return None
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict) and (rec.get("type") == "assistant" or is_prompt(rec)):
                    return True
    except OSError:
        return None
    return False


def is_empty(entry, state: str) -> bool:
    """An idle interactive session with no transcript, or one holding no prompt and no reply. Busy and
    waiting sessions are never empty here, nor background ones (they start with a prompt, so one whose
    transcript isn't found is still real work), nor one whose session id the list doesn't give."""
    if state != "idle" or not isinstance(entry, dict) or entry.get("kind") == "background" \
            or entry.get("backend"):
        return False
    sid = entry.get("sessionId")
    if not sid:
        return False
    p = transcript_path(sid, entry.get("cwd"))
    return p is None or has_conversation(p) is False


def _texts(rec) -> list:
    c = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
    if isinstance(c, str):
        return [c] if c.strip() else []
    return [b["text"] for b in c or () if isinstance(b, dict) and b.get("type") == "text"
            and isinstance(b.get("text"), str) and b["text"].strip()] if isinstance(c, list) else []


def _origin(rec) -> str | None:
    o = rec.get("origin") if isinstance(rec, dict) else None
    return o.get("kind") if isinstance(o, dict) else None


def is_new_work(rec) -> bool:
    """A user turn that brings the session work: something typed, or a message another session sent it
    (SendMessage, which the CLI records as a meta message from a peer)."""
    if not isinstance(rec, dict) or rec.get("type") != "user":
        return False
    if _origin(rec) == "peer":
        return any(_real_text(t) for t in _texts(rec))
    return is_prompt(rec)


def is_turn_input(rec) -> bool:
    """Anything that starts a turn: new work, or the notice that a background task it started has ended."""
    if is_new_work(rec):
        return True
    return (isinstance(rec, dict) and rec.get("type") == "user"
            and (_origin(rec) == "task-notification"
                 or any(t.lstrip().startswith("<task-notification") for t in _texts(rec))))


def _tail(path) -> list:
    """The records in the transcript's last TAIL_BYTES, oldest first; [] when it can't be read."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            start = max(0, size - TAIL_BYTES)
            fh.seek(start)
            lines = fh.read().split(b"\n")
    except OSError:
        return []
    if start:
        lines = lines[1:]                     # the first line read may be cut
    out = []
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _reply_and_after(records) -> tuple:
    """(text of the last assistant message or None, the turn inputs that came after it)."""
    msg_id, parts, after = None, [], []
    for rec in reversed(records):
        if rec.get("type") == "assistant":
            mid = (rec.get("message") or {}).get("id") if isinstance(rec.get("message"), dict) else None
            texts = _texts(rec)
            if parts:
                if mid is None or mid != msg_id:
                    break
                parts[:0] = texts
            elif texts:
                msg_id, parts = mid, texts
            continue
        if parts:
            break
        if is_turn_input(rec):
            after.append(rec)
    return ("\n\n".join(parts) if parts else None), after


def last_reply(path) -> str | None:
    """The text of the transcript's last assistant message, or None (none yet, or something reached the
    session after it)."""
    text, after = _reply_and_after(_tail(path))
    return None if after else text


def _transcript(entry) -> Path | None:
    return transcript_path((entry or {}).get("sessionId"), (entry or {}).get("cwd"))


def asks_user(entry) -> str | None:
    """What the session's last reply asks the user, or None."""
    p = _transcript(entry)
    text = last_reply(p) if p else None
    return H.asks_user(text) if text else None


def has_reply(entry) -> bool:
    p = _transcript(entry)
    return bool(p and last_reply(p))


def pending_input(entry) -> bool:
    """True when something reached the session after its last reply (a prompt, a message, a task notice):
    it has a turn to take, whatever the list says right now."""
    p = _transcript(entry)
    return bool(p and _reply_and_after(_tail(p))[1])


def new_work_since(entry, since) -> bool:
    """True when work reached the session after `since` (an ISO time): a prompt or a message from another
    session timestamped later, or one still waiting after its last reply."""
    p = _transcript(entry)
    if not p:
        return False
    records = _tail(p)
    if any(is_new_work(r) for r in _reply_and_after(records)[1]):
        return True
    t0 = epoch(since)
    if t0 is None:
        return False
    for r in records:
        t = epoch(r.get("timestamp")) if is_new_work(r) else None
        if t is not None and t > t0:
            return True
    return False


def transcript_size(entry) -> int:
    """The size of the session's transcript in bytes, 0 when there is none."""
    p = _transcript(entry)
    try:
        return p.stat().st_size if p else 0
    except OSError:
        return 0


# ---- pull requests -----------------------------------------------------------------------------
def normalise_pr(raw) -> str | None:
    s = str(raw or "").strip()
    m = _PR.match(s)
    return m.group(1).lstrip("#") if m else None


def _gh_cmd() -> list | None:
    raw = os.environ.get("GNOMONKIT_GH_CMD")
    if raw:
        try:
            cmd = json.loads(raw)
        except ValueError:
            return None
        return [str(c) for c in cmd] if isinstance(cmd, list) and cmd else None
    exe = shutil.which("gh")
    return [exe] if exe else None


def gh(args: list, cwd=None, timeout: float | None = None, priority: bool = False, cache: bool = False) -> tuple:
    """(exit code, stdout, stderr) of `gh ARGS` in `cwd`; (127, "", why) when gh can't run. The call goes through
    the GitHub pace every session on this machine shares (hooks/gk_ghpace.py). It waits for its turn up to the
    wait setting, or up to its own `timeout` when that is shorter, so a hook's short limit is kept; a `priority`
    call (a merge) waits up to the priority wait setting and routine calls yield to it. The wait is apart from
    the time limit gh itself runs under. `cache`: the caller takes an answer from the pace's shared cache (a
    `repo view` is kept for hours: its answer does not change with the work)."""
    cmd = _gh_cmd()
    if not cmd:
        return 127, "", "gh was not found on PATH"
    limit = timeout or GH_TIMEOUT_S
    kw = dict(stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
              timeout=limit, creationflags=NO_WINDOW, cwd=str(cwd) if cwd and os.path.isdir(str(cwd)) else None)
    try:
        try:
            import gk_ghpace as PACE
        except ImportError:                # a copy without the pace: the call goes unpaced
            PACE = None
        if PACE is None:
            r = subprocess.run([*cmd, *args], **kw)
        else:
            own = timeout if timeout and not priority and timeout < PACE.settings()["max_wait"] else None
            r = PACE.run([*cmd, *args], runner=subprocess.run, max_wait=own, priority=priority, cache=cache, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"gh could not run ({e.__class__.__name__})"
    return r.returncode, r.stdout or "", (r.stderr or "").strip()[-400:]


def remember_merged(url: str) -> None:
    """A merge this machine made: the pull request's state is remembered as MERGED, so no pass asks it again."""
    key = _url_key(normalise_pr(url) or "") if str(url or "").startswith("https://") else None
    if key:
        _final_put(key, "MERGED")


def _gh_pr(pr: str, field: str, cwd=None) -> tuple:
    """(value, error): one field of `gh pr view <pr> --json <field>`, run in `cwd` (where a bare number
    means that folder's repository's pull request)."""
    pr = normalise_pr(pr)
    if not pr:
        return None, "not a pull request number or URL"
    # Through the shared pace, never cached, and waiting for its turn no longer than gh's own time limit: a list or
    # a pass that asks it must not stall for minutes on a busy machine (an unanswered state keeps the session).
    rc, out, err = gh(["pr", "view", pr, "--json", field], cwd=cwd, timeout=GH_TIMEOUT_S)
    if rc == 127:
        return None, err
    if rc != 0:
        return None, f"gh pr view exited {rc}" + (f": {err.splitlines()[-1][:200]}" if err else "")
    try:
        value = json.loads(out or "{}").get(field)
    except (ValueError, AttributeError):
        return None, "gh printed something that is not JSON"
    return (value, None) if isinstance(value, str) and value.strip() else (None, f"gh gave no {field}")


# A merged pull request's state, kept on disk so the tick's passes do not ask GitHub for it again on every pass:
# MERGED never changes. CLOSED is not kept: a closed pull request can be reopened (GitHub also closes one whose base
# branch was deleted), and a stale CLOSED would hand merged work to a primary as unfinished.
# The entry is keyed by the pull request's repository and number (https://host/owner/name/pull/N), never by a
# folder: a folder can be cloned again, pointed at another remote or reused, and a wrong MERGED stops a live
# session. A bare number whose folder's repository cannot be told without asking GitHub is not remembered at all.

_REMOTE = re.compile(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([A-Za-z0-9.-]+)(?::\d+)?[:/]+([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)"
                     r"(?:\.git)?/?$")


def _final_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "pr-final.json"


def _pr_url_key(host: str, owner: str, name: str, number) -> str:
    return f"https://{host}/{owner}/{name}/pull/{int(number)}".lower()


def _url_key(url) -> str | None:
    m = re.match(r"https://([A-Za-z0-9.-]+)/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d{1,7})/?$", str(url or ""))
    return _pr_url_key(*m.groups()) if m else None


def _folder_repo(cwd) -> tuple | None:
    """(host, owner, name) of the repository a bare `gh pr view N` in `cwd` answers for, read from the folder's own git
    remotes without asking GitHub; None when it cannot be told for certain. GH_REPO decides when it is set; else the
    remote `gh repo set-default` marked; else the only remote. A missing folder, no repository, several remotes and
    no default, or an address that is not host/owner/name: None."""
    env = os.environ.get("GH_REPO", "").strip()
    if env:
        parts = env.split("/")
        host = os.environ.get("GH_HOST", "").strip() or "github.com"
        if len(parts) == 3 and all(parts):
            return parts[0], parts[1], parts[2]
        return (host, parts[0], parts[1]) if len(parts) == 2 and all(parts) else None
    if cwd is None:
        cwd = os.getcwd()
    if not os.path.isdir(str(cwd)):
        return None
    try:
        r = subprocess.run(["git", "-C", str(cwd), "config", "--get-regexp", r"^remote\..*\.(url|gh-resolved)$"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    urls, resolved = {}, {}
    for line in (r.stdout or "").splitlines():
        k, _, v = line.strip().partition(" ")
        m = re.match(r"remote\.(.+)\.(url|gh-resolved)$", k)
        if m:
            (urls if m.group(2) == "url" else resolved)[m.group(1)] = v.strip()
    if resolved:
        if len(resolved) != 1:
            return None
        remote, which = next(iter(resolved.items()))
        m = _REMOTE.match(urls.get(remote, ""))
        if not m:
            return None
        if which == "base":
            return m.groups()
        parts = which.split("/")
        return (m.group(1), parts[0], parts[1]) if len(parts) == 2 and all(parts) else None
    if len(urls) != 1:
        return None
    m = _REMOTE.match(next(iter(urls.values())))
    return m.groups() if m else None


def _final_key(pr: str, cwd) -> str | None:
    """The memo's key for `pr` (a URL or a bare number asked in `cwd`), or None when its repository is unknown."""
    if pr.startswith("https://"):
        return _url_key(pr)
    repo = _folder_repo(cwd)
    return _pr_url_key(*repo, pr) if repo else None


def _pace_off() -> bool:
    """GNOMONKIT_GH_PACE=off: every GitHub read goes straight to GitHub, nothing remembered (the tests run so)."""
    return os.environ.get("GNOMONKIT_GH_PACE", "").strip().lower() in ("off", "0", "false", "no")


def _final_get(key: str) -> str | None:
    if _pace_off():
        return None
    try:
        ent = json.loads(_final_path().read_text(encoding="utf-8")).get(key)
        state, at = str(ent["state"]), float(ent["at"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    # Kept a few days, not for ever: a repository deleted and created again under its name starts its numbers again.
    return state if state == "MERGED" and 0 < time.time() - at < FINAL_KEEP_S else None


FINAL_KEEP_S = 3 * 86400


def _final_put(key: str, state: str) -> None:
    if _pace_off():
        return
    p = _final_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    with _file_lock(p):                     # read, change, replace as one: a concurrent writer keeps its entry
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        # Entries an older version keyed by folder are dropped, never read: they did not name the repository.
        data = {k: v for k, v in data.items() if str(k).startswith("https://")}
        data[key] = {"state": state, "at": time.time()}
        if len(data) > 5000:                # keep the newest
            data = dict(sorted(data.items(), key=lambda kv: float((kv[1] or {}).get("at") or 0))[-4000:])
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data), encoding="utf-8")
            for i in range(5):              # Windows refuses the replace while a reader has the file open
                try:
                    os.replace(tmp, p)
                    return
                except PermissionError:
                    time.sleep(0.02 * (i + 1))
        except OSError:
            pass
        try:
            tmp.unlink()
        except OSError:
            pass


def _file_lock(path):
    """The shared pace's file lock for a read-modify-write of `path`; a do-nothing context without the pace."""
    try:
        import gk_ghpace as PACE
        return PACE.locked(path)
    except (ImportError, AttributeError):
        import contextlib
        return contextlib.nullcontext()


def pr_state(pr: str, cwd=None) -> tuple:
    """(state, error): state is gh's word (OPEN, MERGED, CLOSED) or None. A merged pull request is answered from
    what an earlier pass learned, without asking GitHub; any other state is asked every time. The memo is keyed by
    repository and number: a bare number whose folder's repository cannot be told locally is always asked, and an
    answer is remembered only when the pull request GitHub answered for is the one the key names."""
    n = normalise_pr(pr)
    if not n:
        return None, "not a pull request number or URL"
    if cwd is not None and not n.startswith("https://") and not os.path.isdir(str(cwd)):
        # gh would answer in another folder, for another repository's pull request with this number: unknown.
        return None, f"its folder {cwd} is gone, so pull request {n} cannot be looked up"
    key = _final_key(n, cwd)
    if key:
        known = _final_get(key)
        if known:
            return known, None
    rc, out, err = gh(["pr", "view", n, "--json", "state,url"], cwd=cwd, timeout=GH_TIMEOUT_S)
    if rc == 127:
        return None, err
    if rc != 0:
        return None, f"gh pr view exited {rc}" + (f": {err.splitlines()[-1][:200]}" if err else "")
    try:
        got = json.loads(out or "{}")
        state, url = got.get("state"), got.get("url")
    except (ValueError, AttributeError):
        return None, "gh printed something that is not JSON"
    if not (isinstance(state, str) and state.strip()):
        return None, "gh gave no state"
    state = state.strip().upper()
    got_key = _url_key(url)
    if key and got_key and _repo_part(got_key) != _repo_part(key):
        # gh answered for another repository's pull request (the host is not compared: an ssh alias names it
        # differently from GitHub's url). Not this one's state: unknown, which keeps the session.
        return None, f"gh answered for {url}, not {key}"
    if state == "MERGED" and key and got_key == key:
        _final_put(key, state)
    return state, None


def _repo_part(key: str) -> str:
    """owner/name/pull/N of a memo key, without the host."""
    return key.split("/", 3)[3] if key.count("/") >= 3 else key


def open_prs_on(branch: str, cwd=None, priority: bool = False) -> tuple:
    """(count, error): how many open pull requests have `branch` as their base, in `cwd`'s repository.
    Deleting a branch closes every open pull request that targets it, so a None count means: keep it.
    `priority`: a read a merge rests on takes the merge's place in the shared GitHub pace (#903)."""
    return _open_prs("--base", branch, cwd, priority)


def open_prs_from(branch: str, cwd=None) -> tuple:
    """(count, error): how many open pull requests have `branch` as their head (the branch is somebody's work in
    progress). A None count means gh could not say: keep it."""
    return _open_prs("--head", branch, cwd)


def _open_prs(flag: str, branch: str, cwd=None, priority: bool = False) -> tuple:
    rc, out, err = gh(["pr", "list", flag, branch, "--state", "open", "--json", "number"], cwd=cwd,
                      timeout=GH_TIMEOUT_S, priority=priority)  # a short wait for its turn; no answer keeps it
    if rc == 127:
        return None, err
    if rc != 0:
        return None, f"gh pr list exited {rc}" + (f": {err.splitlines()[-1][:200]}" if err else "")
    try:
        got = json.loads(out or "null")
    except ValueError:
        return None, "gh printed something that is not JSON"
    return (len(got), None) if isinstance(got, list) else (None, "gh gave no list")


def pr_url(pr: str, cwd=None) -> str | None:
    """The URL of the pull request a number names in `cwd`'s repository (a URL is kept as it is), so a
    later check reads the same pull request from any folder. None when gh can't say."""
    pr = normalise_pr(pr)
    if not pr or pr.startswith("https://"):
        return pr
    url, _err = _gh_pr(pr, "url", cwd)
    return normalise_pr(url) if url and normalise_pr(url) and url.startswith("https://") else None


# ---- finished subs -----------------------------------------------------------------------------
def finished(entry, rec, state: str, check_pr=pr_state) -> tuple:
    """(True, why) when this is a finished sub dispatch may stop, else (False, why not)."""
    if not rec:
        return False, "not started by dispatch"
    if rec.get("role") != SUB:
        return False, "a primary" if rec.get("role") == PRIMARY else "not a sub"
    if not rec.get("bg"):
        return False, "not started with --bg"
    if entry is None:
        return False, "not in the session list"
    if entry.get("kind") != "background":
        return False, "an interactive session"
    if state == "ended":
        return False, "already stopped"
    if state == "busy":
        return False, "busy"
    if state == "waiting" or entry.get("waitingFor"):
        return False, "waiting on the user"
    if state != "idle":
        return False, f"state {state}"
    if pending_input(entry):
        return False, "something reached it after its last reply, so it has a turn to take"
    asked = asks_user(entry)
    if asked:
        return False, "its last message asks the user: " + " ".join(asked.split())[:100]
    if rec.get("done"):
        return True, "reported done and is idle"
    if rec.get("pr"):
        # A URL names its repository; a bare number is read where the sub recorded it.
        st, err = check_pr(rec["pr"], rec.get("pr_dir") or entry.get("cwd") or rec.get("project"))
        if st == "MERGED":
            return True, f"its pull request {rec['pr']} merged"
        return False, (f"its pull request {rec['pr']} is {st.lower()}" if st
                       else f"its pull request's state is unknown ({err})")
    return False, "not reported done"


def pending_subs(store: dict) -> dict:
    """Records that could become a finished sub: subs started with --bg and not stopped by dispatch."""
    return {k: r for k, r in store.items() if r.get("role") == SUB and r.get("bg") and not r.get("stopped")}


# ---- every session dispatch may stop on its own --------------------------------------------------
# The one classifier `stop-finished` (the watch loop, `list`) and `gnomonkit ram --clean` share: ram reads
# `stop-finished --dry-run`, so the two can't disagree. Four kinds, and nothing else is ever stopped:
FINISHED, DONE_BLOCKED, RETIRED, ORPHAN = "finished", "done-blocked", "retired", "orphan"


def stop_candidates(store: dict) -> dict:
    """Records stop_reason could ever say yes to: subs started with --bg and primaries a handoff retired, that
    dispatch has not stopped."""
    out = pending_subs(store)
    out.update({k: r for k, r in store.items() if r.get("role") == PRIMARY and r.get("retired")
                and not r.get("stopped")})
    return out


def _live(entry) -> bool:
    return isinstance(entry, dict) and _state(entry) != "ended"


def _open_in_tab(entry, entries) -> bool:
    """A session the list also shows as a running tab (not a background session) with the same session id."""
    sid = str((entry or {}).get("sessionId") or "")
    return bool(sid) and any(isinstance(x, dict) and str(x.get("sessionId") or "") == sid
                             and x.get("kind") != "background" and _live(x) for x in entries or ())


def owner_prompt_since(entry, since) -> float | None:
    """When the user last typed into the session after `since` (an ISO time), as an epoch, else None. A message
    another session sent it (SendMessage, a peer) is not the user: the retired-primary hook forwards those."""
    p = _transcript(entry)
    t0 = epoch(since)
    if not p or t0 is None:
        return None
    last = None
    for r in _tail(p):
        if isinstance(r, dict) and r.get("type") == "user" and _origin(r) != "peer" and is_prompt(r):
            t = epoch(r.get("timestamp"))
            if t is not None and t > t0 and (last is None or t > last):
                last = t
    return last


def has_replied(entry) -> bool:
    """Whether the session has finished at least one reply: a successor that has, has read its brief."""
    p = _transcript(entry)
    return bool(p and _reply_and_after(_tail(p))[0])


def reports_to(ids: set, name, store: dict, entries) -> list:
    """The running subs whose record still names this session as their parent. A handoff carries a retired
    primary's subs to the successor, so one left here was not moved and still reports to it."""
    out = []
    for k, r in (store or {}).items():
        if not isinstance(r, dict) or r.get("role") != SUB or r.get("done") or r.get("stopped"):
            continue
        pid = str(r.get("parent_id") or "")
        if not ((pid and pid in ids) or (not pid and name and r.get("parent") == name)):
            continue
        e = entry_for(entries, k, r)
        if e is not None and _live(e):
            out.append(r.get("name") or k)
    return out


SUCCESSOR_LEAD_S = 600.0     # a handoff starts the successor this long at most before it marks the old one retired


def _started_epoch(entry) -> float | None:
    v = (entry or {}).get("startedAt")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        return v / 1000.0 if v > 1e11 else float(v)
    return None


def _retired_primary(key, entry, rec, state: str, store: dict, entries, now: float | None = None) -> tuple:
    """A primary a handoff retired but left running (the user had typed into it, or it retired itself mid-turn):
    stopped once its successor holds the state. That is: it is idle with nothing waiting for it, its successor
    runs and has finished a reply (it has read its brief), no running sub still reports to it, and the user has
    not typed into it for orphan_grace_minutes. Messages other sessions sent it after the handoff do not keep it
    running: the retired-primary hook forwards them to the successor."""
    if not rec.get("retired"):
        return None, "a primary"                         # the current primary: never
    if rec.get("client") == "vscode" or entry is None:
        return None, "not in the session list" if entry is None else "a tab"
    if entry.get("kind") != "background" or _open_in_tab(entry, entries):
        return None, "a tab"
    if state == "ended":
        return None, "already stopped"
    if state != "idle" or entry.get("waitingFor"):
        return None, "busy" if state == "busy" else "waiting on the user" if state == "waiting" else f"state {state}"
    if _transcript(entry) is None:
        return None, "retired, but its transcript can't be read, so whether the user still uses it is unknown"
    if pending_input(entry):
        return None, "something reached it after its last reply"
    grace = float(setting("orphan_grace_minutes") or 0) * 60.0
    typed = owner_prompt_since(entry, rec["retired"])
    now = time.time() if now is None else now
    if typed is not None and now - typed < grace:
        return None, (f"the user typed into it {(now - typed) / 60:.0f} min after the handoff (it waits "
                      f"{grace / 60:g} min: orphan_grace_minutes)")
    ids = {str(key), str(entry.get("id") or ""), str(entry.get("sessionId") or "")} - {""}
    succ = [e for e in open_primaries(entries, store, rec.get("project"), exclude=ids) if _live(e)]
    if not succ:
        return None, "retired, but no successor of its project is running"
    # The successor the handoff started: a primary started around or after the retire (the handoff starts it
    # first, then marks this one retired). An older primary that stands in the project does not count.
    t_ret = epoch(rec["retired"])
    succ = [e for e in succ if t_ret is not None and (_started_epoch(e) or 0) >= t_ret - SUCCESSOR_LEAD_S]
    if not succ:                # an older primary that stands in the project never holds this one's state
        return None, "retired, but no primary started for its handoff is running"
    sname = succ[0].get("name") or ""
    waiting = [e.get("name") or "" for e in succ if not has_replied(e)]
    if waiting:
        return None, f"retired, but its successor {waiting[0]} has not finished its first reply yet"
    still = reports_to(ids, rec.get("name"), store, entries)
    if still:
        return None, (f"retired, but {len(still)} running sub{'s' if len(still) != 1 else ''} still report"
                      f"{'' if len(still) != 1 else 's'} to it: {', '.join(still[:3])}")
    return RETIRED, f"retired by a handoff, idle; its successor {sname} runs and has replied, nothing reports to it"


def _parent(rec: dict, store: dict, entries) -> tuple:
    """(the record, the listed entry) of the session that started this one; either may be None."""
    pid, pname = str(rec.get("parent_id") or ""), rec.get("parent")
    prec, pkey = None, None
    if pid:
        if pid in store:
            pkey, prec = pid, store[pid]
        else:
            pkey, prec = next(((k, r) for k, r in store.items() if r.get("sessionId") == pid), (None, None))
    if prec is None and pname:
        named = sorted(((k, r) for k, r in store.items() if r.get("name") == pname),
                       key=lambda kr: str(kr[1].get("started") or ""))
        pkey, prec = named[-1] if named else (None, None)
    e = GR.session_entry(entries, pid) if pid else None
    if e is None and prec is not None:
        e = entry_for(entries, pkey, prec)
    if e is None and pname and not pid:
        e = next((x for x in entries or () if isinstance(x, dict) and x.get("name") == pname and _live(x)), None)
    return prec, e


def parent_gone(rec: dict, store: dict, entries) -> str | None:
    """Why the session that started this sub no longer runs as a primary (retired, stopped or gone), else None.
    None too when the record names no parent: an unknown parent is never taken as gone."""
    if not (rec.get("parent_id") or rec.get("parent")):
        return None
    prec, e = _parent(rec, store, entries)
    who = "the session that started it"
    if not rec.get("parent_id"):
        # By title alone (the same title can exist in another folder): any running session of that title that
        # no handoff retired counts as the parent still running, so a wrong match keeps the sub, never stops it.
        for x in entries or ():
            if isinstance(x, dict) and x.get("name") == rec.get("parent") and _live(x):
                xr = record_for(store, x)[1]
                if not (xr and xr.get("retired")):
                    return None
    if prec and prec.get("retired"):
        return who + " was retired by a handoff"
    if _live(e):
        return None
    if prec and prec.get("stopped"):
        return who + " was stopped"
    return who + " is no longer running"


def last_active(entry) -> float | None:
    """When the session last did anything, as an epoch: its transcript's last write. None when there is no
    transcript to read, and then nobody can say how long it has been quiet."""
    p = _transcript(entry)
    try:
        return p.stat().st_mtime if p else None
    except OSError:
        return None


def stop_reason(key, entry, rec, state: str, store: dict, entries, check_pr=pr_state,
                now: float | None = None) -> tuple:
    """(kind, why) when dispatch may stop this session on its own, else (None, why not). kind is one of
    FINISHED: a sub that reported done (or whose pull request merged), idle, asking nothing (finished());
    DONE_BLOCKED: a sub that reported done and then stopped on a prompt, nothing new since it reported;
    RETIRED: a primary a handoff retired but left running, once its successor holds the state (_retired_primary);
    ORPHAN: an idle sub that never reported done, whose parent is retired or gone, quiet for
            orphan_grace_minutes; its unfinished work is handed to the project's primary when it stops.
    Never a working session, the current primary, a tab, or a session dispatch didn't start."""
    if rec and rec.get("role") == PRIMARY:
        return _retired_primary(key, entry, rec, state, store, entries)
    ok, why = finished(entry, rec, state, check_pr=check_pr)
    if ok:
        return FINISHED, why
    if why == "waiting on the user" and rec.get("done") and state == "waiting":
        if new_work_since(entry, rec["done"]):
            return None, "waiting on the user, and something reached it after it reported done"
        what = entry.get("waitingFor") or "a prompt"
        return DONE_BLOCKED, f"reported done, then stopped on {what} with nothing new since"
    if rec and not rec.get("done") and (why == "not reported done" or why.startswith("its pull request")):
        gone = parent_gone(rec, store, entries)
        if not gone:
            return None, why
        grace = setting("orphan_grace_minutes")
        t = last_active(entry)
        now = time.time() if now is None else now
        if t is None:
            return None, f"{why}; {gone}, but its transcript can't be read, so how long it has been quiet is unknown"
        if now - t < grace * 60:
            return None, f"{why}; {gone}, but it was active in the last {grace:g} minutes"
        return ORPHAN, f"idle, {why}, and {gone}; quiet for over {grace:g} minutes"
    return None, why


# ---- grouping ----------------------------------------------------------------------------------
def project_label(cwd: str, rec=None, cache: dict | None = None) -> str:
    """What a session is grouped under: the main repository's name of the recorded project, else of its
    folder (a linked worktree groups with its repository), else the folder's name."""
    cwd = str((rec or {}).get("project") or cwd or "")
    if cache is not None and cwd in cache:
        return cache[cwd]
    label = os.path.basename(os.path.normpath(cwd)) if cwd else ""
    if cwd and os.path.isdir(cwd):
        ident = N.git_identity(cwd)
        if ident:
            label = ident["main"]
    if cache is not None:
        cache[cwd] = label
    return label


def arrange(rows: list, key) -> list:
    """Rows grouped by row["project"]: the group with the most urgent row (by `key`) first; inside a group,
    the primary, then sessions without a role, then subs, each sub straight under its parent (by title).
    Sets row["depth"] (0, or how far a sub sits under its parent)."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(str(r.get("project") or "").casefold(), []).append(r)
    order = sorted(groups.items(), key=lambda kv: (min(key(r) for r in kv[1]), kv[0]))
    out: list = []
    for _, g in order:
        out += _tree(g, key)
    return out


def _tree(rows: list, key) -> list:
    names = {r.get("name") for r in rows if r.get("name")}
    kids: dict = {}
    top = []
    for r in rows:
        p = r.get("parent")
        if r.get("role") == SUB and p and p in names and p != r.get("name"):
            kids.setdefault(p, []).append(r)
        else:
            top.append(r)
    rank = {PRIMARY: 0, SUB: 2}
    top.sort(key=lambda r: (rank.get(r.get("role"), 1), key(r)))
    out, seen = [], set()

    def walk(r, depth):
        if id(r) in seen:
            return
        seen.add(id(r))
        r["depth"] = depth
        out.append(r)
        for k in sorted(kids.get(r.get("name"), ()), key=key):
            walk(k, depth + 1)

    for r in top:
        walk(r, 1 if r.get("role") == SUB else 0)
    for r in rows:                          # a parent loop: still listed, once
        walk(r, 1)
    return out
