"""Per-project usage allocation: the allocation file, the weekly count and its cache.

Shared by the UserPromptSubmit hook (usage_allocation.py) and `gnomonkit usage`.

The allocation file is ~/.gnomonkit/usage-allocation.toml (GNOMONKIT_HOME moves it): a weekly budget in
API-equivalent dollars or tokens, a share in percent per project folder, and lifts written by `gnomonkit
usage lift`. Use is counted from Claude Code's transcripts the way the effectiveness collector's usage
section counts it (each API message id once, its largest usage, priced with that module's table), per
UTC ISO week, and cached in ~/.gnomonkit/usage-allocation.cache.json so a prompt reads only what was
appended since the last scan.

With `unit = "plan"` the budget is a percent of the plan's own 7-day limit. The reading comes from
~/.gnomonkit/plan-meter.json, written by a Claude Code mod from its `session.measure` event (a settings
hook is never told the meter; the spec has the file's shape); the week is then the plan's 7-day window. Where no reading for the current window
exists (an API key, a Claude Code without mods, a window that ran out) the count falls back to the
transcript estimate, priced at the percent per API-equivalent dollar the last reading showed.

Nothing here raises to the hook on a bad file: the loaders report a status, and the hook treats anything
but a clean count as "don't block".
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.dirname(HERE)

VERSION = 1
UNITS = ("usd", "tokens", "plan")
WARN_AT = 0.8
BLOCK_AT = 1.0
RESCAN_S = 30              # the hook rescans at most this often
SCAN_LIMIT_S = 2.0         # and stops a scan after this long, carrying on at the next prompt
CHUNK = 4 << 20            # bytes read at a time
CACHE_V = 2
WEEK_ENDS = "Monday 00:00 UTC"
WEEK_S = 7 * 86400
METER_V = 1


# ---- where things live -------------------------------------------------------------------------
def gnomonkit_home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def alloc_path() -> str:
    return os.path.join(gnomonkit_home(), "usage-allocation.toml")


def orders_path() -> str:
    return os.path.join(gnomonkit_home(), "usage-orders.json")


def orders() -> dict:
    """The owner's switch "the orchestrator may change usage limits on my order":
    {"on": bool, "set": bool, "project": str, "session": str, "seen": [audit ids]}.

    On is the baseline: with no file, the session holding the orchestrator role may carry out the owner's limit
    orders. The file exists once the owner used the board switch: `on` false turns it off. `project` names the
    orchestrator project when the owner picked one there; `session` is an older file's one named session, read
    now only to find its project. `seen` holds the loosening changes the owner has seen. A file that exists but
    can't be read is off (it may have been the owner's off). Only the board route writes it."""
    base = {"on": True, "set": False, "project": "", "session": "", "seen": []}
    try:
        with open(orders_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return base
    except Exception:  # noqa: BLE001
        return dict(base, on=False, set=True)
    if not isinstance(d, dict):
        return dict(base, on=False, set=True)
    seen = [str(x) for x in d.get("seen") or [] if isinstance(x, (str, int))] if isinstance(d.get("seen"), list) else []
    return {"on": d.get("on") is True, "set": True, "project": str(d.get("project") or "").strip(),
            "session": str(d.get("session") or "").strip(), "seen": seen}


# ---- the orchestrator role ---------------------------------------------------------------------
# Who may carry out the owner's limit orders without the owner: the live primary session of the orchestrator
# project, found by role and project folder in session-dispatch's records ($GNOMONKIT_HOME/dispatch/roles.json),
# never by a stored session id, so a replaced primary (handoff, spawn --replace) keeps it. The orchestrator
# project is the owner's pick on the board (usage-orders.json) when there is one, else the one project the
# orchestration grants let start and message other projects' sessions (gk_grants.orchestrator_from_grants).
# Agents can write neither: the grants guard protects both, the records and the usage log. Nothing an agent can
# write (the profile, an environment variable, who reports to whom) names it; those only feed the board's
# suggestion.


def _grants():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import gk_grants
    return gk_grants


def _home_of(p: str) -> str:
    G = _grants()
    return G.norm(G.worktree_home(G.resolve(p)))


def _same_project(a: str, b: str) -> bool:
    """The same project folder, by full normalised path (a worktree counts as its project). A bare folder name
    never matches: two projects may share one."""
    if not a or not b:
        return False
    if not os.path.isabs(os.path.expanduser(a)) or not os.path.isabs(os.path.expanduser(b)):
        return False
    return _home_of(a) == _home_of(b)


def _live_primary(rec) -> bool:
    return isinstance(rec, dict) and rec.get("role") == "primary" and not rec.get("retired") and not rec.get("stopped")


def _rec_of(store: dict, ids) -> dict | None:
    ids = [str(i) for i in ids if i]
    for i in ids:
        if i in store:
            return store[i]
    for rec in store.values():
        if rec.get("sessionId") and str(rec["sessionId"]) in ids:
            return rec
    return None


def orchestrator_project(store: dict | None = None) -> tuple:
    """(project, source): the project the owner picked on the board, source "board" (an older switch file's
    named session is read as that session's recorded project); else the one project the orchestration grants
    name, source "grants"; else ("", None): no session holds the role, and orchestrator_unknown() says why."""
    return _grants().orchestrator_project(store)       # gk_grants holds the one definition


def orchestrator_unknown() -> str:
    """Why no orchestrator project is known, in plain words, when orchestrator_project() found none."""
    why = _grants().orchestrator_from_grants()[1]
    o = orders()
    if o["session"] and not o["project"]:
        return "the session the board named is no longer on record, and " + why
    return why


def orchestrator_candidates() -> list:
    """With no pick, the projects the grants let start and message other projects' sessions when there is not
    exactly one: the board offers each as a one-tap pick. [] when the grants name none."""
    if orchestrator_project()[0]:
        return []
    return _grants().grant_candidates()


SOURCE_WHY = {"board": "the owner picked that project on the board",
              "grants": "the orchestration grants name that project as the one that starts and messages the others"}


def suggested_project(store: dict | None = None) -> str:
    """For the board's pick only, never for the role: the one project other projects' live primaries are
    recorded as reporting to, else ""."""
    store = _grants().roles_store() if store is None else store
    found = {}
    for rec in store.values():
        if not _live_primary(rec) or not rec.get("orchestrator_id"):
            continue
        orch = _rec_of(store, [rec["orchestrator_id"]])
        if orch and orch.get("project") and not _same_project(str(rec.get("project") or ""), str(orch["project"])):
            found.setdefault(_home_of(str(orch["project"])), str(orch["project"]))
    return next(iter(found.values())) if len(found) == 1 else ""


def orchestrator_name(project: str, store: dict | None = None) -> str:
    """The name of the newest live primary recorded for `project`, or ""."""
    store = _grants().roles_store() if store is None else store
    rows = [r for r in store.values() if _live_primary(r) and _same_project(str(r.get("project") or ""), project)]
    rows.sort(key=lambda r: str(r.get("started") or ""), reverse=True)
    return str(rows[0].get("name") or "") if rows else ""


def orchestrator(session_id, store: dict | None = None, entries=None, switch: bool = True) -> dict:
    """Whether `session_id` holds the orchestrator role: {"ok", "why", "project", "name", "source"}.
    `why` is "" when ok, else "off" (the owner's switch), "no-project" (no orchestrator project is known),
    "no-session" (no session id), or "not-orchestrator" (the caller is a sub, another project's primary or a
    session dispatch did not start). `entries` (the session listing) is fetched only when the id is not on a
    record directly. `switch=False` decides by role alone (grant orders: the owner's usage-orders switch is
    about usage limits and does not gate them)."""
    G = _grants()
    store = G.roles_store() if store is None else store
    project, source = orchestrator_project(store)
    out = {"ok": False, "why": "", "project": project, "name": orchestrator_name(project, store) if project else "",
           "source": source}
    if switch and not orders()["on"]:
        out["why"] = "off"
        return out
    if not project:
        out["why"], out["unknown"] = "no-project", orchestrator_unknown()
        return out
    sid = str(session_id or "").strip()
    if not sid:
        out["why"] = "no-session"
        return out
    if entries is None and _rec_of(store, [sid]) is None:
        entries = G.runtime_sessions() or []               # never the GNOMONKIT_CLAUDE_CMD override
    if not G.holds_orchestrator(sid, store, entries):
        out["why"] = "not-orchestrator"
        return out
    out["ok"] = True
    return out


def ordered_by_owner(session_id) -> bool:
    """True when the owner's switch is on and `session_id` holds the orchestrator role."""
    return orchestrator(session_id)["ok"]


def refusal(o: dict) -> str:
    """Why a session may not change a limit on the owner's order, and what the agent does instead. Never sends
    the owner to a terminal, and never asks them to switch anything on."""
    who = ("%s (the primary of %s)" % (o["name"], o["project"]) if o.get("name")
           else "the primary session of %s" % o["project"] if o.get("project") else "")
    if o["why"] == "off":
        return ("The owner switched the orchestrator's limit orders off on the board (Usage limits, on the phone). "
                "Tell the owner in chat that the limit was not set for that reason; the owner sets limits on that "
                "form.")
    if o["why"] == "no-project":
        return ("No orchestrator project is known: %s. Tell the owner once in chat that the limit was not set and "
                "why; the owner can pick the orchestrator project on the board (Usage limits, on the phone). Never "
                "hand them a command line." % (o.get("unknown") or orchestrator_unknown()))
    if o["why"] == "no-session":
        return ("This call carries no session id, so the orchestrator role can't be checked. Report the order to "
                "the orchestrator session (session-dispatch's `say`).")
    return ("Only the orchestrator session%s may change usage limits on the owner's order. Report the order to "
            "it (session-dispatch's `say`), not to the owner." % ((", " + who) if who else ""))


def change_kind(event: str, old, new) -> str:
    """"tighten" or "loosen" for a limit change, as the board's flag reads it (a loosening by the
    orchestrator is flagged until the owner has seen it). Raising or removing a stop
    line or a share, a lift, raising the budget, changing its unit or setting it to 0 loosen; the rest tighten."""
    if event == "lift":
        return "loosen" if not old else "tighten"
    if event in ("ceiling", "allow"):
        if new is None:
            return "loosen" if old is not None else "tighten"
        return "tighten" if old is None or new <= old else "loosen"
    if event == "budget":
        if not isinstance(new, dict):
            return "loosen" if old else "tighten"
        if new.get("weekly") == 0:
            return "tighten" if isinstance(old, dict) and old.get("weekly") == 0 else "loosen"
        if not isinstance(old, dict) or old.get("weekly") == 0:
            return "tighten"
        if old.get("unit") != new.get("unit"):
            return "loosen"
        nums = [isinstance(x, (int, float)) and not isinstance(x, bool) and x == x for x in
                (new.get("weekly"), old.get("weekly"))]
        return "tighten" if all(nums) and new["weekly"] <= old["weekly"] else "loosen"
    return "loosen"


def cache_path() -> str:
    return os.path.join(gnomonkit_home(), "usage-allocation.cache.json")


def meter_path() -> str:
    return os.path.join(gnomonkit_home(), "plan-meter.json")


def claude_projects() -> str:
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    base = os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(base, "projects")


def norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(os.path.expanduser(p))))


