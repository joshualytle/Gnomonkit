"""The plan status file: the user's Claude plan, its usage limits, reset times, bill date and included API credit, in
one file every other part reads (`gnomonkit plan status` prints it; `gnomonkit plan refresh` and the health check's
daily pass write it).

Where it lives: <Gnomonkit home>/plan-status.json (GNOMONKIT_HOME moves the home). path() is the one place that
names it. Readers call read(): it never raises and always returns the full shape below, with "unknown" where
nothing could be read or set.

The interface (version 1; a reader checks `v` and treats a newer major as unreadable). Every group holds one value
with where it came from and when:

    {"v": 1, "written_at": ISO,
     "plan":           {"name": str|null, "tier": str|null,       "source", "as_of"},
     "price":          {"monthly_usd": number|null,               "source", "as_of"},
     "api_credit":     {"included": true|false|null, "monthly_usd": number|null, "source", "as_of"},
     "session_window": {"used_pct": number|null, "resets_at": ISO|null, "untrusted": str, "source", "as_of"},
     "weekly_window":  {"used_pct": number|null, "resets_at": ISO|null, "untrusted": str, "source", "as_of"},
     "sign_in":        {"ends_at": ISO|null, "earliest": ISO|null, "source", "as_of", "note"},
     "bill":           {"day": 1..31|null,                        "source", "as_of"},
     "cycle":          {"start": YYYY-MM-DD|null, "next_bill_date": YYYY-MM-DD|null, "source", "as_of"},
     "credit_estimate":{"used_usd", "remaining_usd", "calls", "input_tokens", "output_tokens", "unpriced_calls",
                        "estimate": true, "note", "source", "as_of"},
     "judge":          {"route", "model", "active", "why",       "source", "as_of"}   the watcher's judge, as the
                       interjector's health pass last saw it (the secretary's own choice and its reason),
     "product": {"subscription", "tier", "at"}                               the plan as Claude Code last reported it,
     "user":    {"name", "monthly_usd", "bill_day", "credit_usd", "set_at", "name_set_at"}   what the user set
                (name_set_at: when the name itself was set, or the imported row's month),
     "override_noted": str|null                                  the user-name/product-tier disagreement last told,
     "history": [{"from": "YYYY-MM", "plan", "monthly_usd"}]                 one entry per plan change,
     "last_change": {"from", "to", "at"} | null,                             the newest plan change seen,
     "imported_from": str|null, "tables": {"plans_checked_on", "prices_checked_on"}}

`source` is one of SOURCES: product (read from Claude Code: the status line's snapshot, `claude auth status`),
user (set by the user: onboarding, `gnomonkit plan set`, `gnomonkit profile set plan.*`), derived (worked out here
from the other values and the shipped tables) or unknown (nothing could be read and nothing was set: never a guess).
`as_of` is when that value was read or set (ISO 8601, UTC), null when unknown.

What is read and from where (the vendor's documentation names no command for the bill date or the credit balance;
see docs/PLAN-STATUS.md):
- the plan: `claude auth status --json`'s subscriptionType and planTier, taken by the sign-in watch in the same call
  it already makes (nothing else that command prints is kept). A plan read from the product wins over a different
  name the user set when the plan table knows its tier and the reading is newer than the name (a name set after
  the last reading wins until a later reading): the user's name and price are then kept as
  `plan.overridden` (with when they were set) and one owner finding says so, once per disagreement. The user's
  name is used while the product reports nothing or a tier the table does not know. A saved sign-in pass from
  before the plan was kept (no `plan` key at all) is asked again.
- usage percentages and reset times: the newest reading in the plan meter file (plan-meter.json), which the status
  line step (`gnomonkit meter step`) and the interjector's mod write from the status line's `rate_limits` whenever
  any session runs. A window whose reset has passed since its reading is unknown.
- the sign-in end: the sign-in watch (gk_loginwatch: `claude auth status`), its last pass when recent, else asked.
- the price, bill day and credit amount: set by the user. A shipped plan table (PLANS, with its checked-on date)
  fills only the price from the plan's tier; the user's own price wins (unless the user's plan was overridden by
  the product's: then it was a price for another plan). Setting a name without a price drops the old price. Whether a plan includes API credit is never
  taken from a table: it is unknown until the user sets the amount (0 for none).
- the cycle: from the bill day (month lengths, leap years, a day 29-31 falls on the month's last day).
- the credit estimate: the included amount minus the judge's counted spend this cycle, from the judge's call
  counter (below), priced from PRICES (checked-on date shipped). Only the "api" route spends credit. Always
  labelled an estimate.

THE SECRETARY'S SIDE (the watcher's judge, interjector/secretary.py) reads two things here and writes one:
read_status() / api_credit_included() / plan_name() read the file raw and tolerate a missing or partial one
(`api_credit.included` false turns its auto route off), and add_usage() / day_calls() keep THE JUDGE'S CALL COUNTER,
$GNOMONKIT_HOME/dispatch/judge-usage.json, one entry per day, per route, model and purpose; never any finding text:

    {"format": 1,
     "days": {"YYYY-MM-DD": {"<route>|<model>|<purpose>": {"route": str, "model": str, "purpose": "watch"|"trial",
                                                            "calls": int, "input_tokens": int,
                                                            "output_tokens": int}}}}

Token counts are added only when the route reports them. Days older than KEEP_DAYS are dropped on write. The daily
cost line in the journal and the credit estimate are read from it.

A plan change between two writes (name or price) is one finding: it is kept as `last_change`, returned to the
caller, and queued for the owner through the owner outbox (<home>/owner-outbox/, the interjector's needs-owner path
files it on the orchestrator's poll). An unchanged run queues nothing.

The old hand-kept subscription file (the core plugin's subscription_file option, GNOMONKIT_SUBSCRIPTION_FILE, else
<home>/subscription.json, a list of {"from", "plan", "monthly_usd"}) is imported once: its entry in effect this
month becomes the user's plan (source user, dated the first of that row's month, not the import) and its rows the
history. Until the status file is first written,
read() shows that import without writing it, so every reader agrees from the start.

Two byte-identical copies ship, in plugins/core/hooks/ and plugins/interjector/hooks/ (a test fails when they
differ). Standard library only, no work at import time; read() never raises.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import math
import os
import re
import time
from pathlib import Path

V = 1
FILE = STATUS_FILE = "plan-status.json"
USAGE_FILE = "judge-usage.json"
PLAN, PLAN_NAME, PLAN_SOURCE = "plan", "name", "source"
API_CREDIT, CREDIT_INCLUDED = "api_credit", "included"
SOURCES = ("product", "user", "derived", "unknown")
GROUPS = ("plan", "price", "api_credit", "session_window", "weekly_window", "sign_in", "bill", "cycle",
          "credit_estimate", "judge")
KEEP_DAYS = 62
FORMAT = 1
REFRESH_EVERY_S = 23 * 3600          # the daily pass: a little under a day, so an hourly timer never skips a day
LOGIN_CACHE_S = 24 * 3600            # the sign-in watch's last pass is used while this recent
OUTBOX_MAX = 50

# The plan table: the list price per month (USD) the vendor's public pricing page gave for each individual plan
# tier. Used only to fill the price, labelled "derived" with this checked-on date; the user's own price wins, and a
# tier not listed here (a team or enterprise seat, a regional price) is unknown. Keys are planTier values as
# `claude auth status --json` reports them, lower case; PLAN_ALIASES maps names a person types.
PLANS_CHECKED_ON = "2026-12-19"
PLANS = {
    "pro": {"monthly_usd": 20.0, "label": "Pro"},
    "max_5x": {"monthly_usd": 100.0, "label": "Max 5x"},
    "max_20x": {"monthly_usd": 200.0, "label": "Max 20x"},
}
PLAN_ALIASES = {"claude pro": "pro", "max 5x": "max_5x", "claude max 5x": "max_5x", "max5x": "max_5x",
                "max 20x": "max_20x", "claude max 20x": "max_20x", "max20x": "max_20x"}

# API list prices per million tokens (input, output) for the models a judge would call, from the vendor's pricing
# page. Matched by a model id containing the key. An unlisted model's calls are counted, not priced.
PRICES_CHECKED_ON = "2026-12-19"
PRICES = {
    "haiku-5-5": (0.10, 0.50),
    "haiku-4-5": (1.0, 5.0),
    "sonnet-5-5": (2.0, 10.0),
    "opus-5-5": (4.0, 20.0),
}

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])$")


# ---- where things live ------------------------------------------------------------------------------------------
def home(env=None) -> str:
    env = os.environ if env is None else env
    raw = (env.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def path(home_dir: str | None = None, env=None) -> str:
    """The status file."""
    return os.path.join(home_dir or home(env), FILE)


def status_path() -> Path:
    """The status file as a Path (the secretary's spelling of path())."""
    return Path(path())


def usage_path(home_dir: str | None = None, env=None) -> Path:
    """The judge's call counter."""
    return Path(home_dir or home(env)) / "dispatch" / USAGE_FILE


def old_subscription_path(home_dir: str | None = None, env=None) -> str:
    """The hand-kept subscription file this replaces (read once, to import)."""
    env = os.environ if env is None else env
    raw = (env.get("CLAUDE_PLUGIN_OPTION_SUBSCRIPTION_FILE") or env.get("GNOMONKIT_SUBSCRIPTION_FILE") or "").strip()
    return os.path.expanduser(raw) if raw else os.path.join(home_dir or home(env), "subscription.json")


def meter_file(home_dir: str | None = None, env=None) -> str:
    return os.path.join(home_dir or home(env), "plan-meter.json")


def outbox_dir(home_dir: str | None = None, env=None) -> str:
    return os.path.join(home_dir or home(env), "owner-outbox")


# ---- small helpers ----------------------------------------------------------------------------------------------
def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def iso(t) -> str | None:
    if not _num(t):
        return None
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch(v) -> float | None:
    """Epoch seconds from a number (seconds, or milliseconds when huge) or an ISO 8601 text."""
    if _num(v):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    if isinstance(v, str) and v.strip():
        try:
            d = dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.timestamp()
    return None


def _unknown(**fields) -> dict:
    return {**fields, "source": "unknown", "as_of": None}


def empty() -> dict:
    """The full shape with every value unknown."""
    return {"v": V, "written_at": None,
            "plan": _unknown(name=None, tier=None), "price": _unknown(monthly_usd=None),
            "api_credit": _unknown(included=None, monthly_usd=None),
            "session_window": _unknown(used_pct=None, resets_at=None, untrusted=""),
            "weekly_window": _unknown(used_pct=None, resets_at=None, untrusted=""),
            "sign_in": _unknown(ends_at=None, earliest=None, note=""),
            "bill": _unknown(day=None),
            "cycle": _unknown(start=None, next_bill_date=None),
            "credit_estimate": _unknown(used_usd=None, remaining_usd=None, calls=None, input_tokens=None,
                                        output_tokens=None, unpriced_calls=None, estimate=True, note=""),
            "judge": _unknown(route=None, model=None, active=None, why=""),
            "product": {"subscription": None, "tier": None, "at": None},
            "user": {"name": None, "monthly_usd": None, "bill_day": None, "credit_usd": None, "set_at": None,
                     "name_set_at": None},
            "history": [], "last_change": None, "override_noted": None, "imported_from": None,
            "tables": {"plans_checked_on": PLANS_CHECKED_ON, "prices_checked_on": PRICES_CHECKED_ON}}


def _merge(base: dict, data) -> dict:
    """`base` with the groups `data` holds laid over it (unknown keys kept, wrong types dropped)."""
    if not isinstance(data, dict):
        return base
    out = dict(base)
    for k, v in data.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = {**out[k], **v}
        elif k in ("history",) and isinstance(v, list):
            out[k] = [r for r in v if isinstance(r, dict)]
        elif k not in out or out[k] is None or type(out[k]) is type(v):
            out[k] = v
    for g in GROUPS:
        if out[g].get("source") not in SOURCES:
            out[g]["source"] = "unknown"
    return out


def _load_json(p: str):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# ---- the old subscription file, imported once -------------------------------------------------------------------
def schedule_rows(raw) -> list:
    """The usable rows of a subscription list, sorted by `from`: a YYYY-MM `from` and a monthly_usd that is a number,
    not a bool and not below zero (the effectiveness loader's rule)."""
    rows = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        frm, usd = str(r.get("from") or ""), r.get("monthly_usd")
        if _MONTH.match(frm) and _num(usd) and usd >= 0:
            rows.append({"from": frm, "plan": str(r.get("plan") or ""), "monthly_usd": float(usd)})
    return sorted(rows, key=lambda r: r["from"])


def in_effect(rows: list, month: str | None = None):
    """The row in effect for a YYYY-MM month (this one, UTC): the latest `from` at or before it, else None."""
    month = month or time.strftime("%Y-%m", time.gmtime())
    best = None
    for r in rows:
        if r["from"] <= month:
            best = r
    return best


def import_old(st: dict, now: float, home_dir: str | None = None, env=None) -> bool:
    """Take the old subscription file's entry in effect this month as the user's plan, once. True when it did."""
    if st.get("imported_from") or st["user"].get("name") is not None or st["user"].get("monthly_usd") is not None:
        return False
    p = old_subscription_path(home_dir, env)
    rows = schedule_rows(_load_json(p)) if os.path.isfile(p) else []
    if not rows:
        return False
    row = in_effect(rows, time.strftime("%Y-%m", time.gmtime(now)))
    st["history"] = rows
    st["imported_from"] = os.path.basename(p)
    if row is not None:                 # dated by its own month: a hand-kept row can be months old, and must lose
        dated = row["from"] + "-01T00:00:00Z"   # to a newer product reading, not look as fresh as the import
        st["user"].update(name=row["plan"], monthly_usd=row["monthly_usd"], set_at=dated, name_set_at=dated)
    return True


# ---- reading ----------------------------------------------------------------------------------------------------
def read(home_dir: str | None = None, env=None, now: float | None = None) -> dict:
    """The status, never raising: the file, else (before its first write) the shape with the old subscription file
    imported in memory, else every value unknown."""
    now = time.time() if now is None else now
    p = path(home_dir, env)
    data = _load_json(p)
    written = isinstance(data, dict) and data.get("v") == V
    st = _merge(empty(), data) if written else empty()
    try:
        if not written:
            import_old(st, now, home_dir, env)
        derive(st, now, home_dir, env)      # the cycle and the estimate are as of now, not as of the last write
    except Exception:  # noqa: BLE001 - a reader always gets the shape
        return empty()
    return st


def history(home_dir: str | None = None, env=None) -> list:
    """The plan schedule ([{from, plan, monthly_usd}] sorted): what the effectiveness report prices plan dollars by."""
    return schedule_rows(read(home_dir, env).get("history"))


def user_value(st: dict, name: str):
    """A user-set value (name, monthly_usd, bill_day, credit_usd) or None."""
    return (st.get("user") or {}).get(name)


# ---- the plan table and the cycle -------------------------------------------------------------------------------
def plan_key(name) -> str | None:
    """The PLANS key for a tier or a typed plan name, or None when the table has no row for it."""
    if not isinstance(name, str) or not name.strip():
        return None
    k = " ".join(name.strip().lower().split())
    k = PLAN_ALIASES.get(k, k)
    if k in PLANS:
        return k
    words = " ".join(re.sub(r"[^a-z0-9_]+", " ", k).split())     # "Max (5x)", "Claude Max 5x"
    if words.startswith("claude "):
        words = words[len("claude "):]
    words = PLAN_ALIASES.get(words, words)
    return words if words in PLANS else None


_TOKEN = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


def product_plan(auth: dict | None) -> dict | None:
    """{"subscription", "tier"} from a `claude auth status --json` answer: those two fields only, each a short
    token, everything else dropped. None when neither is there."""
    if not isinstance(auth, dict):
        return None
    sub, tier = auth.get("subscriptionType"), auth.get("planTier")
    sub = sub.strip().lower() if isinstance(sub, str) and _TOKEN.match(sub.strip()) else None
    tier = tier.strip().lower() if isinstance(tier, str) and _TOKEN.match(tier.strip()) else None
    return {"subscription": sub, "tier": tier} if sub or tier else None


def plan_label(subscription, tier) -> str | None:
    """A plan's display name from what the product reported: the table's label for a known tier, else the words."""
    k = plan_key(tier) if tier else None
    if k:
        return PLANS[k]["label"]
    for v in (tier, subscription):
        if isinstance(v, str) and v:
            return " ".join(w.capitalize() for w in v.replace("_", " ").split())
    return None


def local_date(now: float) -> dt.date:
    """The local calendar date: the one clock for the bill cycle, the credit estimate and the judge counter's days
    (today() keys the counter by local date, and a bill day is a day on the user's own calendar)."""
    return dt.date.fromtimestamp(now)


def _clamp_day(y: int, m: int, day: int) -> dt.date:
    return dt.date(y, m, min(day, calendar.monthrange(y, m)[1]))


def cycle(bill_day: int, day0: dt.date) -> tuple:
    """(start, next bill date) of the cycle `day0` falls in, for a bill on day `bill_day` of each month. A day past
    the month's end falls on its last day (31 -> 30 April, 29 -> 28 February outside leap years)."""
    if not isinstance(bill_day, int) or isinstance(bill_day, bool) or not 1 <= bill_day <= 31:
        raise ValueError("bill day must be 1-31")
    this = _clamp_day(day0.year, day0.month, bill_day)
    if day0 >= this:
        start = this
        ny, nm = (day0.year + 1, 1) if day0.month == 12 else (day0.year, day0.month + 1)
        nxt = _clamp_day(ny, nm, bill_day)
    else:
        py, pm = (day0.year - 1, 12) if day0.month == 1 else (day0.year, day0.month - 1)
        start = _clamp_day(py, pm, bill_day)
        nxt = this
    return start, nxt


# ---- the judge's counters and the credit estimate ---------------------------------------------------------------
def price_of(model) -> tuple | None:
    m = str(model or "").lower().replace(".", "-")
    for key in sorted(PRICES, key=len, reverse=True):
        if key in m:
            return PRICES[key]
    return None


def _int(v) -> int:
    """A count: a finite number above zero as an int, else 0 (one definition for the counter and the estimate)."""
    return int(v) if _num(v) and v > 0 else 0


def day_cost(day: str, home_dir: str | None = None, env=None, usage: dict | None = None) -> dict | None:
    """One day of the judge's call counter: {"calls", "input_tokens", "output_tokens", "usd", "credit_usd",
    "unpriced_calls", "routes", "purposes"}; None when it counted nothing that day. Only the api route spends the
    plan's API credit; a token-less row (a local agent) costs nothing it can price and is counted as unpriced only
    when it ran on a route that bills (api, headless)."""
    rows = (usage if usage is not None else read_usage(usage_path(home_dir, env)))["days"].get(day)
    if not isinstance(rows, dict) or not rows:
        return None
    out = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0, "credit_usd": 0.0, "unpriced_calls": 0,
           "routes": [], "purposes": []}
    for e in rows.values():
        if not isinstance(e, dict):
            continue
        calls, tin, tout = _int(e.get("calls")), _int(e.get("input_tokens")), _int(e.get("output_tokens"))
        out["calls"] += calls
        out["input_tokens"] += tin
        out["output_tokens"] += tout
        route, purpose = str(e.get("route") or ""), str(e.get("purpose") or "")
        if route and route not in out["routes"]:
            out["routes"].append(route)
        if purpose and purpose not in out["purposes"]:
            out["purposes"].append(purpose)
        if route == "local":
            continue
        pr = price_of(e.get("model"))
        if pr is None or not (tin or tout):
            out["unpriced_calls"] += calls
            continue
        usd = (tin * pr[0] + tout * pr[1]) / 1e6
        out["usd"] += usd
        if route == "api":
            out["credit_usd"] += usd
    out["usd"], out["credit_usd"] = round(out["usd"], 6), round(out["credit_usd"], 6)
    return out


