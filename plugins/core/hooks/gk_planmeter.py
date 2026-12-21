"""The plan reading's writer: ~/.gnomonkit/plan-meter.json (GNOMONKIT_HOME moves it).

Claude Code tells a mod (`session.measure`, `$.session.usage().rateLimits`) and a status-line command
(`rate_limits`) how much of each plan limit window is used. Whichever of them sees a reading hands it to
record(), which merges it into the one file every reader uses (gk_usage.read_meter: `gnomonkit usage`, the
plan budget, the queue's plan ceiling, dispatch's limit-resume and usage-watch):

    {"v": 1, "at": <ms written>,
     "limits": [{"kind": "seven_day", "percentUsed": 41.5, "resetsAt": "2026-01-03T12:00:00.000Z", "at": <ms>}, ...]}

The rules (docs/specs/2026-10-29-usage-allocation-design.md, "The reading"): per kind, the newer reading
wins. Within one window (the same `resetsAt`, to the minute) a single lower reading does not lower the
percent, so a session reporting an older response can't undo what another session already saw. But a plan
change mid-window (a bigger plan) keeps the reset time and lowers the percent for good, so lower readings
that keep coming for DROP_CONFIRM_S, with none agreeing with the held percent in between, replace it. Each
limit also carries how far it can be trusted (trust()): readings that disagree, or a percent that has not
moved across hours of use, are untrusted, and every reader acts on an untrusted reading with no warning,
stop or hold. A reading whose window has already reset is dropped. Several sessions write at once, so a lock file serialises the read-merge-write
and the file is replaced atomically.

This file is shared: plugins/interjector/hooks/gk_planmeter.py must stay a byte-identical copy (the mod that
writes from `session.measure` lives in the interjector plugin, because Claude Code refuses a hooks module
from a plugin named `core`). Standard library only. record() never raises.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
import time

METER_V = 1
LOCK_WAIT_S = 2.0           # how long a writer waits for another one to finish
LOCK_STALE_S = 30.0         # a lock older than this was left by a writer that died; it is broken
TOL = 0.5                   # points: a reading this close to the held percent agrees with it
DROP_CONFIRM_S = 20 * 60    # lower readings for this long, none agreeing in between: the percent drops to them
DROP_MIN_READINGS = 3       # ... and at least this many of them
SUSPECT_GAP = 5.0           # points: readings this far under the held percent make it untrusted ...
                            # ... until DROP_CONFIRM_S has passed with none (sticky: one agreeing reading won't do)
ACTIVE_GAP_S = 60           # readings at least this far apart count as one more minute of use
FROZEN_S = 6 * 3600         # a 7-day percent unchanged across this long ...
FROZEN_ACTIVE = 180         # ... with at least this many minutes of readings (use) in it is frozen: untrusted
ECHO_JUMP = 10.0            # points: after a drop, a jump this big back up toward the old percent is stale
BOOK = ("since", "active", "lastActive", "confirmed", "lower", "upper", "disputed", "dropped")   # trust bookkeeping


def gnomonkit_home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def meter_path() -> str:
    return os.path.join(gnomonkit_home(), "plan-meter.json")


def _num(v) -> bool:
    """A finite number (JSON can carry Infinity and NaN; neither is a reading or a time)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def epoch(v) -> float | None:
    """Seconds since 1970 from an ISO 8601 time (a Z or an offset; fractions allowed) or a number (seconds,
    or milliseconds when it is that large)."""
    if _num(v):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.timestamp()


def iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def minute(t: float) -> float:
    return round(t / 60) * 60.0


def clean(limits, at_ms: float, now: float, keep: bool = False) -> dict:
    """{kind: limit} for each usable reading: a kind, a percent of 0 or more, a reset still ahead. `keep` (the
    file's own limits) keeps their trust bookkeeping (BOOK); an incoming reading never brings any."""
    out = {}
    for r in limits if isinstance(limits, list) else []:
        if not isinstance(r, dict) or not isinstance(r.get("kind"), str) or not r["kind"]:
            continue
        pct, resets = r.get("percentUsed"), epoch(r.get("resetsAt"))
        if not (_num(pct) and pct >= 0) or resets is None or resets <= now:
            continue
        at = r.get("at") if _num(r.get("at")) else at_ms
        out[r["kind"]] = {"kind": r["kind"], "percentUsed": round(float(pct), 1),
                          "resetsAt": iso(minute(resets)), "at": int(at)}
        if keep:
            out[r["kind"]].update({k: r[k] for k in BOOK if k in r})
    return out


