"""Usage estimates for open work items and milestones, learned from the cost ledger.

The method (docs/WORK-COST.md, "Estimates"), following the learned-corrections rules:

- One finished item is one vote: the ledger's closed items with a cost above zero.
- Reference class: finished items of the same repository and size; shrunk toward the same size in any
  repository; that shrunk toward everything. Each step mixes the narrower class's quantiles with the
  wider one's by n/(n+K): a class of a few items moves the estimate a little, a large one a lot. An item
  with no size uses its repository (shrunk toward everything) and is marked "no size".
- Fewer than MIN_N finished items in all: no number ("too few finished items to estimate").
- An estimate is a median and the middle half (p25 to p75) in USD, and the same three as percent of the
  weekly plan through limit_meter.usd_per_percent (source measured, carried or none; with none, USD only).
- A milestone's estimate is its open items' sum, resampled: each draw takes, for every item, one finished
  item's cost from its class (the narrow class with probability n/(n+K), else the wider one, the same
  mixing the quantiles use), and the quantiles are of the summed draws. A sum of medians with a fixed band
  would understate the spread.
- Calibration (check()): leave-one-out over the ledger: each finished item estimated from the others,
  then the median ratio error (actual over estimate, folded so 2x high and 2x low both read 2.0) and how
  often the actual cost fell inside p25 to p75 (about half, when the spread is honest).

Pure functions over ledger records; the caller reads the ledger and the rate.
"""
from __future__ import annotations

import json
import math
import os
import random
import sys

from . import _common as C

MIN_N = 5            # finished items needed before any number is given
K = 5                # the prior's weight, in items: a class of K items moves the estimate halfway
DRAWS = 2000
SEED = 442


def _quantile(xs: list, q: float) -> float:
    xs = sorted(xs)
    i = (len(xs) - 1) * q
    lo = int(i)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)


def finished(ledger: dict) -> list:
    """The ledger's finished items: closed, with a cost above zero."""
    return [r for r in ledger.values() if r.get("state") == "closed" and float(r.get("usd") or 0) > 0]


def _q3(xs: list) -> tuple:
    return (_quantile(xs, 0.25), _quantile(xs, 0.5), _quantile(xs, 0.75))


def classes(pool: list, repo: str, size: str | None) -> list:
    """[(name, costs)] narrowest first, ending with everything."""
    repo = (repo or "").lower()
    allc = [float(r["usd"]) for r in pool]
    if size:
        return [("same repository and size", [float(r["usd"]) for r in pool
                                              if (r.get("repo") or "").lower() == repo and r.get("size") == size]),
                ("same size", [float(r["usd"]) for r in pool if r.get("size") == size]),
                ("every finished item", allc)]
    return [("same repository, any size", [float(r["usd"]) for r in pool if (r.get("repo") or "").lower() == repo]),
            ("every finished item", allc)]


def _mix(cls: list) -> tuple:
    """(p25, median, p75), and the weights [(name, n, weight)], shrinking from the widest class inward."""
    name, costs = cls[-1]
    q = _q3(costs)
    used = [(name, len(costs), 1.0)]
    for name, costs in reversed(cls[:-1]):
        if not costs:
            continue
        w = len(costs) / (len(costs) + K)
        q = tuple(w * a + (1 - w) * b for a, b in zip(_q3(costs), q))
        used = [(name, len(costs), round(w, 3))] + used
    return q, used


def _pct(q: tuple, rate: dict):
    r = (rate or {}).get("usd_per_pct")
    if not r or r <= 0:
        return None
    return {"p25": q[0] / r, "median": q[1] / r, "p75": q[2] / r}


def estimate(pool: list, repo: str, size: str | None, rate: dict | None = None) -> dict:
    """One item's estimate. state: "measured" (a number), or "too few"."""
    out = {"size": size, "no_size": not size, "n_total": len(pool), "rate_source": (rate or {}).get("source", "none")}
    if len(pool) < MIN_N:
        return dict(out, state="too few", text="too few finished items to estimate (%d of %d needed)"
                    % (len(pool), MIN_N))
    cls = classes(pool, repo, size)
    q, used = _mix(cls)
    narrow = next((u for u in used if u[1]), used[-1])
    return dict(out, state="measured", usd={"p25": round(q[0], 4), "median": round(q[1], 4), "p75": round(q[2], 4)},
                pct=_round(_pct(q, rate)), n=narrow[1], reference_class=narrow[0],
                classes=[{"class": c, "n": n, "weight": w} for c, n, w in used])


def _round(d):
    return {k: round(v, 3) for k, v in d.items()} if d else None


def _sampler(pool: list, repo: str, size: str | None):
    """A draw function for one item: the shrinkage as a mixture over its classes."""
    cls = [(n, c) for n, c in classes(pool, repo, size) if c]

    def draw(rng):
        for name, costs in cls[:-1]:
            if rng.random() < len(costs) / (len(costs) + K):
                return rng.choice(costs)
        return rng.choice(cls[-1][1])
    return draw


