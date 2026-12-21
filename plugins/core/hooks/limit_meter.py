"""The limit meter: how much weighted work one percent of each plan limit window holds.

Plans don't publish how much work a limit window holds, and the windows differ by plan (a rolling short
window and a weekly one, or a weekly one only). Claude Code tells a status-line command what each window
reads (`rate_limits.<window>.used_percentage` and `resets_at`). The status-line step, `gnomonkit meter
step`, records that reading next to the price-weighted use (API-equivalent dollars, priced the way
gk_usage and the effectiveness collector price a turn) the session and its subagents added since its last
sample, as one line in ~/.gnomonkit/limit-meter/samples.jsonl (GNOMONKIT_HOME moves it). Only numbers,
model ids and the session id are kept: no transcript text, no folder. The same step also merges the
reading into ~/.gnomonkit/plan-meter.json (gk_planmeter), the file `gnomonkit usage`, the queue and
dispatch read, so a status line is one of the two ways that file is written (the interjector's mod is the
other).

The report (`gnomonkit meter report`) only reads. Per window it takes each rise of the percent, adds up the
weighted use every local session made in that time (main transcripts and subagents, each message id once),
and gives the exchange rate: weighted dollars per 1%. Per model it uses the stretches where that model did
most of the work. It prints a baseline (the median) and a spread, and works with whichever windows the
plan has. Where the transcripts are gone (Claude Code cleans old ones up), the samples' own use stands in.

The percent is account-wide, so use from another machine or the web app shows up as a rise with no local
use behind it; the median keeps a few such stretches from moving the baseline.

The step never raises and never blocks: a status-line command that fails only loses one sample.
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import gk_usage as U  # noqa: E402

SAMPLE_V = 1
PURE = 0.8                  # a stretch counts for a model when it did at least this share of the work
KEEP_IDS = 400              # message ids a session remembers, to count a message split over calls once
FORGET_S = 14 * 86400       # a session not seen for this long is dropped from the step's state
FIRST_S = 600               # a session's first sample counts only the use of its last ten minutes
NAMES = {"five_hour": "5-hour", "seven_day": "7-day"}
SHORT = {"five_hour": "5h", "seven_day": "7d"}


# ---- where things live -------------------------------------------------------------------------
def folder() -> str:
    return os.path.join(U.gnomonkit_home(), "limit-meter")


def samples_path() -> str:
    return os.path.join(folder(), "samples.jsonl")


def state_path() -> str:
    return os.path.join(folder(), "state.json")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ---- the status line's reading -----------------------------------------------------------------
def windows(payload) -> dict:
    """{window: {"pct", "resets"}} for each window in a status-line payload's rate_limits with a usable
    percent and reset (epoch seconds or ISO 8601), the reset rounded to the minute."""
    rl = payload.get("rate_limits") if isinstance(payload, dict) else None
    out = {}
    if not isinstance(rl, dict):
        return out
    for kind, r in rl.items():
        if not isinstance(kind, str) or not isinstance(r, dict):
            continue
        pct, raw = r.get("used_percentage"), r.get("resets_at")
        resets = float(raw) if _num(raw) else U.ts_epoch(raw) if isinstance(raw, str) else None
        if not (_num(pct) and pct >= 0) or resets is None:
            continue
        out[kind] = {"pct": float(pct), "resets": round(resets / 60) * 60.0}
    return out


def short_line(w: dict) -> str:
    """The step's own status line: `5h 12% · 7d 41%`."""
    order = sorted(w, key=lambda k: (k != "five_hour", k != "seven_day", k))
    return " · ".join("%s %.0f%%" % (SHORT.get(k, k), w[k]["pct"]) for k in order)


# ---- the step ----------------------------------------------------------------------------------
def _files(transcript: str) -> list:
    """The session's transcript and its subagents' transcripts."""
    out = [transcript]
    sub = os.path.join(transcript[:-len(".jsonl")] if transcript.endswith(".jsonl") else transcript, "subagents")
    if os.path.isdir(sub):
        for root, _dirs, files in os.walk(sub):
            out.extend(os.path.join(root, f) for f in sorted(files) if f.endswith(".jsonl"))
    return out