def cost_line(day: str, home_dir: str | None = None, env=None, usage: dict | None = None) -> str | None:
    """The journal's one cost line for a day: calls, tokens and what they cost, in API credit for the api route and
    in plan usage for the headless one; None when the judge counted nothing that day."""
    c = day_cost(day, home_dir, env, usage)
    if c is None:
        return None
    paid = ("; $%.4f of it from the API credit" % c["credit_usd"]) if c["credit_usd"] else ""
    plan = "; headless calls count against the plan's usage limits" if "headless" in c["routes"] else ""
    return ("judge: %d call%s, %d tokens in, %d out, estimated $%.4f at list prices (checked %s)%s%s%s%s" % (
        c["calls"], "" if c["calls"] == 1 else "s", c["input_tokens"], c["output_tokens"], c["usd"],
        PRICES_CHECKED_ON, paid, plan, "; routes: " + ", ".join(c["routes"]) if c["routes"] else "",
        "; %d call(s) not priced (no token count or an unlisted model)" % c["unpriced_calls"]
        if c["unpriced_calls"] else ""))


def credit_estimate(st: dict, now: float, home_dir: str | None = None, env=None) -> dict:
    """The included credit minus the judge's counted spend this cycle. Unknown without a credit amount or a cycle."""
    as_of = iso(now)
    cr, cy = st["api_credit"], st["cycle"]
    if cr.get("included") is False:
        return {**_unknown(used_usd=None, remaining_usd=None, calls=None, input_tokens=None, output_tokens=None,
                           unpriced_calls=None, estimate=True), "note": "the plan includes no API credit"}
    if not _num(cr.get("monthly_usd")) or not cy.get("start"):
        return {**_unknown(used_usd=None, remaining_usd=None, calls=None, input_tokens=None, output_tokens=None,
                           unpriced_calls=None, estimate=True),
                "note": "needs the credit amount and the bill day (gnomonkit plan set)"}
    start = dt.date.fromisoformat(cy["start"])
    end = local_date(now)
    tot = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "credit_usd": 0.0, "unpriced_calls": 0}
    days = 0
    d = start
    usage = read_usage(usage_path(home_dir, env))
    while d <= end:
        c = day_cost(d.isoformat(), usage=usage)
        if c is not None:
            days += 1
            for k in tot:
                tot[k] += c[k]
        d += dt.timedelta(days=1)
    used = round(tot["credit_usd"], 4)
    note = ("an estimate: the included credit less what the judge counted since %s at list prices (checked %s); "
            "other API use on the same organisation, and the judge's days older than %d, are not seen" % (cy["start"], PRICES_CHECKED_ON, KEEP_DAYS))
    if not days:
        note += "; no judge counter this cycle"
    return {"used_usd": used, "remaining_usd": round(float(cr["monthly_usd"]) - used, 4), "calls": tot["calls"],
            "input_tokens": tot["input_tokens"], "output_tokens": tot["output_tokens"],
            "unpriced_calls": tot["unpriced_calls"], "estimate": True, "note": note, "source": "derived",
            "as_of": as_of}


