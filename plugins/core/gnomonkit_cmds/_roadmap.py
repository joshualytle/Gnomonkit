"""`gnomonkit work roadmap` and `gnomonkit work week`: what each product has ahead, and the owner's picks for
this week, priced with the estimates (docs/ROADMAP.md).

    gnomonkit work roadmap [--repo R | --all] [--fresh] [--json]
    gnomonkit work week [show] [--json]
    gnomonkit work week suggest [--json]                      read-only: what would fit this week
    gnomonkit work week pick REF...  | unpick REF... | clear  the owner's picks             terminal only

A product is a repository. The list is derived from what is already set: the profile's projects.repos and
work.repo, the folders of the dispatch plan_projects setting, the usage allocation's project folders, and
the folders dispatch sessions ran in (each folder's GitHub origin). No new setting.

The week is the plan's 7-day window when the plan meter has a reading, else the UTC ISO week. Picks are
kept in $GNOMONKIT_HOME/work/week-picks.json, one list per week. Only the owner changes them: `pick`,
`unpick` and `clear` run only where stdin and stdout are a terminal (an agent's shell is not), or from the
board server, which proves itself with the board token. The core guard hook blocks agents from running
them or editing the file. Each change is logged to $GNOMONKIT_HOME/work/audit.jsonl. A pick is the owner's
priority for the week, not an order to start anything.

GitHub reads are bounded (at most MAX_REPOS repositories, 3 calls each) and cached for CACHE_TTL_S; a
repository that cannot be read is named in `unreadable`, and its last good copy is used when there is one.
"""
from __future__ import annotations

import hmac
import json
import math
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import _common as C
from . import _plan as P
from . import _work_cost as K
from . import _work_estimate as E
from . import _work_source as W

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_grants as G  # noqa: E402
import gk_usage as U  # noqa: E402

