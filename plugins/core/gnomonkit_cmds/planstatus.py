"""gnomonkit plan: the plan status file (your Claude plan, usage limits, reset times, bill date, included API credit).

    gnomonkit plan status [--json]     every value in plain words, with where it came from and how old it is
    gnomonkit plan refresh [--json]    read what can be read now and write the file (the health check's timer runs
                                       this once a day)
    gnomonkit plan set [--name NAME] [--price USD] [--bill-day N] [--credit USD]
                                       what cannot be read: the plan's name and price, the day of the month you are
                                       billed, the API credit it includes ("" clears a value)

The file and its fields: hooks/gk_planstatus.py. What is read and what you set, and why: docs/PLAN-STATUS.md. A
plan change (name or price) is one finding, queued for you through the owner queue.
"""
from __future__ import annotations

import json
import os
import sys

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_planstatus as PS  # noqa: E402


def register(sub) -> None:
    p = sub.add_parser("plan", help="your Claude plan, usage limits, resets, bill date and API credit, in one file",
                       description=__doc__.split("\n\n")[0])
    ps = p.add_subparsers(dest="plan_cmd", metavar="<status|refresh|set>")
    q = ps.add_parser("status", help="every value with its source and age (changes nothing)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_status)
    q = ps.add_parser("refresh", help="read what can be read now and write the file")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_refresh)
    q = ps.add_parser("set", help="set what cannot be read: plan name, price, bill day, included credit")
    q.add_argument("--name", help="the plan's name, e.g. Pro (\"\" clears it)")
    q.add_argument("--price", help="what the plan costs a month in USD (default: from the plan table)")
    q.add_argument("--bill-day", dest="bill_day", help="the day of the month you are billed, 1-31")
    q.add_argument("--credit", help="the API credit the plan includes each cycle, in USD (0: none; unset: "
                   "unknown, never taken from a table)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_set)
    p.set_defaults(func=cmd_status, json=False)


def _money(raw, what: str):
    if raw is None:
        return None
    if raw.strip() == "":
        return ""
    try:
        v = float(raw.strip().lstrip("$").replace(",", ""))
    except ValueError:
        raise C.CommandError("%s must be a number of dollars, e.g. 20" % what) from None
    if v < 0 or v != v or v in (float("inf"),):
        raise C.CommandError("%s must be zero or more" % what)
    return v


def parse_bill_day(raw):
    if raw is None:
        return None
    if str(raw).strip() == "":
        return ""
    try:
        v = int(str(raw).strip())
    except ValueError:
        raise C.CommandError("--bill-day must be a whole number from 1 to 31") from None
    if not 1 <= v <= 31:
        raise C.CommandError("--bill-day must be a whole number from 1 to 31")
    return v


def _report(args, res: dict) -> int:
    st = res["status"]
    if args.json:
        print(json.dumps({"status": st, "finding": res.get("finding"), "queued": res.get("queued"),
                          "path": PS.path()}, indent=1))
        return 0
    print("\n".join(PS.lines(st)))
    if res.get("finding"):
        f = res["finding"]
        print("\nPlan changed from %s to %s%s" % (f["from"], f["to"], "; queued for you in the owner queue (%s)"
                                                  % res["queued"] if res.get("queued") else ""))
    print("\nsaved %s" % PS.path())
    return 0


def cmd_status(args) -> int:
    st = PS.read()
    if getattr(args, "json", False):
        print(json.dumps({"status": st, "path": PS.path()}, indent=1))
        return 0
    print("\n".join(PS.lines(st)))
    if not st.get("written_at"):
        print("\n(not written yet: `gnomonkit plan refresh` writes it; the health check's timer does once a day)")
    return 0


def _write(fn, **kw) -> dict:
    """A write through the module; a file of a newer format is refused in plain words, never replaced."""
    try:
        return fn(**kw)
    except PS.NewerFormat as e:
        raise C.CommandError(str(e)) from None


def cmd_refresh(args) -> int:
    return _report(args, _write(PS.refresh))


def cmd_set(args) -> int:
    values = {"name": None if args.name is None else args.name.strip()[:60],
              "monthly_usd": _money(args.price, "--price"),
              "bill_day": parse_bill_day(args.bill_day),
              "credit_usd": _money(args.credit, "--credit")}
    if all(v is None for v in values.values()):
        raise C.CommandError("say what to set: --name, --price, --bill-day or --credit")
    return _report(args, _write(PS.set_user, **values))