def _cost(t) -> float | None:
    _mid, _cwd, _ts, nums, model, speed = t
    inp, cw, cr, out, cw1h = nums
    if not inp + cw + cr + out:
        return 0.0
    return U._effectiveness().turn_cost(model, inp, cw, cr, out, cw1h, speed)


def _new_use(sess: dict, transcript: str, now: float) -> dict:
    """{model: weighted USD} added to the session's transcripts since the offsets in `sess`. A message
    seen before counts only what its usage grew by. A session seen for the first time (a new one, or one
    resumed from before the meter was on) counts only its last FIRST_S seconds, not its whole history."""
    since = now - FIRST_S if "files" not in sess else None
    offsets = sess.setdefault("files", {})
    ids = sess.setdefault("ids", {})
    use: dict = {}
    for path in _files(transcript):
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        off = offsets.get(path, 0)
        if size < off:
            off = 0
        if size == off:
            continue
        try:
            with open(path, "rb") as fh:
                fh.seek(off)
                buf = fh.read()
        except OSError:
            continue
        end = buf.rfind(b"\n")
        if end < 0:
            continue
        for line in buf[:end].split(b"\n"):
            t = U._turn(line)
            if t is None:
                continue
            if since is not None:
                at = U.ts_epoch(t[2])
                if at is None or at < since:
                    continue
            c = _cost(t)
            if c is None:
                continue
            before = ids.get(t[0], 0.0)
            if c > before:
                use[t[4]] = use.get(t[4], 0.0) + (c - before)
                ids.pop(t[0], None)
                ids[t[0]] = c
        offsets[path] = off + end + 1
    while len(ids) > KEEP_IDS:
        ids.pop(next(iter(ids)))
    return {m: round(v, 6) for m, v in use.items() if v > 0}


def _load_state() -> dict:
    try:
        with open(state_path(), encoding="utf-8") as fh:
            s = json.load(fh)
        if isinstance(s, dict) and s.get("v") == SAMPLE_V and isinstance(s.get("sessions"), dict):
            return s
    except (OSError, ValueError):
        pass
    return {"v": SAMPLE_V, "sessions": {}}