# ---- deriving the user-set groups -------------------------------------------------------------------------------
def derive(st: dict, now: float, home_dir: str | None = None, env=None) -> dict:
    """Fill plan, price, api_credit, bill, cycle and credit_estimate from the product block, the user block and the
    price table. The plan: the product's reading, else the user's name. The price: the user's, else the table's for
    the plan's tier. API credit: only what the user set (a table never says a plan has or lacks it).

    A product reading of a tier the table knows, taken at or after the user set the name, wins over a different
    user-set name (a name set after the last reading wins until a newer one); the user's name and price are
    then shown as `overridden` and the price is the table's. A user-set name wins when the product reports nothing
    or a tier the table does not know."""
    u, pr = st["user"], st.get("product") or {}
    set_at = u.get("set_at")
    name = u.get("name") if isinstance(u.get("name"), str) and u.get("name").strip() else None
    pkey = plan_key(pr.get("tier")) or plan_key(pr.get("subscription"))
    overridden = None
    named_at = epoch(u.get("name_set_at") or set_at)
    read_at = epoch(pr.get("at"))
    newer = named_at is None or (read_at is not None and read_at >= named_at)
    if (pr.get("subscription") or pr.get("tier")) and (not name or (pkey and newer)):
        label = plan_label(pr.get("subscription"), pr.get("tier"))
        st["plan"] = {"name": label, "tier": pr.get("tier"), "source": "product", "as_of": pr.get("at")}
        key = pkey
        if name and not same_plan(name, pkey):
            overridden = {"name": name, "monthly_usd": u.get("monthly_usd") if _num(u.get("monthly_usd")) else None,
                          "set_at": u.get("name_set_at") or set_at}
            st["plan"]["overridden"] = overridden
    elif name:
        key = plan_key(name)
        st["plan"] = {"name": name, "tier": key, "source": "user", "as_of": set_at}
    else:
        key = None
        st["plan"] = _unknown(name=None, tier=None)
    row = PLANS.get(key) if key else None
    if _num(u.get("monthly_usd")) and overridden is None:
        st["price"] = {"monthly_usd": float(u["monthly_usd"]), "source": "user", "as_of": set_at}
    elif row is not None:
        st["price"] = {"monthly_usd": row["monthly_usd"], "source": "derived", "as_of": st["plan"]["as_of"]}
    else:
        st["price"] = _unknown(monthly_usd=None)
    if _num(u.get("credit_usd")):
        c = float(u["credit_usd"])
        st["api_credit"] = {"included": c > 0, "monthly_usd": c, "source": "user", "as_of": set_at}
    else:
        st["api_credit"] = _unknown(included=None, monthly_usd=None)
    bd = u.get("bill_day")
    if isinstance(bd, int) and not isinstance(bd, bool) and 1 <= bd <= 31:
        st["bill"] = {"day": bd, "source": "user", "as_of": set_at}
        start, nxt = cycle(bd, local_date(now))
        st["cycle"] = {"start": start.isoformat(), "next_bill_date": nxt.isoformat(), "source": "derived",
                       "as_of": iso(now)}
    else:
        st["bill"] = _unknown(day=None)
        st["cycle"] = _unknown(start=None, next_bill_date=None)
    st["credit_estimate"] = credit_estimate(st, now, home_dir, env)
    st["tables"] = {"plans_checked_on": PLANS_CHECKED_ON, "prices_checked_on": PRICES_CHECKED_ON}
    return st


