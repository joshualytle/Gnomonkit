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


def fetch_agents(timeout: float = CLAUDE_TIMEOUT_S) -> tuple[list[dict], str | None]:
    """(entries, error). Never raises: a missing or broken CLI is an error string, not a crash. A caller with
    a deadline of its own (a hook) passes a shorter `timeout`; every other caller keeps the default."""
    cmd = _claude_cmd()
    if not cmd:
        return [], GR.CLAUDE_MISSING
    try:
        r = subprocess.run([*cmd, "agents", "--json", "--all"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return [], f"claude agents did not answer within {timeout:g} s"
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
    # A last state that says the session finished wins over a status the list kept: a stopped or failed
    # session is not running, whatever a stale status field still says.
    # ("done" is not here: a session that ended its turn reads done and idles with a live process.)
    if str(entry.get("state") or "").lower() in DEAD_STATES:
        return "ended"
    if status == "waiting" or entry.get("state") == "blocked":
        return "waiting"
    if status in ("busy", "idle"):
        return status
    if entry.get("state") == "working":
        return "busy"
    return "ended"                       # no live process: a finished, failed or stopped background session


DEAD_STATES = {"failed", "stopped", "killed", "error", "cancelled", "canceled", "exited"}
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
AUDIT_TAIL_BYTES = 512 * 1024      # the usage audit log is read from its tail only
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


def session_link(entry: dict) -> str | None:
    """The session's web URL (claude.ai/code), so an app's "Open session" opens that exact session: the session
    list's own URL when it gives one, else the one its session id makes; None for a session with neither."""
    for k in ("url", "webUrl", "remoteUrl"):
        v = entry.get(k)
        if isinstance(v, str) and v.startswith("https://claude.ai/"):
            return v
    sid = str(entry.get("sessionId") or "")
    return f"https://claude.ai/code/{sid}" if sid.startswith("session_") else None


def _add_answers(board: dict, rows: list) -> None:
    """The owner's answers, per record and per session (interjector/answers.py), and on each owner-queue item the
    state of the newest answer to it. Never an answer's text."""
    from interjector import answers as A
    view = A.board_view()
    board["answers"], board["answers_errors"] = view["answers"], view["errors"]
    for r in rows:
        ids = {str(r.get("sessionId") or ""), str(r.get("id") or "")} - {""}
        r["answers"] = A.counts([a for a in view["answers"] if a["session"] in ids])
    newest = A.newest_by_item(view["answers"])
    keep, answered = [], []
    for item in board.get("owner_queue") or []:
        item["answer"] = newest.get(item.get("ref"))
        (answered if item["answer"] in A.DONE else keep).append(item)
    if isinstance(board.get("owner_queue"), list):
        board["owner_queue"], board["owner_answered"] = keep, answered


def _event_mtime(sid: str | None) -> float | None:
    if not sid:
        return None
    try:
        return (S.home() / S._sid(sid) / "events.jsonl").stat().st_mtime
    except OSError:
        return None


def collect(since: dict | None = None, now: float | None = None, include_all: bool = False,
            hosts: bool = True, queue: bool = True, queue_cache=None, plans_cache=None, repos_cache=None) -> dict:
    """One poll: the board's data. `since` (key -> [state, first seen in it]) carries status changes
    from poll to poll while watching; pass the same dict each time. Sessions are grouped by project, each
    project's primary first and its subs under their parent (roles.arrange). Empty sessions and finished,
    stopped subs are left out and counted in "hidden", unless `include_all`. With `queue`, the owner queue
    (steps only a person can take) and the open work items of the sessions' repositories are added, and each
    session lists the owner steps it is blocked on. `queue_cache` (an ownerq.CachedQueue, given by the
    board server) answers the queue from its last copy instead of looking it up, and adds `loading` and
    `queue_error`. With `queue`, core's roadmap and week JSON (docs/ROADMAP.md) are added as `roadmap` and
    `week` (None when they cannot be read); `plans_cache` (an ownerq.CachedPlans) answers them from its last
    copy, and without one they are read alongside the owner queue."""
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
            "link": session_link(e),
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
    plans = {"roadmap": None, "week": None}
    if queue:
        from interjector import ownerq as Q
        if queue_cache is not None:
            q = queue_cache.get(cwds)
            if plans_cache is not None:
                plans = plans_cache.get()
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pf = pool.submit(Q.fetch_plans)
                q = Q.fetch(cwds, with_work=True)
                plans = pf.result()
    owner_live, owner_stale = q["owner"], []
    if queue:
        from interjector import ownerstale as OS
        owner_live, owner_stale = OS.split(q["owner"])      # asks the tick marked stale leave "Needs you"
        Q.attach(rows, owner_live, id_key="sessionId")
    board = {"generated": now, "error": error, "counts": counts, "sessions": rows, "hidden": hidden,
             "hosts": others, "owner_queue": owner_live, "owner_stale": owner_stale, "open_work": q["work"]}
    try:
        from interjector import decisions as DC
        board["decisions"] = DC.open_entries()       # decisions sessions ended a turn on (docs/DECISIONS.md)
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the decision file holds
        board["decisions"] = []
    try:
        from interjector import usagewatch as UW
        board["usage"] = UW.board_line(now)
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the usage watch's files hold
        board["usage"] = None
    try:
        board["usage_orders"] = usage_orders_view()
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the usage files hold
        board["usage_orders"] = None
    board["accomplished"] = read_accomplished()
    try:
        board["switches"] = switches_view()
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the switch files hold
        board["switches"] = None
    try:
        from interjector import startpass as SP
        board["start_rules"] = SP.view()
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the start pass's files hold
        board["start_rules"] = None
    try:
        from interjector import stopenforce as SE
        board["stop_enforcement"] = SE.view(now)
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the enforcement file holds
        board["stop_enforcement"] = None
    try:
        from interjector import health as HL
        board["health"] = HL.view(now=now)
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the health check's file holds
        board["health"] = None
    try:
        board["branches"] = branches_view()
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the close-out pass's file holds
        board["branches"] = None
    try:
        from interjector import health as HL
        board["folder_permissions"] = HL.folder_permissions(now, run=False)   # the poll's last pass: a refresh scans nothing
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the monitor's files hold
        board["folder_permissions"] = None
    try:
        from interjector import health as HL
        board["login"] = HL.login_view(now)        # the poll's last pass: a refresh asks Claude Code nothing
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the watch's file holds
        board["login"] = None
    try:
        from interjector import health as HL
        board["plan"] = HL.plan_status(now, refresh=False)   # the plan status file: a refresh reads it, writes nothing
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the plan file holds
        board["plan"] = None
    try:
        from interjector import jobq as JQ
        board["game"] = JQ.game_report(now) or None
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the game-mode files hold
        board["game"] = None
    try:
        from interjector import jobq as JQ
        board["queue_reruns"] = JQ.rerun_report(now)
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the queue's log holds
        board["queue_reruns"] = []
    try:
        from interjector import pagedata as PD
        from interjector import poll as TK
        live = {TK._project({"project": r.get("cwd") or ""}) for r in rows if r.get("state") != "ended"}
        board["needs_you"] = PD.needs_you_saved(now=now, live_projects=live - {""})
    except Exception as ex:  # noqa: BLE001 - the board shows sessions whatever the item files hold
        # never null here: null means "no project has items", and a failure must not read as "nothing needs you"
        board["needs_you"] = {"v": 1, "error": f"the owner's items could not be read ({ex.__class__.__name__}: "
                                               f"{str(ex)[:200]})", "errors": [], "items": [], "answered": [],
                              "finished": [], "counts": {"total": 0}}
    try:
        _add_answers(board, rows)
    except Exception as ex:  # noqa: BLE001 - the board shows sessions whatever the answer queues hold
        board["answers"], board["answers_errors"] = None, [{"session": None, "error": ex.__class__.__name__}]
    try:
        board["paused_projects"], board["paused_projects_from_env"] = paused_view()
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the settings hold
        board["paused_projects"], board["paused_projects_from_env"] = [], False
    try:
        board["projects"] = projects_view(rows, board["paused_projects"])
    except Exception:  # noqa: BLE001 - the board shows sessions whatever the projects folder holds
        board["projects"] = []
    try:
        from interjector import repolist as RL
        # A board request never calls GitHub: the server's cache refreshes in the background when due; any
        # other caller reads the kept copy only.
        board["repos"], board["repos_state"] = repos_cache.get() if repos_cache is not None else RL.view(RL.read())
    except Exception as ex:  # noqa: BLE001 - the board shows sessions whatever the kept list holds
        board["repos"], board["repos_state"] = [], {"fetched": None, "error": ex.__class__.__name__,
                                                    "loading": False, "truncated": False}
    jobs = agent_jobs()
    if jobs:
        board["agent_jobs"] = jobs
    board["roadmap"], board["week"] = plans.get("roadmap"), plans.get("week")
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
.bar {{ position: relative; height: 10px; border-radius: 999px; background: var(--chip); margin: 8px 0 4px; overflow: hidden; }}
.bar span {{ position: absolute; left: 0; top: 0; bottom: 0; border-radius: 999px; background: var(--accent); }}
.bar span.band {{ opacity: .35; }}
.bar.over span {{ background: var(--warn); }}
details {{ margin: 0 0 8px; }}
details > summary {{ cursor: pointer; overflow-wrap: anywhere; }}
section.product details {{ border-top: 1px solid var(--line); padding-top: 6px; margin-top: 6px; }}
.tl {{ display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: baseline; }}
.chip.late, .chip.over {{ background: var(--warn); color: var(--card); }}
.chip.fits {{ background: var(--accent); color: var(--accent-fg); }}
ul.items {{ margin: 6px 0 0; padding-left: 20px; }}
ul.items li {{ overflow-wrap: anywhere; margin-bottom: 4px; }}
ul.items button {{ font-size: .75rem; padding: 1px 8px; margin-left: 6px; }}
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
    app = r.get("link") or session_link(r) or ""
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


def _answer_form(it: dict, recipients: dict) -> str:
    """The live page's Answer form for one needs-you item: the answer goes to the one session blocked on it (none
    when several or none are: the batch rule then routes it), with the board's proof."""
    e = html.escape
    ref = str(it.get("ref") or "")
    if not ref:
        return ""
    state = it.get("answer")
    if state:
        return f'<div class="facts">answered: {e(str(state))}</div>'
    who = recipients.get(ref) or []
    fixed = {"item": ref, **({"session": who[0]} if len(who) == 1 else {})}
    return (f'<form class="meta swform" data-act="answer" data-fixed="{e(json.dumps(fixed))}">'
            '<input name="answer" placeholder="your answer" required maxlength="4000"> '
            '<button type="submit">Answer</button></form>')


def _answers_section(rows: list, errors: list, live: bool) -> str:
    """Every answer's state: queued, delivered, acted (with the session's one line), confirmed. Confirm on acted."""
    e = html.escape
    if not rows and not errors:
        return ""
    out = ['<h2 class="group">Answers</h2>']
    for a in rows:
        proof = "proven" if a.get("proven") else "UNPROVEN: " + str(a.get("problem") or "")
        btn = (f' <button data-act="answer-confirm" data-id="{e(a["id"])}">Confirm</button>'
               if live and a.get("state") == "acted" else "")
        out.append(f'<p class="meta">{e(str(a.get("item") or ""))} · {e(a["state"])} · '
                   f'{e(str(a.get("session") or "no recipient yet"))} · {e(proof)}'
                   + (f' · {e(str(a["result"]))}' if a.get("result") else "") + btn + "</p>")
    for er in errors:
        out.append(f'<p class="meta warn">answer queue {e(str(er.get("session") or ""))}: {e(str(er.get("error")))}</p>')
    return "\n".join(out)


def _owner_cards(items: list, live: bool = False, recipients: dict | None = None) -> str:
    """The owner queue, the most-blocked step first: what it is, who asked, the exact command."""
    e = html.escape
    out = []
    from interjector import ownerq as OQ       # where each step can be done; the phone ones first
    for it in sorted(items, key=lambda x: OQ.where_of(x) != "phone"):
        sessions = ", ".join(it.get("sessions") or []) or "a session"
        where = OQ.where_of(it)
        n = int(it.get("blocked") or 1)
        cmd = f'<pre>{e(str(it["command"]))}</pre>' if it.get("command") else ""
        detail = f'<div class="facts">{e(str(it["detail"]))}</div>' if it.get("detail") else ""
        url = it.get("url") or ""
        ref = f'<a href="{e(url)}">{e(str(it.get("ref") or ""))}</a>' if url.startswith("https://") \
            else e(str(it.get("ref") or ""))
        out.append(f'<section class="owner"><div class="top"><span class="title">{e(str(it.get("title") or ""))}</span>'
                   f'<span class="chip waiting">{n} session{"s" if n != 1 else ""} blocked</span>'
                   f'<span class="chip" data-where="{where}">{OQ.WHERE_TITLE[where]}</span></div>{detail}{cmd}'
                   f'<div class="facts">{ref} · asked by {e(sessions)}'
                   f'{" · last " + e(str(it["last_asked_age"])) + " ago" if it.get("last_asked_age") else ""}</div>'
                   f'<div class="facts">clear it: <code>dispatch.py needs-owner done {e(str(it.get("ref") or ""))}</code></div>'
                   + (f'<div class="acts"><button class="go" data-act="done" data-ref="{e(str(it.get("ref") or ""))}">Done</button>'
                      f'<button data-act="copy" data-text="{e(str(it.get("command") or ""))}">Copy command</button></div>'
                      + _answer_form(it, recipients or {}) if live else "") + "</section>")
    return "\n".join(out)


def _direct_cards(items: list) -> str:
    """Asks that need the user's own word (decisions record, kind "direct"): the session to answer in, what it
    asks and why it must be the user directly."""
    e = html.escape
    out = []
    for d in items:
        who = d.get("session_name") or str(d.get("session") or "")[:8] or "a session"
        opts = "".join(f'<li>{e(str(o.get("text") or ""))}</li>' for o in d.get("options") or [])
        out.append(f'<section class="owner"><div class="top"><span class="title">{e(str(d.get("question") or ""))}</span>'
                   f'<span class="chip waiting">needs your own word</span></div>'
                   + (f'<ol class="facts">{opts}</ol>' if opts else "")
                   + f'<div class="facts">answer in session {e(str(who))} · why direct: {e(str(d.get("reason") or "other"))}'
                   f'</div></section>')
    return "\n".join(out) + ("\n" if out else "")


def usage_limits_view(home: str) -> dict:
    """The limits in force, read from the allocation file: the every-project stop line, per-project stop lines,
    per-project shares and the weekly budget. Numbers and folder names only; a missing or unreadable file is
    "no limits"."""
    out = {"ceiling_all": None, "warn_points": None, "ceilings": [], "shares": [], "budget": None, "unit": None,
           "lifts": []}
    path = os.path.join(home, "usage-allocation.toml")
    try:
        from interjector import usagewatch as UW
        c = UW.read_ceilings(Path(path))
        out["ceiling_all"], out["warn_points"] = c["all"], c["warn_points"]
        out["ceilings"] = [{"folder": x["folder"], "at": x["at"]} for x in c["projects"]]
        with open(path, encoding="utf-8") as fh:
            data = GR.parse_toml(fh.read())
        b = data.get("budget") if isinstance(data.get("budget"), dict) else {}
        if isinstance(b.get("weekly"), (int, float)) and not isinstance(b.get("weekly"), bool):
            out["budget"], out["unit"] = b["weekly"], str(b.get("unit") or "usd")
        out["shares"] = [{"folder": str(p["folder"]), "share": p["share"]} for p in data.get("project") or []
                         if isinstance(p, dict) and isinstance(p.get("folder"), str)
                         and isinstance(p.get("share"), (int, float))]
        out["lifts"] = lifts_view(data)
    except Exception:  # noqa: BLE001
        pass
    return out


MAX_PROJECTS = 500
_origin_cache: dict = {}


def origin_repo(folder: str) -> str | None:
    """owner/name of a folder's GitHub origin, read from its .git/config (no git process: the board reads every
    project folder on each request), or None: no repository, no origin, or an origin that is not GitHub. Kept
    per process by the config file's modification time."""
    import configparser
    cfg = os.path.join(folder, ".git", "config")
    try:
        mtime = os.stat(cfg).st_mtime
    except OSError:
        return None                       # no .git folder: not a repository (a worktree's .git file is skipped)
    hit = _origin_cache.get(cfg)
    if hit and hit[0] == mtime:
        return hit[1]
    repo = None
    try:
        cp = configparser.RawConfigParser(strict=False)
        cp.read(cfg, encoding="utf-8")
        url = cp.get('remote "origin"', "url", fallback="").strip()
        from interjector import ownerq as Q
        m = Q._REMOTE.search(url) if url else None
        repo = m.group("repo") if m else None
    except (configparser.Error, OSError, UnicodeDecodeError):
        repo = None
    _origin_cache[cfg] = (mtime, repo)
    return repo


def paused_view() -> tuple:
    """(entries, from_env): dispatch's paused_projects setting as a list, and whether the environment variable
    GNOMONKIT_DISPATCH_PAUSED_PROJECTS sets it (then a change to the profile, the pause action's, has no effect
    until that variable is gone)."""
    from interjector import limitresume as LR
    from interjector import roles as R
    return LR.paused_list(R.setting("paused_projects")), bool(
        (os.environ.get("GNOMONKIT_DISPATCH_PAUSED_PROJECTS") or "").strip())


def projects_view(rows: list, paused: list, root: str | None = None, known=None) -> list:
    """Every known project folder, also ones with no session: the folders under the projects root
    (gk_grants.default_root(): GNOMONKIT_PROJECTS_ROOT, the plugin's projects_root option or the profile's
    projects.root) together with the project folders the records name (known_folders(): dispatch's session
    records and the git folders whose trust prompt was accepted; `known` replaces them, for tests). No root set,
    or one that can't be read: the records alone. Each folder once, compared as paths (either slash, no trailing
    separator, case ignored on Windows); a root folder wins over the same folder from the records.
    [{name, folder, repo, has_primary, paused}], sorted by name, at most MAX_PROJECTS. `repo` is owner/name of
    the folder's GitHub origin, else None; `has_primary` whether one of `rows` (the board's sessions) is a live
    primary working in the folder or one of its worktrees; `paused` whether dispatch's paused_projects covers
    it. Hidden folders and `<name>.worktrees` folders under the root are not projects; folders the owner set
    aside (left_out_test()) are left out wherever they come from."""
    from interjector import limitresume as LR
    root = GR.default_root() if root is None else root
    folders = []                                    # (name, folder): the root's first, then the records'
    if root:
        try:
            folders = sorted(((d, os.path.join(root, d)) for d in os.listdir(root)
                              if not d.startswith(".") and not d.endswith(".worktrees")
                              and os.path.isdir(os.path.join(root, d))), key=lambda x: x[0].lower())
        except OSError:
            folders = []
    for f in (known_folders() if known is None else known):
        f = str(f)
        folders.append((os.path.basename(f.replace("\\", "/").rstrip("/")), f))

    def home(p):
        return GR.norm(GR.worktree_home(GR.resolve(p)))

    live = set()
    for r in rows or []:
        if r.get("role") == "primary" and r.get("state") != "ended" and r.get("cwd"):
            try:
                live.add(home(str(r["cwd"])))
            except Exception:  # noqa: BLE001 - a row whose folder can't be read counts for no project
                pass
    left_out = left_out_test()
    out, seen = [], set()
    for n, folder in folders:
        if not n:
            continue
        try:
            key = home(folder)
        except Exception:  # noqa: BLE001
            key = None
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        if left_out(folder):
            continue
        has_primary = bool(key) and any(x == key or x.startswith(key + "/") for x in live)
        out.append({"name": n, "folder": folder, "repo": origin_repo(folder), "has_primary": has_primary,
                    "paused": bool(LR.is_paused(folder, paused))})
        if len(out) >= MAX_PROJECTS:
            break
    out.sort(key=lambda p: (p["name"].lower(), p["folder"].lower()))
    return out


_known_cache: dict = {}
KNOWN_TTL_S = 60


def known_folders() -> list:
    """The project folders the records name, each once, only those that exist: every dispatch session record's
    project ($GNOMONKIT_HOME/dispatch/roles.json), and every folder whose Claude Code trust prompt was accepted
    (~/.claude.json) that is a git repository (that file also names home folders and scratch folders). Each is
    folded to its project: a worktree counts as the checkout it was made from. Kept for KNOWN_TTL_S, read again
    sooner when either file changes. Records that can't be read add nothing."""
    try:
        import gk_trust as T
        import gk_trustwatch as TM
    except Exception:  # noqa: BLE001 - the list shows the projects root whatever the trust code holds
        return []
    roles = os.path.join(GR.gnomonkit_home(), "dispatch", "roles.json")
    cfg = T.claude_json_path()

    def stamp(p):
        try:
            st = os.stat(p)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None
    key = (roles, cfg, stamp(roles), stamp(cfg))
    hit = _known_cache.get("v")
    if hit and hit[0] == key and time.time() - hit[1] < KNOWN_TTL_S:
        return list(hit[2])
    raw = [(str(r.get("project")), False) for r in GR.roles_store().values() if r.get("project")]
    try:
        entries = T.read_claude_config(cfg).projects or {}
        raw += [(str(k), True) for k, v in entries.items() if isinstance(v, dict) and v.get(T.TRUST_KEY) is True]
    except Exception:  # noqa: BLE001 - the session records still count
        pass
    out, seen, tried = [], set(), set()
    for f, from_trust in dict.fromkeys(raw):
        try:
            first = GR.norm(GR.worktree_home(GR.resolve(f)))
            if (first, from_trust) in tried:        # many records name the same folder or its worktrees
                continue
            tried.add((first, from_trust))
            p = TM.fold(f)
            k = GR.norm(p)
        except (OSError, ValueError):
            continue
        if k in seen or not os.path.isdir(p) or (from_trust and not T.is_repo(p)):
            continue
        seen.add(k)
        out.append(os.path.normpath(p))
    _known_cache["v"] = (key, time.time(), list(out))
    return out


def left_out_test():
    """A test for the folders the owner set aside, read once from the existing records (no setting of its own):
    a folder marked ignore with `gnomonkit trust ignore` (left untrusted on purpose: a third-party checkout, an
    SDK), itself or a parent; or one under a root whose folder-trust level is `never` (no session is started
    there). Records that can't be read leave nothing out."""
    try:
        import gk_trust as T
        import gk_trustwatch as TM
        ignores = TM.load_ignores()
        levels = T.load_levels()
    except Exception:  # noqa: BLE001 - the list shows every folder whatever the trust records hold
        return lambda folder: False

    def test(folder: str) -> bool:
        try:
            if ignores and TM.ignored_by(folder, ignores):
                return True
            gov = T.governing(folder, levels) if levels.ok else None
            return gov is not None and gov.level == "never"
        except Exception:  # noqa: BLE001
            return False
    return test


def known_project(folder: str, root: str | None = None) -> dict | None:
    """The projects[] entry a client's folder names (its absolute folder, or its name), else None: the pause
    action accepts only these, so a typo can't leave a stray entry that later pauses a same-named folder."""
    f = str(folder or "").strip()
    if not f:
        return None
    is_path = "/" in f.replace("\\", "/") or os.path.isabs(f)
    for p in projects_view([], [], root):
        if is_path:
            try:
                if GR.norm(f) == GR.norm(p["folder"]):
                    return p
            except Exception:  # noqa: BLE001
                continue
        elif (f.casefold() == p["name"].casefold()) if os.name == "nt" else f == p["name"]:
            return p
    return None


def lift_until(week) -> str | None:
    """When a lift's week ends, as ISO 8601 UTC, from the week id core writes with it ("YYYY-Www": the ISO week;
    "plan-YYYY-MM-DDTHHMMZ": the plan's 7-day window ending then). None for an id that doesn't parse."""
    import datetime as dt
    w = str(week or "")
    try:
        if w.startswith("plan-"):
            end = dt.datetime.strptime(w[5:], "%Y-%m-%dT%H%MZ").replace(tzinfo=dt.timezone.utc)
        else:
            y, n = w.split("-W")
            end = (dt.datetime.fromisocalendar(int(y), int(n), 1).replace(tzinfo=dt.timezone.utc)
                   + dt.timedelta(days=7))
    except (ValueError, TypeError):
        return None
    return end.strftime("%Y-%m-%dT%H:%M:%SZ")


def lifts_view(data: dict, now: float | None = None) -> list:
    """The lifts in the allocation file still in force: [{folder, week, until}] (`until`: when the week ends,
    ISO 8601 UTC). A lift whose week is over, or whose week id doesn't parse, is left out."""
    import datetime as dt
    now = time.time() if now is None else now
    out = []
    for x in data.get("lift") or []:
        if not isinstance(x, dict) or not isinstance(x.get("folder"), str) or not x["folder"].strip():
            continue
        until = lift_until(x.get("week"))
        if until is None:
            continue
        end = dt.datetime.strptime(until, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
        if end > now:
            out.append({"folder": x["folder"], "week": str(x["week"]), "until": until})
    return out


def _orchestrator_view(d: dict) -> dict:
    """Who holds the orchestrator role, as core reads it (gk_usage.orchestrator_project is the authority): the
    project the owner picked on the board (or an older file's named session's project), else the one project the
    orchestration grants name, and the name of its newest live primary; with neither, why not. Also, for the
    pick only: the live primaries' projects, and the one other primaries report to as a suggestion. Nothing in
    the records or the profile names the project: an agent can write those."""
    try:
        from interjector import roles as R
        store = R.load()
    except Exception:  # noqa: BLE001
        store = {}

    def live(r):
        return isinstance(r, dict) and r.get("role") == "primary" and not r.get("retired") and not r.get("stopped")

    def rec_of(i):
        i = str(i or "")
        return store.get(i) or next((r for r in store.values() if i and str(r.get("sessionId") or "") == i), None)

    def home(p):
        return GR.norm(GR.worktree_home(GR.resolve(p)))

    def same(a, b):
        return bool(a and b and os.path.isabs(os.path.expanduser(a)) and os.path.isabs(os.path.expanduser(b))
                    and home(a) == home(b))

    project = str(d.get("project") or "").strip()
    if not project and d.get("session"):
        project = str((rec_of(d["session"]) or {}).get("project") or "")
    source, unknown = ("board" if project else ""), ""
    if not project:                     # no pick: the one project the grants name, as core reads it
        try:
            project, why = GR.orchestrator_from_grants()
        except Exception:  # noqa: BLE001
            project, why = "", "the orchestration grants could not be read"
        source, unknown = ("grants", "") if project else ("", why)
    candidates = []
    if not project:
        try:
            candidates = GR.grant_candidates()
        except Exception:  # noqa: BLE001
            candidates = []
    found = {}
    for r in store.values():
        o = rec_of(r.get("orchestrator_id")) if live(r) and r.get("orchestrator_id") else None
        if o and o.get("project") and not same(str(r.get("project") or ""), str(o["project"])):
            found.setdefault(home(str(o["project"])), str(o["project"]))
    projects = {}
    for r in store.values():
        if live(r) and r.get("project"):
            projects.setdefault(home(str(r["project"])), GR.worktree_home(GR.resolve(str(r["project"]))))
    rows = sorted((r for r in store.values() if live(r) and same(str(r.get("project") or ""), project)),
                  key=lambda r: str(r.get("started") or ""), reverse=True) if project else []
    return {"project": project, "name": str(rows[0].get("name") or "") if rows else "", "source": source,
            "unknown": unknown, "projects": sorted(projects.values()), "candidates": candidates,
            "suggested": next(iter(found.values())) if len(found) == 1 else ""}


def _limit_value(op: str, v) -> str:
    if v is None:
        return "none"
    if isinstance(v, bool):
        return "lifted" if v else "not lifted"
    if isinstance(v, dict):
        return f'{v.get("weekly")} {v.get("unit") or ""}'.strip()
    return f"{v:g}%" if isinstance(v, (int, float)) else str(v)


def usage_orders_view(limit: int = 8) -> dict:
    """The owner's "orchestrator may change usage limits on my order" switch (on unless the owner turned it off),
    who holds the role, and the latest limit changes (who, what, when, the old and new value, the owner's words
    the orchestrator quoted), each with whether it can still be undone and whether it is a loosening the owner has
    not seen yet. Read-only; a missing log is "no changes"."""
    home = (os.environ.get("GNOMONKIT_HOME") or "").strip() or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    out = {"on": True, "set": False, "project": "", "orchestrator": "", "source": "", "unknown": "",
           "projects": [], "candidates": [], "suggested": "", "log": [], "unseen": 0, "limits": usage_limits_view(home)}
    d = {}
    try:
        with open(os.path.join(home, "usage-orders.json"), encoding="utf-8") as fh:
            d = json.load(fh)
        out["set"] = True
        out["on"] = isinstance(d, dict) and d.get("on") is True
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - a file that can't be read is off, as core reads it
        out["set"], out["on"] = True, False
    d = d if isinstance(d, dict) else {}
    seen = {str(x) for x in d.get("seen") or []} if isinstance(d.get("seen"), list) else set()
    who = _orchestrator_view(d)
    out["project"], out["orchestrator"] = who["project"], who["name"]
    out["projects"], out["suggested"] = who["projects"], who["suggested"]
    out["source"], out["unknown"] = who["source"], who["unknown"]
    out["candidates"] = who.get("candidates") or []
    try:
        # Only the tail: a log a session could grow without limit must not make every board refresh read it all.
        with open(os.path.join(home, "usage", "audit.jsonl"), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - AUDIT_TAIL_BYTES))
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        if size > AUDIT_TAIL_BYTES:
            lines = lines[1:]               # the first line of a tail read is cut part way
        rows = []
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and str(r.get("event") or "").startswith("usage-"):
                rows.append(r)
        undone = {str(r.get("of")) for r in rows if r.get("event") == "usage-undo"}
        failed = {str(r.get("of")) for r in rows if r.get("event") == "usage-failed"}
        # A change whose write failed was never made: it is not listed, flagged or undoable.
        changes = [r for r in rows if r.get("event") not in ("usage-seen", "usage-failed")
                   and str(r.get("id") or "") not in failed]
        # Every change the orchestrator made is unseen until the owner has seen it (a tightening too), and so is a
        # loosening by the terminal route: same-user code launched under the desktop shell can look like a person.
        def flagged(r):
            return r.get("via") == "order" or (r.get("via") == "terminal" and r.get("loosened") is True)

        unseen = [r for r in changes if flagged(r) and str(r.get("id")) not in seen and str(r.get("id")) not in undone]
        out["unseen"] = len(unseen)
        # The latest changes, plus every one still unseen however old, so none drops off the list unseen.
        recent = changes[-limit:]
        shown = [r for r in changes if r in recent or any(r is u for u in unseen)]
        for r in shown[::-1]:
            ev, rid = str(r["event"])[6:], str(r.get("id") or "")
            if "old" in r and "new" in r and ev != "undo":
                what = f'{r.get("folder") or ""} {_limit_value(ev, r["old"])} → {_limit_value(ev, r["new"])}'.strip()
            elif ev == "undo":
                what = f'{r.get("op") or ""} {r.get("folder") or ""} back to {_limit_value("", r.get("new"))}'
            else:
                what = " ".join(f"{k} {r[k]}" for k in ("folder", "at", "share", "weekly", "unit", "on", "project")
                                if k in r and r[k] not in ("", None))
            out["log"].append({"id": rid, "when": str(r.get("time") or ""), "event": ev, "what": what.strip(),
                               "via": str(r.get("via") or "terminal"), "order": str(r.get("order") or ""),
                               "loosened": r.get("loosened") is True,
                               "unseen": flagged(r) and rid not in seen and rid not in undone,
                               "undone": rid in undone,
                               "undoable": bool(rid) and "old" in r and ev in ("ceiling", "allow", "budget", "lift")
                               and rid not in undone})
    except Exception:  # noqa: BLE001
        pass
    return out


def _gk_home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def _toml(path: str) -> dict:
    try:
        with open(path, encoding="utf-8-sig") as fh:
            d = GR.parse_toml(fh.read())
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001 - a missing or broken file shows as empty; the commands refuse to write it
        return {}


def _grant_id(g: dict) -> str:
    """The id core's `grants list --json` gives a grant (its content), which `grants remove --expect` checks."""
    import hashlib
    raw = json.dumps(g, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def switches_view(limit: int = 12) -> dict:
    """The owner's switches as they stand, for the board's Switches section, and the latest logged changes to
    them with Undo and Seen. Read-only: every change goes through core's command with the board's proof."""
    home = _gk_home()
    out = {"grants": [], "grants_status": "", "tokens": [], "session_vars": [], "op_var": None,
           "ci": [], "cap": None, "blocks": [], "log": [], "unseen": 0}
    loaded = GR.load()
    out["grants_status"] = loaded.status
    if loaded.status == "ok":
        out["grants"] = [{"number": g.index, "id": _grant_id(g.source), "from": str(g.source.get("from") or ""),
                          "to": [str(x) for x in g.source.get("to") or []],
                          "except": [str(x) for x in g.source.get("except") or []],
                          "actions": [str(x) for x in g.source.get("actions") or []],
                          "agents": [str(x) for x in g.agents]} for g in loaded.grants]
    try:
        import gk_tokens as TK
        t = TK.load()
        out["tokens"] = [{"number": x.index, "variable": x.variable, "projects": [p.raw for p in x.projects]}
                         for x in t.entries]
        out["session_vars"], out["op_var"] = list(t.session_vars), t.op_var
    except Exception:  # noqa: BLE001
        pass
    rows = _toml(os.path.join(home, "ci-runners.toml")).get("project")
    out["ci"] = [{"folder": str(r["folder"]), "state": str(r.get("state") or "")} for r in rows or []
                 if isinstance(r, dict) and isinstance(r.get("folder"), str)] if isinstance(rows, list) else []
    cap = _toml(os.path.join(home, "agent-jobs-cap.toml")).get("monthly_usd")
    out["cap"] = cap if isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap >= 0 else None
    try:
        import gk_blocks as BK
        out["blocks"] = [{"id": b["id"], "name": b["name"], "levels": list(b["levels"]), "level": BK.level(b["id"])}
                         for b in BK.BLOCKS if len(b["levels"]) > 1 and b["key"]]
    except Exception:  # noqa: BLE001
        pass
    rs = []
    try:
        with open(os.path.join(home, "switches", "audit.jsonl"), encoding="utf-8") as fh:
            for ln in fh.read().splitlines():
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rs.append(r)
    except OSError:
        pass
    failed = {str(r.get("of")) for r in rs if r.get("event") == "switch-failed"}
    undone = {str(r.get("of")) for r in rs if r.get("event") == "switch-undo" and str(r.get("id")) not in failed}
    seen = {str(x) for r in rs if r.get("event") == "switch-seen" for x in (r.get("of") or [])
            if isinstance(r.get("of"), list)}
    made = [r for r in rs if r.get("event") in ("switch-change", "switch-undo") and str(r.get("id")) not in failed]

    def unseen(r):
        return r.get("via") == "order" and str(r.get("id")) not in seen and str(r.get("id")) not in undone

    recent = made[-limit:]
    for r in [r for r in made if any(r is x for x in recent) or unseen(r)][::-1]:
        rid = str(r.get("id") or "")
        out["log"].append({"id": rid, "when": str(r.get("time") or ""), "kind": str(r.get("kind") or ""),
                           "what": str(r.get("what") or ""), "via": str(r.get("via") or ""),
                           "order": str(r.get("order") or ""), "loosened": r.get("loosened") is True,
                           "unseen": unseen(r), "undone": rid in undone,
                           "undoable": r.get("event") == "switch-change" and isinstance(r.get("undo"), dict)
                           and rid not in undone})
    out["unseen"] = sum(1 for r in made if unseen(r))
    return out


def _btn(act: str, label: str, body: dict, ask: str) -> str:
    """A switch button: its JSON body rides in data-body, and the page asks once more before posting it."""
    e = html.escape
    return (f'<button type="button" data-sw="{e(act)}" data-body="{e(json.dumps(body))}" '
            f'data-confirm="{e(ask)}">{e(label)}</button>')


def _start_rules_block(sr: dict) -> str:
    """The Start rules section: what the last start pass decided for each session (and by which rule), and the
    logged rule changes, newest first, each with Undo; an orchestrator's change is flagged until seen."""
    e = html.escape
    last = "".join(f"<li>{e(ln.strip())}</li>" for ln in sr.get("lines") or [])
    last = (f'<ul class="items">{last}</ul>' if last else '<p class="meta">No start pass has run yet.</p>')

    def row(x):
        flag = (' <b class="warn">changed by the orchestrator</b> '
                + _btn("rules-seen", "Seen", {"id": x["id"]}, "Mark as seen") if x.get("unseen") else "")
        undo = (" " + _btn("rules-undo", "Undo", {"id": x["id"]}, "Undo: " + x["what"]) if x.get("undoable")
                else " · undone" if x.get("undone") else "")
        return (f'<li>{e(x["when"])} · {e(x["what"])} · by {e(x["who"])}'
                + (f' · “{e(x["why"])}”' if x.get("why") else "") + f"{flag}{undo}</li>")

    log = "".join(row(x) for x in sr.get("log") or [])
    unseen = (f'<p class="meta warn">{sr["unseen"]} rule change{"s" if sr["unseen"] != 1 else ""} by the '
              "orchestrator not seen yet " + _btn("rules-seen", "All seen", {"id": "all"}, "Mark every change as seen")
              + " " + _btn("rules-undo-unseen", "Undo all unseen", {"id": "unseen"},
                           "Undo every rule change the orchestrator made that you have not seen") + "</p>"
              if sr.get("unseen") else "")
    return ('<section class="rules"><h2 class="group">Start rules</h2>' + unseen
            + '<p class="meta">What may start after a restart, a usage-limit reset or a lifted stop '
              "(<code>dispatch.py rules show</code>).</p>" + "<h3>Last pass</h3>" + last
            + "<h3>Rule changes</h3>" + (f'<ul class="items">{log}</ul>' if log else
                                         '<p class="meta">No rule changes.</p>') + "</section>")


def _switches_block(sv: dict) -> str:
    """The Switches section: each protected switch with its board form. Every change asks twice, is made by core's
    command (with the board's proof), is logged, and can be undone from the list at the bottom."""
    e = html.escape
    lis = []
    for g in sv.get("grants") or []:
        line = (f'{g["number"]}. from {g["from"]} to {", ".join(g["to"])}'
                + (f' except {", ".join(g["except"])}' if g["except"] else "") + f' may {", ".join(g["actions"])}'
                + ("" if g.get("agents", ["claude"]) == ["claude"] else f' (agents: {", ".join(g["agents"])})'))
        lis.append(f'<li>{e(line)} ' + _btn("grants", "Remove", {"op": "remove", "number": g["number"],
                                                                 "expect": g["id"]}, "Remove grant " + line) + "</li>")
    status = sv.get("grants_status") or ""
    grants = ((f'<ul class="items">{"".join(lis)}</ul>' if lis else
               f'<p class="meta">No grants{" (the grants file is " + e(status) + ")" if status not in ("ok", "") else ""}.</p>')
              + '<form class="meta swform" data-act="grants" data-op="add" data-lists="to,except,actions,agents">'
              '<input name="from" placeholder="from: folder, dir/* or dir/**" required> '
              '<input name="to" placeholder="to (comma-separated), same-project or *" required> '
              '<input name="except" placeholder="except (optional)"> '
              '<input name="actions" placeholder="actions: spawn, message, stop or all" required> '
              '<input name="agents" placeholder="agents: claude (default) or assistant"> '
              '<button type="submit">Add grant</button></form>')
    tl = [f'<li>{t["number"]}. {e(t["variable"])} in {e(", ".join(t["projects"]))} '
          + _btn("tokens", "Revoke", {"op": "revoke", "number": t["number"], "expect": t["variable"]},
                 "Stop %s being used in %s" % (t["variable"], ", ".join(t["projects"]))) + "</li>"
          for t in sv.get("tokens") or []]
    sv_names = " ".join(f'{e(n)} ' + _btn("tokens", "Remove", {"op": "session-vars", "action": "remove", "name": n},
                                         "Stop handing %s to every session" % n) for n in sv.get("session_vars") or [])
    tokens = ((f'<ul class="items">{"".join(tl)}</ul>' if tl else '<p class="meta">No token entries.</p>')
              + '<form class="meta swform" data-act="tokens" data-op="allow" data-lists="projects">'
              '<input name="var" placeholder="variable" required> '
              '<input name="projects" placeholder="projects (comma-separated folders, dir/*, *)" required> '
              '<button type="submit">Allow</button></form>'
              f'<p class="meta">Every session gets: {sv_names or "none"}</p>'
              '<form class="meta swform" data-act="tokens" data-op="session-vars" data-fixed=\'{"action": "add"}\'>'
              '<input name="name" placeholder="variable" required> <button type="submit">Hand to every session</button>'
              '</form>'
              f'<form class="meta swform" data-act="tokens" data-op="op-var">1Password variable: '
              f'<b>{e(sv.get("op_var") or "none")}</b> <input name="name" placeholder="variable, or none" required> '
              '<button type="submit">Set</button></form>')
    ci = ("".join(f'<li>{e(c["folder"])}: {e(c["state"])}</li>' for c in sv.get("ci") or []))
    ci = ((f'<ul class="items">{ci}</ul>' if ci else '<p class="meta">No CI-runner answers yet.</p>')
          + '<form class="meta swform" data-act="ci"><input name="folder" placeholder="project folder" required> '
          '<select name="op"><option value="allow">allow CI runners</option><option value="deny">deny</option>'
          '</select> <button type="submit">Answer</button></form>')
    cap = sv.get("cap")
    capf = (f'<form class="meta swform" data-act="agent-jobs-cap" data-nums="amount">Monthly cap: '
            f'<b>{"$%.2f" % cap if cap is not None else "none (no job runs)"}</b> '
            '<input name="amount" type="number" min="0" max="1000" step="1" required style="width:6em"> USD '
            '<button type="submit">Set</button></form>')
    bl = []
    for b in sv.get("blocks") or []:
        opts = "".join(f'<option value="{e(v)}"{" selected" if v == b["level"] else ""}>{e(v)}</option>'
                       for v in b["levels"])
        bl.append(f'<form class="meta swform" data-act="blocks" data-fixed="{e(json.dumps({"id": b["id"]}))}">'
                  f'{e(b["name"])}: <b>{e(b["level"])}</b> <select name="level">{opts}</select> '
                  '<button type="submit">Set</button></form>')

    def row(x):
        by = "the orchestrator" if x["via"] == "order" else x["via"]
        words = f' · order: “{e(x["order"])}”' if x.get("order") else ""
        flag = (' <b class="warn">changed by the orchestrator</b> '
                + _btn("switch-seen", "Seen", {"id": x["id"]}, "Mark as seen") if x.get("unseen") else "")
        undo = (" " + _btn("switch-undo", "Undo", {"id": x["id"]}, "Undo: " + x["what"]) if x.get("undoable")
                else " · undone" if x.get("undone") else "")
        return f'<li>{e(x["when"])} · {e(x["what"])} · by {e(by)}{words}{flag}{undo}</li>'

    log = "".join(row(x) for x in sv.get("log") or [])
    unseen = (f'<p class="meta warn">{sv["unseen"]} change{"s" if sv["unseen"] != 1 else ""} by the orchestrator '
              'not seen yet: check each below, then Seen or Undo.</p>' if sv.get("unseen") else "")
    return ('<section class="switches"><h2 class="group">Switches</h2>' + unseen
            + '<h3>Grants</h3>' + grants
            + '<h3>Folder trust</h3><p class="meta">Trust the repositories under folders set to the trusted level '
            + _btn("trust-sync", "Trust now", {}, "Trust every repository that qualifies") + '</p>'
            + '<h3>Token access</h3>' + tokens
            + '<h3>CI runners</h3>' + ci
            + "<h3>Agent jobs' spend cap</h3>" + capf
            + '<h3>Guard switches</h3>' + ("".join(bl) or '<p class="meta">No guard has a switch.</p>')
            + '<h3>Board link</h3>' + ('<p class="meta warn">This board link came from the old setting: rotate it '
                                       'once so the setting no longer matters.</p>' if sv.get("token_from_setting") else '')
            + '<form id="rotform" class="meta">The board link: '
              '<button type="submit">Rotate token</button> (the old link stops working; this page moves to the '
              'new one)</form>'
            + '<h3>Changes</h3>' + (f'<ul class="items">{log}</ul>' if log else
                                    '<p class="meta">No switch changes logged yet.</p>')
            + '</section>')


def _pick(uo: dict) -> str:
    """The orchestrator project select: the picked one first, then the suggestion, then every live primary's
    project. Only the owner's pick here names the project the role rests on."""
    e = html.escape
    first = uo.get("project") or uo.get("suggested") or ""
    opts = [first] if first else []
    opts += [p for p in uo.get("projects") or [] if p and p not in opts]
    if not opts:
        return ""
    label = {uo.get("suggested"): " (suggested)"}
    label[uo.get("project")] = " (named by the grants)" if uo.get("source") == "grants" else " (picked)"
    label.pop("", None)
    return ('Orchestrator project: <select name="project">' + "".join(
        f'<option value="{e(p)}">{e(p)}{e(label.get(p, ""))}</option>' for p in opts) + "</select> ")


def _limits_block(uo: dict, sessions: list) -> str:
    e = html.escape
    if uo.get("on"):
        by = {"board": "; you picked it here", "grants": "; the orchestration grants name it"}.get(
            uo.get("source") or "", "")
        who = (f'{e(uo["orchestrator"])}, the primary of {e(uo["project"])}{by}' if uo.get("orchestrator")
               else f'the primary of {e(uo["project"])}{by}' if uo.get("project")
               else f'but no orchestrator project is known: {e(uo.get("unknown") or "none is named")}. '
                    + ('Tap the one to use' if uo.get("candidates") else 'Pick one here'))
        state = f"on ({who})"
    else:
        state = "off (you switched it off here)"

    def row(x):
        by = "the orchestrator" if x["via"] == "order" else x["via"]
        words = f' · order: “{e(x["order"])}”' if x.get("order") else ""
        whom = "by the orchestrator" if x["via"] == "order" else "at a terminal"
        flag = (f' <b class="warn">{"loosened" if x.get("loosened") else "changed"} {whom}</b> '
                f'<button data-act="limit-seen" data-id="{e(x["id"])}">Seen</button>' if x.get("unseen") else "")
        undo = (f' <button data-act="limit-undo" data-id="{e(x["id"])}">Undo</button>' if x.get("undoable") else
                " · undone" if x.get("undone") else "")
        return f'<li>{e(x["when"])} · {e(x["event"])} {e(x["what"])} · by {e(by)}{words}{flag}{undo}</li>'

    log = "".join(row(x) for x in uo.get("log") or [])
    lim = uo.get("limits") or {}
    parts = [f'stop line {lim["ceiling_all"]:g}% for every project'] if lim.get("ceiling_all") is not None else []
    parts += [f'{e(str(c["folder"]))} stops at {c["at"]:g}%' for c in lim.get("ceilings") or []]
    parts += [f'{e(str(s["folder"]))} share {s["share"]:g}%' for s in lim.get("shares") or []]
    if lim.get("budget") is not None:
        parts.append(f'budget {lim["budget"]:g} {e(str(lim.get("unit") or ""))} a week')
    inforce = (f'<p class="meta">In force: {"; ".join(parts)}</p>'
               if parts else '<p class="meta">No limit is set.</p>')
    unseen = (f'<p class="meta warn">{uo["unseen"]} change{"s" if uo["unseen"] != 1 else ""} not seen yet (by the '
              'orchestrator, or a loosening at a terminal): check each below, then Seen or Undo.</p>'
              if uo.get("unseen") else "")
    return ('<section class="limits"><h2 class="group">Usage limits</h2>' + inforce + unseen +
            '<form id="limform" class="meta"><select name="op">'
            '<option value="ceiling">Stop line (% of weekly plan)</option><option value="allow">Project share (%)</option>'
            '<option value="lift">Lift for this week</option><option value="budget">Weekly budget</option></select> '
            '<input name="folder" placeholder="project folder, or all" style="width:12em"> '
            '<input name="value" placeholder="number, or none to remove" style="width:9em"> '
            '<select name="unit"><option value="plan">plan %</option><option value="usd">usd</option>'
            '<option value="tokens">tokens</option></select> <button type="submit">Apply</button></form>'
            f'<form id="ordform" class="meta">The orchestrator may change usage limits on my order: <b>{state}</b> '
            + "".join(f'<button type="button" data-act="orders-pick" data-project="{e(p)}">Use {e(p)}</button> '
                      for p in (uo.get("candidates") or [] if uo.get("on") and not uo.get("project") else []))
            + _pick(uo) +
            f'<button type="submit" data-on="1">{"Pick" if uo.get("on") else "Allow again"}</button> '
            '<button type="button" id="ordoff">Switch off</button></form>'
            + (f'<ul class="items">{log}</ul>' if log else '<p class="meta">No limit changes logged yet.</p>')
            + '</section>')


def agent_jobs() -> dict | None:
    """What `gnomonkit agent-jobs` last wrote for the board (agent-jobs/board.json), or None."""
    try:
        with open(os.path.join(GR.gnomonkit_home(), "agent-jobs", "board.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("jobs") is not None else None


def _money(v) -> str:
    try:
        return "$%.2f" % float(v)
    except (TypeError, ValueError):
        return "-"


def _agent_jobs_section(b: dict, now: float) -> str:
    """One line of spend against the cap; refusals and failures in full; each job's last result folded."""
    e = html.escape
    cap = b.get("cap_usd")
    head = (f'Agent jobs, {e(str(b.get("month") or ""))}: {_money(b.get("spent_usd"))} of '
            + (f"a {_money(cap)} cap" if cap is not None else "no cap set, so nothing runs"))
    out = [f'<h2 class="group">{head}</h2>']
    attention = b.get("attention") or []
    if attention or cap is None or b.get("problems"):
        lis = "".join(f'<li><b>{e(str(r.get("job") or ""))}</b> {e(str(r.get("status") or ""))} '
                      f'{_ago(r.get("at"), now)}: {e(str(r.get("why") or ""))}</li>' for r in attention)
        lis += "".join(f"<li>{e(str(p))}</li>" for p in b.get("problems") or [])
        if lis:
            out.append(f'<ul class="work warn">{lis}</ul>')
    rows = []
    for r in b.get("jobs") or []:
        when = _ago(r.get("last_at"), now) if r.get("last_at") else "never"
        result = f'<pre>{e(str(r.get("result") or ""))}</pre>' if r.get("result") else ""
        rows.append(f'<details><summary><b>{e(str(r.get("job") or ""))}</b> {e(str(r.get("last_status") or "not run"))} '
                    f'{when} · {int(r.get("runs") or 0)} runs, {_money(r.get("spent_usd"))} this month · '
                    f'{e(str(r.get("schedule") or ""))}</summary>{result}</details>')
    return "\n".join(out + rows)


# ---- the week and the roadmap (core's JSON, docs/ROADMAP.md "JSON contract") -----------------------------
def _local_time(stamp) -> str:
    """'Tue 22 Dec 09:00' in this machine's local time, from an ISO 8601 time; the text itself when unreadable."""
    from datetime import datetime
    try:
        t = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return str(stamp)
    return time.strftime("%a %d %b %H:%M", time.localtime(t))


def _pct(v) -> str:
    try:
        return "%.1f%%" % float(v)
    except (TypeError, ValueError):
        return "?"


def _est(e) -> str:
    """One short line for an estimate from core's JSON."""
    if not isinstance(e, dict):
        return ""
    if e.get("state") == "too few":
        return "too few finished items to estimate"
    if e.get("state") == "empty":
        return "nothing open"
    u, p = e.get("usd") or {}, e.get("pct")
    if p:
        s = f"{_pct(p.get('median'))} of the week ({_pct(p.get('p25'))} to {_pct(p.get('p75'))})"
    elif u:
        s = f"{_money(u.get('median'))} ({_money(u.get('p25'))} to {_money(u.get('p75'))}), no plan rate yet"
    else:
        return ""
    if e.get("no_size") is True:
        s += ", no size"
    elif e.get("no_size"):
        s += f", {int(e['no_size'])} without a size"
    return s


def week_line(wk) -> str:
    """One line for the plain text board, or "" with no week JSON."""
    if not isinstance(wk, dict):
        return ""
    picks = wk.get("picks") or []
    if not picks:
        return "Week: nothing picked (gnomonkit work week suggest)"
    t = wk.get("total") or {}
    est = _pct((t.get("pct") or {}).get("median")) if t.get("pct") else (
        _money((t.get("usd") or {}).get("median")) if t.get("usd") else "?")
    return f"Week: {len(picks)} pick{'s' if len(picks) != 1 else ''}, about {est}; {wk.get('verdict_text') or ''}".rstrip("; ")


def _pick_button(ref: str, picked: bool) -> str:
    e = html.escape
    return (f'<button data-act="{"unpick" if picked else "pick"}" data-ref="{e(ref)}">'
            f'{"Unpick" if picked else "Pick"}</button>')


def _week_section(wk: dict, live: bool) -> str:
    """Picks, a bar of the total against what is left, the verdict, per-product subtotals."""
    e = html.escape
    w = wk.get("week") or {}
    picks = wk.get("picks") or []
    verdict = str(wk.get("verdict") or "unknown")
    head = (f'This week ({e(str(w.get("source") or ""))}, to {e(str(w.get("end") or "")[:10])}): '
            f'{len(picks)} pick{"s" if len(picks) != 1 else ""}')
    out = [f'<h2 class="group">{head}</h2>', '<section class="week">']
    plan = wk.get("plan") or {}
    room = [x for x in (plan.get("left_pct"), plan.get("left_to_ceiling_pct")) if isinstance(x, (int, float))]
    left = min(room) if room else None
    tp = (wk.get("total") or {}).get("pct") or {}
    out.append(f'<div class="top"><span class="title">{e(_est(wk.get("total")) or "nothing picked")}</span>'
               f'<span class="chip {e(verdict)}">{e(verdict)}</span></div>')
    if left and tp.get("median") is not None:
        mid = min(100.0, 100.0 * float(tp["median"]) / left)
        hi = min(100.0, 100.0 * float(tp.get("p75") or tp["median"]) / left)
        out.append(f'<div class="bar{" over" if verdict == "over" else ""}" role="img" '
                   f'aria-label="estimate {_pct(tp["median"])} of {_pct(left)} left">'
                   f'<span class="band" style="width:{hi:.1f}%"></span><span style="width:{mid:.1f}%"></span></div>')
    if plan.get("used_pct") is not None:
        # the owner reads the plan as used, like the plan meter; the reset time says when the window starts again
        resets = plan.get("resets_at") or w.get("end")
        out.append(f'<div class="facts">{_pct(plan["used_pct"])} of the plan used this window'
                   + (f", resets {e(_local_time(resets))}" if resets else "")
                   + (f', {_pct(plan["left_to_ceiling_pct"])} to your ceiling' if plan.get("left_to_ceiling_pct") is not None
                      else "") + "</div>")
    out.append(f'<div class="facts">{e(str(wk.get("verdict_text") or ""))}</div>')
    if picks:
        lis = []
        for r in picks:
            ref = str(r.get("ref") or "")
            if r.get("missing"):
                lis.append(f"<li>{e(ref)}: not found{_pick_button(ref, True) if live else ''}</li>")
                continue
            so_far = f", {_money(r['cost_so_far'])} so far" if r.get("cost_so_far") else ""
            lis.append(f'<li>{e(ref)} <b>{e(str(r.get("state") or ""))}</b> {e(str(r.get("title") or ""))}: '
                       f'{e(_est(r.get("estimate")))}{so_far}{_pick_button(ref, True) if live else ""}</li>')
        out.append(f'<ul class="items">{"".join(lis)}</ul>')
    for p in wk.get("products") or []:
        out.append(f'<div class="facts"><b>{e(str(p.get("repo") or ""))}</b>: {int(p.get("picks") or 0)} '
                   f'pick{"s" if p.get("picks") != 1 else ""}, {e(_est(p.get("estimate")))}'
                   + (f', {_money(p["cost_so_far"])} so far' if p.get("cost_so_far") else "") + "</div>")
    out.append(f'<div class="facts">{e(str(wk.get("error_text") or ""))}. {e(str(wk.get("note") or ""))}</div>')
    if not live:
        out.append('<div class="facts">pick: <code>gnomonkit work week pick REF</code> in your own terminal</div>')
    out.append("</section>")
    return "\n".join(out)


def _item_li(i: dict, picked: set, live: bool) -> str:
    e = html.escape
    ref = str(i.get("ref") or "")
    bits = [f'#{e(str(i.get("number") or ""))} <b>{e(str(i.get("state") or ""))}</b> {e(str(i.get("title") or ""))}']
    if i.get("holder"):
        bits.append(f'held by {e(str(i["holder"]))}')
    if i.get("blockers"):
        bits.append("blocked by " + ", ".join(f"#{int(n)}" for n in i["blockers"] if isinstance(n, int)))
    bits.append(f'size {e(str(i.get("size") or "none"))}')
    est = _est(i.get("estimate"))
    if est:
        bits.append(e(est))
    btn = _pick_button(ref, ref.lower() in picked) if live and i.get("state") != "closed" else ""
    return f'<li>{" · ".join(bits)}{btn}</li>'


def _roadmap_section(rm: dict, picked: set, live: bool) -> str:
    """Per product: milestones as timeline rows (items folded), items in no milestone, recent weeks."""
    e = html.escape
    out = ['<h2 class="group">Roadmap</h2>']
    for p in rm.get("products") or []:
        repo = str(p.get("repo") or "")
        pct = f'{_pct(p["weekly_pct"])} a week ({e(str(p.get("basis") or ""))})' if p.get("weekly_pct") else \
            "no weekly percent"
        stale = f' · showing the copy read at {e(str(p.get("read_at") or ""))}' if p.get("stale") else ""
        out.append(f'<section class="product"><div class="top"><span class="title">{e(repo)}</span>'
                   f'<span class="chip">{int(p.get("open_items") or 0)} open</span></div>'
                   f'<div class="facts">{pct}{stale}</div>')
        for m in p.get("milestones") or []:
            tl = m.get("timeline") or {}
            when = []
            if tl.get("due"):
                when.append(f'due {e(str(tl["due"]))}')
            if tl.get("projected_week"):
                when.append(f'projected week of {e(str(tl["projected_week"]))}')
            elif tl.get("why") and m.get("state") == "open":
                when.append(e(str(tl["why"])))
            chip = ('<span class="chip late">late</span>' if tl.get("late") else
                    f'<span class="chip">{e(str(m.get("state") or ""))}</span>')
            items = m.get("items") or []
            lis = "".join(_item_li(i, picked, live) for i in items)
            out.append(f'<details><summary><span class="tl"><b>{e(str(m.get("title") or ""))}</b>{chip}'
                       f'<span class="facts">{int(m.get("open") or 0)} open, {int(m.get("closed") or 0)} closed'
                       f'{" · " + " · ".join(when) if when else ""}</span></span>'
                       f'<div class="facts">{e(_est(m.get("estimate")))}</div></summary>'
                       + (f'<ul class="items">{lis}</ul>' if lis else "") + "</details>")
        loose = (p.get("unplanned") or {}).get("items") or []
        if loose:
            lis = "".join(_item_li(i, picked, live) for i in loose)
            out.append(f'<details><summary><b>In no milestone</b> <span class="facts">{len(loose)} open · '
                       f'{e(_est((p.get("unplanned") or {}).get("estimate")))}</span></summary>'
                       f'<ul class="items">{lis}</ul></details>')
        hist = p.get("history") or []
        if hist:
            weeks = ", ".join(f'{e(str(h.get("week") or ""))}: {int(h.get("closed") or 0)} closed'
                              + (f' ({_money(h["usd"])})' if h.get("usd") else "") for h in hist)
            out.append(f'<div class="facts">Recent weeks: {weeks}</div>')
        out.append("</section>")
    for u in rm.get("unreadable") or []:
        out.append(f'<p class="meta warn">{e(str(u.get("repo") or ""))} could not be read: {e(str(u.get("error") or ""))}'
                   + (f' ({e(str(u["showing"]))})' if u.get("showing") else "") + "</p>")
    if rm.get("error_text"):
        out.append(f'<p class="meta">{e(str(rm["error_text"]))}</p>')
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


ACCOMPLISHED_DAYS = 3          # days the board shows; the portal and `journal accomplished` go further back


def read_accomplished() -> dict | None:
    """Core's accomplishments file ($GNOMONKIT_HOME/journal/accomplished.json, written by the journal tick and
    `journal done`; core's _accomplished.py), or None when there is none or it can't be read."""
    try:
        with open(os.path.join(GR.gnomonkit_home(), "journal", "accomplished.json"), encoding="utf-8") as fh:
            v = json.load(fh)
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) and isinstance(v.get("days"), list) and v["days"] else None


def _accomplished_section(v: dict) -> str:
    """Done: the major completed things of the last ACCOMPLISHED_DAYS days with a link each, newest first, by day
    and project; routine work is one count per project. The texts are the journal's own one-liners."""
    e = html.escape
    out = []
    for d in (v.get("days") or [])[:ACCOMPLISHED_DAYS]:
        if not isinstance(d, dict):
            continue
        items = []
        for p in d.get("projects") or []:
            if not isinstance(p, dict):
                continue
            for x in (p.get("major") or [])[:12]:
                if not isinstance(x, dict):
                    continue
                url = str(x.get("url") or "")
                ref = e(str(x.get("ref") or ""))
                link = f' <a href="{e(url)}">{ref}</a>' if url.startswith("https://github.com/") else (f" {ref}" if ref else "")
                when = str(x.get("at") or "")[11:16]
                items.append(f'<li><span class="meta">{e(when)}</span> <b>{e(str(p.get("project") or ""))}</b> '
                             f'{e(str(x.get("text") or ""))}{link}</li>')
            n = p.get("routine") if type(p.get("routine")) is int else 0
            if n > 0:
                items.append(f'<li class="meta">{e(str(p.get("project") or ""))}: {n} routine '
                             f'change{"s" if n != 1 else ""}</li>')
        if items:
            out.append(f'<h3>{e(str(d.get("date") or ""))}</h3><ul class="work">{"".join(items)}</ul>')
    if not out:
        return ""
    return ('<section id="accomplished"><h2 class="group">Done</h2>' + "".join(out)
            + '<p class="meta">Major: a finished task or merge naming a work item, or a closed work item. '
              'gnomonkit journal accomplished shows more days.</p></section>')


def _game_block(report, now: float) -> str:
    """Game mode, only while it is on or there is something to say about the jobs it held: its source, the
    window jobs it holds, and after play which held jobs started and how long each waited."""
    if not report:
        return ""
    try:
        from interjector import jobq as JQ
        lines = JQ.game_lines(now, report)
    except Exception:  # noqa: BLE001
        return ""
    if not lines:
        return ""
    items = "".join(f"<li>{html.escape(x)}</li>" for x in lines)
    return f'<section class="meta" id="game"><h2 class="group">Game mode</h2><ul>{items}</ul></section>'


def _reruns_block(rows) -> str:
    """The heavy-job queue's failed and stopped jobs of the last day, each with Run again (the `rerun` action)
    unless a usage stop still holds for it."""
    if not rows:
        return ""
    e = html.escape
    items = []
    for r in rows:
        what = f'#{r.get("id")} {r.get("label") or "job"} ({r.get("project") or "?"}): {r.get("outcome")}'
        act = (f' <button data-act="rerun" data-id="{e(str(r.get("id")))}">Run again</button>' if r.get("rerun")
               else f' <span class="meta">{e(r.get("why") or "")}</span>')
        items.append(f"<li>{e(what)}{act}</li>")
    return (f'<section class="meta" id="reruns"><h2 class="group">Stopped jobs</h2><ul>{"".join(items)}</ul>'
            '</section>')


def _permission_buttons(f: dict) -> str:
    """The one-tap fixes for one finding, on the served board only: each is an owner switch (POST /api/<switch>
    with the board's token, run as core's command with --from-board, logged with Undo where it has one), the same
    path every other switch on the board takes. Trust now, add the origin's owner to the trusted root's owners, add
    the missing grant, and Ignore."""
    out = []
    project = str(f.get("project") or "")
    for x in f.get("fixes") or []:
        if not isinstance(x, dict):
            continue
        kind = x.get("kind")
        if kind in ("owner-not-listed", "level") and x.get("owner") and x.get("root"):
            out.append(_btn("trust-owner", "Add %s to trusted owners" % x["owner"],
                            {"root": x["root"], "owner": x["owner"]},
                            "Add %s to the owners of %s? Its repositories there then qualify for Trust now."
                            % (x["owner"], x["root"])))
        elif kind == "trust" and x.get("root") and "depth" in x:
            out.append(_btn("trust-sync", "Trust now", {}, "Trust every repository that qualifies"))
        elif kind == "grants" and x.get("orchestrator") and x.get("actions"):
            out.append(_btn("grants", "Add the grant",
                            {"op": "add", "from": x["orchestrator"], "to": [project], "actions": list(x["actions"])},
                            "Let the orchestrator project %s %s sessions in %s?"
                            % (x["orchestrator"], "/".join(x["actions"]), project)))
    if project and "folder-missing" not in (f.get("kinds") or []):
        out.append(_btn("trust-ignore", "Ignore", {"folder": project},
                        "Stop reporting %s? Use this for a folder left untrusted on purpose." % project))
    return (" " + " ".join(dict.fromkeys(out))) if out else ""


def _permissions_section(v, live: bool = False) -> str:
    """The folder permissions monitor (hooks/gk_trustwatch.py): broken projects open at the top of the page, each
    with its age and its one fix; informational ones folded; what cleared once. Empty when nothing is found. With
    `live` (the served board), each finding carries its one-tap fixes (_permission_buttons)."""
    if not isinstance(v, dict):
        return ""
    found = [f for f in v.get("findings") or [] if isinstance(f, dict)]
    cleared = [c for c in v.get("cleared") or [] if isinstance(c, dict)]
    if not found and not cleared:
        return ""
    e = html.escape
    broken = [f for f in found if f.get("severity") == "broken"]
    info = [f for f in found if f.get("severity") != "broken"]
    out = ['<section id="folder-permissions"><h2 class="group">Folder permissions</h2>']
    if broken:
        out.append(f'<p class="meta warn">{len(broken)} project{"s" if len(broken) != 1 else ""} stuck: no session can '
                   "start or be steered there until this is fixed.</p><ul>")
        out += [f'<li class="warn">{e(str(f.get("text")))}{_permission_buttons(f) if live else ""}</li>'
                for f in broken]
        out.append("</ul>")
    if info:
        out.append(f"<details><summary>{len(info)} informational (nothing waits behind them)</summary><ul>")
        out += [f"<li>{e(str(f.get('text')))}{_permission_buttons(f) if live else ''}</li>" for f in info]
        out.append("</ul></details>")
    out += [f'<p class="meta">{e(str(c.get("text")))}</p>' for c in cleared]
    out.append('<p class="meta">A folder left untrusted on purpose (a third-party checkout, an SDK) can be marked '
               "ignore once: press its Ignore button on the served board (<code>trust ignore</code>).</p></section>")
    return "".join(out)


def _login_section(v) -> str:
    """The sign-in watch (hooks/gk_loginwatch.py): shown from the warning on, at the very top while it is urgent or
    lapsed or sessions are still signed out, with the numbered steps. Empty while the login is fine."""
    if not isinstance(v, dict):
        return ""
    rec = v.get("recovery") if isinstance(v.get("recovery"), dict) else {}
    c = rec.get("counts") or {}
    if v.get("state") not in ("warn", "urgent", "expired") and not v.get("lapse") and not (
            c.get("no_answer_yet") or c.get("still_signed_out")):
        return ""
    e = html.escape
    cls = "warn" if v.get("attention") else "meta"
    out = ['<section id="sign-in"><h2 class="group">Sign-in</h2>', f'<p class="{cls}">{e(str(v.get("text")))}</p>']
    if v.get("steps"):
        out.append("<ol>" + "".join(f"<li>{e(s.split('. ', 1)[-1])}</li>" for s in v["steps"]) + "</ol>")
    if c.get("delivered") or c.get("still_signed_out"):
        out.append('<p class="meta">Recovery: %d delivered, %d verified awake, %d with no answer yet, %d still '
                   "signed out</p>" % (c.get("delivered", 0), c.get("verified_awake", 0), c.get("no_answer_yet", 0),
                                      c.get("still_signed_out", 0)))
        names = (rec.get("unverified") or []) + (rec.get("still_signed_out") or []) + (rec.get("signed_out") or [])
        if names:
            out.append('<p class="meta warn">Not verified awake: ' + e(", ".join(map(str, names))) + "</p>")
    out.append("</section>")
    return "".join(out)


def _plan_section(v) -> str:
    """The plan status file (hooks/gk_planstatus.py): plan, usage, resets, next bill date and the credit estimate,
    each with its source and age, folded (it asks nothing)."""
    if not isinstance(v, dict) or not v.get("lines"):
        return ""
    e = html.escape
    return ('<section id="plan"><details><summary class="group">Plan and usage</summary>'
            + "".join(f'<p class="meta">{e(str(x))}</p>' for x in v["lines"]) + "</details></section>")


def _health_section(v) -> str:
    """The health check's status view: last run, each finding, the limits in force per project, recent changes."""
    if not isinstance(v, dict):
        return ""
    from interjector import health as HL
    if not v.get("ran"):
        return ('<section class="meta" id="health"><h2 class="group">Health check</h2>'
                "<p>No run yet: the orchestrator's poll runs it when it is due.</p></section>")
    n = len(v.get("findings") or [])
    head = (f"Last run {html.escape(str(v.get('ago')))}, every {html.escape(str(v.get('every_hours') or '?'))} h: "
            + (f"{n} finding{'s' if n != 1 else ''}" if n else "all healthy"))
    found = "".join(f'<li class="warn">{html.escape(str(f.get("text") or f.get("id")))}</li>'
                    for f in v.get("findings") or [])
    rows = "".join(
        f"<tr><td>{html.escape(str(p['project']))}</td><td>{HL._k(p.get('budget'))} "
        f"<small>{html.escape(str(p.get('budget_source') or ''))}</small></td>"
        f"<td>{HL._k(p.get('orchestrator_budget'))}</td><td>{HL._k(p.get('compact_at'))} "
        f"<small>{html.escape(str(p.get('compact_source') or ''))}</small></td><td>{HL._k(p.get('window'))}</td>"
        f"<td>{' · '.join(str((p.get('sessions') or {}).get(k, 0)) for k in HL.KINDS)}</td></tr>"
        for p in v.get("projects") or [])
    table = ('<div style="overflow-x:auto"><table><tr><th>Project</th><th>Budget</th><th>Orchestrator</th>'
             "<th>Compaction</th><th>Window</th><th>Orch · primary · sub</th></tr>" + rows + "</table></div>"
             if rows else "")
    ch = "".join(f"<li>{html.escape(time.strftime('%Y-%m-%d %H:%M', time.localtime(c.get('ts') or 0)))} "
                 f"{html.escape(str(c.get('project')))}: {html.escape(str(c.get('setting')))} "
                 f"{html.escape(str(c.get('old')))} → {html.escape(str(c.get('new')))} "
                 f"({html.escape(str(c.get('by')))})</li>" for c in v.get("changes") or [])
    return ('<section class="meta" id="health"><h2 class="group">Health check</h2>'
            f"<p>{head}</p>" + (f"<ul>{found}</ul>" if found else "") + table
            + _ci_share_table(v.get("ci_budget"))
            + (f"<p>Limit changes</p><ul>{ch}</ul>" if ch else "") + "</section>")


def branches_view(data: dict | None = None) -> dict | None:
    """Each project's branch and worktree counts from the close-out pass's last result (reconcile.json, #996):
    {at, limit, projects: [{project, branches, worktrees, orphans, over}]}, the projects over the limit first. None
    before the pass has counted anything. Reads the file only."""
    from interjector import reconcile as RC
    data = RC.load_result() if data is None else data
    counts = data.get("counts") if isinstance(data, dict) else None
    if not isinstance(counts, dict) or not counts:
        return None
    limit = RC.branch_limit()
    orphans: dict = {}
    for f in data.get("findings") or []:
        if isinstance(f, dict) and f.get("kind") == "branch-orphan":
            orphans[f.get("project")] = orphans.get(f.get("project"), 0) + 1
    rows = []
    for name, c in counts.items():
        if not isinstance(c, dict):
            continue
        b = c.get("branches") if isinstance(c.get("branches"), int) else 0
        rows.append({"project": str(name), "branches": b,
                     "worktrees": c.get("worktrees") if isinstance(c.get("worktrees"), int) else 0,
                     "orphans": orphans.get(name, 0), "over": bool(limit) and b > limit})
    rows.sort(key=lambda r: (not r["over"], -r["branches"], r["project"].lower()))
    return {"at": data.get("at"), "limit": limit, "projects": rows}


def _branches_section(v) -> str:
    """Branches and worktrees per project, the ones over dispatch.branch_limit marked: the close-out pass removes
    what is provably finished and hands each orphan to its project's session."""
    if not isinstance(v, dict) or not v.get("projects"):
        return ""
    lim = v.get("limit") or 0
    warn = ' class="warn"'
    rows = "".join(
        f'<tr{warn if r["over"] else ""}><td>{html.escape(r["project"])}</td><td>{r["branches"]}'
        f'{" (over " + str(lim) + ")" if r["over"] else ""}</td><td>{r["worktrees"]}</td><td>{r["orphans"]}</td></tr>'
        for r in v["projects"])
    over = sum(1 for r in v["projects"] if r["over"])
    head = (f"{over} project{'s' if over != 1 else ''} over the limit of {lim} branches" if over else
            (f"every project within the limit of {lim} branches" if lim else "no branch limit set"))
    return ('<section class="meta" id="branches"><h2 class="group">Branches</h2>'
            f"<p>{html.escape(head)}. Counted by the close-out pass at {html.escape(str(v.get('at') or '?'))}; it "
            "removes what is provably finished and hands each orphan to its project's session.</p>"
            '<div style="overflow-x:auto"><table><tr><th>Project</th><th>Branches</th><th>Worktrees</th>'
            "<th>Orphans</th></tr>" + rows + "</table></div></section>")


def _ci_share_table(rep) -> str:
    """Each project's hosted CI minutes this month against its reserved share (hooks/gk_cibudget.py); empty while
    no shares are set."""
    if not isinstance(rep, dict) or not rep.get("on"):
        return ""
    e = html.escape
    rows = list(rep.get("rows") or []) + ([rep["pool"]] if isinstance(rep.get("pool"), dict) else [])

    def cell(v, suffix=""):
        return "?" if v is None else e(f"{v:g}{suffix}" if isinstance(v, (int, float)) else str(v))

    body = ""
    for r in rows:
        cls = ' class="warn"' if r.get("state") in ("near", "over") else ""
        share = "no limit" if r.get("share") is None else cell(r.get("share"))
        body += (f"<tr{cls}><td>{e(str(r.get('project')))}</td><td>{cell(r.get('used'))}</td><td>{share}</td>"
                 f"<td>{cell(r.get('pct'), '%')}</td><td>{e(str(r.get('state')))}</td></tr>")
    note = f" ({e(str(rep['error']))})" if rep.get("error") else ""
    return (f"<p>Hosted CI shares, {e(str(rep.get('month')))}, minutes{note}</p>"
            '<div style="overflow-x:auto"><table><tr><th>Project</th><th>Used</th><th>Share</th><th>%</th>'
            "<th>State</th></tr>" + body + "</table></div>")


def render(board: dict, refresh: int | None = None, live: str | None = None) -> str:
    """The page. `live` is the board server's token: the page then carries the action buttons and the small
    script that posts them back to the server that sent it. Without it the page has no script at all."""
    now = board["generated"]
    c = board["counts"]
    rows = board["sessions"]
    n_wait = c.get("waiting", 0)
    owner = board.get("owner_queue") or []
    n_owner = len(owner)
    direct = [d for d in board.get("decisions") or [] if isinstance(d, dict) and d.get("kind") == "direct"]
    headline = (f"{n_wait} session{'s' if n_wait != 1 else ''} need{'s' if n_wait == 1 else ''} you"
                if n_wait else "Nothing is waiting on you" if not direct else
                f"{len(direct)} session{'s' if len(direct) != 1 else ''} need{'s' if len(direct) == 1 else ''} "
                "your own word")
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
    if board.get("owner_stale"):
        from interjector import ownerq as Q
        error += f'<p class="meta">{html.escape(Q.stale_line(board["owner_stale"]))}</p>'
    if board.get("usage"):
        hot = " STOP" in board["usage"] or " WARN" in board["usage"]
        error += f'<p class="meta{" warn" if hot else ""}">{html.escape(board["usage"])}</p>'
    error += _game_block(board.get("game"), now)
    error += _reruns_block(board.get("queue_reruns"))
    if live:
        error += ('<form id="ceilform" class="meta">Stop all projects at <input name="percent" type="number" min="1" '
                  'max="100" step="1" required style="width:4.5em"> % of the weekly plan '
                  '<button type="submit">Set</button></form>')
        error += _limits_block(board.get("usage_orders") or {}, rows)
        if board.get("switches"):
            error += _switches_block(board["switches"])
        if board.get("start_rules"):
            error += _start_rules_block(board["start_rules"])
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
    answers = _answers_section(board.get("answers") or [], board.get("answers_errors") or [], bool(live))
    if answers:
        cards = answers + "\n" + cards
    if owner or direct:
        recipients: dict = {}
        for r in rows:
            for ref in r.get("owner_items") or ():
                recipients.setdefault(str(ref), []).append(str(r.get("sessionId") or r.get("id") or ""))
        cards = ('<h2 class="group">Needs you</h2>\n' + _direct_cards(direct) + _owner_cards(owner, bool(live), recipients)
                 + '\n<h2 class="group">Sessions</h2>\n' + cards)
    perms = _permissions_section(board.get("folder_permissions"), bool(live))
    if perms:
        cards = perms + "\n" + cards          # a stuck project comes before everything else (broken first)
    signin = _login_section(board.get("login"))
    if signin:
        cards = signin + "\n" + cards         # a lapsing sign-in stops every project: first of all
    if live:
        cards = NEW_FORM + cards
    wk = board.get("week") if isinstance(board.get("week"), dict) else None
    if wk:
        cards += "\n" + _week_section(wk, bool(live))
    if isinstance(board.get("roadmap"), dict):
        picked = {str(p.get("ref") or "").lower() for p in (wk or {}).get("picks") or []}
        cards += "\n" + _roadmap_section(board["roadmap"], picked, bool(live))
    if board.get("open_work"):
        cards += "\n" + _work_list(board["open_work"])
    if board.get("accomplished"):
        cards += "\n" + _accomplished_section(board["accomplished"])
    if board.get("agent_jobs"):
        cards += "\n" + _agent_jobs_section(board["agent_jobs"], now)
    if board.get("health"):
        cards += "\n" + _health_section(board["health"])
    if board.get("branches"):
        cards += "\n" + _branches_section(board["branches"])
    if board.get("plan"):
        cards += "\n" + _plan_section(board["plan"])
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
  var cf = document.getElementById("ceilform");
  if (cf) cf.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var n = Number(new FormData(cf).get("percent"));
    if (!(n > 0 && n <= 100)) { say("failed: give a number from 1 to 100"); return; }
    if (cf.dataset.ask !== String(n)) { cf.dataset.ask = String(n); say("Press Set again to stop all projects at " + n + "% of the weekly plan"); return; }
    cf.dataset.ask = ""; post("ceiling", {percent: n});
  });
  var rf = document.getElementById("rotform");
  if (rf) rf.addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (rf.dataset.ask !== "1") { rf.dataset.ask = "1"; say("Press Rotate token again to replace the board's token: the old link stops working and this page moves to the new one"); return; }
    rf.dataset.ask = "";
    post("rotate-token", {}).then(function (j) { if (j && j.ok && j.link) location.replace(j.link); });
  });
  var lf = document.getElementById("limform");
  if (lf) lf.addEventListener("submit", function (ev) {
    ev.preventDefault();
    var f = new FormData(lf), op = f.get("op"), raw = String(f.get("value") || "").trim().toLowerCase();
    var b = {op: op, folder: String(f.get("folder") || "").trim()};
    if (op === "budget") { b.value = Number(raw); b.unit = f.get("unit"); }
    else if (op !== "lift") { b.value = raw === "none" ? "none" : Number(raw); }
    if (op === "ceiling" && !b.folder) b.folder = "all";
    var key = JSON.stringify(b);
    if (lf.dataset.ask !== key) { lf.dataset.ask = key; say("Press Apply again to confirm: " + op + " " + (b.folder || "") + " " + (b.value === undefined ? "" : b.value)); return; }
    lf.dataset.ask = ""; post("limits", b);
  });
  var of = document.getElementById("ordform");
  if (of) {
    of.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var ps = of.querySelector("select[name=project]");
      post("orders", ps && ps.value ? {on: true, project: ps.value} : {on: true});
    });
    document.getElementById("ordoff").addEventListener("click", function () { post("orders", {on: false}); });
  }
  // The owner's switches: every form and button asks once more before it posts.
  function twice(el, key, text) {
    if (el.dataset.ask !== key) { el.dataset.ask = key; say("Press again to confirm: " + text); return false; }
    el.dataset.ask = ""; return true;
  }
  document.querySelectorAll("form.swform").forEach(function (f) {
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var b = f.dataset.fixed ? JSON.parse(f.dataset.fixed) : {}, lists = (f.dataset.lists || "").split(","),
        nums = (f.dataset.nums || "").split(",");
      if (f.dataset.op) b.op = f.dataset.op;
      new FormData(f).forEach(function (v, k) {
        v = String(v).trim(); if (!v) return;
        if (lists.indexOf(k) >= 0) b[k] = v.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
        else if (nums.indexOf(k) >= 0) b[k] = Number(v);
        else b[k] = v;
      });
      if (twice(f, JSON.stringify(b), f.dataset.act + " " + JSON.stringify(b))) post(f.dataset.act, b);
    });
  });
  document.addEventListener("click", function (ev) {
    var s = ev.target.closest("button[data-sw]");
    if (s) { if (twice(s, s.dataset.body, s.dataset.confirm)) post(s.dataset.sw, JSON.parse(s.dataset.body)); return; }
    var b = ev.target.closest("button[data-act]"); if (!b) return;
    var a = b.dataset.act;
    if (a === "copy") { (navigator.clipboard ? navigator.clipboard.writeText(b.dataset.text) : Promise.reject()).then(
      function () { say("copied"); }, function () { say(b.dataset.text); }); }
    else if (a === "orders-pick") { post("orders", {on: true, project: b.dataset.project}); }
    else if (a === "attach") { say("claude attach " + b.dataset.id + (b.dataset.app ? "\\nor open " + b.dataset.app : "")); }
    else if (a === "message") { var t = window.prompt("Message to send"); if (t) post("message", {session: b.dataset.id, text: t}); }
    else if (a === "done") { post("done", {ref: b.dataset.ref}); }
    else if (a === "pick" || a === "unpick") { post(a, {ref: b.dataset.ref}).then(function (j) {
      if (j && j.ok) { b.dataset.act = a === "pick" ? "unpick" : "pick"; b.textContent = a === "pick" ? "Unpick" : "Pick"; } }); }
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