def _fresh(n: dict, **extra) -> dict:
    """A limit whose percent starts now: its bookkeeping starts over."""
    out = {k: n[k] for k in ("kind", "percentUsed", "resetsAt", "at")}
    out.update(since=n["at"], active=0, lastActive=n["at"], confirmed=n["at"], **extra)
    return out


def _within(o: dict, n: dict) -> dict:
    """One window's held limit `o` and a reading `n` of the same window arriving. `o["at"]` stays the time a
    reading last agreed with (or raised) the held percent; lower readings are kept in `lower` beside it."""
    o = dict(o)
    for k, v in (("since", o["at"]), ("active", 0), ("lastActive", o["at"]), ("confirmed", o["at"])):
        if not _num(o.get(k)):
            o[k] = v
    held, pct, at = o["percentUsed"], n["percentUsed"], n["at"]
    if at - o["lastActive"] >= ACTIVE_GAP_S * 1000:          # use goes on, whatever the reading says
        o["active"], o["lastActive"] = int(o["active"]) + 1, at
    dropped = o.get("dropped") if isinstance(o.get("dropped"), dict) else None
    if dropped and _num(dropped.get("from")) and pct - held > ECHO_JUMP and pct <= dropped["from"] + TOL:
        # Most likely a session still showing the old plan's figure; held apart like a lower run, it is taken
        # only if such readings keep coming for DROP_CONFIRM_S with none agreeing with the held percent.
        run = _run(o.get("upper"), pct, at)
        if run["last"] - run["first"] >= DROP_CONFIRM_S * 1000 and run["n"] >= DROP_MIN_READINGS:
            return _fresh(dict(n, percentUsed=run["pct"], at=run["last"]), dropped=dropped)
        o["upper"] = run
        return o
    if pct >= held - TOL:                                     # agrees with the held percent, or is higher
        o.pop("upper", None)
        lower = o.pop("lower", None)
        if isinstance(lower, dict) and _num(lower.get("pct")) and _num(lower.get("last")):
            o["disputed"] = {"pct": lower["pct"], "at": lower["last"]}   # trust() keeps doubting a while
        o["confirmed"] = max(o["confirmed"], at)
        if pct > held:
            o.update(percentUsed=pct, since=max(at, o["at"]), active=0, lastActive=max(at, o["lastActive"]))
        if at >= o["at"]:
            o["resetsAt"] = n["resetsAt"]
        o["at"] = max(o["at"], at)
        return o
    if at <= o["confirmed"]:                                  # lower, but older than a reading that agreed
        return o
    run = _run(o.get("lower"), pct, at)
    if run["last"] - run["first"] >= DROP_CONFIRM_S * 1000 and run["n"] >= DROP_MIN_READINGS:   # a real change
        return _fresh(dict(n, percentUsed=run["pct"], at=run["last"]), dropped={"from": held, "at": run["last"]})
    o["lower"] = run
    return o


def _run(old, pct: float, at: float) -> dict:
    """A run of readings that disagree with the held percent, `pct` at `at` added: {"pct" (the newest),
    "first", "last", "n"}."""
    old = old if isinstance(old, dict) else {}
    first = min(old["first"], at) if _num(old.get("first")) else at
    last = max(old["last"], at) if _num(old.get("last")) else at
    count = (int(old["n"]) if _num(old.get("n")) else 1) + 1 if old else 1
    newest = pct if at >= last or not _num(old.get("pct")) else old["pct"]
    return {"pct": newest, "first": first, "last": last, "n": count}


def merge(old: dict, new: dict) -> dict:
    """The spec's rule, per kind: the newer reading wins; within one window a lower reading replaces the held
    percent only once lower readings have kept coming for DROP_CONFIRM_S with none agreeing (_within)."""
    out = dict(old)
    for kind, n in new.items():
        o = out.get(kind)
        if o is None:
            out[kind] = _fresh(n)
            continue
        same = minute(epoch(o["resetsAt"]) or 0) == minute(epoch(n["resetsAt"]) or 0)
        if same:
            out[kind] = _within(o, n)
        elif n["at"] >= o["at"]:
            out[kind] = _fresh(n)
    return out


