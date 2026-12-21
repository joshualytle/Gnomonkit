"""gnomonkit pref: what you have decided and what is only a default (read-only).

    gnomonkit pref show [KEY] [--group G] [--undecided | --decided] [--json]
    gnomonkit pref check [--json]
    gnomonkit pref migrate [--json]
    gnomonkit pref coverage [--markdown]

`show` lists every preference with its value, where the value comes from and whether anyone decided it.
`check` reports keys no preference accounts for, values that do not fit, looser overrides in use (a later part ignores them)
and files that cannot be read; it exits 1 when it finds any. `migrate` is a dry run: it lists what the first
migration would import from your existing settings and which keys it does not know, and writes nothing.
`coverage` prints the table of preferences and the components that enforce them.

This build only reads. Changing a preference is still `gnomonkit profile set`; nothing here has a write path.
"""
from __future__ import annotations

import json
import os
import sys

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_prefs as P  # noqa: E402
import gk_prefs_catalogue as K  # noqa: E402


def register(sub) -> None:
    p = sub.add_parser("pref", help="what you have decided and what is a default (read-only)",
                       description=__doc__.split("\n\n")[0])
    ps = p.add_subparsers(dest="pref_cmd", metavar="<show|check|migrate|coverage>")
    q = ps.add_parser("show", help="every preference: value, where it comes from, decided or default")
    q.add_argument("key", nargs="?", help="one preference (with its explanation)")
    q.add_argument("--group", choices=K.GROUPS)
    g = q.add_mutually_exclusive_group()
    g.add_argument("--undecided", action="store_true", help="only what is still a default")
    g.add_argument("--decided", action="store_true", help="only what someone set")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_show)
    q = ps.add_parser("check", help="unknown keys, values that do not fit, looser overrides in use, unreadable files")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_check)
    q = ps.add_parser("migrate", help="dry run: what the first migration would import (writes nothing)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_migrate)
    q = ps.add_parser("coverage", help="the preferences and the components that enforce them")
    q.add_argument("--markdown", action="store_true", help="a Markdown table")
    q.set_defaults(func=cmd_coverage)
    p.set_defaults(func=lambda a: (p.print_help(), 0)[1])


def cmd_show(args) -> int:
    r = P.Reader()
    if args.key:
        if args.key not in K.BY_KEY:
            print("unknown preference: %s (see `gnomonkit pref show`)" % args.key, file=sys.stderr)
            return 2
        v = r.get(args.key)
        if args.json:
            print(json.dumps(v.as_dict(), indent=1, default=str))
        else:
            print("%s = %s  [%s]" % (v.key, P.display_text(v.key, v.value), v.source))
            print(r.explain(args.key))
            if v.problem:
                print("problem: %s" % v.problem)
            if v.looser:
                print("looser override in use: %s" % v.looser)
        return 0
    rows = [(p, r.get(p.key)) for p in K.PREFS if not args.group or p.group == args.group]
    if args.undecided:
        rows = [(p, v) for p, v in rows if not v.decided]
    elif args.decided:
        rows = [(p, v) for p, v in rows if v.decided]
    if args.json:
        print(json.dumps([dict(v.as_dict(), group=p.group, tier=p.tier, ask=p.ask) for p, v in rows], indent=1, default=str))
        return 0
    print("Preferences read from %s (%s)" % (r.profile_path, r.profile_why))
    print("%d shown; decided means someone set it, anything else is the default.\n" % len(rows))
    for group in K.GROUPS:
        part = [(p, v) for p, v in rows if p.group == group]
        if not part:
            continue
        print(K.GROUP_TITLES[group])
        for p, v in part:
            print("  %-34s %-26s %s" % (p.key, P.display_text(v.key, v.value)[:26], "set (%s)" % v.source if v.decided else "default"))
        print()
    return 0


def cmd_check(args) -> int:
    res = P.Reader().check()
    if args.json:
        print(json.dumps(res, indent=1))
        return 0 if res["ok"] else 1
    f = res["files"]
    if f:
        print("Personal profile: %s (%s)%s" % (f["personal"], f["personal_from"], "" if f["personal_exists"] else ", not created"))
    for title, items in (("Problems", res["problems"]), ("Keys no preference accounts for", res["unknown"]),
                         ("Looser overrides in use (will be ignored once the readers move)", res["looser"]),
                         ("Components that disagree today", res.get("divergent", []))):
        if items:
            print("\n%s:" % title)
            for i in items:
                print("  - " + i)
    if res["ok"]:
        print("Nothing to report.")
    return 0 if res["ok"] else 1


def cmd_migrate(args) -> int:
    rep = P.Reader().migrate_report()
    if args.json:
        print(json.dumps(rep, indent=1, default=str))
        return 0
    print("Dry run: nothing is written. Source: %s%s" % (rep.get("source", "?"), "" if rep.get("source_exists") else " (not there)"))
    imp = rep["import"]
    print("\nWould import %d value(s):" % len(imp))
    for row in imp:
        print("  %-34s %-24s from %s%s" % (row["key"], P.show(row["value"])[:24], row["from"],
                                          "" if row["differs_from_default"] else " (same as the default)"))
    for title, items in (("Folded", rep["folded"]), ("User-tier values looser than the default (kept, listed once)",
                                                      rep["looser_user_values"]),
                         ("Left out", ["%s: %s" % (x["key"], x["why"]) for x in rep["left_out"]]),
                         ("Unknown keys (reported, not imported)", rep["unknown"]), ("Problems", rep["problems"])):
        if items:
            print("\n%s:" % title)
            for i in items:
                print("  - " + i)
    return 0


def cmd_coverage(args) -> int:
    if args.markdown:
        print("| Key | Tier | Enforced in | Status | Proved by |")
        print("| --- | --- | --- | --- | --- |")
        for p in K.PREFS:
            enf = ", ".join("`%s`" % e for e in p.enforced_in) or "(none yet)"
            if p.later:
                enf += " (arrives in part %d)" % p.later
            print("| `%s` | %s | %s | %s | |" % (p.key, p.tier, enf, p.status))
        print("\nStores: " + ", ".join("`%s`" % s.name for s in K.STORES))
        return 0
    for p in K.PREFS:
        print("%-34s %-6s %s%s" % (p.key, p.tier, ", ".join(p.enforced_in) or "-", " (part %d)" % p.later if p.later else ""))
    return 0
