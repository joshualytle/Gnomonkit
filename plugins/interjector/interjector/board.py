"""Session board: every open Claude Code session on one local page, the ones waiting on you first.

Polls `claude agents --json --all` (the supported way to read session state from outside Claude Code)
and adds what git says about each session's cwd: repo, branch, whether it is a linked worktree, and
how many files are dirty. Writes one self-contained HTML file; `--watch N` rewrites it every N seconds
and the page reloads itself on the same beat. No server, nothing leaves the machine.

Last activity is the newest of: the Interjector's own event log for that session (its mtime only;
nothing in it is read) and, while watching, the moment the session's status last changed. Without
either, the page shows when the session started.

Sessions are grouped by project (a linked worktree with its repository), the group with the most
urgent session first; inside a group the primary comes first and each sub sits under its parent
(roles.arrange, from session-dispatch's roles.json). Empty sessions (an IDE tab with no prompt yet)
and finished, stopped subs are left out behind a one-line count; `--all` shows them.

Structure borrowed from pieteradejong/claude-session-monitor (MIT): stdlib only, polling, sessions
waiting on the user sorted to the top.
"""
from __future__ import annotations

import html
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402
import ij_naming as N  # noqa: E402
import ij_store as S  # noqa: E402

# A hook's children must never open a console window on Windows (a detached parent has none to share).
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

CLAUDE_TIMEOUT_S = 20
GIT_TIMEOUT_S = 5
# Sort order: what needs you first, then what is working, then what is resting, then what has ended.
RANK = {"waiting": 0, "busy": 1, "idle": 2, "ended": 3}
LABEL = {"waiting": "Needs you", "busy": "Busy", "idle": "Idle", "ended": "Ended"}


def default_out() -> Path:
    return S.home() / "board.html"


def _claude_cmd() -> list[str] | None:
    """GNOMONKIT_CLAUDE_CMD (a JSON list) overrides the executable, for tests and odd installs; then claude on
    PATH, then the VS Code extension's own binary."""
    return GR.claude_command()


