"""Reserved hosted-CI shares: each project's monthly share of the paid hosted CI minutes, its use, and its state.

WHY. Hosted CI minutes (GitHub-hosted runners) come from one allowance per billing account. Without a limit per
project, one project's runs can use the whole month's allowance, and every other project is left with nothing
(or with a bill). So each project that may use hosted runners gets a reserved monthly share, no session spends
past its own project's share, and the projects without a share draw only on what the shares leave of the total.

THE SETTINGS, in the personal profile's [delivery] table (`gnomonkit profile set ...` in a terminal):
  hosted_ci_account      the account the minutes are billed to: a user name, or `org:<name>` for an organization.
  hosted_ci_shares       the reserved shares, as a list of `<repository name>=<minutes>` (minutes a month).
  hosted_minutes_budget  the account's monthly hosted minutes; what the shares leave of it is the pool every
                         repository of the account without a share draws on together (another owner's
                         repository, or one whose owner can't be told, is not in it). An empty pool refuses only
                         once some use is recorded in it. Unset: those projects are not limited here.
  hosted_ci_warn_pct     the share used (percent, default 80) from which a project is "near" it.
With no shares set, nothing here is on.

WHERE THE USE COMES FROM. The billing usage report of the account (`GET /users/<name>/settings/billing/usage`, or
`/organizations/<name>/...`, read with `gh api`), for the current month: its Actions line items, each with a
repository and a SKU. Minutes count as the hosted allowance counts them: Linux x1, Windows x2, macOS x10 (any other
SKU x1). The report is kept in ~/.gnomonkit/ci-usage.json and read again when it is older than REFRESH_S. The
report needs a token that may read the account's billing; when it can't be read, the state is "unknown".

STATES. off (no shares, or none applies), unknown (no usable report), ok, near (at or past the warning share),
over (the share is used up). The CI-runner guard (ci_guard.py) refuses a new hosted run in a project that is
over; the health check shows each project's use against its share and warns at near. The account's own
spending limit (set on the billing site) is the hard stop behind all of this: when the report can't be read,
nothing is refused here. A report whose last good read is older than STALE_S is stale: use only grows within a
month, so what it shows over stays over, and every other row is unknown (the health check alerts). A report from
another month is never used.

Two byte-identical copies ship, in plugins/core/hooks/ (the guard, `gnomonkit ci usage`) and plugins/interjector/
hooks/ (the health check and the board); a test fails when they differ. Standard library only, no work at
import time, and nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

import gk_grants as G

CACHE_NAME = "ci-usage.json"
REFRESH_S = 30 * 60              # a report older than this is read again before a decision
RETRY_S = 10 * 60                # after a failed read, the next try waits this long
STALE_S = 6 * 3600               # a last good read older than this is stale: only what was over stays over
FETCH_TIMEOUT_S = 20            # a read from the health check or `gnomonkit ci usage`
GUARD_TIMEOUT_S = 6             # a read from inside the guard, tried once: the hooks share one 30 s limit
DEFAULT_WARN_PCT = 80
WEIGHTS = (("macos", 10), ("windows", 2), ("linux", 1))
OFF, UNKNOWN, OK, NEAR, OVER = "off", "unknown", "ok", "near", "over"
POOL = "(projects without a share)"


# ---- settings ------------------------------------------------------------------------------------------------
def _delivery() -> dict:
    try:
        with open(G._personal_profile(), encoding="utf-8-sig") as fh:
            data = G.parse_toml(fh.read())
    except Exception:  # noqa: BLE001 - no profile: nothing is set
        return {}
    t = data.get("delivery") if isinstance(data, dict) else None
    return t if isinstance(t, dict) else {}


def _int(v, default=None):
    try:
        n = int(float(str(v).strip()))
    except (TypeError, ValueError, OverflowError):
        return default
    return n if n >= 0 else default


def repo_key(name) -> str:
    """A repository or project as the shares name it: its last path part, lower case."""
    return re.split(r"[\\/]", str(name or "").strip().strip("\"'").rstrip("\\/"))[-1].lower()


def parse_shares(raw) -> dict:
    """{repo key: minutes} from a list (or a comma/semicolon separated text) of `name=minutes`; bad items are
    dropped."""
    items = raw if isinstance(raw, list) else re.split(r"[;,\n]", raw) if isinstance(raw, str) else []
    out = {}
    for it in items:
        name, sep, mins = str(it).partition("=")
        n = _int(mins)
        if sep and repo_key(name) and n is not None:
            out[repo_key(name)] = n
    return out


def settings(table: dict | None = None) -> dict:
    t = _delivery() if table is None else table
    acct = str(t.get("hosted_ci_account") or "").strip()
    org = acct.lower().startswith("org:")
    pct = _int(t.get("hosted_ci_warn_pct"), DEFAULT_WARN_PCT)
    return {"account": acct[4:].strip() if org else acct, "org": org,
            "shares": parse_shares(t.get("hosted_ci_shares")),
            "total": _int(t.get("hosted_minutes_budget")),
            "warn_pct": pct if pct and pct <= 100 else DEFAULT_WARN_PCT}


# ---- the usage report ----------------------------------------------------------------------------------------
def cache_path() -> str:
    return os.path.join(G.gnomonkit_home(), CACHE_NAME)


def load_cache() -> dict:
    try:
        with open(cache_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_cache(data: dict) -> None:
    path = cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        pass


def weight(sku) -> int:
    s = str(sku or "").lower()
    for word, w in WEIGHTS:
        if word in s:
            return w
    return 1


def summarise(report: dict) -> dict:
    """{repo key: {minutes, raw, gross}} from a billing usage report: the Actions items counted in minutes."""
    out: dict = {}
    for it in (report or {}).get("usageItems") or []:
        if not isinstance(it, dict):
            continue
        if str(it.get("product") or "").lower() != "actions" or str(it.get("unitType") or "").lower() != "minutes":
            continue
        try:
            q = float(it.get("quantity") or 0)
            gross = float(it.get("grossAmount") or 0)
        except (TypeError, ValueError):
            continue
        row = out.setdefault(repo_key(it.get("repositoryName")) or "", {"minutes": 0.0, "raw": 0.0, "gross": 0.0})
        row["minutes"] += q * weight(it.get("sku"))
        row["raw"] += q
        row["gross"] += gross
    for row in out.values():
        for k in row:
            row[k] = round(row[k], 2)
    return out


def endpoint(cfg: dict, year: int, month: int) -> str:
    kind = "organizations" if cfg.get("org") else "users"
    return "/%s/%s/settings/billing/usage?year=%d&month=%d" % (kind, cfg["account"], year, month)


def _gh(argv: list, runner=None, timeout: float = FETCH_TIMEOUT_S):
    cmd = ["gh", *argv]
    kw = dict(capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
              timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if runner is not None:
        return runner(cmd, **kw)
    try:
        import gk_ghpace as GP              # every session shares one GitHub login: take a turn
        return GP.run(cmd, max_wait=timeout, attempts=1 if timeout <= GUARD_TIMEOUT_S else GP.ATTEMPTS, **kw)
    except ImportError:
        return subprocess.run(cmd, **kw)


def month_of(now: float) -> tuple:
    t = time.gmtime(now)                     # billing months run in UTC
    return t.tm_year, t.tm_mon


def refresh(cfg: dict | None = None, now: float | None = None, force: bool = False, runner=None,
            timeout: float = FETCH_TIMEOUT_S) -> dict:
    """The kept report, read again from the account when it is older than REFRESH_S, from another month, or
    `force`; a failed read keeps what was there, records the error and waits RETRY_S before the next try."""
    cfg = settings() if cfg is None else cfg
    now = time.time() if now is None else now
    cache = load_cache()
    if not cfg["account"]:
        return cache
    year, month = month_of(now)
    same = cache.get("account") == cfg["account"] and cache.get("month") == "%04d-%02d" % (year, month)
    fresh = same and now - float(cache.get("fetched") or 0) < REFRESH_S
    tried = same and now - float(cache.get("tried") or 0) < RETRY_S and cache.get("error")
    if not force and (fresh or tried):
        return cache
    error, items = "", None
    try:
        r = _gh(["api", "-H", "Accept: application/vnd.github+json", endpoint(cfg, year, month)], runner, timeout)
        if r.returncode != 0:
            error = " ".join(str(r.stderr or r.stdout or "gh api failed").split())[:200]
        else:
            items = summarise(json.loads(r.stdout or "{}"))
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        error = "the usage report could not be read (%s)" % type(e).__name__
    out = dict(cache) if same else {}
    out.update(account=cfg["account"], month="%04d-%02d" % (year, month), tried=now, error=error)
    if items is not None:
        out.update(fetched=now, repos=items)
    _save_cache(out)
    return out


# ---- the shares against the use --------------------------------------------------------------------------------
def _state(used: float, share, warn_pct: int) -> str:
    if share is None:
        return OFF
    if used >= share:
        return OVER
    return NEAR if share and used * 100 >= share * warn_pct else OK


def report(cfg: dict | None = None, cache: dict | None = None, now: float | None = None) -> dict:
    """Each project with a share, and the pool, against this month's use: {on, state, month, fetched, error,
    rows: [{project, share, used, gross, pct, state}], pool: {...} or None}."""
    cfg = settings() if cfg is None else cfg
    cache = load_cache() if cache is None else cache
    now = time.time() if now is None else now
    year, month = month_of(now)
    out = {"on": bool(cfg["shares"]), "account": cfg["account"], "month": "%04d-%02d" % (year, month),
           "fetched": cache.get("fetched"), "error": cache.get("error") or "", "rows": [], "pool": None,
           "warn_pct": cfg["warn_pct"], "total": cfg["total"]}
    if not out["on"]:
        out["state"] = OFF
        return out
    # A report from another month never counts (a new month starts every share afresh). Within the month, use
    # only grows, so a stale report (its last good read older than STALE_S) still proves "over", but no longer
    # proves "ok" or "near": those rows become unknown, which refuses nothing, and the health check says so.
    usable = (cfg["account"] and cache.get("account") == cfg["account"] and cache.get("month") == out["month"]
              and isinstance(cache.get("repos"), dict))
    try:
        age = now - float(cache.get("fetched") or 0)
    except (TypeError, ValueError):
        age = now
    out["stale"] = bool(usable) and age > STALE_S
    if not usable:
        out["state"] = UNKNOWN
        out["error"] = out["error"] or ("no billing account set (delivery.hosted_ci_account)" if not cfg["account"]
                                        else "no usage report for this month yet")
        out["rows"] = [{"project": k, "share": v, "used": None, "gross": None, "pct": None, "state": UNKNOWN}
                       for k, v in sorted(cfg["shares"].items())]
        return out
    repos = cache["repos"]

    def judged(state):
        return state if not out["stale"] or state in (OVER, OFF) else UNKNOWN
    for k, share in sorted(cfg["shares"].items()):
        r = repos.get(k) or {}
        used = float(r.get("minutes") or 0)
        out["rows"].append({"project": k, "share": share, "used": round(used, 2), "gross": r.get("gross", 0.0),
                            "pct": round(used * 100 / share) if share else None,
                            "state": judged(_state(used, share, cfg["warn_pct"]))})
    rest = {k: v for k, v in repos.items() if k not in cfg["shares"]}
    used = round(sum(float(v.get("minutes") or 0) for v in rest.values()), 2)
    share = max(0, cfg["total"] - sum(cfg["shares"].values())) if cfg["total"] is not None else None
    # A pool the shares leave empty refuses only once some use is recorded in it: shares that add up to the total
    # are a natural setup, and the first run of a project without a share is let through until the report shows
    # what it used (at most one report period of runs).
    state = OK if share == 0 and not used else _state(used, share, cfg["warn_pct"])
    out["pool"] = {"project": POOL, "share": share, "used": used,
                   "gross": round(sum(float(v.get("gross") or 0) for v in rest.values()), 2),
                   "pct": round(used * 100 / share) if share else None, "state": judged(state),
                   "repos": sorted(k or "(no repository)" for k in rest)}
    out["state"] = OK
    return out


def owner_of(project) -> str:
    """The owner part of exactly `owner/name` (lower case), or '' for a bare name or a folder."""
    m = re.fullmatch(r"([A-Za-z0-9_.-]+)/[A-Za-z0-9_.-]+", str(project or "").strip().strip("\"'"))
    return m.group(1).lower() if m else ""


def check(project, cfg: dict | None = None, now: float | None = None, fetch: bool = True, runner=None,
          timeout: float = GUARD_TIMEOUT_S) -> dict:
    """The state of one project (`owner/name`, a bare repository name or a folder) for a new hosted run: {state,
    row, text}. Reads the report again first when it is due and `fetch`. A repository another owner holds bills
    its minutes to that owner, so it is off here; the pool holds only repositories the billing account is known
    to own, while a named share holds whenever the name matches and the owner can't be told."""
    cfg = settings() if cfg is None else cfg
    key = repo_key(project)
    if not cfg["shares"] or not key:
        return {"state": OFF, "row": None, "text": ""}
    owner = owner_of(project)
    if owner and cfg["account"] and owner != cfg["account"].lower():
        return {"state": OFF, "row": None, "text": ""}      # billed to another account
    if key not in cfg["shares"] and (cfg["total"] is None or not owner):
        return {"state": OFF, "row": None, "text": ""}      # no share, and no pool it is known to draw on
    cache = refresh(cfg, now, runner=runner, timeout=timeout) if fetch else load_cache()
    rep = report(cfg, cache, now)
    if rep["state"] == UNKNOWN:
        return {"state": UNKNOWN, "row": None, "text": rep["error"]}
    row = next((r for r in rep["rows"] if r["project"] == key), None) or rep["pool"]
    if row["state"] == UNKNOWN:
        return {"state": UNKNOWN, "row": row, "text": stale_text(rep)}
    return {"state": row["state"], "row": row, "text": row_text(row, rep["month"])}


