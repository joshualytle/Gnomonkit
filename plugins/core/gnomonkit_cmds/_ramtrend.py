"""The memory watch's active monitor: what is growing, how fast, since when, and who owns it.

The watch's pass records one sample every `ram.history_minutes` into a rolling history (`ram/history.jsonl`):
commit charge, per-program private memory, kernel paged and non-paged pool, the remainder no process holds and,
when the pass is elevated, the pool's top tags. This module turns that history into growth rates over the last
hour, the last day and since start-up, names the steady climber (a program, a pool tag, the remainder) with its
owner where one can be resolved, and says when a climb is fast enough to alert on before the commit line is hit.

Everything here is pure except the three small readers at the end (`uptime`, `tag_owner_scan`, and the file
helpers in `ramwatch` it calls): each one only reads, and each says in plain words when it cannot.
"""
from __future__ import annotations

import os

GB = 1024 ** 3
MB = 1024 ** 2
HOUR = 3600.0
MIN_GROUP = 32 * MB          # a program group smaller than this is not kept in a sample
KEEP_GROUPS = 40
KEEP_TAGS = 25
REBOOT_SLACK = 120.0         # seconds the computed boot time may move before it counts as a restart
NOISE_FRAC = 0.05            # a dip under this fraction of a series' value (or NOISE_MIN) is not the end of a climb
NOISE_MIN = 64 * MB
MIN_RATE = 50 * MB           # bytes per hour below which nothing is called a climber
MIN_SPAN = {"hour": 20 * 60.0, "day": 3 * HOUR, "start": 20 * 60.0}   # least time a window must cover to be read
WINDOWS = (("hour", HOUR, "last hour"), ("day", 24 * HOUR, "last day"), ("start", None, "since start-up"))
KIND_WORD = {"group": "program", "tag": "pool tag", "remainder": "memory no process holds", "pool": "kernel pool"}


# ---- samples ---------------------------------------------------------------------------------------------------
def make_sample(now: float, r: dict, procs: list, pool, tags, uptime) -> dict:
    """One history line from the pass's readings. `pool` {"paged","nonpaged"} or None, `tags` the pool's top tags
    ([{"tag","paged","nonpaged"}]) or None, `uptime` seconds since the machine started or None."""
    from . import ram
    groups = {}
    for p in procs:
        n = ram.base_name(p.get("name"))
        groups[n] = groups.get(n, 0) + (int(p.get("private") or 0) or int(p.get("bytes") or 0))
    kept = sorted(((n, v) for n, v in groups.items() if v >= MIN_GROUP), key=lambda kv: -kv[1])[:KEEP_GROUPS]
    used = int(r.get("commit_used") or 0)
    held = sum(int(p.get("private") or 0) for p in procs)
    s = {"t": round(now, 1), "commit": used, "limit": int(r.get("commit_limit") or 0),
         "groups": dict(kept), "remainder": max(used - held, 0) if used and held else None,
         "pool": None, "tags": None, "uptime": None if uptime is None else round(float(uptime), 1),
         "boot": None if uptime is None else int(now - float(uptime))}
    if pool:
        s["pool"] = {"paged": int(pool.get("paged") or 0), "nonpaged": int(pool.get("nonpaged") or 0)}
    if tags:
        s["tags"] = {t["tag"]: int(t.get("paged") or 0) + int(t.get("nonpaged") or 0) for t in tags[:KEEP_TAGS]}
    return s


def restarted(prev: dict | None, cur: dict) -> bool:
    """True when `cur` was taken after the machine restarted since `prev` (the boot time moved, or the up-time
    counter went backwards). Without up-times nothing is called a restart."""
    if not prev or prev.get("boot") is None or cur.get("boot") is None:
        return False
    if abs(float(cur["boot"]) - float(prev["boot"])) > REBOOT_SLACK:
        return True
    return float(cur.get("uptime") or 0) + 60.0 < float(prev.get("uptime") or 0)


def since_start(samples: list) -> list:
    """The samples taken since the last restart: they are the baseline, so a leak's start can be seen."""
    run = []
    for s in samples:
        if run and restarted(run[-1], s):
            run = []
        run.append(s)
    return run