def _save(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def record(payload, now: float | None = None) -> dict | None:
    """Append a sample for this status-line payload when it carries a reading and either something new was
    used or a window moved since the session's last sample. Returns the sample, or None. Never raises."""
    try:
        return _record(payload, time.time() if now is None else now)
    except Exception:  # noqa: BLE001 - a status line must never fail on the meter
        return None


def _record(payload, now: float) -> dict | None:
    w = windows(payload)
    if not w:
        return None
    import gk_planmeter
    gk_planmeter.record(gk_planmeter.from_status_line(payload), now=now)   # the plan reading every reader uses
    sid =str(payload.get("session_id") or "")
    transcript = payload.get("transcript_path") if isinstance(payload.get("transcript_path"), str) else ""
    state = _load_state()
    sessions = state["sessions"]
    for k in [k for k, v in sessions.items() if now - float(v.get("seen") or 0) > FORGET_S]:
        del sessions[k]
    sess = sessions.setdefault(sid or "-", {})
    use = _new_use(sess, transcript, now) if transcript else {}
    moved = sess.get("last") != w
    sess["seen"], sess["last"] = now, w
    sample = None
    if use or moved:
        sample = {"v": SAMPLE_V, "at": now, "sid": sid, "windows": w, "use": use}
        os.makedirs(folder(), exist_ok=True)
        with open(samples_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(sample, separators=(",", ":")) + "\n")
    _save(state_path(), json.dumps(state, separators=(",", ":")))
    return sample


# ---- reading the samples -----------------------------------------------------------------------
def load_samples(since: float | None = None, path: str | None = None) -> list:
    """Every well-formed sample (at or after `since`), oldest first; bad lines are skipped."""
    out = []
    try:
        with open(path or samples_path(), encoding="utf-8") as fh:
            for line in fh:
                try:
                    s = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(s, dict) or s.get("v") != SAMPLE_V or not _num(s.get("at")) \
                        or not isinstance(s.get("windows"), dict):
                    continue
                if since is not None and s["at"] < since:
                    continue
                if not isinstance(s.get("use"), dict):
                    s["use"] = {}
                out.append(s)
    except OSError:
        pass
    out.sort(key=lambda s: s["at"])
    return out


def latest(now: float | None = None, path: str | None = None, samples: list | None = None) -> dict:
    """{window: {"pct", "resets", "at"}}: the newest reading of each window whose reset is still ahead."""
    now = time.time() if now is None else now
    out: dict = {}
    for s in samples if samples is not None else load_samples(path=path):
        for kind, r in s["windows"].items():
            if not isinstance(r, dict) or not _num(r.get("pct")) or not _num(r.get("resets")):
                continue
            if r["resets"] <= now:
                continue
            if kind not in out or s["at"] >= out[kind]["at"]:
                out[kind] = {"pct": float(r["pct"]), "resets": float(r["resets"]), "at": s["at"]}
    return out


# ---- the report --------------------------------------------------------------------------------
def transcript_turns(since: float, projects: str | None = None) -> list:
    """[(epoch, model, weighted USD)] for every priced assistant message from `since` on, in every local
    session's main and subagent transcripts, each message id once at its largest usage."""
    best: dict = {}
    for path, _size, _mtime in U.transcripts(projects or U.claude_projects(), since):
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        for line in data.split(b"\n"):
            t = U._turn(line)
            if t is None:
                continue
            at = U.ts_epoch(t[2])
            if at is None or at < since:
                continue
            c = _cost(t)
            if c is None:
                continue
            old = best.get(t[0])
            if old is None or c > old[2]:
                best[t[0]] = (old[0] if old else at, t[4], c)
    return sorted(best.values())


def _quantile(xs: list, q: float) -> float:
    xs = sorted(xs)
    i = (len(xs) - 1) * q
    lo = int(i)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)


def _row(model: str, rates: list) -> dict:
    return {"model": model, "n": len(rates), "median": _quantile(rates, 0.5), "p25": _quantile(rates, 0.25),
            "p75": _quantile(rates, 0.75), "low": min(rates), "high": max(rates)}


def intervals(samples: list, turns: list) -> dict:
    """{window: [stretch]}: each rise of a window's percent within one reset, with the weighted use per
    model in that time. A stretch: {"start", "end", "resets", "points", "use": {model: USD}, "source"}."""
    by: dict = {}
    for s in samples:
        for kind, r in s["windows"].items():
            if isinstance(r, dict) and _num(r.get("pct")) and _num(r.get("resets")):
                by.setdefault(kind, {}).setdefault(r["resets"], []).append((s["at"], float(r["pct"]), s))
    out: dict = {}
    for kind, groups in by.items():
        rows = out.setdefault(kind, [])
        for resets, pts in sorted(groups.items()):
            pts.sort(key=lambda x: x[0])
            anchor = pts[0]
            between: list = []
            for p in pts[1:]:
                between.append(p[2])
                if p[1] <= anchor[1]:
                    continue
                use = _use_in(turns, anchor[0], p[0])
                source = "transcripts"
                if not use:
                    use = {}
                    for s in between:
                        for m, v in s["use"].items():
                            if _num(v):
                                use[m] = use.get(m, 0.0) + v
                    source = "samples"
                rows.append({"start": anchor[0], "end": p[0], "resets": resets, "points": p[1] - anchor[1],
                             "use": use, "source": source})
                anchor, between = p, []
    return out


def _use_in(turns: list, start: float, end: float) -> dict:
    use: dict = {}
    for at, model, c in turns:
        if start < at <= end:
            use[model] = use.get(model, 0.0) + c
    return {m: v for m, v in use.items() if v > 0}


