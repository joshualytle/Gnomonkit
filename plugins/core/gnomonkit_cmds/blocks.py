"""gnomonkit blocks: every check Gnomonkit adds on top of Claude Code that can stop something.

    gnomonkit blocks [list] [--json]    each block in plain words: what it stops, why, and its level now
    gnomonkit blocks set ID LEVEL       the owner's: keep, warn or off for one block (the board, or a terminal)
    gnomonkit blocks setup              at a terminal: for each block that has a switch, keep, loosen or turn off

A block is a hook that refuses a tool call, a prompt or a session command, or holds a turn. The list comes
from gk_blocks.py, the one place they are defined. A block that guards your own permissions (the grants, the
protected files, the sync gate, the usage share) has no switch here: those have their own commands. Your
choices go in the personal profile (`blocks.*`, `work.approval_watch`). They are the owner's: the board's
Switches section sets one with `blocks set ... --from-board` (logged, with Undo, in `gnomonkit switches`), and
at a terminal `blocks set` or `blocks setup` asks for a typed word. `profile set` refuses `blocks.*` outside a
terminal and the grants guard refuses `blocks set` for agents, so an agent can't switch a check off for you.
`gnomonkit setup security` runs these questions too.
"""
from __future__ import annotations

import json
import os
import sys

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_blocks as B  # noqa: E402

SECURITY_ORDER = 30     # after the grants (10) and folder trust (20)
LEVEL_WORDS = {"keep": "on (blocks)", "warn": "loosened (warns, doesn't block)", "off": "off"}


def register(sub) -> None:
    p = sub.add_parser("blocks", help="every check Gnomonkit adds that can stop something, and how to switch it",
                       description=__doc__.split("\n\n")[0])
    bs = p.add_subparsers(dest="blocks_cmd", metavar="<list|setup>")
    q = bs.add_parser("list", help="each block in plain words, with its level now")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_list)
    q = bs.add_parser("set", help="keep, loosen or turn off one block (the owner's)")
    q.add_argument("id", metavar="ID")
    q.add_argument("level", choices=("keep", "warn", "off"))
    q.add_argument("--from-board", action="store_true", help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_set)
    q = bs.add_parser("setup", help="keep, loosen or turn off each block that has a switch (at a terminal)")
    q.set_defaults(func=cmd_setup)
    p.set_defaults(func=cmd_list, json=False)


def _row(b: dict) -> dict:
    return {"id": b["id"], "name": b["name"], "what": b["what"], "why": b["why"], "off": b["off"],
            "levels": list(b["levels"]), "level": B.level(b["id"]), "switch": len(b["levels"]) > 1}


def cmd_list(args) -> int:
    rows = [_row(b) for b in B.BLOCKS]
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=1))
        return 0
    print("Checks Gnomonkit adds on top of Claude Code that can stop something:\n")
    for r in rows:
        print("%s [%s]" % (r["name"], LEVEL_WORDS.get(r["level"], r["level"]) if r["switch"] else _fixed(r)))
        print("  stops: %s" % r["what"])
        print("  why:   %s" % r["why"])
        print("  off:   %s" % r["off"])
    print("\nChange the ones that have a switch on the board (Switches: guard switches), or with `%s` in a terminal."
          % C.command_line("blocks", "setup"))
    return 0


def _fixed(b: dict) -> str:
    """How a block without a keep/loosen/off switch is labelled: always on, or changed by its own setting."""
    return "always on" if b["off"].startswith("there is no") else "on; changed with its own setting"


def _ask(prompt: str, default: str) -> str:
    sys.stdout.write("%s [%s]: " % (prompt, default))
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise C.CommandError("no answer (end of input); nothing was changed")
    return line.strip().lower() or default


def _value(b: dict, level: str):
    """The value written to the profile for `level` (two keys keep the spelling they had before)."""
    if b["id"] == "approval_watch":
        return {"keep": "on", "warn": "remind", "off": "off"}[level]
    return level


