"""The folder permissions monitor: every project the dispatcher knows where a session cannot start, or cannot be
steered, because a permission is missing, and what waits behind it.

Per project (dispatch's records in roles.json, the orchestrator project, and the repositories `trust status` finds
under the `trusted` and `per-project` roots and directly under the projects root, since a project nobody could start
a session in has no record; a linked worktree folds into the main checkout it was made from, so a project's
worktrees are counted under it, never listed one by one) it reads:

- Claude Code's folder trust (gk_trust.trust_state): `claude --bg` refuses a folder whose prompt was never
  accepted. A worktree shares its main checkout's answer.
- The folder's trust level (gk_trust, [[trust]] in the grants file) and why it does not qualify: the origin's
  owner is not in the root's owners, it has no remote, it is under no root, or the root is `never`.
- The orchestration grants spawn, message and stop from the orchestrator project to it (gk_grants.decide).
- The work behind it, from local files only (no GitHub call): open items in core's work cache
  ($GNOMONKIT_HOME/work/items.json) for its origin repository, and sessions dispatch started there that have not
  finished (started in the last ASKED_DAYS days).

A blocking gap with work behind it is **broken**: it is reported again every day it stays open, with its age in
days. A gap with nothing behind it is **informational**, reported once; so is a `never` level, which the user set
on purpose. A folder the user marked ignore (IGNORE_FILE, written only by `gnomonkit trust ignore`, the user's
switch) is not reported. A finding that clears is reported once as cleared.

Each finding carries the fix that needs the least from the user: Trust now on the board (the existing folder
trust switch) where it would trust the folder, otherwise the single command and the folder to run it in.

This module only reads permissions; it never changes trust, grants or settings. It writes one file of its own,
STATE_FILE (when each finding was first seen, and what cleared), which says nothing about what is allowed. Two
byte-identical copies ship, in plugins/core/hooks/ (`gnomonkit trust monitor`) and plugins/interjector/hooks/
(the poll, the board, the health check); a test fails when they differ. Standard library only, no work at import
time, and nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone

import gk_grants as G
import gk_trust as T

DAY_S = 86400.0
ASKED_DAYS = 7                 # a session dispatch started this recently, and not finished, counts as asked for
CLEARED_KEEP_S = DAY_S         # how long a cleared finding stays in the result (the poll reports it once)
SCAN_S = 20.0                  # the folder scan stops after this long (and at gk_trust.SCAN_MAX folders per root)
STEER = ("spawn", "message", "stop")
BROKEN, INFO = "broken", "info"
KEY = "trustmon|"              # the poll's key prefix
STATE_FILE = ("dispatch", "trust-monitor.json")
IGNORE_FILE = "monitor-ignore.json"     # under gk_trust.trust_home(), the folder the core guard keeps agents out of


# ---- files -----------------------------------------------------------------------------------------------------
def state_path() -> str:
    return os.path.join(G.gnomonkit_home(), *STATE_FILE)


def ignore_path() -> str:
    return os.path.join(T.trust_home(), IGNORE_FILE)


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: str, data: dict) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def load_ignores(path: str | None = None) -> dict:
    """{norm(folder): {"folder", "at", "why"}}: the folders the user marked ignore."""
    raw = _read_json(path or ignore_path()).get("folders")
    out = {}
    for k, v in (raw or {}).items() if isinstance(raw, dict) else ():
        if isinstance(v, dict) and isinstance(v.get("folder"), str) and v["folder"].strip():
            out[G.norm(v["folder"])] = v
    return out


def save_ignores(ignores: dict, path: str | None = None) -> bool:
    """Write the ignore marks. Only `gnomonkit trust ignore` (the user's switch) calls this."""
    return _write_json(path or ignore_path(), {"version": 1, "folders": {G.norm(v["folder"]): v
                                                                          for v in ignores.values()}})


def ignored_by(project: str, ignores: dict) -> str | None:
    """The ignored folder that covers `project` (itself or a parent), else None."""
    p = G.norm(project)
    for k, v in ignores.items():
        if p == k or p.startswith(k.rstrip("/") + "/"):
            return v["folder"]
    return None


# ---- which projects ---------------------------------------------------------------------------------------------
def fold(folder) -> str:
    """A folder as its project: the repository root, and for a linked worktree the main checkout it was made
    from (a worktree path whose folder is gone still folds by its form). Resolved, for showing."""
    p = G.worktree_home(G.resolve(folder))
    root = T.repo_root_of(p) if os.path.isdir(p) else None
    if not root:
        return p
    main = T.main_checkout(root)
    return main or root


def worktree_count(project: str) -> int:
    """How many linked worktrees the repository has (its git folder's worktrees/ entries)."""
    gdir = T.git_dir(project)
    try:
        return sum(1 for e in os.scandir(os.path.join(gdir, "worktrees")) if e.is_dir()) if gdir else 0
    except OSError:
        return 0


def scanned_repos(levels, deadline: float | None = None) -> tuple:
    """([repository roots], complete): what `trust status` lists under the `trusted` and `per-project` roots (the
    same scan, SYNC_DEPTH plain folders down) and directly under the projects root. A project nobody could start a
    session in has no dispatch record, so the records alone would never show it."""
    out, complete = [], True
    roots = [r.root for r in (levels.roots if levels.ok else []) if r.level != "never"]
    for root in roots:
        if os.path.isdir(root):
            found, done = T.find_repos(root, T.SYNC_DEPTH, deadline, nested=False)
            out += found
            complete = complete and done
    pr = G.default_root()
    if pr and os.path.isdir(pr):
        found, done = T.find_repos(pr, 1, deadline, nested=False)
        out += found
        complete = complete and done
    return out, complete


def known_projects(store: dict, orchestrator: str = "", extra=()) -> list:
    """The project folders to watch, resolved and folded, each once, only those that exist."""
    raw = [str(r.get("project")) for r in (store or {}).values() if isinstance(r, dict) and r.get("project")]
    raw += [orchestrator] if orchestrator else []
    raw += [str(x) for x in extra if x]
    out, seen = [], set()
    for c in dict.fromkeys(raw):     # many records name the same folder: fold each spelling once
        try:
            p = fold(c)
        except (OSError, ValueError):
            continue
        k = G.norm(p)
        if k in seen or not os.path.isdir(p):
            continue
        seen.add(k)
        out.append(p)
    return out


# ---- what waits behind a project --------------------------------------------------------------------------------
def origin_repo(project: str) -> str | None:
    """owner/name of the project's origin remote, as the work cache keys it, else None. Never the URL."""
    urls = (T.remotes(project) or {}).get("origin") or []
    for url in urls:
        if T.parse_remote(url) is None:
            continue
        tail = re.split(r"[/:\\]", url.split("?", 1)[0].split("#", 1)[0].rstrip("/"))
        parts = [x for x in tail if x]
        if len(parts) >= 2:
            name = parts[-1][:-4] if parts[-1].lower().endswith(".git") else parts[-1]
            owner = T.parse_remote(url)[1]
            return "%s/%s" % (owner, name) if name else None
    return None


def work_cache() -> dict | None:
    """{owner/name (lower-case): {"items": [open item summaries], "read_at": epoch or None}} from core's work cache,
    or None when there is no cache at all. Every state but closed counts as open work: an item that is active,
    blocked or in review still waits on the project. The cache is refreshed by core's `work` commands, never here."""
    path = os.path.join(G.gnomonkit_home(), "work", "items.json")
    if not os.path.isfile(path):
        return None
    data = _read_json(path)
    out = {}
    for repo, entry in (data.get("repos") or {}).items() if isinstance(data.get("repos"), dict) else ():
        if not isinstance(entry, dict):
            continue
        items = [i for i in entry.get("items") or [] if isinstance(i, dict) and i.get("state") != "closed"]
        out[str(repo).lower()] = {"items": items, "read_at": _epoch(entry.get("read_at"))}
    return out


def _epoch(iso) -> float | None:
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def asked_map(store: dict, now: float) -> dict:
    """{norm(project folder): [session names]} for the sessions dispatch started in the last ASKED_DAYS days that have
    not finished, built once per pass. Each record's folder is folded once; a folder that is gone keeps its own path
    (fold reads it by its form), so missing_folders() can name it."""
    out: dict = {}
    for key, r in (store or {}).items():
        if not isinstance(r, dict) or not r.get("project"):
            continue
        if any(r.get(x) for x in ("done", "merged", "stopped", "retired")):
            continue
        t = _epoch(r.get("started"))
        if t is None or now - t > ASKED_DAYS * DAY_S:
            continue
        try:
            k = G.norm(fold(r["project"]))
        except (OSError, ValueError):
            continue
        out.setdefault(k, set()).add(str(r.get("name") or key))
    return {k: sorted(v) for k, v in out.items()}


def asked_sessions(store: dict, project: str, now: float, asked: dict | None = None) -> list:
    """Names of sessions dispatch started for `project` in the last ASKED_DAYS days that have not finished."""
    return list((asked if asked is not None else asked_map(store, now)).get(G.norm(project), []))


WORK_STALE_S = 3 * DAY_S       # a repository's entry in the work cache older than this says nothing about today


def work_behind(project: str, store: dict, cache: dict | None, now: float, paused: bool = False,
                asked: dict | None = None) -> dict:
    """What waits behind `project`. `unknown` says why the open items can't be told (the cache entry is too old, or
    there is no cache at all); a stale entry's items are not counted, so a closed item never reads as open work."""
    repo = origin_repo(project)
    entry = (cache or {}).get(repo.lower()) if repo else None
    unknown = ""
    items: list = []
    if cache is None:
        unknown = "no work list on this machine yet (core's `work` commands write it)"
    elif entry is not None:
        age = now - entry["read_at"] if isinstance(entry.get("read_at"), (int, float)) else None
        if age is None or age > WORK_STALE_S:
            unknown = ("its work list is %d days old" % int(age // DAY_S) if age is not None
                       else "its work list has no date") + " (`gnomonkit work list` in the project refreshes it)"
        else:
            items = entry["items"]
    sessions = asked_sessions(store, project, now, asked)
    stale_entry = bool(unknown) and cache is not None
    return {"repo": repo, "items": len(items), "refs": ["%s#%s" % (repo, i.get("number")) for i in items[:3]],
            "sessions": sessions, "paused": paused, "unknown": unknown,
            # A stale entry means work was there when it was read: the project stays on top until it is known again.
            "any": not paused and bool(items or sessions or stale_entry)}


def work_text(w: dict) -> str:
    bits = []
    if w.get("unknown"):
        bits.append("work unknown: " + w["unknown"])
    if w.get("items"):
        bits.append("%d open work item%s (%s%s)" % (w["items"], "" if w["items"] == 1 else "s",
                                                     ", ".join(w["refs"]), ", ..." if w["items"] > len(w["refs"]) else ""))
    if w.get("sessions"):
        bits.append("session%s asked for: %s" % ("" if len(w["sessions"]) == 1 else "s", ", ".join(w["sessions"][:3])))
    if w.get("paused"):
        bits.append("the project is paused")
    return "; ".join(bits) or "no open work"


# ---- the gaps ---------------------------------------------------------------------------------------------------
def _gap(kind: str, text: str, fix: str, blocking: bool = True, **data) -> dict:
    return {"kind": kind, "text": text, "fix": fix, "blocking": blocking, **({"data": data} if data else {})}


def _owner_fix(owner: str, root: str, prog: str) -> str:
    return ('add %s to the owners of %s: press "Add %s to trusted owners" on the board (Folder permissions), or in a '
            'terminal: %s trust owner-add --root "%s" --owner %s' % (owner, root, owner, prog, root, owner))


def _claude_once(project: str) -> str:
    return "open a terminal in %s and run: claude (accept its trust prompt once; it covers the worktrees too)" % project


def trust_gaps(project: str, levels, cfg, prog: str) -> list:
    """The folder-trust gaps for one project: [] when Claude Code trusts it."""
    state = T.trust_state(project, cfg)
    gov = T.governing(project, levels) if levels.ok else None
    if gov is not None and gov.level == "never":
        return [_gap("level-never", "its folder-trust level is never (under %s), so no session is started there"
                     % gov.root, "if that is no longer wanted, change the level in a terminal: %s setup security"
                     % prog, blocking=False, root=gov.root)]
    if state is None:
        return [_gap("trust-unknown", "Claude Code's file can't be read (%s), so its folder trust is unknown"
                     % (cfg.problem or "unreadable"), "start Claude Code once, so it writes its file", blocking=False)]
    if state:
        if gov is None or gov.level != "trusted":
            return []
        ok, why = T.qualifies(project, gov)
        if ok:
            return []
        # Trusted by hand, but the level does not cover it: a new clone or a fresh worktree folder of it is not
        # trusted for the user, so the next start there can be refused. Not blocking today.
        m = re.match(r"origin's owner (\S+) is not in owners", why)
        fix = (_owner_fix(m.group(1), gov.root, prog) if m else "in a terminal: %s setup security" % prog)
        return [_gap("level", "Claude Code trusts it, but its folder-trust level does not (%s, under the trusted root "
                     "%s), so a new clone of it is not trusted for you" % (why, gov.root), fix, blocking=False,
                     root=gov.root, **({"owner": m.group(1)} if m else {}))]
    note = T.trust_note(project, cfg)
    head = "Claude Code's folder trust is NOT accepted, so claude --bg refuses it" + ("; " + note if note else "")
    if gov is None:
        return [_gap("trust", head + " (it is under no folder-trust root)", _claude_once(project))]
    if gov.level != "trusted":
        return [_gap("trust", head + " (its root %s is per-project)" % gov.root, _claude_once(project))]
    ok, why = T.qualifies(project, gov)
    if ok:
        reach = T.sync_reach(project, gov.root)
        if reach is not None:
            sync = "%s trust sync%s" % (prog, " --depth %d" % reach if reach else "")
            return [_gap("trust", head + " (it qualifies under %s: %s)" % (gov.root, why),
                         "press Trust now on the board (Switches: folder trust), or in a terminal: %s" % sync,
                         root=gov.root, depth=reach)]
        return [_gap("trust", head + " (it qualifies, but no trust sync scan of %s reaches it)" % gov.root,
                     _claude_once(project))]
    m = re.match(r"origin's owner (\S+) is not in owners", why)
    if m:
        return [_gap("owner-not-listed", head + " (%s under the trusted root %s)" % (why, gov.root),
                     "%s, then press Trust now on the board (that covers its worktrees and every other clone from "
                     "that owner there); or %s" % (_owner_fix(m.group(1), gov.root, prog), _claude_once(project)),
                     root=gov.root, owner=m.group(1))]
    return [_gap("trust", head + " (%s, under the trusted root %s)" % (why, gov.root), _claude_once(project))]


def grant_gaps(project: str, orchestrator: str, loaded, prog: str) -> list:
    """The orchestration grants the orchestrator project lacks to start, message and stop sessions in `project`."""
    if not orchestrator or G.norm(orchestrator) == G.norm(project):
        return []
    missing = [a for a in STEER if not G.decide(orchestrator, project, a, loaded=loaded).allowed]
    if not missing:
        return []
    acts = ",".join(missing)
    why = ("no grant allows it" if loaded.usable or loaded.status == "missing"
           else "the grants file %s is %s: %s" % (loaded.path, loaded.status, "; ".join(loaded.problems)[:200]))
    return [_gap("grants", "the orchestrator project %s may not %s sessions here (%s)"
                 % (orchestrator, "/".join(missing), why),
                 "add the grant on the board (Switches: grants, from %s to %s, actions %s), or in a terminal: "
                 '%s grants add --from "%s" --to "%s" --actions %s'
                 % (orchestrator, project, acts, prog, G.pattern_text(orchestrator), G.pattern_text(project), acts),
                 orchestrator=orchestrator, actions=missing)]


def levels_gap(levels, prog: str) -> list:
    if levels.status in ("ok", "missing"):
        return []
    return [_gap("levels", "the folder-trust levels in %s are %s (%s), so session-dispatch starts no session"
                 % (levels.path, levels.status, "; ".join(levels.problems)[:200]),
                 "fix the file in an editor, or in a terminal: %s setup security" % prog)]


# ---- one pass ---------------------------------------------------------------------------------------------------
def _day(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


def finding_line(f: dict) -> str:
    gaps = "; ".join(g["text"] for g in f["gaps"])
    fixes = " | ".join(dict.fromkeys(g["fix"] for g in f["gaps"]))
    wt = " (and its %d worktree%s)" % (f["worktrees"], "" if f["worktrees"] == 1 else "s") if f.get("worktrees") else ""
    if f["severity"] == BROKEN:
        return ("folder permissions: BROKEN, day %d: %s%s: %s; stuck behind it: %s; fix: %s"
                % (f["days"], f["project"], wt, gaps, work_text(f["work"]), fixes))
    return "folder permissions: %s%s: %s (%s); fix: %s" % (f["project"], wt, gaps, work_text(f["work"]), fixes)


_UNSET = object()
SCAN_EVERY_S = 3600.0          # the folder scan is reused for this long; the dispatch records are read every pass
KEEP_UNSEEN_S = 14 * DAY_S     # a finding not seen in a pass (scan cut short, folder briefly gone) keeps its age this long


def _scan(levels, st: dict, now: float, scan_s: float) -> tuple:
    """(repositories, complete, from_cache): the folder scan, reused from STATE_FILE while it is younger than
    SCAN_EVERY_S and complete, so a poll every few minutes walks the roots at most once an hour."""
    last = st.get("scan") if isinstance(st.get("scan"), dict) else {}
    at = last.get("at")
    if (isinstance(at, (int, float)) and 0 <= now - at < SCAN_EVERY_S and last.get("complete")
            and isinstance(last.get("repos"), list)):
        return [str(x) for x in last["repos"]], True, True
    found, complete = scanned_repos(levels, time.monotonic() + scan_s)
    return found, complete, False


def missing_folders(asked: dict, projects: list, ignores: dict) -> list:
    """Folders that unfinished session records point at but that no longer exist (moved or deleted): nothing can
    start there, and the records alone would otherwise drop them silently."""
    have = {G.norm(p) for p in projects}
    out = []
    for k, names in sorted(asked.items()):
        if k in have or os.path.isdir(k) or ignored_by(k, ignores):
            continue
        out.append((k, names))
    return out


def check(store: dict | None = None, now: float | None = None, orchestrator: str | None = None, extra=(),
          paused=(), state: dict | None = None, save: bool = True, prog: str | None = None,
          ignores: dict | None = None, cfg=None, levels=None, loaded=None, cache=_UNSET, scan: bool = True,
          scan_s: float = SCAN_S) -> dict:
    """One pass over every known project. Returns {"ran", "checked", "findings", "cleared", "ignored",
    "orchestrator", "broken", "informational", "complete", "took_s", "work_list"}; `findings` broken first. Updates
    STATE_FILE (first-seen dates, cleared findings, the reused scan) unless `save` is False. STATE_FILE is a cache
    of what the monitor saw, not a record of what is allowed. Everything it reads can be passed in, for tests."""
    t0 = time.monotonic()
    now = time.time() if now is None else now
    store = G.roles_store() if store is None else store
    if orchestrator is None:
        orchestrator = G.orchestrator_project(store)[0] or ""
    orchestrator = fold(orchestrator) if orchestrator else ""
    prog = prog or G.gnomonkit_prog()
    ignores = load_ignores() if ignores is None else ignores
    cfg = T.read_claude_config() if cfg is None else cfg
    levels = T.load_levels() if levels is None else levels
    loaded = G.load() if loaded is None else loaded
    cache = work_cache() if cache is _UNSET else cache
    st = _read_json(state_path()) if state is None else state
    seen = st.get("open") if isinstance(st.get("open"), dict) else {}
    paused_keys = {str(x).strip().lower() for x in paused if str(x).strip()}
    paused_paths = {G.norm(x) for x in paused if os.path.isabs(str(x))}
    findings, ignored = [], []
    found, complete, reused = _scan(levels, st, now, scan_s) if scan else ([], True, False)
    projects = known_projects(store, orchestrator, list(extra) + found)
    asked = asked_map(store, now)
    shared = levels_gap(levels, prog)

    def first_of(k):
        prev = seen.get(k) if isinstance(seen.get(k), dict) else {}
        return float(prev["first"]) if isinstance(prev.get("first"), (int, float)) else now

    for p in projects:
        k = G.norm(p)
        ig = ignored_by(p, ignores)
        if ig:
            ignored.append({"project": p, "by": ig})
            continue
        gaps = list(shared) + trust_gaps(p, levels, cfg, prog) + grant_gaps(p, orchestrator, loaded, prog)
        if not gaps:
            continue
        is_paused = os.path.basename(p).lower() in paused_keys or k in paused_paths
        work = work_behind(p, store, cache, now, paused=is_paused, asked=asked)
        blocking = any(g["blocking"] for g in gaps)
        first = first_of(k)
        findings.append({"key": k, "project": p, "name": os.path.basename(p),
                         "severity": BROKEN if blocking and work["any"] else INFO, "gaps": gaps,
                         "kinds": sorted({g["kind"] for g in gaps}), "work": work, "worktrees": worktree_count(p),
                         "first_seen": first, "days": int(max(0.0, now - first) // DAY_S) + 1})
    for k, names in missing_folders(asked, projects, ignores):
        first = first_of(k)
        gap = _gap("folder-missing", "the folder is gone (moved or deleted), and %d unfinished session record%s "
                   "point%s at it" % (len(names), "" if len(names) == 1 else "s", "s" if len(names) == 1 else ""),
                   "put the folder back, or tell the orchestrator where the project moved to (dispatch's records "
                   "still name this path)")
        is_paused = os.path.basename(k).lower() in paused_keys or k in paused_paths
        work = {"repo": None, "items": 0, "refs": [], "sessions": names, "paused": is_paused, "unknown": "",
                "any": not is_paused}
        findings.append({"key": k, "project": k, "name": os.path.basename(k), "severity": BROKEN if work["any"] else INFO,
                         "gaps": [gap], "kinds": ["folder-missing"], "work": work, "worktrees": 0,
                         "first_seen": first, "days": int(max(0.0, now - first) // DAY_S) + 1})
    for f in findings:
        f["text"] = finding_line(f)
    findings.sort(key=lambda f: (f["severity"] != BROKEN, -f["days"], f["project"].lower()))
    open_now = {f["key"] for f in findings}
    skipped = {G.norm(i["project"]) for i in ignored}
    cleared = [c for c in (st.get("cleared") or []) if isinstance(c, dict) and now - float(c.get("at") or 0) < CLEARED_KEEP_S
               and c.get("key") not in open_now]
    known = {G.norm(p) for p in projects}
    new_open = {f["key"]: {"project": f["project"], "first": f["first_seen"], "last": now,
                           "severity": f["severity"], "kinds": f["kinds"]} for f in findings}
    for k, v in seen.items():
        if k in open_now or not isinstance(v, dict) or k in skipped:
            continue                  # still open, or ignored now: an ignored folder is dropped, not "fixed"
        if k in known:
            first = v.get("first") if isinstance(v.get("first"), (int, float)) else now
            days = int(max(0.0, now - first) // DAY_S) + 1
            cleared.append({"key": k, "project": v.get("project") or k, "first": first, "at": now,
                            "kinds": v.get("kinds") or [],
                            "text": "folder permissions: %s is fixed (%s cleared after %d day%s)"
                                    % (v.get("project") or k, ", ".join(v.get("kinds") or ["the gap"]), days,
                                       "" if days == 1 else "s")})
            continue
        # Not seen this pass (a scan cut short, a folder briefly unreachable, records pruned): keep its age, so the
        # day count does not start again when it comes back; forget it once it has been away KEEP_UNSEEN_S.
        last = v.get("last") if isinstance(v.get("last"), (int, float)) else now
        if now - last <= KEEP_UNSEEN_S:
            new_open[k] = dict(v, last=last, unseen=True)
    st = {"version": 1, "ran": now, "open": new_open, "cleared": cleared,
          "scan": {"at": now if not reused else (st.get("scan") or {}).get("at", now), "repos": found,
                   "complete": complete}}
    result = {"ran": now, "checked": len(projects), "findings": findings, "cleared": cleared, "ignored": ignored,
              "orchestrator": orchestrator or None, "complete": complete,
              "work_list": "missing" if cache is None else "ok",
              "broken": sum(1 for f in findings if f["severity"] == BROKEN),
              "informational": sum(1 for f in findings if f["severity"] == INFO),
              "took_s": round(time.monotonic() - t0, 3), "scan_reused": reused}
    st["result"] = result
    if save:
        _write_json(state_path(), st)
    if state is not None:
        state.clear()
        state.update(st)
    return result


LAST_FRESH_S = 3600.0          # the board and the health check read the last pass while it is this recent


def last_result(now: float | None = None, max_age_s: float = LAST_FRESH_S) -> dict | None:
    """The last saved pass (the poll runs one every poll), or None when there is none this recent."""
    now = time.time() if now is None else now
    r = _read_json(state_path()).get("result")
    if not isinstance(r, dict) or not isinstance(r.get("ran"), (int, float)) or now - r["ran"] > max_age_s:
        return None
    return r


def current(now: float | None = None) -> dict:
    """The last pass while it is fresh, else a new one that saves nothing (a board refresh is not a tick)."""
    return last_result(now) or check(now=now, save=False)


def poll_rows(result: dict | None) -> list:
    """(key, line) per finding for the orchestrator's poll: a broken one is keyed by the day, so it wakes again every
    day it stays open; an informational one once per set of gaps; a cleared one once."""
    out = []
    if not isinstance(result, dict):
        return out
    day = _day(float(result.get("ran") or time.time()))
    for f in result.get("findings") or []:
        if f.get("severity") == BROKEN:
            out.append(("%s%s|%s" % (KEY, f["key"], day), f["text"]))
        else:
            out.append(("%s%s|info|%s" % (KEY, f["key"], ",".join(f.get("kinds") or [])), f["text"]))
    for c in result.get("cleared") or []:
        out.append(("%s%s|cleared|%s" % (KEY, c.get("key"), c.get("first")), c.get("text") or ""))
    return out


def summary_line(result: dict) -> str:
    n = result.get("checked", 0)
    b, i, ig = result.get("broken", 0), result.get("informational", 0), len(result.get("ignored") or [])
    if not n:
        return "folder permissions: no known projects to check (dispatch has started none, and no orchestrator is set)"
    line = ("folder permissions: %d project%s checked: %d broken, %d informational, %d ignored"
            % (n, "" if n == 1 else "s", b, i, ig))
    if not result.get("complete", True):
        line += "; the folder scan stopped early (too many folders, or too slow), so some projects may be missing"
    if result.get("work_list") == "missing":
        line += "; there is no work list on this machine yet, so open work is known only from dispatch's records"
    return line