def fetch_agents() -> tuple[list[dict], str | None]:
    """(entries, error). Never raises: a missing or broken CLI is an error string, not a crash."""
    cmd = _claude_cmd()
    if not cmd:
        return [], GR.CLAUDE_MISSING
    try:
        r = subprocess.run([*cmd, "agents", "--json", "--all"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=CLAUDE_TIMEOUT_S,
                           creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return [], f"claude agents did not answer within {CLAUDE_TIMEOUT_S} s"
    except OSError as e:
        return [], f"claude agents could not start ({e.__class__.__name__})"
    if r.returncode != 0:
        return [], f"claude agents exited {r.returncode}"
    try:
        data = json.loads(r.stdout or "[]")
    except ValueError:
        return [], "claude agents printed something that is not JSON"
    if not isinstance(data, list):
        return [], "claude agents did not print a JSON array"
    return [d for d in data if isinstance(d, dict)], None


def fetch_all() -> tuple[list[dict], str | None]:
    """Claude Code's sessions plus those of any extra backend switched on (interjector/backends.py), for the
    views (`list`, the board). Actions keep using fetch_agents: they only act on Claude Code sessions."""
    entries, error = fetch_agents()
    from interjector import backends as BK
    extra, extra_error = BK.extra_entries()
    return entries + extra, error or extra_error


def git_info(cwd: str) -> dict:
    """Repo label, branch, worktree flag and dirty-file count for one cwd. Empty values outside git."""
    out = {"repo": None, "branch": None, "worktree": False, "dirty": None, "git": False}
    if not cwd or not os.path.isdir(cwd):
        out["repo"] = os.path.basename(os.path.normpath(cwd)) if cwd else None
        return out
    ident = N.git_identity(cwd)
    out["repo"] = N.repo_label(cwd, ident)
    if not ident:
        return out
    out.update(git=True, worktree=ident["worktree"], branch=ident["branch"], main=ident["main"])
    try:
        r = subprocess.run(["git", "-C", cwd, "status", "--porcelain=v2", "--branch", "--untracked-files=normal"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=GIT_TIMEOUT_S, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return out
    if r.returncode == 0:
        lines = r.stdout.splitlines()
        out["dirty"] = sum(1 for ln in lines if ln and not ln.startswith("#"))
        for ln in lines:
            if ln.startswith("# branch.head ") and not out["branch"]:
                head = ln[len("# branch.head "):].strip()
                out["branch"] = None if head == "(detached)" else head
    return out


def _state(entry: dict) -> str:
    status = entry.get("status")
    if status == "waiting" or entry.get("state") == "blocked":
        return "waiting"
    if status in ("busy", "idle"):
        return status
    if entry.get("state") == "working":
        return "busy"
    return "ended"                       # no live process: a finished, failed or stopped background session


FINISHED_STATES = {"done", "failed", "stopped", "killed", "error", "cancelled", "canceled", "completed", "exited"}


def entry_state(entry: dict) -> str:
    """The state of a listing entry from another machine, where no pid can be checked: a background session
    with no live status, or one in a finished state, has ended."""
    if entry.get("kind") == "background" and (
            not (entry.get("status") or entry.get("pid"))
            or str(entry.get("state") or "").lower() in FINISHED_STATES):
        return "ended"
    return _state(entry)


HOSTS_TTL_S = 45.0
_hosts_cache: dict = {"at": 0.0, "blocks": None}


def host_blocks(now: float, only=None) -> list:
    """Each configured host's sessions (hosts.gather), kept for HOSTS_TTL_S so a watching board does not run
    ssh on every poll. [] when no hosts are set."""
    from interjector import hosts as H
    if only is None and _hosts_cache["blocks"] is not None and now - _hosts_cache["at"] < HOSTS_TTL_S:
        return _hosts_cache["blocks"]
    try:
        blocks = H.gather(only)
    except LookupError:
        blocks = []
    if only is None:
        _hosts_cache.update(at=now, blocks=blocks)
    return blocks


def remote_rows(block: dict, include_all: bool = False) -> list:
    """Board rows for one host's entries; ended ones left out unless include_all."""
    from interjector import roles as R
    rows = []
    for e in block.get("entries") or ():
        st = entry_state(e)
        if st == "ended" and not include_all:
            continue
        name = e.get("name")
        rows.append({"key": f"{block['host']}:{_key(e)}", "name": name, "kind": e.get("kind"), "state": st,
                     "jobState": e.get("state"), "waitingFor": e.get("waitingFor"), "id": e.get("id"),
                     "sessionId": e.get("sessionId"), "cwd": str(e.get("cwd") or ""),
                     "role": R.role_of(e, None), "parent": R.sub_parent_label(name) or None, "empty": False,
                     "host": block["host"]})
    return sorted(rows, key=lambda r: (RANK[r["state"]], str(r.get("name") or "")))


def _key(entry: dict) -> str:
    return str(entry.get("sessionId") or entry.get("id") or entry.get("pid") or entry.get("cwd") or "")


def _event_mtime(sid: str | None) -> float | None:
    if not sid:
        return None
    try:
        return (S.home() / S._sid(sid) / "events.jsonl").stat().st_mtime
    except OSError:
        return None


def collect(since: dict | None = None, now: float | None = None, include_all: bool = False,
            hosts: bool = True, queue: bool = True, queue_cache=None) -> dict:
    """One poll: the board's data. `since` (key -> [state, first seen in it]) carries status changes
    from poll to poll while watching; pass the same dict each time. Sessions are grouped by project, each
    project's primary first and its subs under their parent (roles.arrange). Empty sessions and finished,
    stopped subs are left out and counted in "hidden", unless `include_all`. With `queue`, the owner queue
    (steps only a person can take) and the open work items of the sessions' repositories are added, and each
    session lists the owner steps it is blocked on. `queue_cache` (an ownerq.CachedQueue, given by the
    board server) answers the queue from its last copy instead of looking it up, and adds `loading` and
    `queue_error`."""
    from interjector import roles as R
    now = time.time() if now is None else now
    entries, error = fetch_all()
    cwds = sorted({str(e.get("cwd") or "") for e in entries})
    with ThreadPoolExecutor(max_workers=min(8, len(cwds) or 1)) as pool:
        gits = dict(zip(cwds, pool.map(git_info, cwds)))
    store = R.load()
    projects = {c: g.get("main") or (os.path.basename(os.path.normpath(c)) if c else "") for c, g in gits.items()}
    hidden = {"empty": 0, "archived": 0}
    rows = []
    for e in entries:
        cwd = str(e.get("cwd") or "")
        st = _state(e)
        _, rec = R.record_for(store, e)
        blank = R.is_empty(e, st)
        if not include_all and (blank or R.is_archived(rec, st)):
            hidden["empty" if blank else "archived"] += 1
            continue
        key = _key(e)
        changed = None
        if since is not None:
            prev = since.get(key)
            if not prev or prev[0] != st:
                since[key] = [st, now]
            changed = since[key][1] if prev else None     # first sight is not a change
        started = e.get("startedAt") / 1000 if isinstance(e.get("startedAt"), (int, float)) else None
        stamps = [t for t in (_event_mtime(e.get("sessionId")), changed) if t]
        rows.append({
            "key": key, "name": e.get("name"), "kind": e.get("kind"), "state": st,
            "status": e.get("status"), "jobState": e.get("state"), "waitingFor": e.get("waitingFor"),
            "pid": e.get("pid"), "sessionId": e.get("sessionId"), "id": e.get("id"), "cwd": cwd,
            "startedAt": started, "lastActivity": max(stamps) if stamps else None,
            "stateSince": since[key][1] if since is not None and key in since else None,
            **gits.get(cwd, {}),
            "role": R.role_of(e, rec), "parent": (rec or {}).get("parent"), "empty": blank,
            "turnEnded": R.turn_ended(e, rec),
            "project": R.project_label(cwd, rec, projects),
        })
    if since is not None:
        for gone in set(since) - {r["key"] for r in rows}:
            del since[gone]
    rows = R.arrange(rows, key=lambda r: (RANK[r["state"]],
                                          (r["stateSince"] or r["lastActivity"] or r["startedAt"] or now)
                                          if r["state"] == "waiting" else -(r["lastActivity"] or r["startedAt"] or 0)))
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in RANK}
    others = []
    for block in (host_blocks(now) if hosts else ()):
        rrows = remote_rows(block, include_all)
        for r in rrows:
            counts[r["state"]] += 1
        others.append({"host": block["host"], "error": block["error"], "sessions": rrows,
                       "revive_summary": block.get("revive_summary") or "", "revived": block.get("revived") or [],
                       "revive_error": block.get("revive_error")})
    q = {"owner": [], "work": []}
    if queue:
        from interjector import ownerq as Q
        q = queue_cache.get(cwds) if queue_cache is not None else Q.fetch(cwds, with_work=True)
        Q.attach(rows, q["owner"], id_key="sessionId")
    board = {"generated": now, "error": error, "counts": counts, "sessions": rows, "hidden": hidden,
             "hosts": others, "owner_queue": q["owner"], "open_work": q["work"]}
    if queue_cache is not None:
        board["loading"] = bool(q.get("loading"))
        board["queue_error"] = q.get("error")
    return board


def _ago(t: float | None, now: float) -> str:
    if not t:
        return ""
    s = max(0, int(now - t))
    if s < 60:
        return f"{s} s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min ago"
    return f"{s // 86400} d ago"


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
{refresh}<title>Session Board</title>
<meta name="description" content="Open Claude Code sessions: which need you, which are working, which are idle.">
<style>
:root {{
  --bg: #fbfaf7; --fg: #1d1d1b; --muted: #66645e; --line: #e2dfd7; --card: #ffffff;
  --accent: #0f766e; --accent-fg: #ffffff; --chip: #f1efe9; --warn: #9a3412;
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    --bg: #161614; --fg: #ecebe6; --muted: #a3a19a; --line: #2e2d29; --card: #1e1e1b;
    --accent: #2dd4bf; --accent-fg: #0b1f1d; --chip: #2a2925; --warn: #fdba74;
  }}
}}
:root[data-theme="dark"] {{
  --bg: #161614; --fg: #ecebe6; --muted: #a3a19a; --line: #2e2d29; --card: #1e1e1b;
  --accent: #2dd4bf; --accent-fg: #0b1f1d; --chip: #2a2925; --warn: #fdba74;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--fg); font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main, header {{ max-width: 760px; margin: 0 auto; padding: 0 16px; }}
header {{ padding-top: 24px; }}
h1 {{ font-size: 1.5rem; line-height: 1.25; margin: 0 0 4px; }}
.meta {{ color: var(--muted); margin: 0 0 16px; font-size: .9rem; }}
.meta.warn {{ color: var(--warn); }}
section {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; margin: 0 0 12px; }}
section.waiting {{ border-color: var(--warn); border-width: 2px; }}
section.ended {{ opacity: .7; }}
.top {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; justify-content: space-between; }}
.title {{ font-weight: 600; overflow-wrap: anywhere; }}
.chip {{ display: inline-block; font-size: .8rem; padding: 2px 10px; border-radius: 999px; background: var(--chip); white-space: nowrap; }}
.chip.waiting {{ background: var(--warn); color: var(--card); font-weight: 600; }}
.chip.busy {{ background: var(--accent); color: var(--accent-fg); }}
.why {{ color: var(--warn); font-weight: 600; margin-top: 4px; }}
.facts {{ color: var(--muted); font-size: .9rem; margin-top: 4px; overflow-wrap: anywhere; }}
.facts b {{ color: var(--fg); font-weight: 500; }}
.path {{ font: .8rem/1.4 ui-monospace, Consolas, monospace; color: var(--muted); overflow-wrap: anywhere; margin-top: 2px; }}
.empty {{ color: var(--muted); }}
h2.group {{ font-size: 1rem; margin: 20px 0 8px; color: var(--muted); font-weight: 600; }}
section.d1 {{ margin-left: 24px; }}
section.d2 {{ margin-left: 48px; }}
.chip.role {{ background: transparent; border: 1px solid var(--line); }}
section.owner {{ border-color: var(--warn); border-width: 2px; }}
section.owner pre {{ margin: 6px 0 0; padding: 8px 10px; background: var(--chip); border-radius: 6px; overflow-x: auto; font: .85rem/1.4 ui-monospace, Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }}
ul.work {{ margin: 0; padding-left: 20px; }}
.acts {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }}
button {{ font: inherit; font-size: .85rem; padding: 4px 12px; border-radius: 6px; border: 1px solid var(--line); background: var(--chip); color: var(--fg); cursor: pointer; }}
button.go {{ background: var(--accent); color: var(--accent-fg); border-color: var(--accent); }}
form.new {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 12px 16px; margin: 0 0 12px; display: grid; gap: 8px; }}
form.new input, form.new select, form.new textarea, .acts input {{ font: inherit; padding: 4px 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--fg); max-width: 100%; }}
#note {{ position: sticky; bottom: 0; background: var(--card); border-top: 1px solid var(--line); padding: 8px 16px; white-space: pre-wrap; overflow-wrap: anywhere; font: .85rem/1.4 ui-monospace, Consolas, monospace; }}
ul.work li {{ overflow-wrap: anywhere; }}
</style></head><body>
<header>
  <h1>{headline}</h1>
  <p class="meta">{summary}</p>
  {error}
