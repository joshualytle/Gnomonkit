"""gnomonkit skills: specialise a core skill in your overlay, and see when core has moved on.

    gnomonkit skills shadow NAME [--overlay DIR]
    gnomonkit skills drift [--overlay DIR]

An overlay skill with the same name as a core skill is a shadow, and it wins: core's skill router and
skill map name the overlay's version. `shadow` copies a core skill into the overlay with a record of
the core version and text it was taken from (it never overwrites an existing skill). `drift` lists
every shadow with the core version it was taken from and whether core's text has changed since, so
a shadowed skill does not silently rot. Exit 0 when every shadow is current, 1 when any needs a look.

The overlay is the one named by --overlay, else the one your personal profile lives in.
"""
from __future__ import annotations

import os

from . import _common as C
from . import _shadow as S
from . import overlay as O

LABELS = {
    "current": "current",
    "changed": "CORE CHANGED since the copy",
    "unrecorded": "no record of where it came from",
    "gone": "core no longer has this skill",
}


def cmd_shadow(args) -> int:
    root = O._overlay_arg(args.overlay)
    name = args.name.strip().lower()
    if not S._NAME.match(name):
        raise C.CommandError("%r is not a skill name (lower-case words joined by hyphens)." % args.name)
    core_text = S.read_text(S.core_skill_path(name))
    if core_text is None:
        raise C.CommandError("core has no skill named %s." % name)
    dest = os.path.join(S.overlay_plugin_dir(root), "skills", name, "SKILL.md")
    if os.path.exists(dest):
        raise C.CommandError("%s already exists; nothing was changed. Edit it, or delete it to start again." % dest, 1)
    C.ensure_dir(os.path.dirname(dest), 0o755)
    C.atomic_write(dest, S.with_record(core_text, C.core_version(), S.text_hash(core_text)), 0o644)
    print("Shadowed core:%s at %s\n(taken from core %s)" % (name, dest, C.core_version()))
    print("Edit it; the agent now loads %s:%s in place of core:%s. Commit it in your overlay." %
          (S.overlay_plugin_name(root), name, name))
    return 0


def cmd_drift(args) -> int:
    root = O._overlay_arg(args.overlay)
    names = S.shadow_names(root)
    if not names:
        print("No overlay skill in %s shares a name with a core skill, so nothing is shadowed." % root)
        return 0
    rows = [S.classify(root, n) for n in names]
    width = max(len(r["name"]) for r in rows)
    print("Shadowed core skills in %s (core is now %s):" % (root, C.core_version()))
    for r in rows:
        src = ("core %s" % r["taken_from"]) if r["taken_from"] else "unknown version"
        print("  %-*s  taken from %-16s  %s" % (width, r["name"], src, LABELS[r["status"]]))
    bad = [r for r in rows if r["status"] != "current"]
    if bad:
        print("\n%d of %d need a look: compare the overlay copy with core's skills/<name>/SKILL.md, fold in what "
              "you want, then refresh the record with `gnomonkit skills drift --accept NAME`." % (len(bad), len(rows)))
    else:
        print("\nAll %d are current." % len(rows))
    return 1 if bad else 0


def cmd_accept(args) -> int:
    root = O._overlay_arg(args.overlay)
    name = args.name.strip().lower()
    path = os.path.join(S.overlay_plugin_dir(root), "skills", name, "SKILL.md")
    mine, core_text = S.read_text(path), S.read_text(S.core_skill_path(name))
    if mine is None or core_text is None:
        raise C.CommandError("%s is not a shadow (it needs a skill of that name in both the overlay and core)." % name)
    C.atomic_write(path, S.with_record(mine, C.core_version(), S.text_hash(core_text)), 0o644)
    print("Recorded %s as reviewed against core %s." % (name, C.core_version()))
    return 0


def register(sub) -> None:
    p = sub.add_parser("skills", help="shadow a core skill in your overlay; list shadows that have drifted",
                       description=__doc__.split("\n\n")[0])
    ps = p.add_subparsers(dest="skills_cmd", metavar="<shadow|drift>")
    q = ps.add_parser("shadow", help="copy a core skill into your overlay, with a record of its source")
    q.add_argument("name", metavar="NAME")
    q.add_argument("--overlay", metavar="DIR", help="default: the overlay your personal profile is in")
    q.set_defaults(func=cmd_shadow)
    q = ps.add_parser("drift", help="list shadowed skills and whether core changed since the copy "
                                    "(exit 1 when any did)")
    q.add_argument("--overlay", metavar="DIR", help="default: the overlay your personal profile is in")
    q.add_argument("--accept", metavar="NAME", dest="accept",
                   help="record NAME as reviewed against the current core text (no listing)")
    q.set_defaults(func=lambda a: cmd_accept(_accept_args(a)) if a.accept else cmd_drift(a))
    p.set_defaults(func=lambda a: (p.print_help(), 0)[1])


def _accept_args(a):
    a.name = a.accept
    return a