# ---- series ----------------------------------------------------------------------------------------------------
def series(samples: list) -> dict:
    """{(kind, name): [(t, bytes), ...]} for every program group, pool tag, the pools and the remainder."""
    out = {}

    def put(key, t, v):
        if v is not None:
            out.setdefault(key, []).append((float(t), float(v)))

    seen_groups = set()
    for s in samples:
        t = s["t"]
        seen_groups.update((s.get("groups") or {}).keys())   # a program that starts mid-history has no earlier 0s
        put(("remainder", "remainder"), t, s.get("remainder"))
        if s.get("pool"):
            put(("pool", "paged pool"), t, s["pool"].get("paged"))
            put(("pool", "non-paged pool"), t, s["pool"].get("nonpaged"))
        for name in seen_groups:      # a group missing from a sample was under MIN_GROUP: 0 is the honest value
            put(("group", name), t, (s.get("groups") or {}).get(name, 0))
        for tag, v in (s.get("tags") or {}).items():
            put(("tag", tag), t, v)
    return out


def climb(points: list) -> dict | None:
    """The current climb of one series: where it started (walking back while it did not fall by more than the
    noise), how much it grew, the rate in bytes per hour and whether the climb is steady (most steps up)."""
    if len(points) < 3:
        return None
    last_t, last_v = points[-1]
    i = len(points) - 1
    while i > 0:
        t0, v0 = points[i - 1]
        tol = max(NOISE_MIN, NOISE_FRAC * max(points[i][1], v0))
        if points[i][1] < v0 - tol:
            break
        i -= 1
    # the start is the last point still at the run's floor (within the noise of its lowest point): a flat stretch
    # before a leak is not part of the climb, so it neither dilutes the rate nor hides that the climb is steady
    run = points[i:]
    floor = min(v for _, v in run)
    lo = max(k for k, (_, v) in enumerate(run) if v <= floor + NOISE_MIN)
    run = run[lo:]
    if len(run) < 3:
        return None
    span = last_t - run[0][0]
    if span <= 0:
        return None
    steps = [b[1] - a[1] for a, b in zip(run, run[1:])]
    ups = sum(1 for d in steps if d > 0)
    return {"since": run[0][0], "from": run[0][1], "to": last_v, "delta": last_v - run[0][1],
            "rate": (last_v - run[0][1]) / (span / HOUR), "span": span, "steady": ups >= 0.7 * len(steps)}


def window_growth(points: list, now: float, length: float | None, key: str) -> dict | None:
    """Growth of one series over a window (`length` seconds back, None = all of it): first against last."""
    pts = [p for p in points if length is None or p[0] >= now - length]
    if len(pts) < 3:
        return None
    span = pts[-1][0] - pts[0][0]
    if span < MIN_SPAN[key]:
        return None
    delta = pts[-1][1] - pts[0][1]
    return {"delta": delta, "rate": delta / (span / HOUR), "span": span, "start": pts[0][0], "end": pts[-1][0]}


def analyse(samples: list, now: float, owners=None) -> dict:
    """The trend: for each window the series that grew, fastest first, and the suspect (the steady climber with
    the highest rate). `owners` maps a pool tag to the drivers that own it (or a callable doing that lookup)."""
    run = since_start(sorted(samples, key=lambda s: s["t"]))
    out = {"samples": len(run), "baseline": run[0]["t"] if run else None, "restarts": 0, "windows": {},
           "suspect": None, "now": run[-1] if run else None}
    out["restarts"] = sum(1 for a, b in zip(samples, samples[1:]) if restarted(a, b))
    if len(run) < 3:
        return out
    ser = series(run)
    for key, length, label in WINDOWS:
        rows = []
        for (kind, name), pts in ser.items():
            g = window_growth(pts, now, length, key)
            if g and g["rate"] >= MIN_RATE:
                rows.append(dict(g, kind=kind, name=name))
        rows.sort(key=lambda g: -g["rate"])
        out["windows"][key] = {"label": label, "growers": rows[:5]}
    best = None
    for (kind, name), pts in ser.items():
        c = climb(pts)
        if c and c["steady"] and c["rate"] >= MIN_RATE and (best is None or c["rate"] > best["rate"]):
            best = dict(c, kind=kind, name=name)
    if best:
        best["owner"] = owner_of(best["kind"], best["name"], owners)
        out["suspect"] = best
    return out