def within(path: str, folder: str) -> bool:
    p, f = norm(path), norm(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


# ---- the week ----------------------------------------------------------------------------------
def week_id(now: float | None = None) -> str:
    y, w, _ = dt.datetime.fromtimestamp(time.time() if now is None else now, dt.timezone.utc).isocalendar()
    return "%04d-W%02d" % (y, w)


def week_start(now: float | None = None) -> float:
    d = dt.datetime.fromtimestamp(time.time() if now is None else now, dt.timezone.utc)
    monday = (d - dt.timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday.timestamp()


def ts_epoch(ts) -> float | None:
    """A transcript or meter timestamp (ISO 8601) as epoch seconds, or None when it doesn't parse."""
    try:
        d = dt.datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def ts_week(ts: str) -> str | None:
    """The UTC ISO week of a transcript timestamp, or None when it doesn't parse."""
    t = ts_epoch(ts)
    return None if t is None else week_id(t)


def iso_week_bounds(week: str) -> tuple:
    """(start, end) epoch seconds of a "YYYY-Www" week id."""
    y, w = week.split("-W")
    start = dt.datetime.fromisocalendar(int(y), int(w), 1).replace(tzinfo=dt.timezone.utc).timestamp()
    return start, start + WEEK_S


def utc_text(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---- the plan meter ----------------------------------------------------------------------------
def _planmeter():
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import gk_planmeter
    return gk_planmeter


def meter_trusted(meter: dict | None, kind: str = "seven_day") -> dict | None:
    """The reading of `kind` when it can be acted on (a stop, a hold, a block), else None: no reading, or one
    the writer marks untrusted (gk_planmeter.trust: readings that disagree, or a frozen percent)."""
    r = (meter or {}).get(kind)
    return r if r and not r.get("untrusted") else None


def read_meter(now: float | None = None, path: str | None = None) -> dict:
    """{kind: {"pct", "resets", "at", "untrusted"}} for each window the meter file holds a live reading of (its
    reset still ahead); {} for a missing, unreadable or malformed file. Kinds: five_hour, seven_day.
    "untrusted" is "" or why the reading can't be acted on (gk_planmeter.trust); see meter_trusted()."""
    now = time.time() if now is None else now
    try:
        with open(path or meter_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict) or d.get("v") != METER_V or not isinstance(d.get("limits"), list):
        return {}
    at = d["at"] / 1000 if _num(d.get("at")) else None
    out = {}
    for r in d["limits"]:
        if not isinstance(r, dict) or r.get("kind") not in ("five_hour", "seven_day"):
            continue
        pct, resets = r.get("percentUsed"), ts_epoch(r.get("resetsAt"))
        if not (_num(pct) and pct >= 0) or resets is None or resets <= now:
            continue
        resets = round(resets / 60) * 60.0      # one window, whatever seconds a response stamps on it
        try:
            why = _planmeter().trust(r)
        except Exception:  # noqa: BLE001 - a reading whose trust can't be judged is not acted on
            why = "its trust could not be judged"
        out[r["kind"]] = {"pct": float(pct), "resets": resets, "at": at, "untrusted": why}
    return out


def plan_id(end: float) -> str:
    """The id of the plan window that resets at `end`: its cache's key and its lifts' week."""
    return "plan-" + dt.datetime.fromtimestamp(end, dt.timezone.utc).strftime("%Y-%m-%dT%H%MZ")


def window(alloc: "Alloc", now: float | None = None, meter: dict | None = None, carry: dict | None = None):
    """(id, start, end, source) of the week a budget counts in. A usd or tokens budget: the UTC ISO week,
    source None. A plan budget: the 7-day window of a live meter reading (source "meter"); without one, the
    last window seen rolled forward a week at a time, or never seen the ISO week (source "estimate")."""
    now = time.time() if now is None else now
    if alloc.unit == "plan":
        seven = (meter or {}).get("seven_day")
        if seven:
            end = seven["resets"]
            return plan_id(end), end - WEEK_S, end, "meter"
        last = (carry or {}).get("reset")
        if _num(last):
            end = float(last)
            if end <= now:
                end += WEEK_S * (int((now - end) // WEEK_S) + 1)
            return plan_id(end), end - WEEK_S, end, "estimate"
        wid = week_id(now)
        return (wid,) + iso_week_bounds(wid) + ("estimate",)
    wid = week_id(now)
    return (wid,) + iso_week_bounds(wid) + (None,)


# ---- the allocation file -----------------------------------------------------------------------
class Alloc:
    def __init__(self, path: str, status: str, data: dict | None = None, problems: list | None = None):
        self.path, self.status, self.data, self.problems = path, status, data or {}, problems or []

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def budget(self) -> float:
        return float((self.data.get("budget") or {}).get("weekly") or 0)

    @property
    def unit(self) -> str:
        return (self.data.get("budget") or {}).get("unit") or "usd"

    @property
    def projects(self) -> list:
        return list(self.data.get("project") or [])

    def project_for(self, folder: str):
        """The [[project]] entry whose folder holds `folder` (the longest match), or None."""
        best = None
        for p in self.projects:
            if within(folder, p["folder"]) and (best is None or len(norm(p["folder"])) > len(norm(best["folder"]))):
                best = p
        return best

    def lifted(self, folder: str, week: str) -> bool:
        return any(lf.get("week") == week and norm(lf.get("folder") or "") == norm(folder)
                   for lf in self.data.get("lift") or [])


def _num(v) -> bool:
    """A real, finite number: NaN and infinity compare oddly, so neither ever counts as an amount."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def check(data) -> list:
    """Problems with an allocation file's contents; empty when it is fine to use."""
    if not isinstance(data, dict):
        return ["not a table"]
    problems = []
    if data.get("version", VERSION) != VERSION:
        problems.append("version %r is not %d" % (data.get("version"), VERSION))
    b = data.get("budget", {})
    if not isinstance(b, dict):
        problems.append("[budget] is not a table")
    else:
        if "weekly" in b and not (_num(b["weekly"]) and b["weekly"] >= 0):
            problems.append("budget.weekly must be a finite number, 0 or more")
        if b.get("unit", "usd") not in UNITS:
            problems.append("budget.unit must be one of %s" % ", ".join(UNITS))
        elif b.get("unit") == "plan" and _num(b.get("weekly")) and b["weekly"] > 100:
            problems.append("a plan budget is a percent of the plan's 7-day limit, at most 100")
    projects = data.get("project", [])
    total = 0.0
    seen = set()
    if not isinstance(projects, list):
        problems.append("project must be an array of tables ([[project]])")
        projects = []
    for i, p in enumerate(projects, 1):
        if not isinstance(p, dict) or not isinstance(p.get("folder"), str) or not os.path.isabs(
                os.path.expanduser(p.get("folder") or "")):
            problems.append("project %d: folder must be an absolute path" % i)
            continue
        if not (_num(p.get("share")) and 0 < p["share"] <= 100):
            problems.append("project %d: share must be a percent above 0, at most 100" % i)
            continue
        if norm(p["folder"]) in seen:
            problems.append("project %d: %s is listed twice" % (i, p["folder"]))
        seen.add(norm(p["folder"]))
        total += p["share"]
    if total > 100 + 1e-9:
        problems.append("the shares add up to %g%%, more than 100" % total)
    problems += check_ceilings(data)
    lifts = data.get("lift", [])
    if not isinstance(lifts, list) or any(not isinstance(x, dict) or not isinstance(x.get("folder"), str)
                                          or not isinstance(x.get("week"), str) for x in lifts):
        problems.append("lift must be an array of tables with folder and week")
    return problems


CEILING_WARN_POINTS = 5     # the usage watch warns this many points under a ceiling (ceilings.warn_points)


def check_ceilings(data: dict) -> list:
    """Problems with the usage watch's ceilings: `[ceilings] all` and `warn_points`, and `[[ceiling]]` entries
    (folder, at). A ceiling is a percent of the plan's 7-day window; the interjector's usage watch reads them."""
    problems = []
    table = data.get("ceilings", {})
    if not isinstance(table, dict):
        return ["[ceilings] is not a table"]
    if "all" in table and not (_num(table["all"]) and 0 < table["all"] <= 100):
        problems.append("ceilings.all must be a percent above 0, at most 100")
    if "warn_points" in table and not (_num(table["warn_points"]) and 0 <= table["warn_points"] < 100):
        problems.append("ceilings.warn_points must be a number from 0 to under 100")
    entries = data.get("ceiling", [])
    if not isinstance(entries, list):
        return problems + ["ceiling must be an array of tables ([[ceiling]])"]
    seen = set()
    for i, c in enumerate(entries, 1):
        if not isinstance(c, dict) or not isinstance(c.get("folder"), str) or not os.path.isabs(
                os.path.expanduser(c.get("folder") or "")):
            problems.append("ceiling %d: folder must be an absolute path" % i)
            continue
        if not (_num(c.get("at")) and 0 < c["at"] <= 100):
            problems.append("ceiling %d: at must be a percent above 0, at most 100" % i)
        if norm(c["folder"]) in seen:
            problems.append("ceiling %d: %s is listed twice" % (i, c["folder"]))
        seen.add(norm(c["folder"]))
    return problems


def ceilings(alloc: "Alloc") -> dict:
    """{"all", "warn_points", "projects": [{"folder", "at"}]} from a loaded allocation file (empty when it is
    missing or not ok)."""
    data = alloc.data if alloc.ok else {}
    table = data.get("ceilings") or {}
    return {"all": table.get("all"), "warn_points": table.get("warn_points", CEILING_WARN_POINTS),
            "projects": [dict(c) for c in data.get("ceiling") or []]}


def ceiling_level(pct: float, at: float, warn_points: float) -> str:
    """The usage watch's level for a reading against one ceiling: stop, warn or ok."""
    return "stop" if pct >= at else "warn" if pct >= at - warn_points else "ok"


def stop_line_for(cwd: str, c: dict) -> float | None:
    """The stop line that applies to work in `cwd`, as the usage watch reads it: the worktree's project, its own
    line (the longest project folder that holds it) and the line for every project, the lower of the two; None
    when neither is set. `c` is ceilings()'s shape."""
    G = _grants()
    p = G.norm(G.worktree_home(G.resolve(cwd))) if cwd else ""
    own, best = None, -1
    for x in c.get("projects") or []:
        f = G.norm(str(x.get("folder") or ""))
        if p and (p == f or G._under(p, f)) and len(f) > best and _num(x.get("at")):
            own, best = float(x["at"]), len(f)
    found = [v for v in (own, c.get("all")) if _num(v)]
    return float(min(found)) if found else None


def usage_stop_holds(cwd: str, alloc: "Alloc | None" = None, meter: dict | None = None) -> str:
    """Why a usage stop still holds for work in `cwd` ("" when none does): the plan's 7-day reading is at or over
    the stop line for it (stop_line_for). No reading or no line: no hold. The queue's rerun and the board's
    rerun offer both read this one rule. Read errors are no reading (read_meter, load); a fault in the code raises."""
    meter = read_meter() if meter is None else meter
    pct = (meter_trusted(meter) or {}).get("pct")
    if pct is None:                      # no reading, or one that can't be trusted: no hold
        return ""
    at = stop_line_for(cwd, ceilings(load() if alloc is None else alloc))
    if at is not None and pct >= at:
        return "the plan's 7-day reading (%g%%) is at or over its stop line (%g%%)" % (pct, at)
    return ""


def parse_toml(text: str) -> dict:
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import gk_grants
    return gk_grants.parse_toml(text)


def load(path: str | None = None) -> Alloc:
    """status: ok, missing, unreadable, malformed or invalid."""
    path = path or alloc_path()
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return Alloc(path, "missing")
    except (OSError, UnicodeDecodeError) as e:
        return Alloc(path, "unreadable", problems=[str(e)])
    try:
        data = parse_toml(text)
    except Exception as e:  # noqa: BLE001 - any parse failure is a malformed file
        return Alloc(path, "malformed", problems=[str(e)])
    problems = check(data)
    return Alloc(path, "invalid" if problems else "ok", data, problems)


# ---- counting ----------------------------------------------------------------------------------
_EFF = None


def _effectiveness():
    """The effectiveness collector, for its price table. Imported only when a scan finds turns."""
    global _EFF
    if _EFF is None:
        d = os.path.join(CORE, "skills", "effectiveness")
        if d not in sys.path:
            sys.path.insert(0, d)
        import effectiveness
        _EFF = effectiveness
    return _EFF


def new_state(week: str, start: float | None = None, end: float | None = None, carry: dict | None = None) -> dict:
    """An empty cache for the week `week`, counting turns from `start` up to `end` (an ISO week id's own
    bounds when left out). `carry` outlives the week: the last plan window seen and its percent per dollar."""
    if start is None or end is None:
        start, end = iso_week_bounds(week)
    return {"v": CACHE_V, "week": week, "start": start, "end": end, "files": {}, "turns": {}, "warned": [],
            "scanned_at": 0, "complete": False, "carry": dict(carry or {})}


def load_state(week: str, path: str | None = None, start: float | None = None, end: float | None = None) -> dict:
    """The cache for `week`; a missing, unreadable or other-week cache starts over, keeping its carry."""
    carry = {}
    try:
        with open(path or cache_path(), encoding="utf-8") as fh:
            s = json.load(fh)
        if isinstance(s, dict) and isinstance(s.get("carry"), dict):
            carry = s["carry"]
        if isinstance(s, dict) and s.get("v") == CACHE_V and s.get("week") == week and isinstance(
                s.get("files"), dict) and isinstance(s.get("turns"), dict) and _num(s.get("start")) and _num(
                s.get("end")):
            s.setdefault("warned", [])
            s.setdefault("carry", {})
            return s
    except (OSError, ValueError):
        pass
    return new_state(week, start, end, carry)


def save_state(state: dict, path: str | None = None) -> None:
    path = path or cache_path()
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, separators=(",", ":"))
    os.replace(tmp, path)


def transcripts(projects: str, since: float) -> list:
    """Main and subagent transcripts modified since `since`: [(path, size, mtime)]."""
    out = []
    try:
        pdirs = [e.path for e in os.scandir(projects) if e.is_dir()]
    except OSError:
        return out

    def add(p):
        try:
            st = os.stat(p)
        except OSError:
            return
        if st.st_mtime >= since:
            out.append((p, st.st_size, st.st_mtime))

    for pd in pdirs:
        try:
            entries = list(os.scandir(pd))
        except OSError:
            continue
        for e in entries:
            if e.name.endswith(".jsonl") and e.is_file():
                add(e.path)
            elif e.is_dir():
                sub = os.path.join(e.path, "subagents")
                if os.path.isdir(sub):
                    for root, _dirs, files in os.walk(sub):
                        for f in files:
                            if f.startswith("agent-") and f.endswith(".jsonl"):
                                add(os.path.join(root, f))
    return out


_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def _turn(line: bytes):
    """(message id, cwd, ts, [inp, cw, cr, out, cw1h], model, speed) for an assistant line with usage, else None."""
    if b'"type":"assistant"' not in line and b'"type": "assistant"' not in line:
        return None
    try:
        d = json.loads(line)
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("type") != "assistant":
        return None
    msg = d.get("message") if isinstance(d.get("message"), dict) else {}
    u = msg.get("usage")
    if not isinstance(u, dict):
        return None
    mid = msg.get("id") or d.get("requestId") or d.get("uuid")
    if not mid:
        return None
    nums = []
    for k in _FIELDS:
        try:
            nums.append(max(0, int(u.get(k) or 0)))
        except (TypeError, ValueError):
            nums.append(0)
    cw1h = 0
    cc = u.get("cache_creation")
    if isinstance(cc, dict):
        try:
            cw1h = max(0, int(cc.get("ephemeral_1h_input_tokens") or 0))
        except (TypeError, ValueError):
            pass
    speed = u.get("speed") if isinstance(u.get("speed"), str) else ""
    cwd = d.get("cwd") if isinstance(d.get("cwd"), str) else ""
    ts = d.get("timestamp") if isinstance(d.get("timestamp"), str) else ""
    return str(mid), cwd, ts, nums + [cw1h], str(msg.get("model") or ""), speed


def _record(state: dict, turn, fallback_cwd: str) -> None:
    mid, cwd, _ts, nums, model, speed = turn
    turns = state["turns"]
    old = turns.get(mid)
    if old is not None:
        merged = [max(a, b) for a, b in zip(old[1:6], nums)]
        if merged == old[1:6] and (old[6] or not model):
            return
        nums, cwd, model = merged, old[0] or cwd, old[6] or model
    inp, cw, cr, out, cw1h = nums
    cost = None
    if inp + cw + cr + out:
        cost = _effectiveness().turn_cost(model, inp, cw, cr, out, cw1h, speed)
    turns[mid] = [cwd or fallback_cwd, inp, cw, cr, out, cw1h, model, speed,
                  None if cost is None else round(cost, 6)]


def scan(state: dict, projects: str | None = None, now: float | None = None, limit: float | None = None) -> bool:
    """Bring `state` up to date with the transcripts. Returns True when every file was read to its end;
    False when the time limit stopped it (the offsets saved say where to carry on)."""
    now = time.time() if now is None else now
    t0 = time.monotonic()
    start, end_at = state["start"], state["end"]
    files = state["files"]
    for path, size, mtime in sorted(transcripts(projects or claude_projects(), start), key=lambda x: x[2]):
        f = files.get(path)
        if f is None or size < f["offset"]:         # new, or shrunk (replaced): read it from the start
            f = files[path] = {"offset": 0, "size": 0, "mtime": 0, "cwd": ""}
        if f["offset"] >= size:
            f["size"], f["mtime"] = size, mtime
            continue
        try:
            with open(path, "rb") as fh:
                fh.seek(f["offset"])
                while True:
                    buf = fh.read(CHUNK)
                    if not buf:
                        break
                    end = buf.rfind(b"\n")
                    if end < 0:
                        break                       # a half-written last line: next scan
                    for line in buf[:end].split(b"\n"):
                        t = _turn(line)
                        if t is None:
                            continue
                        if t[1]:
                            f["cwd"] = t[1]
                        at = ts_epoch(t[2])
                        if at is not None and start <= at < end_at:
                            _record(state, t, f["cwd"])
                    f["offset"] += end + 1
                    fh.seek(f["offset"])
                    if limit is not None and time.monotonic() - t0 > limit:
                        state["complete"] = False
                        return False
        except OSError:
            continue
        f["size"], f["mtime"] = size, mtime
        if limit is not None and time.monotonic() - t0 > limit:
            state["complete"] = False
            return False
    state["scanned_at"] = now
    state["complete"] = True
    return True


def amount(row: list, unit: str) -> float:
    if unit == "tokens":
        return float(sum(row[1:5]))
    return float(row[8] or 0)       # usd, and plan (apportioned by dollars)


def totals(state: dict, alloc: Alloc) -> dict:
    """{project folder as written: use this week, in the budget's unit}. Turns in no allocated project
    are left out. A plan budget's use is the plan's 7-day percent (`state["plan_pct"]`, see refresh) shared
    out by each project's part of all the dollars counted in the window; with no plan figure, 0."""
    out = {p["folder"]: 0.0 for p in alloc.projects}
    where: dict = {}
    for row in state["turns"].values():
        cwd = row[0]
        if cwd not in where:
            p = alloc.project_for(cwd) if cwd else None
            where[cwd] = p["folder"] if p else None
        key = where[cwd]
        if key is not None:
            out[key] += amount(row, alloc.unit)
    if alloc.unit == "plan":
        pct, everything = state.get("plan_pct"), all_usd(state)
        for k in out:
            out[k] = pct * out[k] / everything if _num(pct) and everything > 0 else 0.0
    return out


def all_usd(state: dict) -> float:
    """API-equivalent dollars of every turn counted in the window, in any folder."""
    return sum(float(r[8] or 0) for r in state["turns"].values())


def _plan(state: dict, meter: dict, source: str) -> None:
    """Set state["plan_pct"], the plan's 7-day percent used, and learn or use the carry.

    With a reading: the reading itself; the window's reset and, from a complete count, the percent per
    dollar are kept for later. Without one: the dollars counted times the last percent per dollar, or None
    (nothing known, so nothing is limited)."""
    carry = state.setdefault("carry", {})
    if source == "meter" and meter_trusted(meter):
        pct = meter["seven_day"]["pct"]
        carry["reset"] = state["end"]
        usd = all_usd(state)
        if state.get("complete") and usd > 0 and pct > 0:
            carry["ratio"] = pct / usd
        state["plan_pct"] = pct
    else:
        ratio = carry.get("ratio")
        state["plan_pct"] = all_usd(state) * ratio if _num(ratio) and ratio > 0 else None


def current_window(alloc: Alloc | None, now: float | None = None, meter: dict | None = None):
    """window() for `alloc` with the live meter and the cache's carry; the ISO week when alloc is None."""
    now = time.time() if now is None else now
    if alloc is None or alloc.unit != "plan":
        wid = week_id(now)
        return (wid,) + iso_week_bounds(wid) + (None,)
    carry = {}
    try:
        with open(cache_path(), encoding="utf-8") as fh:
            old = json.load(fh)
        if isinstance(old, dict) and isinstance(old.get("carry"), dict):
            carry = old["carry"]
    except (OSError, ValueError):
        pass
    return window(alloc, now, read_meter(now) if meter is None else meter, carry)


def refresh(now: float | None = None, limit: float | None = SCAN_LIMIT_S, force: bool = False,
            projects: str | None = None, alloc: Alloc | None = None, meter: dict | None = None) -> dict:
    """The cache for this week, rescanned when it is older than RESCAN_S (or `force`) and saved.

    `alloc` picks the week: a plan budget counts in the plan's 7-day window. The state says where its
    figures came from: "source" (None, "meter" or "estimate"), "meter" (the live readings) and, for a plan
    budget, "plan_pct"."""
    now = time.time() if now is None else now
    plan = alloc is not None and alloc.unit == "plan"
    meter = (read_meter(now) if meter is None else meter) if plan else {}
    wid, start, end, source = current_window(alloc, now, meter)
    state = load_state(wid, start=start, end=end)
    if force or not state.get("complete") or now - float(state.get("scanned_at") or 0) >= RESCAN_S:
        scan(state, projects, now, limit)
    if plan:
        _plan(state, meter, source)
    save_state(state)
    state["source"], state["meter"] = source, meter
    return state


def ends_text(state: dict) -> str:
    """When the counted week ends, in words."""
    if str(state.get("week", "")).startswith("plan-"):
        return "the plan's 7-day limit resets, %s" % utc_text(state["end"])
    return WEEK_ENDS


# ---- words -------------------------------------------------------------------------------------
def fmt(v: float, unit: str) -> str:
    if unit == "plan":
        return "%.1f%%" % v
    return "{:,} tokens".format(int(round(v))) if unit == "tokens" else "%.2f USD" % v


def budget_text(alloc: Alloc) -> str:
    """The weekly budget as the notices name it."""
    if alloc.unit == "plan":
        return "plan's 7-day limit" if alloc.budget >= 100 else "%g%% of the plan's 7-day limit" % alloc.budget
    return "%s budget" % fmt(alloc.budget, alloc.unit)


def label(folder: str) -> str:
    return os.path.basename(folder.rstrip("\\/")) or folder


def status(alloc: Alloc, project: dict, used: float, week: str) -> dict:
    share = float(project["share"])
    cap = alloc.budget * share / 100
    frac = used / cap if cap > 0 else 0.0
    lifted = alloc.lifted(project["folder"], week)
    state = "lifted" if lifted and frac >= BLOCK_AT else "blocked" if frac >= BLOCK_AT else \
        "warn" if frac >= WARN_AT else "ok"
    return {"folder": project["folder"], "label": label(project["folder"]), "share": share, "cap": cap,
            "used": used, "fraction": frac, "state": state, "lifted": lifted}
