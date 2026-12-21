"""gnomonkit meter: how much weighted work one percent of each plan limit window holds.

    gnomonkit meter step [--quiet]              status-line step: record this turn's reading and use
    gnomonkit meter report [--days N] [--json]  weighted work per 1% of each window and model (reads only)
    gnomonkit meter models [--days N] [--json]  weighted cost per model in each window and its share (reads only)

`step` reads the status-line JSON Claude Code sends on stdin, appends a sample to
~/.gnomonkit/limit-meter/samples.jsonl (GNOMONKIT_HOME moves it) and prints a short meter line
(`5h 12% · 7d 41%`); `--quiet` prints nothing, for calling it from your own status-line script. A plugin
can't set the status line, so you wire it in yourself: docs/LIMIT-METER.md. `report` only reads.
"""
from __future__ import annotations

import json
import os
import sys
import time

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_usage as U  # noqa: E402
import limit_meter as M  # noqa: E402

DAYS = 28


def register(sub) -> None:
    p = sub.add_parser("meter", help="weighted work per 1%% of each plan limit window (status-line step and report)",
                       description=__doc__.split("\n\n", 1)[1] if "\n\n" in __doc__ else None)
    ms = p.add_subparsers(dest="meter_cmd", metavar="<step|report|models>")
    q = ms.add_parser("step", help="status-line step: read the status-line JSON on stdin and record a sample")
    q.add_argument("--quiet", action="store_true", help="print nothing (for chaining from your own status line)")
    q.set_defaults(func=cmd_step)
    q = ms.add_parser("report", help="weighted work per 1%% of each window and model, with baseline and spread")
    q.add_argument("--days", type=float, default=DAYS, help="samples from the last N days (0: all; default %d)" % DAYS)
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_report)
    q = ms.add_parser("models", help="weighted cost per model in each limit window and its share (reads only)")
    q.add_argument("--days", type=float, default=DAYS, help="windows from the last N days (0: all; default %d)" % DAYS)
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_models)
    p.set_defaults(func=cmd_report, days=DAYS, json=False)


def cmd_step(args) -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError, UnicodeDecodeError):
        payload = {}
    M.record(payload)
    if not getattr(args, "quiet", False):
        line = M.short_line(M.windows(payload))
        if line:
            print(line)
    return 0


def _usd(v: float) -> str:
    return "%.2f" % v


def cmd_report(args) -> int:
    days = getattr(args, "days", DAYS)
    since = time.time() - days * 86400 if days and days > 0 else None
    samples = M.load_samples(since)
    r = M.report(samples)
    if getattr(args, "json", False):
        print(json.dumps(r, indent=2))
        return 0
    if not samples:
        print("No limit meter samples yet (%s).\n"
              "The samples come from the status-line step. A plugin can't set your status line, so add it to\n"
              "~/.claude/settings.json yourself, for example:\n"
              '  "statusLine": {"type": "command", "command": "%s"}\n'
              "or call `meter step --quiet` from your own status-line script with the same stdin. Details:\n"
              "docs/LIMIT-METER.md in the Gnomonkit repository." % (
                  M.samples_path(), C.command_line("meter", "step").replace("\\", "\\\\").replace('"', '\\"')))
        return 0
    print("Limit meter: %d samples%s. Weighted work is API-equivalent USD (an estimate from list prices);"
          % (r["samples"], "" if since is None else " from the last %g days" % days))
    print("each row is that work per 1%% of the window: median (baseline), middle half, lowest-highest, stretches.")
    print("A model's row uses only the stretches where it did at least %d%% of the work." % int(r["pure"] * 100))
    if not r["windows"]:
        print("No window has risen yet, so there is no rate to show.")
    for kind, w in r["windows"].items():
        print("\n%s window (%d stretches over %d reset%s):" % (
            M.window_name(kind), w["intervals"], w["resets_seen"], "" if w["resets_seen"] == 1 else "s"))
        if not w["rows"]:
            print("  no stretch with local use yet")
        for row in w["rows"]:
            print("  %-22s %8s per 1%%   middle %s-%s   range %s-%s   n=%d" % (
                row["model"], _usd(row["median"]), _usd(row["p25"]), _usd(row["p75"]), _usd(row["low"]),
                _usd(row["high"]), row["n"]))
        fallback = sum(1 for d in w["detail"] if d["source"] == "samples")
        if fallback:
            print("  %d stretch%s counted from the samples' own use: their transcripts are gone."
                  % (fallback, "" if fallback == 1 else "es"))
    live = M.latest(samples=samples)
    if live:
        print("\nLatest: " + "; ".join("%s %.1f%% used, resets %s" % (M.window_name(k), v["pct"], U.utc_text(v["resets"]))
                                       for k, v in sorted(live.items())))
    return 0


def _when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))


def cmd_models(args) -> int:
    days = getattr(args, "days", DAYS)
    now = time.time()
    since = now - days * 86400 if days and days > 0 else None
    samples = M.load_samples(since)
    r = M.model_report(samples, since=since if since is not None else now - DAYS * 86400, now=now)
    if since is not None:
        r["windows"] = [w for w in r["windows"] if w["end"] > since]
    if getattr(args, "json", False):
        print(json.dumps(r, indent=2))
        return 0
    print("Weighted cost per model in each limit window: API-equivalent USD at list price (estimated), from every")
    print("local session's transcripts, main and subagents, each message once. A window's percent is measured")
    print("(the plan's own reading, from the limit meter); a model's part of it is estimated by its share of the cost.")
    if not samples:
        print("No limit meter samples, so the windows are UTC weeks (estimated) with no percent. "
              "`meter report` says how to turn the meter on.")
    shown = 0
    for w in r["windows"]:
        if not w["models"]:
            continue
        shown += 1
        name = "week %s" % U.week_id(w["start"]) if w["kind"] == "week" else "%s window" % M.window_name(w["kind"])
        pct = "" if w["pct"] is None else ", %.0f%% used (measured)" % w["pct"]
        print("\n%s, %s to %s%s: %s USD (estimated)" % (name, _when(w["start"]), _when(w["end"]), pct, _usd(w["usd"])))
        for m in w["models"]:
            part = "" if m["pct"] is None else "   ~%.1f%% of the window (estimated)" % m["pct"]
            print("  %-22s %9s USD  %4.0f%% of the cost%s" % (m["model"], _usd(m["usd"]), m["share"] * 100, part))
    if not shown:
        print("\nNo local use in any window yet.")
    for f in r["flags"]:
        print("\n! %s uses the %s limit faster than its price suggests: %s USD per 1%% (n=%d) against %s for the "
              "other stretches (n=%d), %.1fx." % (f["model"], M.window_name(f["window"]), _usd(f["usd_per_pct"]),
                                                  f["n"], _usd(f["others_usd_per_pct"]), f["others_n"], f["times"]))
    return 0