def owner_of(kind: str, name: str, owners=None) -> str:
    """Who owns a grower: the program for a group, the drivers that use the tag, or why that is not known."""
    if kind == "group":
        return "program %s" % name
    if kind == "tag":
        found = owners(name) if callable(owners) else (owners or {}).get(name)
        if found:
            found = [found] if isinstance(found, str) else list(found)
            return "driver %s" % ", ".join(found[:3])
        return "owner not resolved (needs the elevated task to scan drivers)"
    if kind == "remainder":
        return "no process: kernel, drivers or shared memory"
    return "the kernel"


# ---- words -----------------------------------------------------------------------------------------------------
def _rate(bph: float) -> str:
    return "%.1f GB/h" % (bph / GB) if abs(bph) >= GB / 2 else "%d MB/h" % round(bph / MB)


def _when(t: float, now: float) -> str:
    age = max(now - t, 0.0)
    if age < 90 * 60:
        return "%d min ago" % (age // 60)
    if age < 2 * 86400:
        return "%d h ago" % (age // 3600)
    return "%d days ago" % (age // 86400)


def _what(kind: str, name: str) -> str:
    return "%s %s" % (KIND_WORD.get(kind, kind), name) if kind in ("group", "tag") else KIND_WORD.get(kind, name)


def fastest_line(a: dict, now: float) -> str:
    """"growing fastest: <what>, <rate>, since <when>" (plus its owner), or "" when nothing climbs."""
    s = a.get("suspect")
    if not s:
        return ""
    return "growing fastest: %s, %s, since %s (%s)" % (_what(s["kind"], s["name"]), _rate(s["rate"]),
                                                       _when(s["since"], now), s["owner"])


def summary(a: dict, now: float) -> dict | None:
    """The small record the pass stores in pressure.json for status and the board."""
    s = a.get("suspect")
    if not s:
        return None
    return {"line": fastest_line(a, now), "kind": s["kind"], "name": s["name"], "rate": round(s["rate"]),
            "since": s["since"], "owner": s["owner"], "delta": round(s["delta"])}


def history_lines(a: dict, now: float, samples: list | None = None) -> list:
    """What `ramwatch history` prints: the baseline, the climber, then the fastest growers per window."""
    if not a.get("samples"):
        return ["no history yet: the watch records a sample every `ram.history_minutes` (`gnomonkit ramwatch "
                "tick` records one now)"]
    out = ["%d sample%s since start-up (first %s)%s" % (
        a["samples"], "" if a["samples"] == 1 else "s", _when(a["baseline"], now),
        "; %d restart%s in the history, the first samples after each are its baseline" % (
            a["restarts"], "" if a["restarts"] == 1 else "s") if a.get("restarts") else "")]
    cur = a.get("now") or {}
    if cur.get("commit"):
        line = "commit %.1f GB" % (cur["commit"] / GB)
        if cur.get("limit"):
            line += " of %.1f GB" % (cur["limit"] / GB)
        if cur.get("remainder") is not None:
            line += ", %.1f GB held by no process" % (cur["remainder"] / GB)
        if cur.get("pool"):
            line += ", kernel pool %.1f GB" % ((cur["pool"]["paged"] + cur["pool"]["nonpaged"]) / GB)
        out.append(line)
    fl = fastest_line(a, now)
    out.append(fl or "nothing is climbing steadily")
    for key, _, label in WINDOWS:
        w = (a.get("windows") or {}).get(key)
        if w is None:
            out.append("%s: not enough samples yet" % label)
        elif not w["growers"]:
            out.append("%s: nothing grew by more than %s" % (label, _rate(MIN_RATE)))
        else:
            out.append("%s: " % label + "; ".join("%s %s (+%.1f GB)" % (_what(g["kind"], g["name"]), _rate(g["rate"]),
                                                                       g["delta"] / GB) for g in w["growers"][:3]))
    return out


# ---- the alert -------------------------------------------------------------------------------------------------
def growth_alert(a: dict, cfg: dict, now: float) -> str:
    """Text for a growth alert when the climber is faster than `ram.growth_alert_gb_per_hour`, or has grown by
    more than `ram.growth_alert_share_pct` of the commit limit in the last hour; "" when neither holds."""
    s = a.get("suspect")
    if not s:
        return ""
    rate_cap = float(cfg.get("growth_gb_per_hour") or 0) * GB
    share_cap = float(cfg.get("growth_share_pct") or 0)
    limit = float((a.get("now") or {}).get("limit") or 0)
    why = []
    if rate_cap and s["rate"] >= rate_cap:
        why.append("%s is over the %s line" % (_rate(s["rate"]), _rate(rate_cap)))
    hour = next((g for g in ((a.get("windows") or {}).get("hour") or {}).get("growers", [])
                 if (g["kind"], g["name"]) == (s["kind"], s["name"])), None)
    if share_cap and limit and hour and 100.0 * hour["delta"] / limit >= share_cap:
        why.append("it took %.1f%% of the commit limit in the last hour (line %.1f%%)" % (
            100.0 * hour["delta"] / limit, share_cap))
    if not why:
        return ""
    return "Memory is climbing before the commit line: %s, %s, since %s (%s). %s." % (
        _what(s["kind"], s["name"]), _rate(s["rate"]), _when(s["since"], now), s["owner"],
        (lambda t: t[:1].upper() + t[1:])("; ".join(why)))


# ---- reading the machine (read-only) ---------------------------------------------------------------------------
def uptime() -> float | None:
    """Seconds since the machine started, or None when that cannot be read."""
    try:
        if os.name == "nt":
            import ctypes
            f = ctypes.windll.kernel32.GetTickCount64
            f.restype = ctypes.c_ulonglong
            return f() / 1000.0
        with open("/proc/uptime", encoding="ascii") as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError, AttributeError, IndexError):
        return None


SCAN_CHUNK = 1 << 20          # bytes read at a time from a driver file
SCAN_BUDGET = 15.0            # seconds of one pass spent scanning drivers
OWNER_RETRY = 6 * 3600.0      # an empty result is tried again after this long


def owner_scan_due(tag: str, owners: dict, tries: dict, now: float, retry: float = OWNER_RETRY) -> bool:
    """True when the drivers owning `tag` should be looked up now: never looked up, or looked up with an
    empty result more than `retry` seconds ago (a found owner is kept)."""
    if tag not in owners:
        return True
    if owners[tag]:
        return False
    return now - float(tries.get(tag) or 0) >= retry


def _file_holds(path: str, needle: bytes, read_chunk, chunk: int = SCAN_CHUNK) -> bool:
    """True when the file holds `needle`, read `chunk` bytes at a time so no file is held whole."""
    keep = len(needle) - 1
    tail = b""
    with open(path, "rb") as fh:
        while True:
            block = read_chunk(fh, chunk)
            if not block:
                return False
            if needle in tail + block:
                return True
            tail = (tail + block)[-keep:] if keep else b""


def tag_owner_scan_step(tag: str, drivers_dir: str | None = None, limit: int = 3, listdir=os.listdir,
                        start: int = 0, found: list | None = None, budget: float = SCAN_BUDGET,
                        clock=None, read_chunk=None, chunk: int = SCAN_CHUNK):
    """One bounded step of the driver scan: (found, next). `next` is the file position to resume from, or None
    when the scan finished (all files, or `limit` owners found). Stops after `budget` seconds."""
    import time
    clock = clock or time.monotonic
    read_chunk = read_chunk or (lambda fh, n: fh.read(n))
    folder = drivers_dir or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "drivers")
    needle = tag.encode("latin-1", "replace")[:4]
    found = list(found or [])
    try:
        names = sorted(n for n in listdir(folder) if n.lower().endswith(".sys"))
    except OSError:
        return found, None
    began = clock()
    i = max(int(start), 0)
    first = i
    while i < len(names):
        if i > first and clock() - began >= budget:
            return found, i
        try:
            if _file_holds(os.path.join(folder, names[i]), needle, read_chunk, chunk):
                found.append(names[i])
        except OSError:
            pass
        i += 1
        if len(found) >= limit:
            return found, None
    return found, None


def tag_owner_scan(tag: str, drivers_dir: str | None = None, limit: int = 3, listdir=os.listdir,
                   read=None) -> list:
    """Driver files whose binary holds the four-character pool tag (read-only; the way pool-tag finders work).
    [] when the folder cannot be read. Unbounded: the watch uses `tag_owner_scan_step`, which is bounded."""
    if read is None:
        return tag_owner_scan_step(tag, drivers_dir, limit, listdir, budget=float("inf"))[0]
    folder = drivers_dir or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "drivers")
    needle = tag.encode("latin-1", "replace")[:4]
    found = []
    try:
        names = sorted(n for n in listdir(folder) if n.lower().endswith(".sys"))
    except OSError:
        return []
    for n in names:
        try:
            if needle in read(os.path.join(folder, n)):
                found.append(n)
        except OSError:
            continue
        if len(found) >= limit:
            break
    return found