</header>
<main>
{cards}
</main>
{live}</body></html>
"""


def _session_buttons(r: dict) -> str:
    """The live page's buttons for one session: Message, Attach (shows the command and link), Stop, Archive.
    Stop and Archive are offered to a dispatch-started sub only (a primary or the user's own is theirs)."""
    e = html.escape
    sid = str(r.get("id") or r.get("sessionId") or "")
    if not sid or r.get("host"):
        return ""
    a = f' data-id="{e(sid)}"'
    link = str(r.get("sessionId") or "")
    app = f"https://claude.ai/code/{link}" if link.startswith("session_") else ""
    btns = [f'<button data-act="message"{a}>Message</button>',
            f'<button data-act="attach"{a} data-app="{e(app)}">Attach</button>']
    if r.get("role") == "sub":
        if r["state"] != "ended":
            btns.append(f'<button data-act="stop"{a}>Stop</button>')
        else:
            btns.append(f'<button data-act="archive"{a}>Archive</button>')
    return f'<div class="acts">{"".join(btns)}</div>'


def _card(r: dict, now: float, live: bool = False) -> str:
    e = html.escape
    title = r.get("name") or r.get("repo") or r.get("cwd") or "session"
    chip = LABEL[r["state"]] + (" · background" if r.get("kind") == "background" else "")
    since = r.get("stateSince")
    why = ""
    if r["state"] == "waiting":
        what = r.get("waitingFor") or "something from you"
        why = f'<div class="why">Waiting for: {e(str(what))}{" · " + e(_ago(since, now)) if since else ""}</div>'
    facts = []
    if r.get("repo"):
        facts.append(f"<b>{e(str(r['repo']))}</b>")
    if r.get("git"):
        facts.append(f"branch <b>{e(str(r.get('branch') or 'detached'))}</b>")
        facts.append("worktree" if r.get("worktree") else "main checkout")
        if r.get("dirty") is not None:
            facts.append("clean" if r["dirty"] == 0 else f"{r['dirty']} dirty")
    elif r.get("cwd"):
        facts.append("not a git repo")
    if r.get("lastActivity"):
        facts.append(f"last activity {e(_ago(r['lastActivity'], now))}")
    elif r.get("startedAt"):
        facts.append(f"started {e(_ago(r['startedAt'], now))}")
    if r.get("owner_items"):
        facts.append("needs you for <b>" + ", ".join(e(str(x)) for x in r["owner_items"]) + "</b>")
    if r.get("jobState") and r["state"] == "ended":
        facts.append(e(str(r["jobState"])))
    role = r.get("role")
    if role:
        parent = r.get("parent")
        role_chip = f'<span class="chip role">{e(role + (" of " + str(parent) if role == "sub" and parent else ""))}</span> '
    else:
        role_chip = ""
    if r.get("empty"):
        facts.append("empty (no prompt yet)")
    depth = min(2, int(r.get("depth") or 0))
    return (f'<section class="{r["state"]}{" d" + str(depth) if depth else ""}"><div class="top">'
            f'<span class="title">{e(str(title))}</span>'
            f'<span>{role_chip}<span class="chip {r["state"]}">{e(chip)}</span></span></div>{why}'
            f'<div class="facts">{" · ".join(facts)}</div>'
            f'<div class="path">{e(r.get("cwd") or "")}</div>{_session_buttons(r) if live else ""}</section>')


def _host_section(h: dict, now: float) -> str:
    e = html.escape
    out = [f'<h2 class="group">On {e(h["host"])}</h2>']
    if h.get("error"):
        out.append(f'<p class="meta warn">Could not read sessions on {e(h["host"])}: {e(str(h["error"]))}</p>')
    elif not h["sessions"]:
        out.append('<p class="empty">No open sessions.</p>')
    out += [_card(r, now) for r in h["sessions"]]
    if h.get("revive_summary") and h.get("revived"):
        lost = [r for r in h["revived"] if r.get("action") in ("error", "refused")]
        out.append(f'<p class="meta">After the restart: {e(h["revive_summary"])}</p>')
        out += [f'<p class="meta warn">Not revived: {e(str(r.get("name") or r.get("id")))}: '
                f'{e(str(r.get("reason") or r.get("action")))}</p>' for r in lost]
    if h.get("revive_error"):
        out.append(f'<p class="meta warn">{e(str(h["revive_error"]))}</p>')
    return "\n".join(out)


def _owner_cards(items: list, live: bool = False) -> str:
    """The owner queue, the most-blocked step first: what it is, who asked, the exact command."""
    e = html.escape
    out = []
    for it in items:
        sessions = ", ".join(it.get("sessions") or []) or "a session"
        n = int(it.get("blocked") or 1)
        cmd = f'<pre>{e(str(it["command"]))}</pre>' if it.get("command") else ""
        detail = f'<div class="facts">{e(str(it["detail"]))}</div>' if it.get("detail") else ""
        url = it.get("url") or ""
        ref = f'<a href="{e(url)}">{e(str(it.get("ref") or ""))}</a>' if url.startswith("https://") \
            else e(str(it.get("ref") or ""))
        out.append(f'<section class="owner"><div class="top"><span class="title">{e(str(it.get("title") or ""))}</span>'
                   f'<span class="chip waiting">{n} session{"s" if n != 1 else ""} blocked</span></div>{detail}{cmd}'
                   f'<div class="facts">{ref} · asked by {e(sessions)}'
                   f'{" · last " + e(str(it["last_asked_age"])) + " ago" if it.get("last_asked_age") else ""}</div>'
                   f'<div class="facts">clear it: <code>dispatch.py needs-owner done {e(str(it.get("ref") or ""))}</code></div>'
                   + (f'<div class="acts"><button class="go" data-act="done" data-ref="{e(str(it.get("ref") or ""))}">Done</button>'
                      f'<button data-act="copy" data-text="{e(str(it.get("command") or ""))}">Copy command</button></div>'
                      if live else "") + "</section>")
    return "\n".join(out)


def _work_list(items: list) -> str:
    """Open work items, grouped by repository."""
    e = html.escape
    by_repo: dict = {}
    for it in items:
        by_repo.setdefault(str(it.get("repo") or ""), []).append(it)
    out = []
    for repo, rows in sorted(by_repo.items()):
        lis = "".join(f'<li>#{e(str(r.get("number")))} <b>{e(str(r.get("state") or ""))}</b> '
                      f'{e(str(r.get("title") or ""))}{" (stale)" if r.get("stale") else ""}</li>' for r in rows)
        out.append(f'<h2 class="group">{e(repo)}: {len(rows)} open work item{"s" if len(rows) != 1 else ""}</h2>'
                   f'<ul class="work">{lis}</ul>')
    return "\n".join(out)


def render(board: dict, refresh: int | None = None, live: str | None = None) -> str:
    """The page. `live` is the board server's token: the page then carries the action buttons and the small
    script that posts them back to the server that sent it. Without it the page has no script at all."""
    now = board["generated"]
    c = board["counts"]
    rows = board["sessions"]
    n_wait = c.get("waiting", 0)
    owner = board.get("owner_queue") or []
    n_owner = len(owner)
    headline = (f"{n_wait} session{'s' if n_wait != 1 else ''} need{'s' if n_wait == 1 else ''} you"
                if n_wait else "Nothing is waiting on you")
    others = board.get("hosts") or []
    n_open = len(rows) + sum(1 for h in others for r in h["sessions"] if r["state"] != "ended")
    if n_owner:
        headline += f" · {n_owner} step{'s' if n_owner != 1 else ''} only you can take"
    parts = [f"{n_open} open", f"{c.get('busy', 0)} busy", f"{c.get('idle', 0)} idle"]
    if c.get("ended"):
        parts.append(f"{c['ended']} ended")
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    summary = " · ".join(parts) + f" · as of {stamp}" + (f" · refreshes every {refresh} s" if refresh else "")
    error = f'<p class="meta warn">Could not read sessions: {html.escape(board["error"])}</p>' if board.get("error") else ""
    n_empty = (board.get("hidden") or {}).get("empty", 0)
    if n_empty:
        error += (f'<p class="meta">{n_empty} empty tab{"s" if n_empty != 1 else ""}: close them in your IDE '
                  "(<code>board --all</code> shows them)</p>")
    out, group = [], None
    multi = len({str(r.get("project") or "") for r in rows}) > 1
    for r in rows:
        g = str(r.get("project") or "")
        if multi and g != group:
            out.append(f'<h2 class="group">{html.escape(g or "no folder")}</h2>')
            group = g
        out.append(_card(r, now, bool(live)))
    for h in others:
        out.append(_host_section(h, now))
    cards = "\n".join(out) or '<p class="empty">No open sessions.</p>'
    if owner:
        cards = '<h2 class="group">Needs you</h2>\n' + _owner_cards(owner, bool(live)) + '\n<h2 class="group">Sessions</h2>\n' + cards
    if live:
        cards = NEW_FORM + cards
    if board.get("open_work"):
        cards += "\n" + _work_list(board["open_work"])
    meta = f'<meta http-equiv="refresh" content="{int(refresh)}">\n' if refresh else ""
    return PAGE.format(refresh=meta, headline=html.escape(headline), summary=html.escape(summary),
                       error=error, cards=cards,
                       live=LIVE_TAIL.replace("__TOKEN__", html.escape(live, quote=True)) if live else "")


NEW_FORM = """<form class="new" id="newform"><b>New session</b>
<input name="project" placeholder="project (folder name or path)" required>
<select name="role"><option value="sub">sub</option><option value="primary">primary</option></select>
<input name="task" placeholder="task (a few words)">
<input name="work" placeholder="work item (number, owner/name#N or URL)">
<input name="host" placeholder="host (optional)">
<div class="acts"><button class="go" type="submit">Start</button></div></form>
"""

# Only on a page the board server sends: posts each button to /api/<action> with the token in a header.
LIVE_TAIL = """<div id="note" hidden></div>
<script>
(function () {
  var T = "__TOKEN__", note = document.getElementById("note");
  function say(t) { note.hidden = false; note.textContent = t; }
  function post(act, body) {
    return fetch("/api/" + act, {method: "POST", headers: {"Content-Type": "application/json", "X-Board-Token": T},
      body: JSON.stringify(body)}).then(function (r) { return r.json(); }).then(function (j) {
      say((j.ok ? "done: " : "failed: ") + (j.output || j.error || "")); return j; })
      .catch(function (x) { say("failed: " + x); });
  }
  document.getElementById("newform").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var o = {}; new FormData(ev.target).forEach(function (v, k) { if (v) o[k] = v; });
    post("spawn", o);
  });
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("button[data-act]"); if (!b) return;
    var a = b.dataset.act;
    if (a === "copy") { (navigator.clipboard ? navigator.clipboard.writeText(b.dataset.text) : Promise.reject()).then(
      function () { say("copied"); }, function () { say(b.dataset.text); }); }
    else if (a === "attach") { say("claude attach " + b.dataset.id + (b.dataset.app ? "\\nor open " + b.dataset.app : "")); }
    else if (a === "message") { var t = window.prompt("Message to send"); if (t) post("message", {session: b.dataset.id, text: t}); }
    else if (a === "done") { post("done", {ref: b.dataset.ref}); }
    else { post(a, {id: b.dataset.id}); }
  });
})();
</script>
"""


def write_page(text: str, out: Path) -> Path:
    """Atomic replace, so a browser reloading mid-write never shows half a page."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), prefix=".board-", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    for attempt in range(6):
        try:
            os.replace(tmp, out)
            return out
        except PermissionError:                     # Windows: a reader has the file open for a moment
            if attempt == 5:
                os.unlink(tmp)
                raise
            time.sleep(0.05 * (attempt + 1))
    return out


def run(out: Path | None = None, watch: float | None = None, as_json: bool = False,
        max_polls: int | None = None, include_all: bool = False) -> int:
    out = Path(out) if out else default_out()
    since: dict = {}
    polls = 0
    while True:
        board = collect(since if watch else None, include_all=include_all)
        if as_json:
            sys.stdout.write(json.dumps(board, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        else:
            write_page(render(board, refresh=max(1, int(round(watch))) if watch else None), out)
            if polls == 0:
                print(f"board: {out}")
            if board["error"]:
                print(f"board: {board['error']}", file=sys.stderr)
        polls += 1
        if not watch or (max_polls is not None and polls >= max_polls):
            return 0
        time.sleep(watch)