# ---- reading the product ----------------------------------------------------------------------------------------
def read_windows(now: float, meter_path: str | None = None, home_dir: str | None = None, env=None) -> dict:
    """{"five_hour"|"seven_day": {"pct", "resets", "at", "untrusted"}} from the plan meter file; a window whose reset
    has passed is left out (its percent no longer holds)."""
    d = _load_json(meter_path or meter_file(home_dir, env))
    if not isinstance(d, dict) or d.get("v") != 1 or not isinstance(d.get("limits"), list):
        return {}
    file_at = epoch(d.get("at"))
    out = {}
    try:
        import gk_planmeter as PM
    except Exception:  # noqa: BLE001 - trust is extra; a reading is still a reading
        PM = None
    for r in d["limits"]:
        if not isinstance(r, dict) or r.get("kind") not in ("five_hour", "seven_day"):
            continue
        pct, resets = r.get("percentUsed"), epoch(r.get("resetsAt"))
        if not (_num(pct) and pct >= 0) or resets is None or resets <= now:
            continue
        why = ""
        if PM is not None:
            try:
                why = PM.trust(r) or ""
            except Exception:  # noqa: BLE001
                why = "its trust could not be judged"
        out[r["kind"]] = {"pct": float(pct), "resets": resets, "at": epoch(r.get("at")) or file_at,
                          "untrusted": why}
    return out


