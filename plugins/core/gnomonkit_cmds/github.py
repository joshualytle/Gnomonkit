"""gnomonkit github: where this machine's GitHub calls come from.

    gnomonkit github usage [--hours H] [--json]    the call record summed up: per hour, per API family, per
                                                   caller and per command, how each ended, how many reads
                                                   repeated an identical read from a few minutes before, and
                                                   for the calls the pace refused, which callers spent the
                                                   pace just before

Every session and scripted pass on a machine shares one GitHub login, so they share its hourly budgets (REST and
GraphQL apart) and its secondary (burst) limits. The shared pace (hooks/gk_ghpace.py) records each call it makes
in `gh-calls.jsonl` under the Gnomonkit home, and a shell hook (hooks/gh_record.py) adds the sessions' own `gh`
commands. This reads that record; it makes no GitHub call.
"""
from __future__ import annotations

import collections
import json
import os
import sys
import time

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_ghpace as P  # noqa: E402

REPEAT_WINDOW_S = 300.0     # a read with the same key as one this recently is a repeat
EXHAUST_WINDOW_S = 120.0    # the calls this long before a refusal are the ones that spent the pace
# Calls that took a token from the pace: every call that reached GitHub. A cached answer, a refusal and a call that
# waited on a spent hourly budget took none.
_TOOK_TOKEN = ("ok", "failed", "unchanged", "secondary", "primary")