def trust(limit: dict) -> str:
    """Why `limit` (a limit as the file holds it, with its bookkeeping) can't be trusted; "" when it can.

    - Readings say much less than the held percent and it can't yet tell which is right (a plan changed
      mid-window, or one session shows an old response); this holds until DROP_CONFIRM_S passes with no such
      reading, so one agreeing reading in between does not make it trusted again.
    - A 7-day percent has not moved across FROZEN_S with FROZEN_ACTIVE minutes of readings (use) in it: a live
      reading moves under that much use, so its source is stale. 0% and 100% are exempt."""
    if not isinstance(limit, dict) or not _num(limit.get("percentUsed")):
        return ""
    held = float(limit["percentUsed"])
    lower = limit.get("lower") if isinstance(limit.get("lower"), dict) else None
    disputed = limit.get("disputed") if isinstance(limit.get("disputed"), dict) else None
    if disputed and not (_num(disputed.get("at")) and _num(limit.get("at"))
                         and (limit["at"] - disputed["at"]) / 1000.0 < DROP_CONFIRM_S):
        disputed = None
    for d in (lower, disputed):
        if d and _num(d.get("pct")) and held - d["pct"] >= SUSPECT_GAP:
            return ("readings say %g%%, well under the %g%% it holds, and it can't yet tell which is right "
                    "(a plan change mid-window, or a session showing an old reading)" % (d["pct"], held))
    upper = limit.get("upper") if isinstance(limit.get("upper"), dict) else None
    if upper and _num(upper.get("pct")):
        return ("readings say %g%%, back near the figure from before its last drop, against the %g%% it holds; "
                "it can't yet tell whether they are old" % (upper["pct"], held))
    since, last, active = limit.get("since"), limit.get("lastActive"), limit.get("active")
    if limit.get("kind") == "seven_day" and 0 < held < 100 and _num(since) and _num(last) and _num(active) \
            and active >= FROZEN_ACTIVE and (last - since) / 1000.0 >= FROZEN_S:
        return ("it has stayed at %g%% for %.0f hours across %d minutes of use; a live reading moves under that "
                "much use, so its source looks stale" % (held, (last - since) / 3600000.0, int(active)))
    return ""


def load(path: str | None = None, now: float | None = None) -> dict:
    """{kind: limit} from the file, its expired windows dropped; {} for a missing or malformed file."""
    now = time.time() if now is None else now
    try:
        with open(path or meter_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict) or d.get("v") != METER_V:
        return {}
    at = d.get("at") if _num(d.get("at")) else 0
    return clean(d.get("limits"), at, now, keep=True)


def _lock(path: str) -> str | None:
    lock = path + ".lock"
    end = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            return lock
        except (FileExistsError, PermissionError):  # Windows: PermissionError while the old lock is being deleted
            try:
                if time.time() - os.path.getmtime(lock) > LOCK_STALE_S:
                    os.unlink(lock)
                    continue
            except OSError:
                pass
            if time.monotonic() >= end:
                return None
            time.sleep(0.05)
        except OSError:
            return None


def record(limits, at_ms: float | None = None, path: str | None = None, now: float | None = None) -> dict | None:
    """Merge a reading (a list of {kind, percentUsed, resetsAt}) into the file. Returns the limits written,
    or None when nothing usable came in or the file could not be written. Never raises."""
    try:
        return _record(limits, at_ms, path or meter_path(), time.time() if now is None else now)
    except Exception:  # noqa: BLE001 - a writer on every turn must never fail the session
        return None


def _record(limits, at_ms, path: str, now: float) -> dict | None:
    at_ms = now * 1000.0 if at_ms is None else at_ms
    new = clean(limits, at_ms, now)
    if not new:
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lock = _lock(path)
    if lock is None:
        return None
    try:
        old = load(path, now)
        merged = merge(old, new)
        if merged == old:
            return merged
        order = sorted(merged.values(), key=lambda r: (r["kind"] != "seven_day", r["kind"] != "five_hour", r["kind"]))
        text = json.dumps({"v": METER_V, "at": int(now * 1000), "limits": order}, indent=1) + "\n"
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
        return merged
    finally:
        try:
            os.unlink(lock)
        except OSError:
            pass


def from_status_line(payload) -> list:
    """A status-line payload's `rate_limits` as record()'s list ({kind, percentUsed, resetsAt})."""
    rl = payload.get("rate_limits") if isinstance(payload, dict) else None
    out = []
    for kind, r in (rl.items() if isinstance(rl, dict) else ()):
        if isinstance(r, dict):
            resets = epoch(r.get("resets_at"))
            out.append({"kind": kind, "percentUsed": r.get("used_percentage"),
                        "resetsAt": iso(resets) if resets is not None else None})
    return out


def main(argv=None) -> int:
    """`python gk_planmeter.py`: read {"rateLimits": [...], "at": ms} (a mod's `session.measure`) or a status
    line payload from stdin and record it. Prints nothing; exit 0 always, so a caller never fails on it."""
    try:
        data = json.loads(sys.stdin.read() or "null")
    except (OSError, ValueError):
        return 0
    if isinstance(data, dict) and isinstance(data.get("rateLimits"), list):
        record(data["rateLimits"], data.get("at") if _num(data.get("at")) else None)
    elif isinstance(data, dict) and "rate_limits" in data:
        record(from_status_line(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