def stale_text(rep: dict) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(rep["fetched"])) if rep.get("fetched") else "never"
    return "the usage report is stale (last good read %s%s)" % (
        when, "; " + rep["error"] if rep.get("error") else "")


def row_text(row: dict, month: str = "") -> str:
    if row.get("used") is None:
        return "%s: share %s minutes, use unknown" % (row["project"], row["share"])
    if row["share"] == 0 and row["project"] == POOL:
        return ("%s used %g hosted CI minutes, but the shares take the whole total (delivery.hosted_minutes_budget), "
                "so no pool is left for them (the first run was let through only because no use was recorded "
                "yet)" % (row["project"], row["used"]))
    share = "no limit" if row["share"] is None else "%s minutes" % row["share"]
    pct = "" if row.get("pct") is None else " (%d%%)" % row["pct"]
    return "%s used %g hosted CI minutes%s of its %s share%s" % (
        row["project"], row["used"], pct, share, " for " + month if month else "")


def lines(rep: dict) -> list:
    """The report as text lines (`gnomonkit ci usage`, the health check's status)."""
    if not rep.get("on"):
        return ["hosted CI shares: off (no delivery.hosted_ci_shares set)"]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(rep["fetched"])) if rep.get("fetched") else "never"
    out = ["hosted CI shares for %s, account %s, report read %s%s%s" % (
        rep["month"], rep.get("account") or "(not set)", when,
        " (stale: only shares already used up are enforced)" if rep.get("stale") else "",
        "; " + rep["error"] if rep.get("error") else "")]
    for r in rep["rows"] + ([rep["pool"]] if rep.get("pool") else []):
        out.append("  %-5s %s" % (r["state"], row_text(r)))
    return out
