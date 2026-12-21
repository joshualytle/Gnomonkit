"""gnomonkit whats-new: the release notes the installed plugins carry.

    gnomonkit whats-new                       notes since the versions you were last told about at an update
    gnomonkit whats-new --since 1.70.0        notes after that core version (--plugin picks another plugin)
    gnomonkit whats-new --all                 every note the plugin carries
    gnomonkit whats-new --attention           only behaviour changes, new refusals and steps you must take
    gnomonkit whats-new --json                the same, as data

Attention items come first, then the rest grouped by release, newest first. Settings a recent update asked
about that are still at their default are listed after the notes, with the command that sets them. The session-start notice
after an update shows the first few of the same list; this command never changes what has been seen.
"""
from __future__ import annotations

import json
import os

from . import _common as C
from . import _whatsnew as W


def register(sub) -> None:
    p = sub.add_parser("whats-new", help="release notes: what changed in the installed plugins",
                       description=__doc__.split("\n\n")[0])
    p.add_argument("--since", metavar="VERSION", help="notes after this version of --plugin (default core)")
    p.add_argument("--plugin", default="core", choices=W.PLUGINS, help="the plugin --since is a version of")
    p.add_argument("--all", action="store_true", help="every note the plugin carries")
    p.add_argument("--attention", action="store_true", help="only the notes that need your attention")
    p.add_argument("--json", action="store_true", help="print the entries as JSON")
    p.set_defaults(func=run)


def run(args) -> int:
    notes = W.load_notes()
    current = W.loaded_versions(os.getcwd())
    if args.all:
        entries, what = notes, "every release note"
    elif args.since:
        if not W.vtuple(args.since):
            raise C.CommandError("--since takes a version such as 1.70.0")
        entries = [e for e in notes if args.plugin in e["versions"]
                   and W.vtuple(e["versions"][args.plugin]) > W.vtuple(args.since)]
        what = "release notes after %s %s" % (args.plugin, args.since)
    else:
        last = W.read_last()
        if last:
            entries = W.between(notes, last["from"], last["to"])
            what = "release notes of your last update (%s)" % ", ".join(
                "%s %s -> %s" % (p, last["from"][p], v) for p, v in sorted(last["to"].items()) if p in last["from"])
        else:
            entries = [e for e in notes if any(p in current and W.vtuple(v) == W.vtuple(current[p])
                                               for p, v in e["versions"].items())]
            what = "release notes of the installed versions (%s)" % (
                ", ".join("%s %s" % (p, v) for p, v in sorted(current.items())) or "none found")
        what += "; --since VERSION or --all for more"
    if args.attention:
        entries = [e for e in entries if e.get("attention")]
    waiting = W.waiting_asks()
    if args.json:
        print(json.dumps({"installed": current, "entries": entries,
                          "waiting_settings": [s.key for s in waiting]}, indent=1))
        return 0
    if not entries:
        print("No %s%s." % ("attention items in the " if args.attention else "", what))
    else:
        lines, _left = W.render(entries, attention_only=args.attention, maintenance=args.all)
        print("Gnomonkit: %s.\n" % what)
        print("\n".join(lines))
        upkeep = W.maintenance_count(entries)
        if upkeep and not args.all and not args.attention:
            print("  (and %d maintenance changes: --all lists them)" % upkeep)
    if waiting:
        print("\nSettings a recent update added that still wait for your choice (each works at its default):")
        for s in waiting:
            print("  - %s: %s%s; default %s" % (s.key, s.label, " (%s)" % " | ".join(s.choices) if s.choices else "",
                                              s.default))
        print("Choose with: %s <key>=<value>" % C.command_line("profile", "set"))
    return 0
