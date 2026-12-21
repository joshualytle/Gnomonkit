"""Limit-aware dispatch: whether plan tick should hold queued subs because a plan limit window runs hot.

Many parallel sessions share one plan limit. Stopping running work expires its prompt cache and costs more
on return, so nothing running is ever stopped; instead `dispatch.py plan tick` holds queued, non-urgent
subs (plans.decide) while either rule below fires, and lets them go at the first tick after it stops firing.

- **Pace.** A window's percent used is ahead of the share of the window that has gone by at least
  `limit_hold_margin` points (default 10; 0 turns it off). A 7-day window four days in (57% gone) at 70%
  used is 13 points ahead.
- **Rate.** The last stretches of the current window show far less weighted work per 1% than the baseline:
  under baseline / `limit_hold_rate` (default 2; 0 turns it off). The baseline is the median of the earlier
  stretches of the same window kind, that model's own when the recent stretches are all one model's.

Both read core's limit meter samples (~/.gnomonkit/limit-meter/samples.jsonl, GNOMONKIT_HOME moves it;
docs/LIMIT-METER.md has the format), never the transcripts, so a tick stays cheap. The rate rule uses the
samples' own use, which counts only sessions whose status line runs the meter step. No samples, a window
whose reset has passed, or too little history: no hold. Standard library only.
"""
from __future__ import annotations

import json
import os
import time

SAMPLE_V = 1
LENGTH = {"five_hour": 5 * 3600.0, "seven_day": 7 * 86400.0}
NAMES = {"five_hour": "5-hour", "seven_day": "7-day"}
TAIL_BYTES = 8 << 20        # the newest samples read; weeks of history at a few hundred bytes a sample
RECENT = 3                  # stretches that make "now" for the rate rule
MIN_BASE = 3                # earlier stretches a baseline needs
PURE = 0.8                  # a stretch is one model's when it did at least this share of the work


def samples_path() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    home = os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return os.path.join(home, "limit-meter", "samples.jsonl")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load(path: str | None = None) -> list:
    """The newest samples (the last TAIL_BYTES of the file), oldest first; bad lines skipped."""
    path = path or samples_path()
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            data = fh.read()
    except OSError:
        return []
    lines = data.split(b"\n")
    if size > TAIL_BYTES:
        lines = lines[1:]                       # the first line is cut part way
    out = []
    for line in lines:
        try:
            s = json.loads(line)
        except ValueError:
            continue
        if isinstance(s, dict) and s.get("v") == SAMPLE_V and _num(s.get("at")) and isinstance(s.get("windows"), dict):
            if not isinstance(s.get("use"), dict):
                s["use"] = {}
            out.append(s)
    out.sort(key=lambda s: s["at"])
    return out


def _readings(samples: list):
    for s in samples:
        for kind, r in s["windows"].items():
            if isinstance(r, dict) and _num(r.get("pct")) and _num(r.get("resets")):
                yield kind, float(r["resets"]), float(r["pct"]), s


def latest(samples: list, now: float) -> dict:
    """{window: {"pct", "resets", "at"}}: the newest reading of each window whose reset is still ahead."""
    out: dict = {}
    for kind, resets, pct, s in _readings(samples):
        if resets > now and (kind not in out or s["at"] >= out[kind]["at"]):
            out[kind] = {"pct": pct, "resets": resets, "at": s["at"]}
    return out


def stretches(samples: list) -> dict:
    """{window: [(resets, end, points, use)]}: each rise of the percent within one reset, with the samples'
    own weighted use per model since the last rise."""
    by: dict = {}
    for kind, resets, pct, s in _readings(samples):
        by.setdefault(kind, {}).setdefault(resets, []).append((s["at"], pct, s["use"]))
    out: dict = {}
    for kind, groups in by.items():
        rows = out.setdefault(kind, [])
        for resets, pts in sorted(groups.items()):
            pts.sort(key=lambda p: p[0])
            anchor, use = pts[0], {}
            for p in pts[1:]:
                for m, v in p[2].items():
                    if _num(v):
                        use[m] = use.get(m, 0.0) + v
                if p[1] <= anchor[1]:
                    continue
                if sum(use.values()) > 0:
                    rows.append((resets, p[0], p[1] - anchor[1], use))
                anchor, use = p, {}
    return out


def _median(xs: list) -> float:
    xs = sorted(xs)
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _model(use: dict):
    total = sum(use.values())
    top = max(use, key=use.get)
    return top if total > 0 and use[top] / total >= PURE else None


def pace_reason(kind: str, r: dict, now: float, margin: float) -> str | None:
    length = LENGTH.get(kind)
    if not length or margin <= 0:
        return None
    gone = min(1.0, max(0.0, (now - (r["resets"] - length)) / length)) * 100
    ahead = r["pct"] - gone
    if ahead < margin:
        return None
    return ("%s window %.0f%% used with %.0f%% of it gone, %.0f points ahead of pace (hold margin %g)"
            % (NAMES.get(kind, kind), r["pct"], gone, ahead, margin))


def rate_reason(kind: str, rows: list, current: float, factor: float) -> str | None:
    if factor <= 0:
        return None
    now_rows = [x for x in rows if x[0] == current][-RECENT:]
    if len(now_rows) < RECENT:
        return None
    earlier = [x for x in rows if x not in now_rows]
    models = {_model(x[3]) for x in now_rows}
    model = models.pop() if len(models) == 1 else None
    base_rows = [x for x in earlier if model and _model(x[3]) == model]
    if len(base_rows) < MIN_BASE:
        model, base_rows = None, earlier
    if len(base_rows) < MIN_BASE:
        return None
    rate = _median([sum(x[3].values()) / x[2] for x in now_rows])
    base = _median([sum(x[3].values()) / x[2] for x in base_rows])
    if rate <= 0 or rate * factor > base:
        return None
    return ("%s window giving %.2f USD of weighted work per 1%% over its last %d rises, against a %sbaseline of "
            "%.2f (hold below 1/%g of it)" % (NAMES.get(kind, kind), rate, len(now_rows),
                                              (model + " ") if model else "", base, factor))


def hold(now: float | None = None, margin: float = 10, rate: float = 2, path: str | None = None) -> dict:
    """{"hold": bool, "reasons": [text], "windows": latest readings}. Never raises: any failure is no hold."""
    now = time.time() if now is None else now
    try:
        samples = load(path)
        live = latest(samples, now)
        reasons = []
        rows = stretches(samples) if rate and rate > 0 else {}
        for kind in sorted(live, key=lambda k: (k != "five_hour", k)):
            r = live[kind]
            why = pace_reason(kind, r, now, margin or 0) or rate_reason(kind, rows.get(kind, []), r["resets"], rate or 0)
            if why:
                reasons.append(why)
        return {"hold": bool(reasons), "reasons": reasons, "windows": live}
    except Exception:  # noqa: BLE001 - a broken samples file must never stop the scheduler
        return {"hold": False, "reasons": [], "windows": {}}