def read_sign_in(now: float, env=None, runner=None, cached: bool = True, ask: bool = True) -> dict:
    """{"applies", "expires_at", "earliest", "source", "why"} from the sign-in watch: its last pass while recent,
    else (with `ask`) Claude Code asked now. {} when it cannot be read."""
    try:
        import gk_loginwatch as LW
    except Exception:  # noqa: BLE001
        return {}
    try:
        r = LW.last_result(now, LOGIN_CACHE_S) if cached and runner is None and env is None else None
        if isinstance(r, dict) and "plan" not in r and ask:
            r = None                    # saved before the plan was kept: it cannot say the plan, so ask once now
        if not isinstance(r, dict):
            if not ask:
                return {}
            r = LW.read_login(env=env, runner=runner)
    except Exception:  # noqa: BLE001 - nothing read is "unknown"
        return {}
    return r if isinstance(r, dict) else {}


def apply_reads(st: dict, now: float, windows: dict, login: dict, judge: dict | None = None) -> dict:
    """Lay the readings over `st`: the usage windows, the sign-in end, the plan Claude Code reported with it (kept
    from the last reading when this pass read none) and the judge's route (kept likewise)."""
    for kind, group in (("five_hour", "session_window"), ("seven_day", "weekly_window")):
        w = windows.get(kind) if isinstance(windows, dict) else None
        if isinstance(w, dict) and _num(w.get("pct")):
            st[group] = {"used_pct": w["pct"], "resets_at": iso(w.get("resets")), "untrusted": w.get("untrusted") or "",
                         "source": "product", "as_of": iso(w.get("at")) or iso(now)}
        else:
            st[group] = _unknown(used_pct=None, resets_at=None, untrusted="")
    login = login if isinstance(login, dict) else {}
    exp, early = login.get("expires_at"), login.get("earliest")
    if login.get("applies") is False:
        st["sign_in"] = {**_unknown(ends_at=None, earliest=None), "note": str(login.get("why") or "not a Claude.ai sign-in")}
    elif _num(exp) or _num(early):
        st["sign_in"] = {"ends_at": iso(exp), "earliest": iso(early if _num(early) else exp), "source": "product",
                         "as_of": iso(login.get("ran")) or iso(now), "note": str(login.get("source") or "")}
    else:
        st["sign_in"] = {**_unknown(ends_at=None, earliest=None), "note": "the sign-in end could not be read"}
    plan = login.get("plan") if isinstance(login.get("plan"), dict) else None
    plan = product_plan({"subscriptionType": plan.get("subscription"), "planTier": plan.get("tier")}) if plan else None
    if plan:
        st["product"] = {**plan, "at": iso(login.get("ran")) or iso(now)}
    if isinstance(judge, dict) and judge.get("route"):
        st["judge"] = {"route": str(judge.get("route")), "model": str(judge.get("model") or ""),
                       "active": bool(judge.get("active")), "why": str(judge.get("why") or "")[:300],
                       "source": "derived", "as_of": iso(now)}
    return st


# ---- writing ----------------------------------------------------------------------------------------------------
def _atomic_write(p: str, data: dict) -> None:
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = "%s.%d.tmp" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=1, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, p)


def _plan_of(st: dict) -> tuple:
    return (st["plan"].get("name") if st["plan"].get("source") != "unknown" else None,
            st["price"].get("monthly_usd") if st["price"].get("source") != "unknown" else None)


def same_plan(a, b) -> bool:
    """Two plan names for one plan: the same table key (a typed alias against the label Claude Code reports, "Claude
    Pro" and "Pro"), else the same words ignoring case and spacing."""
    ka, kb = plan_key(a), plan_key(b)
    if ka or kb:
        return ka == kb
    norm = lambda s: " ".join(str(s or "").casefold().split())  # noqa: E731
    return norm(a) == norm(b)


def change(old: dict | None, new: dict) -> dict | None:
    """{"from", "to"} when the plan's name or price differs between two known states, else None. Nothing known
    before (a first set) is not a change."""
    if not isinstance(old, dict):
        return None
    (on, op), (nn, np_) = _plan_of(old), _plan_of(new)
    if on is None and op is None:
        return None
    if nn is None and np_ is None:
        return None
    if same_plan(on, nn) and op == np_:
        return None

    def text(n, p):
        return "%s%s" % (n or "(no name)", " ($%g a month)" % p if _num(p) else "")
    return {"from": text(on, op), "to": text(nn, np_)}


def queue_finding(ch: dict, now: float, home_dir: str | None = None, env=None) -> str | None:
    """Queue one owner ask for a plan change in the owner outbox (the needs-owner path files it). Its name, or None."""
    title = "Plan changed from %s to %s" % (ch["from"], ch["to"])
    body = ("The plan status file now records %s (it was %s). Usage budgets and the effectiveness report read the "
            "new plan from the file. If this is wrong, set it with `gnomonkit plan set --name ...`." % (ch["to"], ch["from"]))
    return _queue(title, body, now, home_dir, env)