def report(samples: list, projects: str | None = None, turns: list | None = None, pure: float = PURE) -> dict:
    """{"samples", "windows": {window: {"intervals", "resets_seen", "rows", "detail"}}}. Rows: "all" first,
    then each model with a stretch where it did at least `pure` of the work; weighted USD per 1%."""
    if turns is None:
        turns = transcript_turns(samples[0]["at"], projects) if samples else []
    out = {"samples": len(samples), "pure": pure, "windows": {}}
    for kind, stretches in sorted(intervals(samples, turns).items(), key=lambda kv: (kv[0] != "five_hour", kv[0])):
        detail, per_model, everything = [], {}, []
        for st in stretches:
            total = sum(st["use"].values())
            if total <= 0:
                continue
            rate = total / st["points"]
            everything.append(rate)
            top = max(st["use"], key=st["use"].get)
            pure_model = top if st["use"][top] / total >= pure else None
            if pure_model:
                per_model.setdefault(pure_model, []).append(rate)
            detail.append(dict(st, rate=rate, model=pure_model))
        rows = ([_row("all", everything)] if everything else []) + [
            _row(m, r) for m, r in sorted(per_model.items())]
        out["windows"][kind] = {"intervals": len(detail), "resets_seen": len({s["resets"] for s in stretches}),
                                "rows": rows, "detail": detail}
    return out


RATE_CACHE_S = 6 * 3600     # usd_per_percent's measured rate is kept this long (the report reads every transcript)


def rate_cache_path() -> str:
    return os.path.join(folder(), "rate.json")


def usd_per_percent(kind: str = "seven_day", now: float | None = None, samples: list | None = None,
                    projects: str | None = None, carry: dict | None = None, cache: bool = True) -> dict:
    """The one conversion from weighted USD to plan percent: {"usd_per_pct", "p25", "p75", "n", "source"}.

    source "measured": the report's median weighted USD per 1% of the window (`kind`), with its middle
    half, over n stretches. "carried": no stretch measured, but the usage count's last reading left a
    percent-per-dollar ratio (gk_usage's carry), so its inverse, with no spread. "none": neither; the
    caller gives dollars only. The measured figure is cached for RATE_CACHE_S in rate.json."""
    now = time.time() if now is None else now
    if cache and samples is None:
        try:
            with open(rate_cache_path(), encoding="utf-8") as fh:
                old = json.load(fh)
            if isinstance(old, dict) and old.get("kind") == kind and now - float(old.get("at") or 0) < RATE_CACHE_S:
                return {k: old.get(k) for k in ("usd_per_pct", "p25", "p75", "n", "source")}
        except (OSError, ValueError, TypeError):
            pass
    out = {"usd_per_pct": None, "p25": None, "p75": None, "n": 0, "source": "none"}
    try:
        smp = load_samples() if samples is None else samples
        rep = report(smp, projects) if smp else {"windows": {}}
        rows = (rep["windows"].get(kind) or {}).get("rows") or []
        row = next((r for r in rows if r["model"] == "all"), None)
        if row and row["median"] > 0:
            out = {"usd_per_pct": row["median"], "p25": row["p25"], "p75": row["p75"], "n": row["n"],
                   "source": "measured"}
    except Exception:  # noqa: BLE001 - no rate is an answer the callers handle
        pass
    if out["source"] == "none":
        if carry is None:
            try:
                with open(U.cache_path(), encoding="utf-8") as fh:
                    c = json.load(fh)
                carry = c.get("carry") if isinstance(c, dict) and isinstance(c.get("carry"), dict) else {}
            except (OSError, ValueError):
                carry = {}
        ratio = (carry or {}).get("ratio")
        if _num(ratio) and ratio > 0:
            out = {"usd_per_pct": 1.0 / ratio, "p25": None, "p75": None, "n": 0, "source": "carried"}
    if cache and samples is None:
        try:
            _save(rate_cache_path(), json.dumps(dict(out, kind=kind, at=now)))
        except OSError:
            pass
    return out


def window_name(kind: str) -> str:
    return NAMES.get(kind, kind)


