#!/usr/bin/env python3
"""Start pacing: session starts are spread out, and heavy jobs and local-model loads give a burst of starts room
to settle.

A usage-limit reset or a lifted stop wakes every orchestrator at once, and each starts or resumes its sessions in
the same few minutes. Every new session brings its own runtime, MCP servers and language servers, and starts its
test suites soon after, so memory can climb steeply in half an hour. Three readers share one log of starts
(<GNOMONKIT_HOME>/dispatch/starts.jsonl, one line per `claude --bg` dispatch runs: time, name, role):

  - dispatch waits before a start until `start_gap_seconds` (45) have passed since the last one, so ten starts
    take at least seven minutes, not one;
  - the heavy-job queue counts `start_reserve_gb` (1) for each start in the last `start_burst_minutes` (10) as
    memory already spoken for, the way it counts a job it has just started;
  - a local-model call Gnomonkit ships (gk_localgate.allowed) waits while `start_burst_count` (3) or more
    sessions started in the last `start_burst_minutes`: a model loads several GB at once.

Settings: GNOMONKIT_DISPATCH_START_<NAME>, else the personal profile's [dispatch] table (start_gap_seconds,
start_burst_count, start_burst_minutes, start_reserve_gb), else the default. 0 turns a part off. The log holds
times and names only.

Standard library only; the interjector carries a byte-identical copy (a test keeps them identical).
"""
from __future__ import annotations

import json
import os
import time

DEFAULTS = {"start_gap_seconds": 45.0, "start_burst_count": 3.0, "start_burst_minutes": 10.0,
            "start_reserve_gb": 1.0}
LIMITS = {"start_gap_seconds": 600.0, "start_burst_count": 100.0, "start_burst_minutes": 240.0,
          "start_reserve_gb": 64.0}
KEEP = 200
GB = 1024 ** 3


def off() -> bool:
    """GNOMONKIT_START_PACE=off (the test suite sets it, so no test waits or writes this machine's log): no wait,
    no record, no reservation and no burst."""
    return (os.environ.get("GNOMONKIT_START_PACE") or "").strip().lower() in ("off", "0", "false", "no")


def _home(home=None) -> str:
    return home or os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")


def log_path(home=None) -> str:
    return os.path.join(_home(home), "dispatch", "starts.jsonl")


def _profile_value(name: str):
    try:
        import gk_ghpace
        import tomllib
        with open(gk_ghpace.profile_path(), "rb") as fh:
            return (tomllib.load(fh).get("dispatch") or {}).get(name)
    except Exception:  # noqa: BLE001 - no profile, no tomllib, a broken file: the default stands
        return None


def setting(name: str, profile=None) -> float:
    """A start-pacing setting: the environment, else the profile's [dispatch] table, else the default. A value
    that is not a number, or is negative, is ignored; a value over its limit is held at the limit."""
    raw = os.environ.get("GNOMONKIT_DISPATCH_" + name.upper())
    v = raw if raw not in (None, "") else (profile(name) if profile else _profile_value(name))
    try:
        f = float(v)
    except (TypeError, ValueError):
        return DEFAULTS[name]
    if f != f or f < 0:
        return DEFAULTS[name]
    return min(f, LIMITS[name])


def starts(home=None) -> list:
    """Every logged start, oldest first: [{"time", "name", "role"}]. An unreadable log is no starts."""
    out = []
    try:
        with open(log_path(home), encoding="utf-8") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and isinstance(d.get("time"), (int, float)):
                    out.append(d)
    except OSError:
        return []
    return out


def recent(home=None, now: float | None = None, seconds: float | None = None) -> list:
    """Starts in the last `seconds` (default `start_burst_minutes`)."""
    now = time.time() if now is None else now
    window = setting("start_burst_minutes") * 60 if seconds is None else seconds
    return [s for s in starts(home) if 0 <= now - s["time"] <= window]


def record(name: str | None, role: str | None, home=None, now: float | None = None) -> None:
    """Log one start. Past 1.25 x KEEP lines the log is cut back to the newest KEEP. Never raises."""
    now = time.time() if now is None else now
    p = log_path(home)
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"time": now, "name": str(name or "")[:120], "role": str(role or "")}) + "\n")
        with open(p, encoding="utf-8") as fh:
            lines = fh.readlines()
        if len(lines) > KEEP * 1.25:
            tmp = p + ".%d.tmp" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.writelines(lines[-KEEP:])
            os.replace(tmp, p)
    except OSError:
        pass


def wait_needed(home=None, now: float | None = None) -> float:
    """Seconds to wait before the next start, so it comes `start_gap_seconds` after the last one; 0 for none."""
    gap = setting("start_gap_seconds")
    if not gap:
        return 0.0
    now = time.time() if now is None else now
    last = max((s["time"] for s in starts(home) if s["time"] <= now), default=None)
    return 0.0 if last is None else max(0.0, gap - (now - last))


def pace(name: str | None, role: str | None, home=None, sleep=time.sleep, clock=time.time, say=None) -> float:
    """Wait out the gap since the last start, then log this one. Returns the seconds waited."""
    if off():
        return 0.0
    waited = wait_needed(home, clock())
    if waited > 0:
        if say:
            say("start pacing: the last session started %d s ago; this one waits %d s so starts land "
                "start_gap_seconds (%d) apart" % (setting("start_gap_seconds") - waited, waited,
                                                  setting("start_gap_seconds")))
        sleep(waited)
    record(name, role, home, clock())
    return waited


def reserved(home=None, now: float | None = None) -> int:
    """Bytes the heavy-job queue counts as spoken for by sessions started in the last `start_burst_minutes`."""
    per = setting("start_reserve_gb")
    if not per or off():
        return 0
    return int(len(recent(home, now)) * per * GB)


def burst(home=None, now: float | None = None) -> str:
    """The plain line when a burst of starts is settling (`start_burst_count` or more in the last
    `start_burst_minutes`), else ""."""
    count = int(setting("start_burst_count"))
    if not count or off():
        return ""
    n = len(recent(home, now))
    if n < count:
        return ""
    return ("%d sessions started in the last %d minutes (start_burst_count %d): they are still settling"
            % (n, setting("start_burst_minutes"), count))
