"""gnomonkit paused: the projects dispatch leaves alone (the dispatch.paused_projects setting).

    gnomonkit paused [list] [--json]       the entries as they stand (changes nothing)
    gnomonkit paused set FOLDER on|off     pause a project or take it off the list (the owner's: the board, or a
                                           terminal)

A paused project gets no session resumed after a usage limit, no keep-working prompt and no relay, and a
planning session puts it last. FOLDER is a project folder's name or its absolute path; `off` removes every
entry naming that folder (by path or by its name), and when another entry still covers it (a parent folder,
or the folder's name) says which. `set` is the owner's switch: the board's pause action
(`/api/pause`, `--from-board` with the board server's token) or a terminal where the owner types the word
shown. Each change is logged in the switch log with Undo (`gnomonkit switches`). The setting lives in the
personal profile's [dispatch] table; when the environment variable GNOMONKIT_DISPATCH_PAUSED_PROJECTS is set it
wins over the profile, and `set` says so.
"""
from __future__ import annotations

import copy
import json
import ntpath
import os
import posixpath

from . import _common as C

KEY = "dispatch.paused_projects"
ENV = "GNOMONKIT_DISPATCH_PAUSED_PROJECTS"
WHERE = "Projects: pause"
MAX_FOLDER = 260


def register(sub) -> None:
    p = sub.add_parser("paused", help="the projects dispatch leaves alone, and the owner's switch to change them",
                       description=__doc__.split("\n\n")[0])
    ps = p.add_subparsers(dest="paused_cmd", metavar="<list|set>")
    q = ps.add_parser("list", help="the paused projects (changes nothing)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_list)
    q = ps.add_parser("set", help="pause a project, or take it off the list (the owner's)")
    q.add_argument("folder", metavar="FOLDER")
    q.add_argument("state", choices=("on", "off"))
    q.add_argument("--from-board", action="store_true", help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_set)
    p.set_defaults(func=cmd_list, json=False)


def entries(raw) -> list:
    """The setting as a list: a list of text, or one comma-separated string (dispatch reads it the same way)."""
    items = raw if isinstance(raw, list) else str(raw or "").split(",")
    return [str(x).strip() for x in items if str(x).strip()]


def _key(p: str) -> str:
    p = str(p).strip().replace("\\", "/").rstrip("/")
    return p.casefold() if os.name == "nt" or ":" in p[:2] else p


def _base(p: str) -> str:
    return posixpath.basename(str(p).strip().replace("\\", "/").rstrip("/"))


def names(entry: str, folder: str) -> bool:
    """Whether an entry names `folder`: the same path, or the folder's own name."""
    e, f = _key(entry), _key(folder)
    if e == f:
        return True
    is_path = "/" in str(entry).replace("\\", "/") or ntpath.isabs(entry)
    return not is_path and e == _key(_base(folder))


def covers(entry: str, folder: str) -> bool:
    """Whether an entry keeps `folder` paused as dispatch reads it (interjector limitresume.is_paused): the
    folder's own name (or `<name>.worktrees`) anywhere in its path, or an absolute folder at or above it."""
    e = str(entry).strip()
    if not e or not str(folder).strip():
        return False
    f = _key(folder)
    if ntpath.isabs(e) or posixpath.isabs(e.replace("\\", "/")):
        n = _key(e)
        return f == n or f.startswith(n + "/") or f.startswith(n + ".worktrees")
    low = _key(e)
    return any(p in (low, low + ".worktrees") for p in (_key(x) for x in f.split("/") if x))


def _raw(path: str):
    from . import profile as P
    t = P._load_strict(path).get("dispatch")
    return t.get("paused_projects") if isinstance(t, dict) else None


def _write(path: str, value) -> None:
    from . import profile as P
    current = P._load_strict(path)
    new = copy.deepcopy(current)
    if value is None:
        if isinstance(new.get("dispatch"), dict):
            new["dispatch"].pop("paused_projects", None)
            if not new["dispatch"]:
                del new["dispatch"]
    else:
        P._set_nested(new, KEY, list(value))
    P._write_personal(path, current, new)


def _folder(raw: str) -> str:
    f = str(raw or "").strip()
    if not f or f.startswith("-") or len(f) > MAX_FOLDER or any(c in f for c in ",\r\n\0"):
        raise C.CommandError("FOLDER must be a project folder's name or absolute path (no commas, at most %d "
                             "characters)" % MAX_FOLDER)
    return f


def view() -> dict:
    path, _source = C.personal_profile_path()
    try:
        raw = _raw(path)
    except C.CommandError:
        raw = None
    env = (os.environ.get(ENV) or "").strip()
    return {"paused": entries(env if env else raw), "from_env": bool(env), "profile": entries(raw)}


def cmd_list(args) -> int:
    v = view()
    if getattr(args, "json", False):
        print(json.dumps(v, indent=1))
        return 0
    if not v["paused"]:
        print("No paused projects.")
    for e in v["paused"]:
        print(e)
    if v["from_env"]:
        print("(set by %s, which wins over the profile)" % ENV)
    return 0


def cmd_set(args) -> int:
    from . import switches as SW
    who = SW.owner(args, "paused set", WHERE)
    folder = _folder(args.folder)
    path, _source = C.personal_profile_path()
    raw = _raw(path)
    old = entries(raw)
    if args.state == "on":
        if any(names(e, folder) for e in old):
            print("%s is already paused." % folder)
            return 0
        new = old + [folder]
        summary = "paused %s" % folder
    else:
        new = [e for e in old if not names(e, folder)]
        keeps = next((e for e in new if covers(e, folder)), None)
        if new == old:
            if keeps:
                print("%s stays paused: the entry %s covers it, so nothing changed. Resume %s to take it off."
                      % (folder, keeps, keeps))
            else:
                print("%s is not on the paused list; nothing to change." % folder)
            return 0
        summary = "resumed %s" % folder
        if keeps:
            summary += " (it stays paused: the entry %s covers it)" % keeps
    print(summary)
    SW.confirm(who, "confirm")
    SW.change("paused-set", who, summary, {"old": raw if raw is None else old, "new": new},
              lambda: _write(path, new), loosened=False)
    print("Saved %s." % path)
    if (os.environ.get(ENV) or "").strip():
        print("Note: %s is set in this environment and wins over the profile until it is removed." % ENV)
    return 0


def _plain(v) -> bool:
    return v is None or (isinstance(v, list) and len(v) <= 200
                         and all(isinstance(x, str) and 0 < len(x) <= MAX_FOLDER for x in v))


def undo_set(u, who) -> str:
    """Put the paused list back as it was (taking the key out when it was unset). Refused when the list has
    changed since, or the row is not a well-formed pause change."""
    u = u if isinstance(u, dict) else {}
    if not _plain(u.get("old")) or not isinstance(u.get("new"), list) or not _plain(u.get("new")):
        raise C.CommandError("that log row is not a well-formed pause change, so it can't be undone")
    path, _source = C.personal_profile_path()
    if entries(_raw(path)) != u["new"]:
        raise C.CommandError("the paused list has changed since, so undoing it would overwrite the later change")
    _write(path, u["old"])
    return "paused projects back to %s" % (", ".join(u["old"]) if u["old"] else "none")