# ---- the model cost report ---------------------------------------------------------------------
LENGTH = {"five_hour": 5 * 3600.0, "seven_day": 7 * 86400.0}
FLAG_X = 1.5                # a model is flagged when its work per 1% is this many times below the others'
FLAG_N = 3                  # and both rest on at least this many stretches


def _windows_of(samples: list) -> list:
    """[(kind, start, end, pct)] for each window and reset the samples saw; pct is the highest reading."""
    seen: dict = {}
    for s in samples:
        for kind, r in s["windows"].items():
            if not (isinstance(r, dict) and _num(r.get("pct")) and _num(r.get("resets"))):
                continue
            key = (kind, float(r["resets"]))
            first, pct = seen.get(key, (s["at"], 0.0))
            seen[key] = (min(first, s["at"]), max(pct, float(r["pct"])))
    out = []
    for (kind, end), (first, pct) in seen.items():
        start = end - LENGTH[kind] if kind in LENGTH else first
        out.append((kind, start, end, pct))
    return sorted(out, key=lambda w: (w[0] != "five_hour", w[0] != "seven_day", w[0], w[2]))


def _weeks(since: float, now: float) -> list:
    out, t = [], since
    while True:
        start, end = U.iso_week_bounds(U.week_id(t))
        out.append(("week", start, end, None))
        if end > now:
            return out
        t = end


def flags(meter: dict, x: float = FLAG_X, n: int = FLAG_N) -> list:
    """Models whose stretches give at least `x` times less weighted work per 1% than the other stretches of
    the same window: they use the limit faster than their list price suggests."""
    out = []
    for kind, w in meter["windows"].items():
        by: dict = {}
        for d in w["detail"]:
            by.setdefault(d["model"], []).append(d["rate"])
        for model, rates in by.items():
            if model is None:
                continue
            others = [d["rate"] for d in w["detail"] if d["model"] != model]
            if len(rates) < n or len(others) < n:
                continue
            mine, base = _quantile(rates, 0.5), _quantile(others, 0.5)
            if mine > 0 and base / mine >= x:
                out.append({"model": model, "window": kind, "usd_per_pct": mine, "others_usd_per_pct": base,
                            "times": base / mine, "n": len(rates), "others_n": len(others)})
    return sorted(out, key=lambda f: -f["times"])


def model_report(samples: list, projects: str | None = None, turns: list | None = None,
                 since: float | None = None, now: float | None = None) -> dict:
    """Weighted cost per model in each limit window, and each model's share of it.

    The windows come from the samples (`bounds` "measured": each window and reset seen, its percent the
    highest reading, `pct_source` "measured"); without samples, UTC ISO weeks from `since` to `now` (`bounds`
    "estimated", no percent). Costs are list-price weighted from every local transcript, main and subagent,
    each message id once (`usd_source` "estimated"). A model's part of the percent is the window's percent
    times its share of the cost (`pct_source` "estimated"). `flags` names models that use the limit faster
    than their price suggests, from the limit meter's stretches."""
    now = time.time() if now is None else now
    wins = _windows_of(samples)
    bounds = "measured"
    if not wins:
        bounds = "estimated"
        wins = _weeks(now - 28 * 86400 if since is None else since, now)
    first = min(w[1] for w in wins)
    if turns is None:
        turns = transcript_turns(first, projects)
    out = {"windows": [], "flags": flags(report(samples, turns=turns)) if samples else []}
    for kind, start, end, pct in wins:
        use = _use_in(turns, start, end)
        total = sum(use.values())
        models = []
        for m, usd in sorted(use.items(), key=lambda kv: -kv[1]):
            share = usd / total if total else 0.0
            models.append({"model": m, "usd": usd, "share": share,
                           "pct": None if pct is None else pct * share,
                           "pct_source": None if pct is None else "estimated"})
        out["windows"].append({"kind": kind, "start": start, "end": end, "bounds": bounds, "pct": pct,
                               "pct_source": None if pct is None else "measured", "usd": total,
                               "usd_source": "estimated", "models": models})
    return out