def register(sub) -> None:
    p = sub.add_parser("github", help="where this machine's GitHub calls come from (the shared pace's record)",
                       description=__doc__.split("\n\n")[0])
    gs = p.add_subparsers(dest="github_cmd", metavar="<usage>")
    q = gs.add_parser("usage", help="the GitHub call record summed up: by hour, family, caller, command, outcome")
    q.add_argument("--hours", type=float, default=24.0, help="how far back to look (24)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_usage)
    p.set_defaults(func=cmd_usage, hours=24.0, json=False)


def caller(e: dict) -> str:
    """Who made a call: the scripted pass that started it, else a session (its role when dispatch set one), and the
    command that ran gh."""
    if e.get("out") == "shell":
        who = "session shell"
    elif e.get("via"):
        who = str(e["via"])
    else:
        who = "session" + (" (%s)" % e["role"] if e.get("role") else "")
    by = str(e.get("by") or "?")
    return who if e.get("out") == "shell" else "%s: %s" % (who, by)


def summarise(entries: list, hours: float, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    total = len(entries)
    out = collections.Counter(str(e.get("out")) for e in entries)
    fam = collections.Counter(str(e.get("fam")) for e in entries)
    # GitHub spends budget only on calls that reached it: a cached answer or a refusal cost nothing (a 304 answer,
    # `unchanged`, reached GitHub but spent no budget either; it is counted apart).
    spent = [e for e in entries if e.get("out") not in ("cached", "refused")]
    by_hour = collections.Counter(time.strftime("%Y-%m-%d %H:00 UTC", time.gmtime(float(e.get("t") or 0)))
                                  for e in spent)
    by_caller = collections.Counter(caller(e) for e in spent)
    by_cmd = collections.Counter("%s  [%s]" % (e.get("gh"), e.get("fam")) for e in spent)
    fam_spent = collections.Counter(str(e.get("fam")) for e in spent)
    last = {}
    repeats = 0
    reads = 0
    for e in sorted(entries, key=lambda e: float(e.get("t") or 0)):
        k = e.get("k")
        if not k:
            continue
        reads += 1
        t = float(e.get("t") or 0)
        if k in last and t - last[k] <= REPEAT_WINDOW_S:
            repeats += 1
        last[k] = t
    watches = sum(1 for e in entries if e.get("watch"))
    exhausted_by, refused_callers = exhausters(entries)
    span = max(hours, 1e-9)
    return {"hours": hours, "calls": total, "reached_github": len(spent),
            "per_hour": round(len(spent) / span, 1), "outcomes": dict(out), "families": dict(fam),
            "families_reaching_github": dict(fam_spent),
            "by_hour": dict(sorted(by_hour.items())), "callers": by_caller.most_common(20),
            "commands": by_cmd.most_common(20), "cacheable_reads": reads,
            "repeated_reads_within_5_min": repeats, "watch_loops": watches,
            "unchanged": out.get("unchanged", 0),
            "refused_callers": refused_callers.most_common(10), "exhausted_by": exhausted_by.most_common(10),
            "limits": {"secondary": out.get("secondary", 0), "primary": out.get("primary", 0),
                       "refused": out.get("refused", 0)}}


def exhausters(entries: list, window: float = EXHAUST_WINDOW_S) -> tuple:
    """(exhausted_by, refused_callers): for each call the pace refused, the caller that made the most calls in the
    `window` seconds before it (the one that spent the shared pace), and the caller that was refused. Counters."""
    ordered = sorted(entries, key=lambda e: float(e.get("t") or 0))
    took = [(float(e.get("t") or 0), caller(e)) for e in ordered if e.get("out") in _TOOK_TOKEN]
    by, refused = collections.Counter(), collections.Counter()
    lo = 0
    for e in ordered:
        if e.get("out") != "refused":
            continue
        t = float(e.get("t") or 0)
        refused[caller(e)] += 1
        while lo < len(took) and took[lo][0] < t - window:
            lo += 1
        near = collections.Counter(c for at, c in took[lo:] if at <= t)
        by[near.most_common(1)[0][0] if near else "(no call in the %d s before)" % int(window)] += 1
    return by, refused


def text(s: dict) -> str:
    lines = ["GitHub calls in the last %g h: %d recorded, %d reached GitHub (about %s an hour)."
             % (s["hours"], s["calls"], s["reached_github"], s["per_hour"])]
    if not s["calls"]:
        lines.append("Nothing is recorded yet: the record starts with this version of the pace.")
        return "\n".join(lines)
    fam = s["families_reaching_github"]
    lines.append("By API family (each has its own hourly budget): " +
                 ", ".join("%s %d" % (k, v) for k, v in sorted(fam.items(), key=lambda kv: -kv[1])))
    o = s["outcomes"]
    lines.append("How they ended: " + ", ".join("%s %d" % (k, v) for k, v in sorted(o.items(), key=lambda kv: -kv[1])))
    lim = s["limits"]
    if lim["secondary"] or lim["primary"] or lim["refused"]:
        lines.append("Refusals: %d secondary (burst) limit, %d spent hourly budget, %d refused by the pace without a "
                     "call." % (lim["secondary"], lim["primary"], lim["refused"]))
    if s.get("exhausted_by"):
        lines.append("Who spent the pace before each refusal (the caller with the most calls in the %d s before it):"
                     % int(EXHAUST_WINDOW_S))
        lines += ["  %5d  %s" % (n, c) for c, n in s["exhausted_by"]]
        lines.append("Refused callers:")
        lines += ["  %5d  %s" % (n, c) for c, n in s["refused_callers"]]
    if s.get("unchanged"):
        lines.append("Conditional reads GitHub answered 304 Not Modified (no budget spent): %d." % s["unchanged"])
    if s["cacheable_reads"]:
        lines.append("Reads: %d cacheable, %d repeated an identical read from the 5 minutes before; %d answered from "
                     "the shared cache." % (s["cacheable_reads"], s["repeated_reads_within_5_min"],
                                           o.get("cached", 0)))
    if s["watch_loops"]:
        lines.append("Watch loops started from a shell (`--watch`): %d." % s["watch_loops"])
    lines.append("")
    lines.append("Per hour (calls that reached GitHub):")
    lines += ["  %s  %d" % (h, n) for h, n in s["by_hour"].items()]
    lines.append("")
    lines.append("Top callers:")
    lines += ["  %5d  %s" % (n, c) for c, n in s["callers"]]
    lines.append("")
    lines.append("Top commands:")
    lines += ["  %5d  %s" % (n, c) for c, n in s["commands"]]
    return "\n".join(lines)


def cmd_usage(args) -> int:
    hours = max(0.01, float(getattr(args, "hours", 24.0) or 24.0))
    now = time.time()
    s = summarise(P.read_log(now - hours * 3600.0), hours, now)
    print(json.dumps(s, indent=1) if getattr(args, "json", False) else text(s))
    return 0