def security_setup(_args=None) -> int:
    if not C.is_terminal():
        raise C.CommandError("refused: the blocks questions are answered by a person who types them. Nothing was "
                             "changed. " + C.OWNER_ROUTE)
    from . import profile as P
    print("Gnomonkit adds these checks on top of Claude Code. For each one that has a switch, say whether to "
          "keep it, loosen it (it warns instead of blocking, where that is possible) or turn it off.\n")
    path, _source = C.personal_profile_path()
    current = P._load_strict(path)
    import copy
    new = copy.deepcopy(current)
    for b in B.BLOCKS:
        if len(b["levels"]) < 2:
            print("%s: %s.\n  stops: %s\n  why:   %s\n  to change: %s\n" % (
                b["name"], _fixed(b), b["what"], b["why"], b["off"]))
            continue
        now = B.level(b["id"])
        print("%s\n  stops: %s\n  why:   %s" % (b["name"], b["what"], b["why"]))
        choices = "/".join(b["levels"])
        while True:
            a = _ask("  %s?" % choices, now)
            if a in b["levels"]:
                break
            print("  Answer one of: %s." % choices)
        if a != now:
            P._set_nested(new, b["key"], _value(b, a))
            print("  -> %s" % LEVEL_WORDS[a])
        print()
    if new == current:
        print("No change.")
        return 0
    P._write_personal(path, current, new)
    print("Saved %s." % path)
    return 0


def cmd_setup(args) -> int:
    return security_setup(args)


WHERE = "Switches: guard switches"
RANK = {"keep": 0, "warn": 1, "off": 2}


def _switchable(block_id: str) -> dict:
    b = B.BY_ID.get(block_id)
    if b is None or len(b["levels"]) < 2 or not b["key"]:
        raise C.CommandError("%r is not a block with a switch (`blocks list` names them)" % block_id)
    return b


def _raw(path: str, key: str):
    from . import profile as P
    table, _, name = key.partition(".")
    t = P._load_strict(path).get(table)
    return t.get(name) if isinstance(t, dict) else None


def _write_raw(path: str, key: str, value) -> None:
    from . import profile as P
    import copy
    current = P._load_strict(path)
    new = copy.deepcopy(current)
    if value is None:
        table, _, name = key.partition(".")
        if isinstance(new.get(table), dict):
            new[table].pop(name, None)
            if not new[table]:
                del new[table]
    else:
        P._set_nested(new, key, value)
    P._write_personal(path, current, new)


def cmd_set(args) -> int:
    from . import switches as SW
    who = SW.owner(args, "blocks set", WHERE)
    b = _switchable(args.id)
    if args.level not in b["levels"]:
        raise C.CommandError("%s can be %s, not %s" % (b["name"], " or ".join(b["levels"]), args.level))
    path, _source = C.personal_profile_path()
    old, new, now = _raw(path, b["key"]), _value(b, args.level), B.level(b["id"])
    print("%s: %s -> %s" % (b["name"], LEVEL_WORDS.get(now, now), LEVEL_WORDS[args.level]))
    SW.confirm(who, "confirm")
    SW.change("blocks-set", who, "%s: %s -> %s" % (b["name"], now, args.level),
              {"id": b["id"], "key": b["key"], "old": old, "new": new},
              lambda: _write_raw(path, b["key"], new), loosened=RANK[args.level] > RANK.get(now, 0))
    print("Saved %s." % path)
    return 0


def _plain(v) -> bool:
    return v is None or (isinstance(v, str) and len(v) <= 20)


def undo_set(u, who) -> str:
    """Put the block's profile value back as it was (taking it out when it was unset). Refused when the value
    has changed since, or the row names a key that is not that block's."""
    bid = (u or {}).get("id")
    b = B.BY_ID.get(bid) if isinstance(bid, str) else None
    if b is None or len(b["levels"]) < 2 or (u or {}).get("key") != b["key"] or not _plain(u.get("old")) \
            or not isinstance(u.get("new"), str) or not _plain(u.get("new")):
        raise C.CommandError("that log row is not a well-formed block change, so it can't be undone")
    path, _source = C.personal_profile_path()
    if _raw(path, b["key"]) != u["new"]:
        raise C.CommandError("%s has changed since, so undoing it would overwrite the later change" % b["name"])
    _write_raw(path, b["key"], u["old"])
    return "%s back to %s" % (b["name"], B.level(b["id"]))