V = 1
CACHE_TTL_S = 600
MAX_REPOS = 12
MAX_FOLDERS = 40
HISTORY_WEEKS = 4
OPEN_LIMIT = 200
CLOSED_LIMIT = 100
KEEP_WEEKS = 6
WEEK_S = U.WEEK_S
NOT_AN_ORDER = "A pick is the owner's priority for the week, not an order to start anything."
_REMOTE = re.compile(r"github\.com[:/](?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_FIELDS_OPEN = "number,title,body,state,labels,milestone,createdAt,closedAt,comments"
_FIELDS_CLOSED = "number,title,body,state,labels,milestone,createdAt,closedAt"


def _iso(t) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None


def _day(t) -> str | None:
    return time.strftime("%Y-%m-%d", time.gmtime(t)) if t else None


# ---- the week ----------------------------------------------------------------------------------------
def week(now: float | None = None, meter: dict | None = None) -> dict:
    """{"id", "start", "end", "source", "used_pct"}: the plan's 7-day window when the meter has a reading,
    else the UTC ISO week (used_pct None)."""
    now = time.time() if now is None else now
    meter = U.read_meter(now) if meter is None else meter
    seven = (meter or {}).get("seven_day")
    if seven:
        end = float(seven["resets"])
        return {"id": U.plan_id(end), "start": end - WEEK_S, "end": end, "source": "plan window",
                "used_pct": float(seven["pct"])}
    wid = U.week_id(now)
    start, end = U.iso_week_bounds(wid)
    return {"id": wid, "start": start, "end": end, "source": "ISO week", "used_pct": None}


def _week_out(wk: dict) -> dict:
    return {"id": wk["id"], "start": _iso(wk["start"]), "end": _iso(wk["end"]), "source": wk["source"],
            "used_pct": wk["used_pct"]}


# ---- products ----------------------------------------------------------------------------------------
_REPO_OF: dict = {}


def repo_of_folder(folder: str) -> str | None:
    """owner/name of a folder's GitHub origin, or None (looked up once per process)."""
    key = os.path.normcase(os.path.abspath(folder))
    if key not in _REPO_OF:
        repo = None
        if os.path.isdir(folder):
            try:
                r = subprocess.run(["git", "remote", "get-url", "origin"], cwd=folder, capture_output=True,
                                   text=True, timeout=10, stdin=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                m = _REMOTE.search(r.stdout.strip()) if r.returncode == 0 else None
                repo = m.group("repo") if m else None
            except (OSError, subprocess.SubprocessError):
                repo = None
        _REPO_OF[key] = repo
    return _REPO_OF[key]


def _list_setting(raw) -> list:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [x.strip() for x in str(raw or "").split(",") if x.strip()]


def _plan_folders() -> list:
    raw = (os.environ.get("GNOMONKIT_DISPATCH_PLAN_PROJECTS") or "").strip() or C.profile_value("dispatch.plan_projects")
    return _list_setting(raw)


def _session_folders() -> list:
    try:
        with open(os.path.join(C.gnomonkit_home(), "dispatch", "roles.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    recs = [r for r in (data.values() if isinstance(data, dict) else []) if isinstance(r, dict)]
    recs.sort(key=lambda r: str(r.get("started") or ""), reverse=True)
    out = []
    for r in recs:
        f = r.get("project")
        if isinstance(f, str) and f and f not in out:
            out.append(f)
        if len(out) >= MAX_FOLDERS:
            break
    return out


def products(alloc=None) -> list:
    """[{"repo", "folders", "sources"}] in a stable order: settings first, then folders."""
    out: dict = {}

    def add(repo, source, folder=None):
        if not isinstance(repo, str) or "/" not in repo or W.is_ado(repo):
            return
        p = out.setdefault(repo.lower(), {"repo": repo, "folders": [], "sources": []})
        if source not in p["sources"]:
            p["sources"].append(source)
        if folder and folder not in p["folders"]:
            p["folders"].append(folder)

    for r in _list_setting(C.checked_profile_value("projects.repos")):
        add(r, "projects.repos")
    add(C.checked_profile_value("work.repo"), "work.repo")
    alloc = U.load() if alloc is None else alloc
    folders = [(f, "plan_projects") for f in _plan_folders()]
    folders += [(p.get("folder"), "usage allocation") for p in (alloc.projects if alloc.ok else [])]
    folders += [(f, "sessions") for f in _session_folders()]
    for folder, source in folders:
        if isinstance(folder, str) and folder:
            add(repo_of_folder(folder), source, folder)
    return list(out.values())


# ---- weekly percent per product ----------------------------------------------------------------------
def capacities(prods: list, alloc, rate: dict) -> dict:
    """{repo.lower(): {"weekly_pct", "basis", "text"}}: the usage share when one is set, else an even split of
    what the shares leave of the week (the owner's overall ceiling, or 100%)."""
    ceil = U.ceilings(alloc).get("all") if alloc.ok else None
    total = float(ceil) if isinstance(ceil, (int, float)) else 100.0
    rpp = (rate or {}).get("usd_per_pct")
    out, unset = {}, []
    for p in prods:
        share = None
        if alloc.ok:
            for f in p["folders"]:
                entry = alloc.project_for(f)
                if entry is not None:
                    share = float(entry.get("share") or 0)
                    break
        if share is None:
            unset.append(p)
            continue
        if alloc.unit == "plan":
            pct = alloc.budget * share / 100.0
        elif alloc.unit == "usd" and rpp:
            pct = alloc.budget * share / 100.0 / rpp
        else:
            pct = None
        out[p["repo"].lower()] = {"weekly_pct": None if pct is None else round(pct, 2), "basis": "share",
                                  "text": "its usage share (%g%% of the %s budget)" % (share, alloc.unit)}
    used = sum(c["weekly_pct"] or 0 for c in out.values())
    left = max(0.0, total - used)
    for p in unset:
        each = left / len(unset)
        out[p["repo"].lower()] = {"weekly_pct": round(each, 2), "basis": "even split",
                                  "text": "an even split of the %.0f%% the shares leave of the week, across %d "
                                          "product%s" % (left, len(unset), "" if len(unset) == 1 else "s")}
    return out


# ---- GitHub reads, cached ----------------------------------------------------------------------------
def cache_path(repo: str) -> str:
    return os.path.join(C.gnomonkit_home(), "work", "roadmap-cache", re.sub(r"[^A-Za-z0-9_.-]", "__", repo) + ".json")


def _read_repo(repo: str, fresh: bool = False) -> dict:
    """The open and recently closed work items and the milestones. Through the repository's shared snapshot and
    conditional REST reads (_gh_snapshot) where they are used, else gh's own lists as before."""
    from . import _gh_snapshot as S
    gh = W.gh_json
    opened = S.open_issues(repo, W.WORK_LABEL, fresh=fresh)
    if opened is None:
        opened = gh(["issue", "list", "--repo", repo, "--label", W.WORK_LABEL, "--state", "open", "--limit",
                     str(OPEN_LIMIT), "--json", _FIELDS_OPEN])
    else:
        opened = opened[:OPEN_LIMIT]
    closed = S.closed_issues(repo, W.WORK_LABEL, CLOSED_LIMIT)
    if closed is None:
        closed = gh(["issue", "list", "--repo", repo, "--label", W.WORK_LABEL, "--state", "closed", "--limit",
                     str(CLOSED_LIMIT), "--json", _FIELDS_CLOSED])
    ms = S.milestones(repo)
    if ms is None:
        ms = gh(["api", "-X", "GET", "repos/%s/milestones" % repo, "-f", "state=all", "-f", "per_page=100"])
    ok = lambda xs: [i for i in xs if isinstance(i, dict) and isinstance(i.get("number"), int)] \
        if isinstance(xs, list) else []  # noqa: E731
    return {"open": ok(opened), "closed": ok(closed), "milestones": ok(ms),
            "limited": isinstance(opened, list) and len(opened) >= OPEN_LIMIT}


def read_repo(repo: str, fresh: bool = False, now: float | None = None) -> dict:
    """{"data", "at", "stale", "error"}: a fresh read, the cached one within CACHE_TTL_S, or on failure the
    last good copy marked stale (data None when there is none)."""
    now = time.time() if now is None else now
    path = cache_path(repo)
    old = None
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
    except (OSError, ValueError):
        old = None
    if old and not fresh and now - float(old.get("at") or 0) < CACHE_TTL_S:
        return {"data": old["data"], "at": old["at"], "stale": False, "error": None}
    try:
        data = _read_repo(repo, fresh)
    except W.GhError as e:
        if old:
            return {"data": old["data"], "at": old["at"], "stale": True, "error": str(e)[:300]}
        return {"data": None, "at": None, "stale": True, "error": str(e)[:300]}
    try:
        C.atomic_write(path, json.dumps({"at": now, "data": data}) + "\n")
    except OSError:
        pass
    return {"data": data, "at": now, "stale": False, "error": None}


def read_repos(repos: list, fresh: bool = False) -> dict:
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(repos)))) as pool:
        got = list(pool.map(lambda r: read_repo(r, fresh), repos))
    return dict(zip(repos, got))


# ---- one item, one milestone -------------------------------------------------------------------------
def _short(e: dict) -> dict:
    keep = ("state", "usd", "pct", "no_size", "n", "reference_class", "rate_source", "items", "text")
    return {k: e[k] for k in keep if k in e}


def item_row(repo: str, issue: dict, open_numbers: set, pool: list, rate: dict) -> dict:
    state = W.state_of(issue)
    claim = W.claim_of(issue) if state in ("active", "review", "blocked") else None
    size = P.item_size(issue.get("body"))
    blockers = [n for n in P.item_plan(issue.get("body"))["blockers"] if n in open_numbers]
    m = issue.get("milestone")
    return {"ref": "%s#%d" % (repo, issue["number"]), "number": issue["number"],
            "title": W.scrub_or_withhold(issue.get("title") or "", "title"), "state": state,
            "holder": (claim or {}).get("session") or None, "blockers": blockers, "size": size,
            "milestone": m.get("title") if isinstance(m, dict) else None,
            "estimate": _short(E.estimate(pool, repo, size, rate)) if state != "closed" else None}


def _ms_sort(m: dict):
    return (m.get("due_on") or "9999", m.get("number") or 0)


def _due(m: dict):
    return U.ts_epoch(m.get("due_on")) if m.get("due_on") else None


def product_view(prod: dict, got: dict, ledger: dict, pool: list, rate: dict, cap: dict, wk: dict,
                 now: float) -> dict:
    repo = prod["repo"]
    data = got["data"]
    opened = [i for i in data["open"] if W.is_work_item(i)]
    closed = [i for i in data["closed"] if W.is_work_item(i)]
    open_numbers = {i["number"] for i in opened}
    rows = [item_row(repo, i, open_numbers, pool, rate) for i in opened]
    by_ms: dict = {}
    for r in rows:
        by_ms.setdefault(r["milestone"], []).append(r)
    closed_by_ms: dict = {}
    for i in closed:
        m = i.get("milestone")
        t = m.get("title") if isinstance(m, dict) else None
        closed_by_ms[t] = closed_by_ms.get(t, 0) + 1
    recent = now - HISTORY_WEEKS * WEEK_S
    milestones = []
    for m in sorted(data["milestones"], key=_ms_sort):
        title = m.get("title") or ""
        items = by_ms.get(title, [])
        is_open = str(m.get("state") or "open").lower() == "open"
        closed_at = U.ts_epoch(m.get("closed_at")) if m.get("closed_at") else None
        if not is_open and not items and (closed_at or 0) < recent:
            continue
        est = E.milestone(pool, [{"repo": repo, "size": r["size"]} for r in items], rate)
        milestones.append({"number": m.get("number"), "title": W.scrub_or_withhold(title, "title"),
                           "plan": P.slug_of_title(title), "due": _day(_due(m)),
                           "state": "open" if is_open else "closed",
                           "open": int(m.get("open_issues") if isinstance(m.get("open_issues"), int) else len(items)),
                           "closed": int(m.get("closed_issues") if isinstance(m.get("closed_issues"), int)
                                         else closed_by_ms.get(title, 0)),
                           "estimate": _short(est), "items": items, "_due_t": _due(m)})
    loose = by_ms.get(None, [])
    unplanned = {"items": loose,
                 "estimate": _short(E.milestone(pool, [{"repo": repo, "size": r["size"]} for r in loose], rate))}
    _project(milestones, cap, wk, now)
    for m in milestones:
        m.pop("_due_t", None)
    return {"repo": repo, "folders": prod["folders"], "sources": prod["sources"],
            "weekly_pct": cap.get("weekly_pct"), "basis": cap.get("basis"), "basis_text": cap.get("text"),
            "milestones": milestones, "unplanned": unplanned, "history": history(repo, closed, ledger, wk, now),
            "open_items": len(rows), "read_at": _iso(got["at"]), "stale": got["stale"], "error": got["error"],
            "limited": bool(data.get("limited"))}


def _project(milestones: list, cap: dict, wk: dict, now: float) -> None:
    """Give each open milestone a timeline: its due date, and the week its work would end if the open
    milestones ran end to end at the product's weekly percent (this window's remaining part first)."""
    weekly = cap.get("weekly_pct")
    left_now = weekly * max(0.0, wk["end"] - now) / WEEK_S if weekly else None
    cum, broken = 0.0, None
    for m in milestones:
        tl = {"due": m["due"], "projected_week": None, "projected": False, "late": False, "why": None}
        m["timeline"] = tl
        if m["state"] != "open":
            continue
        e = m["estimate"]
        if not weekly:
            broken = broken or "no weekly percent for this product (no plan rate)"
        elif e.get("state") == "empty":
            pass
        elif e.get("state") != "measured" or not e.get("pct"):
            broken = broken or ("too few finished items to estimate" if e.get("state") == "too few"
                                else "no plan rate yet")
        if broken:
            tl["why"] = broken
            continue
        cum += (e.get("pct") or {}).get("median") or 0.0
        over = cum - left_now
        offset = 0 if over <= 0 else int(math.ceil(over / weekly))
        start = wk["start"] + offset * WEEK_S
        tl.update(projected_week=_day(start), projected=True, late=bool(m["_due_t"] and start > m["_due_t"]))


def history(repo: str, closed: list, ledger: dict, wk: dict, now: float) -> list:
    """The last HISTORY_WEEKS weeks (aligned to this week's start): items closed, and their real cost from
    the ledger where it holds them."""
    out = []
    for k in range(HISTORY_WEEKS, 0, -1):
        start = wk["start"] - k * WEEK_S
        end = start + WEEK_S
        n, usd, known = 0, 0.0, 0
        for i in closed:
            t = W.parse_time(i.get("closedAt"))
            if t and start <= t < end:
                n += 1
                rec = ledger.get(("%s#%d" % (repo, i["number"])).lower())
                if rec and rec.get("usd"):
                    usd += float(rec["usd"])
                    known += 1
        out.append({"week": _day(start), "closed": n, "usd": round(usd, 2), "measured": known})
    return out


# ---- the roadmap -------------------------------------------------------------------------------------
def estimate_inputs():
    pool = E.finished(K.read_ledger())
    try:
        rate = E.rate()
    except Exception:  # noqa: BLE001 - no rate is an answer
        rate = {"usd_per_pct": None, "source": "none"}
    return pool, rate, E.calibration(K.ledger_path(), pool)


def roadmap(only: list | None = None, fresh: bool = False, now: float | None = None) -> dict:
    """The roadmap JSON (docs/ROADMAP.md, "JSON contract")."""
    now = time.time() if now is None else now
    alloc = U.load()
    prods = products(alloc)
    if only:
        want = {r.lower() for r in only}
        prods = [p for p in prods if p["repo"].lower() in want] + [
            {"repo": r, "folders": [], "sources": ["--repo"]} for r in only
            if r.lower() not in {p["repo"].lower() for p in prods}]
    skipped = [p["repo"] for p in prods[MAX_REPOS:]]
    prods = prods[:MAX_REPOS]
    ledger = K.read_ledger()
    pool, rate, cal = estimate_inputs()
    wk = week(now)
    caps = capacities(prods, alloc, rate)
    got = read_repos([p["repo"] for p in prods], fresh)
    out, unreadable = [], []
    for p in prods:
        g = got[p["repo"]]
        if g["data"] is None:
            unreadable.append({"repo": p["repo"], "error": g["error"]})
            continue
        if g["error"]:
            unreadable.append({"repo": p["repo"], "error": g["error"], "showing": "the copy read at %s" % _iso(g["at"])})
        out.append(product_view(p, g, ledger, pool, rate, caps.get(p["repo"].lower(), {}), wk, now))
    return {"v": V, "generated_at": _iso(now), "week": _week_out(wk), "rate": rate, "calibration": cal,
            "error_text": E.error_text(cal), "products": out, "unreadable": unreadable, "skipped": skipped}


def _est_text(e: dict | None) -> str:
    return E.text(e) if e else ""


def roadmap_text(rm: dict) -> str:
    lines = ["Roadmap (%s %s to %s). Estimates: %s." % (rm["week"]["source"], rm["week"]["start"][:10],
                                                         rm["week"]["end"][:10], rm["error_text"])]
    for p in rm["products"]:
        lines.append("")
        lines.append("%s: %d open item%s; weekly %s (%s)%s" % (
            p["repo"], p["open_items"], "" if p["open_items"] == 1 else "s",
            "%.1f%%" % p["weekly_pct"] if p["weekly_pct"] is not None else "percent unknown", p["basis_text"] or "-",
            "; stale copy from %s" % p["read_at"] if p["stale"] else ""))
        for m in p["milestones"]:
            tl = m["timeline"]
            when = ("due %s" % tl["due"]) if tl["due"] else ""
            if tl["projected"]:
                when += ("%sprojected week of %s%s" % ("; " if when else "", tl["projected_week"],
                                                       " (after its due date)" if tl["late"] else ""))
            elif tl["why"] and m["state"] == "open":
                when += ("%sno projection: %s" % ("; " if when else "", tl["why"]))
            lines.append("  %s [%s] %d open, %d closed%s" % (m["title"], m["state"], m["open"], m["closed"],
                                                              ("; " + when) if when else ""))
            if m["items"]:
                lines.append("    estimate: %s" % _est_text(m["estimate"]))
            for i in m["items"]:
                lines.append("    #%d %s [%s%s]%s" % (i["number"], i["title"][:60], i["state"],
                                                     ", " + i["holder"] if i["holder"] else "",
                                                     " blocked by %s" % ", ".join("#%d" % b for b in i["blockers"])
                                                     if i["blockers"] else ""))
        if p["unplanned"]["items"]:
            lines.append("  no milestone: %d open; %s" % (len(p["unplanned"]["items"]),
                                                         _est_text(p["unplanned"]["estimate"])))
        hist = ", ".join("%s: %d closed%s" % (h["week"][5:], h["closed"], " (%s)" % E.usd(h["usd"])
                                                if h["measured"] else "") for h in p["history"])
        lines.append("  last weeks: %s" % hist)
    for u in rm["unreadable"]:
        lines.append("not read: %s (%s)%s" % (u["repo"], u["error"], "; " + u["showing"] if u.get("showing") else ""))
    if rm["skipped"]:
        lines.append("not shown (over %d repositories): %s" % (MAX_REPOS, ", ".join(rm["skipped"])))
    return "\n".join(lines)


# ---- picks -------------------------------------------------------------------------------------------
def picks_path() -> str:
    return os.path.join(C.gnomonkit_home(), "work", "week-picks.json")


def read_picks() -> dict:
    try:
        with open(picks_path(), encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and d.get("v") == V and isinstance(d.get("weeks"), dict) \
            else {"v": V, "weeks": {}}
    except (OSError, ValueError):
        return {"v": V, "weeks": {}}


def picks_for(wid: str, data: dict | None = None) -> list:
    data = read_picks() if data is None else data
    w = data["weeks"].get(wid) or {}
    return [p for p in w.get("picks") or [] if isinstance(p, dict) and isinstance(p.get("ref"), str)]


def board_token() -> str:
    """The board server's token, from its own file only: the dispatch.board_token setting is ignored, since a
    session can set it."""
    try:
        with open(os.path.join(C.gnomonkit_home(), "interjector", "board_token"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def owner_only(what: str, from_board: bool) -> str:
    """"terminal" or "board", or CommandError. The board server passes its token in GNOMONKIT_BOARD_ACTION."""
    if from_board:
        if G.board_proven():
            return "board"
        raise C.CommandError("refused: `work week %s --from-board` needs the board server's token. Nothing was "
                             "changed." % what)
    if not C.is_terminal():
        raise C.CommandError("refused: `work week %s` changes the owner's picks for the week, so an agent may not "
                             "run it. The owner picks on the board (the Week section, on the phone). Nothing was "
                             "changed. To suggest a pick, file it with session-dispatch's `dispatch.py needs-owner "
                             "--title \"...\"`." % what)
    return "terminal"


def save_picks(data: dict, wid: str, picks: list, event: dict) -> None:
    data["weeks"][wid] = {"picks": picks}
    for old in sorted(data["weeks"])[:-KEEP_WEEKS]:
        data["weeks"].pop(old, None)
    data["v"] = V
    path = picks_path()
    C.atomic_write(path, json.dumps(data, indent=1, sort_keys=True) + "\n")
    if not G.audit_append(event, G.audit_path("work")):
        print("gnomonkit: the change was made but could not be logged to %s" % G.audit_path("work"), file=sys.stderr)


# ---- the week view -----------------------------------------------------------------------------------
def _view_items(refs: list, fresh: bool):
    """{ref.lower(): (repo, issue or None)} read through the roadmap cache (and a direct read for an item
    not in it, closed long ago or in no product)."""
    repos = []
    for ref in refs:
        repo = ref.split("#")[0]
        if repo.lower() not in {r.lower() for r in repos}:
            repos.append(repo)
    got = read_repos(repos[:MAX_REPOS], fresh)
    out = {}
    for ref in refs:
        repo, n = ref.split("#")[0], int(ref.split("#")[1])
        g = got.get(repo) or {}
        data = g.get("data") or {}
        issue = next((i for i in (data.get("open") or []) + (data.get("closed") or []) if i["number"] == n), None)
        if issue is None:
            try:
                issue = W.view_issue(repo, n)
            except W.GhError:
                issue = None
        out[ref.lower()] = (repo, issue, {i["number"] for i in data.get("open") or []})
    return out


def plan_left(wk: dict, alloc) -> dict:
    ceil = U.ceilings(alloc).get("all") if alloc.ok else None
    used = wk.get("used_pct")
    return {"used_pct": used, "left_pct": None if used is None else round(max(0.0, 100.0 - used), 2),
            "ceiling_all": ceil,
            "left_to_ceiling_pct": None if used is None or not isinstance(ceil, (int, float))
            else round(max(0.0, float(ceil) - used), 2),
            "source": "plan meter" if used is not None else "no plan reading",
            # when the plan's 7-day window starts again: the plan status file's weekly reset, else the meter's
            "resets_at": _weekly_reset() or (_iso(wk.get("end")) if used is not None and wk.get("end") else None)}


def _weekly_reset() -> str | None:
    """The weekly window's reset time from the plan status file (gk_planstatus), None when it has none."""
    try:
        import gk_planstatus as PS
        v = ((PS.read() or {}).get("weekly_window") or {}).get("resets_at")
    except Exception:  # noqa: BLE001 - no plan status: the meter's time stands
        return None
    return v if isinstance(v, str) and v else None


def verdict(total: dict, plan: dict) -> tuple:
    """(fits | tight | over | unknown, text): the picks' estimate against what is left this window (and the
    overall ceiling, when lower)."""
    room = [x for x in (plan.get("left_pct"), plan.get("left_to_ceiling_pct")) if x is not None]
    pct = total.get("pct")
    if total.get("state") == "empty":
        return "fits", "nothing picked"
    if not room or not pct:
        return "unknown", ("no plan reading this window" if not room else
                           "too few finished items to estimate" if total.get("state") == "too few" else
                           "no plan rate yet (USD only)")
    left = min(room)
    which = "the owner's ceiling" if plan.get("left_to_ceiling_pct") == left and plan.get("ceiling_all") \
        else "the plan"
    if pct["p75"] <= left:
        return "fits", "fits: even the high end (%.1f%%) is within the %.1f%% left of %s" % (pct["p75"], left, which)
    if pct["median"] <= left:
        return "tight", "tight: the median (%.1f%%) fits the %.1f%% left of %s, the high end (%.1f%%) does not" % (
            pct["median"], left, which, pct["p75"])
    return "over", "over: the median (%.1f%%) is more than the %.1f%% left of %s" % (pct["median"], left, which)


def week_view(fresh: bool = False, now: float | None = None) -> dict:
    """The week JSON (docs/ROADMAP.md, "JSON contract")."""
    now = time.time() if now is None else now
    alloc = U.load()
    wk = week(now)
    picks = picks_for(wk["id"])
    pool, rate, cal = estimate_inputs()
    ledger = K.read_ledger()
    items = _view_items([p["ref"] for p in picks], fresh)
    rows, subtotal = [], {}
    for p in picks:
        repo, issue, open_numbers = items.get(p["ref"].lower(), (p["ref"].split("#")[0], None, set()))
        if issue is None:
            rows.append({"ref": p["ref"], "picked_at": p.get("at"), "missing": True, "state": None, "title": None,
                         "size": None, "estimate": None, "cost_so_far": None})
            continue
        r = item_row(repo, issue, open_numbers, pool, rate)
        if r["estimate"] is None:     # closed: priced at what the class says, for the total
            r["estimate"] = _short(E.estimate(pool, repo, r["size"], rate))
        cost = None
        rec = ledger.get(r["ref"].lower())
        if r["state"] == "closed" and rec:
            cost = rec.get("usd")
        elif r["state"] in ("active", "review", "blocked"):
            try:
                cost = K.item_cost(repo, issue).get("usd")
            except Exception:  # noqa: BLE001 - the cost so far is a convenience
                cost = None
        r.update(picked_at=p.get("at"), cost_so_far=None if cost is None else round(float(cost), 2))
        rows.append(r)
        subtotal.setdefault(repo, []).append(r)
    total = E.milestone(pool, [{"repo": r["ref"].split("#")[0], "size": r["size"]} for r in rows if not r.get("missing")],
                        rate)
    prods = []
    for repo, rs in subtotal.items():
        e = E.milestone(pool, [{"repo": repo, "size": r["size"]} for r in rs], rate)
        prods.append({"repo": repo, "picks": len(rs), "estimate": _short(e),
                      "cost_so_far": round(sum(r["cost_so_far"] or 0 for r in rs), 2)})
    plan = plan_left(wk, alloc)
    v, vtext = verdict(total, plan)
    return {"v": V, "generated_at": _iso(now), "week": _week_out(wk), "picks": rows, "products": prods,
            "total": _short(total), "plan": plan, "verdict": v, "verdict_text": vtext, "rate": rate,
            "calibration": cal, "error_text": E.error_text(cal),
            "cost_so_far": round(sum(r.get("cost_so_far") or 0 for r in rows), 2), "note": NOT_AN_ORDER}


def week_text(wv: dict) -> str:
    w = wv["week"]
    lines = ["Week %s (%s, %s to %s): %d pick%s. %s" % (w["id"], w["source"], w["start"][:10], w["end"][:10],
                                                       len(wv["picks"]), "" if len(wv["picks"]) == 1 else "s",
                                                       wv["note"])]
    for r in wv["picks"]:
        if r.get("missing"):
            lines.append("  %s: not found" % r["ref"])
            continue
        lines.append("  %s %s [%s]: %s%s" % (r["ref"], r["title"][:50], r["state"], _est_text(r["estimate"]),
                                             "; so far %s" % E.usd(r["cost_so_far"]) if r["cost_so_far"] else ""))
    for p in wv["products"]:
        lines.append("  %s: %d pick%s, %s" % (p["repo"], p["picks"], "" if p["picks"] == 1 else "s",
                                              _est_text(p["estimate"])))
    pl = wv["plan"]
    lines.append("Total: %s" % _est_text(wv["total"]))
    if pl["used_pct"] is not None:
        lines.append("Plan: %.1f%% used this window%s, %.1f%% left%s" % (
            pl["used_pct"], " (resets %s)" % pl["resets_at"] if pl.get("resets_at") else "", pl["left_pct"],
            "; %.1f%% left to your ceiling of %g%%" % (
                pl["left_to_ceiling_pct"], pl["ceiling_all"]) if pl["left_to_ceiling_pct"] is not None else ""))
    lines.append("Verdict: %s" % wv["verdict_text"])
    lines.append(wv["error_text"])
    return "\n".join(lines)


def week_line(wv: dict) -> str:
    """One line for the plain text board."""
    if not wv["picks"]:
        return "Week: nothing picked (gnomonkit work week suggest)"
    t = wv["total"]
    est = ("%.1f%%" % t["pct"]["median"]) if t.get("pct") else (E.usd(t["usd"]["median"]) if t.get("usd") else "?")
    return "Week: %d pick%s, about %s; %s" % (len(wv["picks"]), "" if len(wv["picks"]) == 1 else "s", est,
                                             wv["verdict_text"])


def suggest(rm: dict, wv: dict) -> dict:
    """Read-only: open, unclaimed, unblocked items in milestone order, filled product by product until the
    estimates reach what is left this window (each product held to its weekly percent)."""
    picked = {p["ref"].lower() for p in wv["picks"]}
    plan = wv["plan"]
    room = [x for x in (plan.get("left_pct"), plan.get("left_to_ceiling_pct")) if x is not None]
    left = min(room) if room else None
    already = (wv["total"].get("pct") or {}).get("median") or 0.0
    queues = []
    for p in rm["products"]:
        q = [i for m in p["milestones"] if m["state"] == "open" for i in m["items"]] + p["unplanned"]["items"]
        q = [i for i in q if i["state"] == "open" and not i["blockers"] and i["ref"].lower() not in picked]
        queues.append([p, q, 0.0])
    out, spent = [], already
    while any(q for _, q, _ in queues):
        moved = False
        for entry in queues:
            p, q, used = entry
            if not q:
                continue
            i = q.pop(0)
            pct = ((i["estimate"] or {}).get("pct") or {}).get("median")
            if left is not None and pct is not None:
                cap = p["weekly_pct"]
                if spent + pct > left or (cap is not None and used + pct > cap):
                    q.clear()
                    continue
                spent += pct
                entry[2] = used + pct
            elif len(out) >= 5:
                q.clear()
                continue
            out.append(dict(i, repo=p["repo"]))
            moved = True
        if not moved:
            break
    return {"v": V, "week": wv["week"], "suggested": out, "left_pct": left, "already_picked_pct": round(already, 2),
            "after_pct": round(spent, 2) if left is not None else None,
            "how": "open, unclaimed, unblocked items in milestone order, one product at a time, until the "
                   "estimates reach what is left this window, each product held to its weekly percent"
                   if left is not None else "no plan reading or rate: the first items in milestone order, "
                   "not sized against the week", "note": NOT_AN_ORDER}


# ---- the commands ------------------------------------------------------------------------------------
def register(ps, work) -> None:
    def common(q):
        q.add_argument("--json", action="store_true", help="machine-readable output")
        return q

    q = common(ps.add_parser("roadmap", help="each product's milestones, open items, estimates and timeline"))
    g = q.add_mutually_exclusive_group()
    g.add_argument("--repo", metavar="OWNER/NAME", help="one product (default: this folder's)")
    g.add_argument("--all", action="store_true", help="every product")
    q.add_argument("--fresh", action="store_true", help="read GitHub now rather than the copy under 10 minutes old")
    q.set_defaults(func=lambda a: cmd_roadmap(a, work))
    wp = ps.add_parser("week", help="the owner's picks for this week, priced against the plan")
    common(wp)
    wp.set_defaults(func=cmd_week_show)
    ws = wp.add_subparsers(dest="week_cmd", metavar="<show|suggest|pick|unpick|clear>")
    q = common(ws.add_parser("show", help="the picks, their estimates and whether they fit (reads only)"))
    q.add_argument("--fresh", action="store_true", help="read GitHub now")
    q.set_defaults(func=cmd_week_show)
    q = common(ws.add_parser("suggest", help="what would fit this week (reads only; picks nothing)"))
    q.add_argument("--repo", metavar="OWNER/NAME", help="one product (default: every product)")
    q.set_defaults(func=lambda a: cmd_week_suggest(a, work))
    for name, fn, hlp in (("pick", cmd_week_pick, "add items to this week's picks (owner only, terminal)"),
                          ("unpick", cmd_week_unpick, "remove items from this week's picks (owner only, terminal)")):
        q = common(ws.add_parser(name, help=hlp))
        q.add_argument("refs", nargs="+", metavar="REF", help="owner/name#N, or N with --repo")
        q.add_argument("--repo", metavar="OWNER/NAME")
        q.add_argument("--from-board", action="store_true", help=__import__("argparse").SUPPRESS)
        q.set_defaults(func=lambda a, fn=fn: fn(a, work))
    q = common(ws.add_parser("clear", help="clear this week's picks (owner only, terminal)"))
    q.add_argument("--from-board", action="store_true", help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_week_clear)


def _emit(args, data: dict, text: str) -> int:
    print(json.dumps(data, indent=1, sort_keys=True) if args.json else text)
    return 0


def cmd_roadmap(args, work) -> int:
    only = None
    if args.repo:
        only = [args.repo.strip()]       # read only: a repository that can't be read is named, not an error
    elif not args.all:
        try:
            only = [work.resolve_repo(argparse_ns(repo=None))]
        except C.CommandError:
            only = None
    rm = roadmap(only, fresh=args.fresh)
    return _emit(args, rm, roadmap_text(rm))


def argparse_ns(**kw):
    import argparse
    return argparse.Namespace(**kw)


def cmd_week_show(args) -> int:
    wv = week_view(fresh=getattr(args, "fresh", False))
    return _emit(args, wv, week_text(wv))


def cmd_week_suggest(args, work) -> int:
    wv = week_view()
    rm = roadmap([args.repo.strip()] if args.repo else None)
    if not rm["products"] and not rm["unreadable"] and not args.repo:
        try:
            rm = roadmap([work.resolve_repo(argparse_ns(repo=None))])
        except C.CommandError:
            pass
    s = suggest(rm, wv)
    lines = ["Suggested for week %s (%s). %s" % (s["week"]["id"], s["how"], s["note"])]
    for i in s["suggested"]:
        lines.append("  %s %s: %s" % (i["ref"], i["title"][:50], _est_text(i["estimate"])))
    if not s["suggested"]:
        lines.append("  nothing: no open, unclaimed, unblocked item fits")
    lines.append("Pick with: gnomonkit work week pick REF ... (in your own terminal, or on the board)")
    return _emit(args, s, "\n".join(lines))


def _refs(args, work) -> list:
    out = []
    for raw in args.refs:
        repo, n = work.parse_ref(raw)
        repo = repo or (work._check_repo(args.repo) if args.repo else work.resolve_repo(argparse_ns(repo=None)))
        out.append("%s#%d" % (repo, n))
    return out


def cmd_week_pick(args, work) -> int:
    via = owner_only("pick", args.from_board)
    refs = _refs(args, work)
    wk = week()
    data = read_picks()
    cur = picks_for(wk["id"], data)
    have = {p["ref"].lower() for p in cur}
    added = [r for r in refs if r.lower() not in have]
    for r in added:
        cur.append({"ref": r, "at": _iso(time.time())})
    if added:
        save_picks(data, wk["id"], cur, {"event": "week-pick", "week": wk["id"], "refs": added, "via": via})
    return _emit(args, {"week": wk["id"], "added": added, "picks": [p["ref"] for p in cur]},
                 "%s; %d picked this week. %s" % ("added %s" % ", ".join(added) if added else "already picked",
                                                   len(cur), NOT_AN_ORDER))


def cmd_week_unpick(args, work) -> int:
    via = owner_only("unpick", args.from_board)
    refs = {r.lower() for r in _refs(args, work)}
    wk = week()
    data = read_picks()
    cur = picks_for(wk["id"], data)
    keep = [p for p in cur if p["ref"].lower() not in refs]
    removed = [p["ref"] for p in cur if p["ref"].lower() in refs]
    if removed:
        save_picks(data, wk["id"], keep, {"event": "week-unpick", "week": wk["id"], "refs": removed, "via": via})
    return _emit(args, {"week": wk["id"], "removed": removed, "picks": [p["ref"] for p in keep]},
                 "%s; %d picked this week" % ("removed %s" % ", ".join(removed) if removed else "not picked",
                                              len(keep)))


def cmd_week_clear(args) -> int:
    via = owner_only("clear", args.from_board)
    wk = week()
    data = read_picks()
    cur = picks_for(wk["id"], data)
    if cur:
        save_picks(data, wk["id"], [], {"event": "week-clear", "week": wk["id"], "refs": [p["ref"] for p in cur],
                                        "via": via})
    return _emit(args, {"week": wk["id"], "removed": [p["ref"] for p in cur], "picks": []},
                 "cleared %d pick%s for week %s" % (len(cur), "" if len(cur) == 1 else "s", wk["id"]))