def overridden_text(ov: dict, now: float | None = None) -> str:
    """The user-set plan a product reading overrode, in plain words with its age."""
    a = age(ov.get("set_at"), now)
    price = " ($%g a month)" % ov["monthly_usd"] if _num(ov.get("monthly_usd")) else ""
    return "%s%s%s" % (ov.get("name") or "(no name)", price, ", set %s" % a if a else "")


def queue_override(ov: dict, st: dict, now: float, home_dir: str | None = None, env=None) -> str | None:
    """Queue the one owner finding for a product reading that overrides a different user-set plan."""
    to = st["plan"].get("name") or st["plan"].get("tier")
    price = " ($%g a month)" % st["price"]["monthly_usd"] if _num(st["price"].get("monthly_usd")) else ""
    title = "Plan read from Claude Code is %s, not the user-set %s" % (to, ov.get("name"))
    body = ("Claude Code's sign-in status reports the plan as %s%s; the plan status file had %s, set by hand or "
            "imported. The product's reading now wins and the user-set value is shown as overridden. Drop it with "
            "`gnomonkit plan set --name ''`, or set the right name if the product is wrong." % (
                to, price, overridden_text(ov, now)))
    return _queue(title, body, now, home_dir, env)


def _queue(title: str, body: str, now: float, home_dir: str | None = None, env=None) -> str | None:
    """One owner ask in the owner outbox (the needs-owner path files it). Its name, or None."""
    d = outbox_dir(home_dir, env)
    argv = ["owner", "file", "--title", title, "--body", body, "--where", "phone", "--as", "plan-status"]
    try:
        os.makedirs(d, exist_ok=True)
        if len([n for n in os.listdir(d) if n.endswith(".json")]) >= OUTBOX_MAX:
            return None
        stamp = int(now * 1000)
        for seq in range(1000):
            name = "%d-%d-%03d.json" % (stamp, os.getpid(), seq)
            try:
                with open(os.path.join(d, name), "x", encoding="utf-8") as fh:
                    json.dump({"argv": argv, "folder": None}, fh)
            except FileExistsError:
                continue
            return name
    except OSError:
        return None
    return None


def commit(st: dict, now: float, home_dir: str | None = None, env=None, previous: dict | None = None) -> dict:
    """Write `st`; a plan change against `previous` (the file before) is recorded and queued once. Returns
    {"status", "finding": the change or None, "queued": outbox name or None}."""
    p = path(home_dir, env)
    if previous is None:
        raw = _load_json(p)
        previous = _merge(empty(), raw) if isinstance(raw, dict) and raw.get("v") == V else None
    ch = change(previous, st)
    queued = None
    if ch:
        st["last_change"] = {**ch, "at": iso(now)}
    ov = st["plan"].get("overridden") if st["plan"].get("source") == "product" else None
    sig = "%s|%s" % (ov.get("name"), st["plan"].get("tier")) if isinstance(ov, dict) else None
    told = (previous if isinstance(previous, dict) else st).get("override_noted")
    new_override = sig is not None and sig != told
    st["override_noted"] = sig
    st["written_at"] = iso(now)
    _atomic_write(p, st)
    # after the write: a failed write queues nothing, so the next run cannot queue it twice. A new disagreement is
    # the one finding of its pass (it names the plan change too); a plain change is one otherwise.
    if new_override:
        queued = queue_override(ov, st, now, home_dir, env)
        if queued is None:      # not queued (outbox full or unwritable): forget it was told, so a later pass tries
            st["override_noted"] = told
            try:
                _atomic_write(p, st)
            except OSError:
                pass
    elif ch:
        queued = queue_finding(ch, now, home_dir, env)
    return {"status": st, "finding": ch, "override": ov if new_override else None, "queued": queued}


class NewerFormat(RuntimeError):
    """The status file was written by a newer Gnomonkit (a format above V): read as unknown, never written over."""


def _start(now: float, home_dir, env) -> tuple:
    """(working copy, previous file or None): the file, else an empty shape with the old file imported. Raises
    NewerFormat for a file of a newer format, so a downgrade never replaces it."""
    raw = _load_json(path(home_dir, env))
    if isinstance(raw, dict) and isinstance(raw.get("v"), int) and not isinstance(raw.get("v"), bool) \
            and raw["v"] > V:
        raise NewerFormat("the plan status file has format %d, newer than this Gnomonkit's %d: update Gnomonkit; "
                          "the file is left as it is" % (raw["v"], V))
    if isinstance(raw, dict) and raw.get("v") == V:
        prev = _merge(empty(), raw)
        return _merge(empty(), raw), prev
    st = empty()
    import_old(st, now, home_dir, env)
    return st, None


def refresh(now: float | None = None, home_dir: str | None = None, env=None, windows=None, login=None,
            judge: dict | None = None, ask: bool = True) -> dict:
    """Read what can be read, derive the rest, write the file. `windows` / `login` are the readings (injected by
    tests); by default the meter file and the sign-in watch (its last pass; with `ask`, Claude Code is asked when
    there is none). Never raises for a missing input."""
    now = time.time() if now is None else now
    st, prev = _start(now, home_dir, env)
    if windows is None:
        windows = read_windows(now, home_dir=home_dir, env=env)
    if login is None:
        login = read_sign_in(now, ask=ask)
    apply_reads(st, now, windows, login, judge)
    prev = _take_newer_user(st, home_dir, env) or prev
    derive(st, now, home_dir, env)
    follow_history(st, now)
    st["refreshed_at"] = iso(now)
    return commit(st, now, home_dir, env, prev)


def _take_newer_user(st: dict, home_dir, env) -> dict | None:
    """Just before a refresh writes: the user block and history as the file holds them now, when a `plan set`
    changed them since this refresh read the file. There is no lock: this narrows the lost-update window to the
    write itself, and two refreshes overlapping exactly may still queue one finding twice (rare: a refresh starts
    no process and takes milliseconds). Returns the file as it is now when it took it (the change a `plan set` made
    is that set's finding, already queued: the refresh compares against the newer file), else None."""
    raw = _load_json(path(home_dir, env))
    if not (isinstance(raw, dict) and raw.get("v") == V and isinstance(raw.get("user"), dict)):
        return None
    if raw["user"].get("set_at") == st["user"].get("set_at"):
        return None
    st["user"] = {**st["user"], **raw["user"]}
    if isinstance(raw.get("history"), list):
        st["history"] = [r for r in raw["history"] if isinstance(r, dict)]
    return _merge(empty(), raw)