def milestone(pool: list, items: list, rate: dict | None = None, draws: int = DRAWS) -> dict:
    """The sum of `items` ([{"repo", "size"}]) resampled. state measured, too few, or empty."""
    out = {"items": len(items), "method": "resampled sum: each of %d draws takes one finished item's cost from "
           "every open item's reference class (shrunk as the item estimates are)" % draws,
           "rate_source": (rate or {}).get("source", "none"), "n_total": len(pool),
           "no_size": sum(1 for i in items if not i.get("size"))}
    if not items:
        return dict(out, state="empty", usd={"p25": 0.0, "median": 0.0, "p75": 0.0}, pct=_pct((0, 0, 0), rate))
    if len(pool) < MIN_N:
        return dict(out, state="too few", text="too few finished items to estimate (%d of %d needed)"
                    % (len(pool), MIN_N))
    rng = random.Random(SEED)
    fns = [_sampler(pool, i.get("repo") or "", i.get("size")) for i in items]
    sums = [sum(f(rng) for f in fns) for _ in range(draws)]
    q = _q3(sums)
    return dict(out, state="measured", usd={"p25": round(q[0], 4), "median": round(q[1], 4), "p75": round(q[2], 4)},
                pct=_round(_pct(q, rate)))


# ---- calibration ---------------------------------------------------------------------------------------
def check(pool: list) -> dict:
    """Leave-one-out over the finished items. {"n", "median_ratio_error", "inside_middle_half", "rows"}."""
    rows = []
    for i, rec in enumerate(pool):
        rest = pool[:i] + pool[i + 1:]
        if len(rest) < MIN_N:
            continue
        e = estimate(rest, rec.get("repo") or "", rec.get("size"))
        actual = float(rec["usd"])
        u = e["usd"]
        ratio = actual / u["median"] if u["median"] > 0 else None
        rows.append({"ref": rec["ref"], "actual": round(actual, 4), "median": u["median"], "p25": u["p25"],
                     "p75": u["p75"], "ratio": None if ratio is None else round(ratio, 3),
                     "inside": u["p25"] <= actual <= u["p75"], "size": rec.get("size")})
    errs = [math.exp(abs(math.log(r["ratio"]))) for r in rows if r["ratio"]]
    return {"n": len(rows), "median_ratio_error": round(_quantile(errs, 0.5), 3) if errs else None,
            "inside_middle_half": round(sum(r["inside"] for r in rows) / len(rows), 3) if rows else None,
            "method": "leave-one-out: each finished item estimated from the others; ratio error is actual over "
                      "estimate folded so 2x high and 2x low both read 2.0", "rows": rows}


def check_cache_path() -> str:
    return os.path.join(C.gnomonkit_home(), "work", "estimate-check.json")


def calibration(ledger_path: str, pool: list) -> dict:
    """check() without its rows, cached against the ledger's size and time, so every view can show the error."""
    try:
        st = os.stat(ledger_path)
        stamp = [st.st_size, int(st.st_mtime)]
    except OSError:
        stamp = None
    path = check_cache_path()
    try:
        with open(path, encoding="utf-8") as fh:
            old = json.load(fh)
        if isinstance(old, dict) and old.get("stamp") == stamp and old.get("min_n") == MIN_N and old.get("k") == K:
            return old["calibration"]
    except (OSError, ValueError, KeyError):
        pass
    c = check(pool)
    c.pop("rows", None)
    try:
        C.atomic_write(path, json.dumps({"stamp": stamp, "min_n": MIN_N, "k": K, "calibration": c}) + "\n")
    except OSError:
        pass
    return c


def rate() -> dict:
    """limit_meter.usd_per_percent for the 7-day window (the one conversion; see that function)."""
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import limit_meter
    return limit_meter.usd_per_percent("seven_day")


def error_text(cal: dict) -> str:
    if not cal or not cal.get("n"):
        return "error not measured yet (too few finished items)"
    return "measured error: typically off by %.1fx; real cost inside the middle half %d%% of the time (%d items)" % (
        cal["median_ratio_error"] or 0, round((cal["inside_middle_half"] or 0) * 100), cal["n"])


def usd(v) -> str:
    v = float(v or 0)
    return "$%.2f" % v if v < 100 else "$%.0f" % v


def text(e: dict) -> str:
    """One line for an estimate."""
    if e.get("state") == "too few":
        return e["text"]
    if e.get("state") == "empty":
        return "nothing open"
    u, p = e["usd"], e.get("pct")
    s = "%s (%s to %s)" % (usd(u["median"]), usd(u["p25"]), usd(u["p75"]))
    if p:
        s += ", %.1f%% (%.1f to %.1f%%) of the week, rate %s" % (p["median"], p["p25"], p["p75"], e["rate_source"])
    else:
        s += ", no plan rate yet (USD only)"
    if "n" in e:
        s += "; %d in class %s" % (e["n"], e["reference_class"])
    if e.get("no_size") is True:
        s += "; no size"
    elif e.get("no_size"):
        s += "; %d without a size" % e["no_size"]
    return s