def follow_history(st: dict, now: float) -> None:
    """Keep the plan history (what the effectiveness report prices plan dollars by) in step with a plan read from
    the product: when its name or known price differs from the row in effect this month, this month's row becomes
    it. A plan with no known price adds nothing."""
    if st["plan"].get("source") != "product" or not _num(st["price"].get("monthly_usd")):
        return
    month = time.strftime("%Y-%m", time.gmtime(now))
    rows = schedule_rows(st.get("history"))
    cur = in_effect(rows, month)
    name, price = str(st["plan"].get("name") or ""), float(st["price"]["monthly_usd"])
    if cur is not None and same_plan(cur["plan"], name) and cur["monthly_usd"] == price:
        return
    rows = [r for r in rows if r["from"] != month] + [{"from": month, "plan": name, "monthly_usd": price}]
    st["history"] = sorted(rows, key=lambda r: r["from"])


def due(now: float | None = None, home_dir: str | None = None, env=None) -> bool:
    now = time.time() if now is None else now
    raw = _load_json(path(home_dir, env))
    t = epoch(raw.get("refreshed_at")) if isinstance(raw, dict) else None
    return t is None or now - t >= REFRESH_EVERY_S


def refresh_if_due(now: float | None = None, home_dir: str | None = None, env=None,
                   judge: dict | None = None) -> dict | None:
    """refresh() once a day (the health check calls this every pass); None when not due, {"error": why} when it
    failed (the health view shows it). It starts no process: the sign-in end and the plan come from the sign-in
    watch's last pass, which the orchestrator's poll keeps."""
    e = os.environ if env is None else env
    if (e.get("GNOMONKIT_PLAN_REFRESH") or "").strip().lower() in ("off", "0", "false", "no"):
        return None
    try:
        return refresh(now, home_dir, env, judge=judge, ask=False) if due(now, home_dir, env) else None
    except Exception as e:  # noqa: BLE001 - the daily pass never fails its caller, and says why
        return {"error": error_text(e)}


def error_text(e: BaseException) -> str:
    """Why a refresh failed, with no file path and no file data: the board may show it. An OS error gives its class
    and reason only; a newer-format file its fixed message; anything else its class."""
    if isinstance(e, NewerFormat):
        return str(e)[:300]
    if isinstance(e, OSError):
        return "%s: %s" % (e.__class__.__name__, (e.strerror or "the file could not be read or written")[:120])
    return "%s while reading or writing the plan status file" % e.__class__.__name__


def set_user(now: float | None = None, home_dir: str | None = None, env=None, **values) -> dict:
    """Set what the user knows (name, monthly_usd, bill_day, credit_usd; a value of "" clears it), add a history
    entry for this month when the name or price changed, derive and write. Returns commit()'s answer."""
    now = time.time() if now is None else now
    st, prev = _start(now, home_dir, env)
    u = st["user"]
    before = (u.get("name"), u.get("monthly_usd"))
    for k in ("name", "monthly_usd", "bill_day", "credit_usd"):
        if k in values and values[k] is not None:
            u[k] = None if values[k] == "" else values[k]
    if u.get("name") != before[0]:
        u["name_set_at"] = iso(now)
        if values.get("monthly_usd") is None and before[0] and u.get("name") and not same_plan(before[0], u["name"]):
            u["monthly_usd"] = None     # the old price was another plan's: the table's price for this one
    if (u.get("name"), u.get("monthly_usd")) != before:
        month = time.strftime("%Y-%m", time.gmtime(now))
        price = u.get("monthly_usd")
        if not _num(price):
            row = PLANS.get(plan_key(u.get("name")) or "")
            price = row["monthly_usd"] if row else None
        hist = [r for r in schedule_rows(st.get("history")) if r["from"] != month]
        if _num(price):
            hist.append({"from": month, "plan": str(u.get("name") or ""), "monthly_usd": float(price)})
        st["history"] = sorted(hist, key=lambda r: r["from"])
    u["set_at"] = iso(now)
    derive(st, now, home_dir, env)
    return commit(st, now, home_dir, env, prev)


# ---- plain words ------------------------------------------------------------------------------------------------
def age(as_of, now: float | None = None) -> str:
    t = epoch(as_of)
    if t is None:
        return ""
    s = max(0.0, (time.time() if now is None else now) - t)
    if s < 3600:
        return "%d min old" % (s // 60)
    if s < 2 * 86400:
        return "%.0f h old" % (s / 3600)
    return "%.0f days old" % (s / 86400)


def _tag(g: dict, now) -> str:
    src = g.get("source") or "unknown"
    a = age(g.get("as_of"), now)
    return "[%s%s]" % (src, ", " + a if a else "")


def lines(st: dict, now: float | None = None) -> list:
    """`gnomonkit plan status` in plain words, one line per value with where it came from and how old it is."""
    now = time.time() if now is None else now
    out = []
    p, pr, cr = st["plan"], st["price"], st["api_credit"]
    tier = " (tier %s)" % p["tier"] if p.get("tier") and p.get("source") == "product" else ""
    out.append("Plan: %s%s %s" % (p.get("name") or "unknown", tier, _tag(p, now)))
    if isinstance(p.get("overridden"), dict) and p.get("source") == "product":
        out.append("Plan read from Claude Code overrides the user-set %s; clear it with `gnomonkit plan set --name ''`"
                   % overridden_text(p["overridden"], now))
    out.append("Price: %s %s" % ("$%g a month" % pr["monthly_usd"] if _num(pr.get("monthly_usd")) else "unknown",
                                 _tag(pr, now)))
    if cr.get("included") is True:
        amt = "$%g a cycle" % cr["monthly_usd"] if _num(cr.get("monthly_usd")) else "amount unknown"
        out.append("API credit included: yes, %s %s" % (amt, _tag(cr, now)))
    elif cr.get("included") is False:
        out.append("API credit included: no %s" % _tag(cr, now))
    else:
        out.append("API credit included: unknown %s" % _tag(cr, now))
    for g, label in (("session_window", "Session window"), ("weekly_window", "Weekly window")):
        w = st[g]
        gone = epoch(w.get("resets_at"))
        if _num(w.get("used_pct")) and gone is not None and gone <= now:
            out.append("%s: reset at %s, after the last reading (%g%% used then): stale until the next refresh %s" % (
                label, w["resets_at"], w["used_pct"], _tag(w, now)))
        elif _num(w.get("used_pct")):
            out.append("%s: %g%% used, resets %s%s %s" % (label, w["used_pct"], w.get("resets_at") or "unknown",
                                                          " (untrusted: %s)" % w["untrusted"] if w.get("untrusted") else "",
                                                          _tag(w, now)))
        else:
            out.append("%s: unknown %s" % (label, _tag(w, now)))
    s = st["sign_in"]
    if s.get("ends_at") or s.get("earliest"):
        out.append("Sign-in ends: %s (earliest %s) %s" % (s.get("ends_at") or "unknown", s.get("earliest") or "unknown",
                                                        _tag(s, now)))
    else:
        out.append("Sign-in ends: unknown%s %s" % (" (%s)" % s["note"] if s.get("note") else "", _tag(s, now)))
    b, c = st["bill"], st["cycle"]
    out.append("Bill day: %s %s" % (b.get("day") or "unknown", _tag(b, now)))
    out.append("Next bill date: %s (cycle from %s) %s" % (c.get("next_bill_date") or "unknown", c.get("start") or "unknown",
                                                         _tag(c, now)))
    e = st["credit_estimate"]
    if _num(e.get("remaining_usd")):
        out.append("API credit left (estimate): $%.2f of $%g; judge spent $%.4f in %d call(s) %s" % (
            e["remaining_usd"], cr["monthly_usd"], e["used_usd"], e.get("calls") or 0, _tag(e, now)))
    else:
        out.append("API credit left (estimate): unknown%s %s" % (" (%s)" % e["note"] if e.get("note") else "",
                                                                 _tag(e, now)))
    j = st["judge"]
    if j.get("route"):
        out.append("Judge route: %s%s%s: %s %s" % (j["route"], " (%s)" % j["model"] if j.get("model") else "",
                                                   "" if j.get("active") else ", not in use", j.get("why") or "",
                                                   _tag(j, now)))
    else:
        out.append("Judge route: unknown (the interjector's health check records it) %s" % _tag(j, now))
    if st.get("last_change"):
        lc = st["last_change"]
        out.append("Last plan change: %s -> %s at %s" % (lc.get("from"), lc.get("to"), lc.get("at")))
    out.append("Tables: plans checked %s, prices checked %s" % (PLANS_CHECKED_ON, PRICES_CHECKED_ON))
    return out


def view(st: dict | None = None, now: float | None = None, home_dir: str | None = None, env=None,
         error: str | None = None) -> dict:
    """What the board shows: each group's value with its source and age, and the plain lines. The judge's token
    counts stay in the file and the journal: the board's data carries no field named for tokens (a board test
    keeps any credential-like name off it)."""
    now = time.time() if now is None else now
    st = read(home_dir, env, now) if st is None else st
    groups = {g: {k: v for k, v in {**st[g], "age": age(st[g].get("as_of"), now)}.items() if "token" not in k}
              for g in GROUPS}
    for g in ("session_window", "weekly_window"):
        gone = epoch(groups[g].get("resets_at"))
        groups[g]["stale"] = gone is not None and gone <= now      # its reset passed after the reading
    out = lines(st, now)
    if error:
        out.append("Daily refresh failed: %s" % error)
    return {"written_at": st.get("written_at"), "groups": groups, "last_change": st.get("last_change"),
            "refresh_error": error or None, "lines": out}


# ---- the secretary's side: the raw file and the judge's call counter -----------------------------------------------
def read_status(p: Path | None = None) -> dict:
    """The plan status file as a dict, {} when missing or unreadable. Never raises."""
    try:
        data = json.loads((p or status_path()).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def api_credit_included(status: dict | None = None):
    """True, False or None (not known) from the status file's api_credit.included."""
    status = read_status() if status is None else status
    credit = status.get(API_CREDIT) if isinstance(status, dict) else None
    v = credit.get(CREDIT_INCLUDED) if isinstance(credit, dict) else None
    return v if isinstance(v, bool) else None


def plan_name(status: dict | None = None):
    status = read_status() if status is None else status
    plan = status.get(PLAN) if isinstance(status, dict) else None
    v = plan.get(PLAN_NAME) if isinstance(plan, dict) else None
    return v if isinstance(v, str) and v.strip() else None


def today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def read_usage(path: Path | None = None, strict: bool = False) -> dict:
    """The counter as {"format", "days"}; a missing file is an empty counter. A file that exists but cannot be read
    or parsed is an empty counter too, unless `strict`: then it raises ValueError, so a day cap is never reset by a
    broken counter (the secretary treats that as the cap reached and tells)."""
    empty = {"format": FORMAT, "days": {}}
    try:
        data = json.loads((path or usage_path()).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    except (OSError, ValueError):
        if strict:
            raise ValueError("the judge's call counter cannot be read") from None
        return empty
    days = data.get("days") if isinstance(data, dict) else None
    if not isinstance(days, dict):
        if strict:
            raise ValueError("the judge's call counter cannot be read")
        return empty
    return {"format": FORMAT, "days": days}


def add_usage(route: str, model: str, purpose: str = "watch", input_tokens=None, output_tokens=None,
              now: float | None = None, path: Path | None = None, calls: int = 1) -> bool:
    """Count one judged call (`calls` 1), add tokens to a call already counted (0) or take back a counted call that
    never went out (-1). True when written. Never raises. A counter that exists but cannot be read is left as it is
    and False is returned: rewriting it would reset the day's count."""
    p = path or usage_path()
    day = today(now)
    try:
        data = read_usage(p, strict=True)
        days = data["days"]
        row = days.setdefault(day, {}).setdefault(f"{route}|{model}|{purpose}", {
            "route": str(route), "model": str(model), "purpose": str(purpose),
            "calls": 0, "input_tokens": 0, "output_tokens": 0})
        if not isinstance(row, dict):
            return False
        row["calls"] = max(0, _int(row.get("calls")) + int(calls))
        row["input_tokens"] = _int(row.get("input_tokens")) + _int(input_tokens)
        row["output_tokens"] = _int(row.get("output_tokens")) + _int(output_tokens)
        for old in sorted(days)[:-KEEP_DAYS]:
            days.pop(old, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def day_calls(purpose: str = "watch", now: float | None = None, path: Path | None = None,
              strict: bool = False) -> int:
    """The calls counted today for `purpose`, over every route and model. `strict`: a counter that exists but
    cannot be read raises ValueError instead of reading as 0."""
    rows = read_usage(path, strict=strict)["days"].get(today(now), {})
    if not isinstance(rows, dict):
        if strict:
            raise ValueError("the judge's call counter cannot be read")
        rows = {}
    return sum(_int(r.get("calls")) for r in rows.values() if isinstance(r, dict) and r.get("purpose") == purpose)
