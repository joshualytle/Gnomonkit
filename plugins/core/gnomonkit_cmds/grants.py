"""gnomonkit grants: which sessions may start, hand off to, message or stop sessions in which projects.

    gnomonkit grants list [--json]                     the grants, numbered, and any problem with the file
    gnomonkit grants check --from DIR --to DIR --action A [--agent NAME] [--json]   would this be allowed?
    gnomonkit grants add --from PATTERN --to PATTERN [--to ...] [--except PATTERN ...]
                         --actions spawn,handoff,message,stop [--agents claude,assistant]   the owner's
    gnomonkit grants remove N [--expect ID]            the owner's
    gnomonkit grants deny-rules                        the permissions.deny lines for your Claude Code settings

The file is ~/.gnomonkit/grants.toml (GNOMONKIT_HOME moves it). Default deny: with no file, a file with a
problem, or no matching grant, session-dispatch and the interjector refuse when an agent asks them to act.
A PATTERN is an absolute folder, `<dir>/*` (any folder directly under it), `<dir>/**` (any depth), and in
`--to` also `same-project` (the requesting session's own project) or `*` (anywhere).

`add` and `remove` are the owner's: from the board (Switches: grants, on the phone; --from-board with the
board server's token), or at a terminal where you type the word shown on screen. The orchestrator session
carrying out the owner's order (--order "<the owner's words>", decided by role) may only add a grant that lets
its own project start, message, hand off or stop sessions in one sibling project folder, bounded by the
grants file alone (see ORDER_ACTIONS and _order_bounds). Any other caller gets exit 2
and nothing changes. Each change is logged in the switch log with an Undo. The core guard hook also
blocks agents from running them or editing the file. They keep the previous file as grants.toml.bak and
log the change to the dispatch audit log. `list`, `check` and `deny-rules` only read, so anyone may run them.

`gnomonkit setup security` runs this module's questions (security_setup) in a terminal.
"""
from __future__ import annotations

import json
import os
import secrets
import sys

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_grants as G  # noqa: E402

SECURITY_ORDER = 10     # grants first; folder trust follows
HEADER = ("Gnomonkit orchestration grants: which sessions may start, hand off to, message or stop which others.\n"
          "Default deny: no file, a problem in it, or no matching grant means refused.\n"
          "Only the owner changes this file: on the board (Switches: grants) or with `gnomonkit grants`.\n"
          "Comments are not kept; the previous version is saved beside this file as grants.toml.bak.")
LAYOUT = [("", ["version"]), ("grant", []), ("trust", [])]
WORDS = ("allow", "grant", "permit", "confirm", "agree")


def register(sub) -> None:
    p = sub.add_parser("grants", help="orchestration grants: which sessions may start or steer which others",
                       description=__doc__.split("\n\n")[0])
    gs = p.add_subparsers(dest="grants_cmd", metavar="<list|check|add|remove|deny-rules>")
    q = gs.add_parser("list", help="the grants, numbered, and any problem with the file")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_list)
    q = gs.add_parser("check", help="would a session in one folder be allowed to act in another? (changes nothing)")
    q.add_argument("--from", dest="from_", required=True, metavar="DIR", help="the requesting session's folder")
    q.add_argument("--to", required=True, metavar="DIR", help="the folder it would act in")
    q.add_argument("--action", required=True, choices=G.ACTIONS)
    q.add_argument("--agent", default="claude",
                   help="who asks: %s (default: claude)" % ", ".join(G.AGENTS_SUPPORTED))
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_check)
    q = gs.add_parser("add", help="add a grant (the owner's, or the orchestrator's on the owner's order)")
    q.add_argument("--from", dest="from_", required=True, metavar="PATTERN",
                   help="where the requesting session runs: a folder, <dir>/* or <dir>/**")
    q.add_argument("--to", action="append", required=True, metavar="PATTERN",
                   help="where it may act (repeat for more): a folder, <dir>/*, <dir>/**, same-project or *")
    q.add_argument("--except", dest="except_", action="append", default=[], metavar="PATTERN",
                   help="never these, whatever --to says (repeat for more)")
    q.add_argument("--actions", required=True, help="comma-separated: %s, or all" % ", ".join(G.ACTIONS))
    q.add_argument("--agents", default="claude", help="comma-separated, who the grant is for: %s (default: claude)"
                        % ", ".join(G.AGENTS_SUPPORTED))
    _owner_flags(q)
    q.set_defaults(func=cmd_add)
    q = gs.add_parser("remove", help="remove grant N, as numbered by `list` (the owner's)")
    q.add_argument("number", type=int)
    q.add_argument("--expect", default="", metavar="ID",
                   help="refuse unless grant N is still the one with this id (`list --json` shows it)")
    _owner_flags(q)
    q.set_defaults(func=cmd_remove)
    q = gs.add_parser("deny-rules", help="the permissions.deny lines to add to your Claude Code user settings")
    q.set_defaults(func=cmd_deny_rules)
    p.set_defaults(func=cmd_list)


# ---- reading -------------------------------------------------------------------------------------
def _status_line(loaded) -> str:
    if loaded.status == "missing" and loaded.default:
        return ("not created yet, so the default grant applies: sessions in any project under %s may start, hand "
                "off to, message and stop sessions in any other project there (`%s` lets you confirm it or choose "
                "something stricter)" % (loaded.default, C.command_line("setup", "security")))
    if loaded.status == "missing":
        return ("not created yet and no projects root is set, so everything is refused (`%s` sets it up)"
                % C.command_line("setup", "security"))
    if not loaded.ok:
        return "%s, so everything is refused until it is fixed:" % loaded.status
    if not loaded.grants:
        return "no grants: you chose to refuse every request from a session"
    return "%d grant%s" % (len(loaded.grants), "" if len(loaded.grants) == 1 else "s")


def _grant_lines(g) -> list:
    out = [("%2d. from %s" % (g.index, g.from_.raw)) if g.index else (" -  from %s  (default)" % g.from_.raw),
           "    to   %s" % ", ".join(p.raw for p in g.to)]
    if g.except_:
        out.append("    except %s" % ", ".join(p.raw for p in g.except_))
    ignored = [a for a in g.agents if a not in G.AGENTS_SUPPORTED]
    out.append("    may  %s  (agents: %s%s)" % (", ".join(g.actions), ", ".join(g.agents),
                                                "; %s not supported yet, ignored" % ", ".join(ignored) if ignored
                                                else ""))
    return out


def cmd_list(args) -> int:
    loaded = G.load()
    trust = (loaded.data or {}).get("trust") if isinstance(loaded.data, dict) else None
    if getattr(args, "json", False):
        print(json.dumps({"path": loaded.path, "status": loaded.status, "problems": loaded.problems,
                          "default_root": loaded.default,
                          "grants": [dict(g.source, number=g.index, id=grant_id(g.source)) for g in loaded.grants],
                          "trust_tables": len(trust) if isinstance(trust, list) else 0}, indent=1))
        return 0
    print("Grants file: %s" % loaded.path)
    print("Status:      %s" % _status_line(loaded))
    for problem in (loaded.problems if loaded.status not in ("ok", "missing") else []):
        print("  - " + problem)
    for g in loaded.grants:
        print("\n".join(_grant_lines(g)))
    if isinstance(trust, list) and trust:
        print("Folder-trust levels: %d [[trust]] table%s (`gnomonkit trust status` shows them)"
              % (len(trust), "" if len(trust) == 1 else "s"))
    print("Run outside a Claude Code session (a person at a terminal), dispatch and the interjector don't check "
          "grants: you need no permission from yourself.")
    return 0


def cmd_check(args) -> int:
    d = G.decide(G.repo_root(args.from_), G.repo_root(args.to), args.action, args.agent)
    if args.json:
        print(json.dumps(d.as_dict(), indent=1))
    elif d.allowed:
        print("allowed by %s: a session in %s may %s in %s" % (d.reason if d.status == "default" else "grant %d" % d.grant,
                                                               d.from_dir, args.action, d.to_dir))
    else:
        print(G.refusal_text(d, _prog()))
    return 0 if d.allowed else 2


def _prog() -> str:
    return C.command_line()


# ---- writing -------------------------------------------------------------------------------------
def _store_pattern(raw: str, field: str) -> str:
    """A pattern as the file keeps it: resolved, forward slashes. ValueError says what is wrong."""
    s = str(raw).strip()
    if s in (G.ANYWHERE, G.SAME_PROJECT):
        G.parse_pattern(s, field)
        return s
    t = s.replace("\\", "/")
    suffix = ""
    for end in ("/**", "/*"):
        if t.endswith(end):
            suffix, t = end, t[:-len(end)] or "/"
            break
    if not os.path.isabs(os.path.expanduser(t)) and not (len(t) == 2 and t[1] == ":"):
        raise ValueError("%s: %r is not an absolute path" % (field, s))
    stored = G.resolve(t if not (len(t) == 2 and t[1] == ":") else t + "/")
    stored = stored.rstrip("/") + suffix if suffix else stored
    G.parse_pattern(stored, field)
    return stored


def _split(raw: str) -> list:
    return [x.strip() for x in str(raw or "").split(",") if x.strip()]


def build_grant(from_, to, except_=(), actions=(), agents=("claude",)) -> dict:
    """One [[grant]] table, every entry checked and stored resolved. ValueError says what is wrong."""
    actions = list(G.ACTIONS) if [a.lower() for a in actions] == ["all"] else [a.lower() for a in actions]
    bad = [a for a in actions if a not in G.ACTIONS]
    if not actions or bad:
        raise ValueError("actions must be some of: %s (or all)%s" % (", ".join(G.ACTIONS),
                                                                    "; not %s" % ", ".join(bad) if bad else ""))
    g = {"from": _store_pattern(from_, "from"), "to": [_store_pattern(t, "to") for t in to]}
    if except_:
        g["except"] = [_store_pattern(x, "except") for x in except_]
    g["actions"] = [a for a in G.ACTIONS if a in actions]
    g["agents"] = [a.lower() for a in agents] or ["claude"]
    status, problems, _ = G.check({"version": G.VERSION, "grant": [g]})
    if status != "ok":
        raise ValueError("; ".join(p.replace("grant 1: ", "") for p in problems))
    return g


def _writable() -> tuple:
    """(loaded, data) for a rewrite. A file that exists but can't be read or checked is never overwritten:
    that would lose whatever is in it."""
    loaded = G.load()
    if loaded.status == "missing":
        return loaded, {"version": G.VERSION}
    if not loaded.ok:
        raise C.CommandError("%s is %s, so it is left as it is: %s. Fix it in an editor, or move it aside and run "
                             "`%s`." % (loaded.path, loaded.status, "; ".join(loaded.problems),
                                        C.command_line("setup", "security")))
    return loaded, dict(loaded.data)


def render(data: dict) -> str:
    out = {k: v for k, v in data.items() if not (k == "grant" and not v)}
    out["version"] = G.VERSION
    return C.dumps(out, LAYOUT, HEADER)


def save(data: dict, event: dict) -> str:
    """Back up the old file, write the new one atomically (0600), log the change. Returns the path."""
    path = G.grants_path()
    text = render(data)
    status, problems, _ = G.check(G.parse_toml(text))
    if status != "ok":     # never write a file the readers would refuse
        raise C.CommandError("the new grants would not pass the check (%s); nothing was changed" % "; ".join(problems))
    try:
        with open(path, "rb") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = None
    if old is not None:
        C.atomic_write(path + ".bak", old)
    C.atomic_write(path, text)
    if not G.audit_append(dict(event, grants=len(data.get("grant") or []))):
        print("gnomonkit: the change was made but could not be logged to %s" % G.audit_path(), file=sys.stderr)
    return path


def confirm_word(kind: str = "grant") -> str:
    """A word to type, new each time, so a script that pipes in a fixed answer doesn't fit."""
    return "%s-%04d" % (kind if kind in WORDS else "confirm", secrets.randbelow(10000))


def _owner_flags(q) -> None:
    import argparse
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)
    q.add_argument("--order", default="", metavar="WORDS",
                   help="the orchestrator session only: the owner's words that order this change")


WHERE = "Switches: grants"


def _toml_block(g: dict) -> str:
    return C.dumps({"grant": [g]}, [("grant", [])]).strip()


def grant_id(g: dict) -> str:
    """A short id for one grant's content, so the board can say which grant it means when the numbers move."""
    import hashlib
    raw = json.dumps(g, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _one_line(g: dict) -> str:
    return "from %s to %s%s may %s" % (g.get("from"), ", ".join(g.get("to") or []),
                                       " except %s" % ", ".join(g["except"]) if g.get("except") else "",
                                       ", ".join(g.get("actions") or []))


# What an orchestrator's order may let its own project do in one other project: start, message, hand off and
# stop sessions there. Anything wider (another source, a wildcard, the root, an exception, another agent, a
# removal, the first grants file, a change to which project the grants name as the orchestrator) is the owner's.
ORDER_ACTIONS = ("spawn", "message", "handoff", "stop")
ORDER_REFUSED = ("refused: an order may only add a grant that lets the orchestrator's own project (%s) start, "
                 "message, hand off or stop sessions in one sibling project folder (a folder beside it, in the same "
                 "parent folder), for the "
                 "default agent; %s. Anything wider is the owner's, on the board (Switches: grants, on the phone): "
                 "tell the owner what you need and why. Nothing was changed.")


def _order_bounds(args, who: dict, loaded, data: dict, g: dict) -> None:
    """Refuse an order's grant that is anything but the one narrow form (see ORDER_ACTIONS)."""
    own = str(who.get("project") or "")

    def no(why):
        raise C.CommandError(ORDER_REFUSED % (own or "unknown", why))

    if not own:
        no("no orchestrator project is known")
    if loaded.status == "missing":
        no("there is no grants file yet, and the first one replaces the default grant")
    if str(args.from_).strip().replace("\\", "/").endswith(("/*", "/**")) or G.norm(g["from"]) != G.norm(own):
        no("`--from` must be exactly %s" % own)
    if len(args.to or []) != 1:
        no("`--to` must name exactly one project folder")
    raw = str(args.to[0]).strip().replace("\\", "/")
    to = g["to"][0]
    if (raw in (G.ANYWHERE, G.SAME_PROJECT) or any(c in raw for c in "*?[")
            or any(c in to for c in "*?[") or to.endswith(("/*", "/**"))):
        no("`--to` must be one project folder, not a pattern")
    # The bound is read from the grants file alone, the one file the guard keeps every agent off: the parent
    # folder of the project it names as the orchestrator. No profile, record, environment name or plugin
    # option is read here, since a session can write those. The target is resolved (links and junctions
    # followed) and must be an existing folder directly inside that parent.
    orch, why = G.orchestrator_from_grants(loaded)
    if not orch:
        no("the grants file names no orchestrator project (%s). The owner adds that on the board (Switches: "
           "grants): a grant from %s that may start and message sessions in another project. Picking the "
           "orchestrator under Usage limits alone does not name it here" % (why, own))
    if G.norm(orch) != G.norm(own):
        no("the grants file names %s as the orchestrator project, not %s" % (orch, own))
    parent = G.root_ok(os.path.dirname(G.resolve(orch)))
    if not parent:
        no("the orchestrator project's parent folder is a drive root, the home folder or missing")
    if not os.path.isdir(to):
        no("%s is not an existing folder" % to)
    real = G.resolve(os.path.realpath(to))
    if G.norm(os.path.dirname(real)) != G.norm(parent):
        no("%s is not a folder directly inside %s, the orchestrator project's parent folder" % (real, parent))
    if G.norm(real) == G.norm(own):
        no("`--to` is the orchestrator's own folder")
    if args.except_:
        no("an order takes no `--except`")
    if [a.lower() for a in _split(args.agents)] not in ([], ["claude"]):
        no("an order is for the default agent only")
    wide = [a for a in g["actions"] if a not in ORDER_ACTIONS]
    if wide:
        no("not %s" % ", ".join(wide))
    after = dict(data, grant=list(data.get("grant") or []) + [g])
    status, problems, grants = G.check(after)
    now = G.Loaded(loaded.path, status, problems, grants, after)
    if (G.grant_candidates(now) != G.grant_candidates(loaded)
            or G.orchestrator_from_grants(now)[0] != G.orchestrator_from_grants(loaded)[0]):
        no("this grant would change which projects the grants name as the orchestrator (%s now, %s after)"
           % (", ".join(G.grant_candidates(loaded)) or "none", ", ".join(G.grant_candidates(now)) or "none"))


def cmd_add(args) -> int:
    from . import switches as SW
    who = SW.owner_or_order(args, "grants add", WHERE)
    try:
        g = build_grant(args.from_, args.to, args.except_, _split(args.actions), _split(args.agents))
    except ValueError as e:
        raise C.CommandError(str(e)) from None
    loaded, data = _writable()
    if who["via"] == "order":
        _order_bounds(args, who, loaded, data, g)
    print("This grant will be added to %s:\n" % loaded.path)
    print(_toml_block(g) + "\n")
    print("It lets a session whose project matches `from` %s in the projects `to` names."
          % ", ".join(g["actions"]))
    SW.confirm(who, confirm_word("grant"))
    data["grant"] = list(data.get("grant") or []) + [g]
    ev = {"event": "grants-add", "grant": g, "via": who["via"]}
    paths = []
    SW.change("grants-add", who, "add grant " + _one_line(g), {"grant": g},
              lambda: paths.append(save(data, ev)), loosened=True)
    print("Added as grant %d in %s." % (len(data["grant"]), paths[0]))
    return 0


def cmd_remove(args) -> int:
    from . import switches as SW
    who = SW.owner_or_order(args, "grants remove", WHERE)
    if who["via"] == "order":
        raise C.CommandError("refused: an order only adds a grant; removing one is the owner's, on the board "
                             "(Switches: grants, on the phone). Tell the owner which grant and why. Nothing was "
                             "changed.")
    loaded, data = _writable()
    grants = list(data.get("grant") or [])
    if not 1 <= args.number <= len(grants):
        raise C.CommandError("there is no grant %d (%d in the file; `grants list` numbers them)"
                             % (args.number, len(grants)))
    if args.expect and grant_id(grants[args.number - 1]) != args.expect.strip():
        raise C.CommandError("grant %d is no longer the one with id %s (the grants changed since the list was "
                             "read); reload the list and try again. Nothing was changed." % (args.number, args.expect))
    print("This grant will be removed from %s:\n" % loaded.path)
    print(_toml_block(grants[args.number - 1]) + "\n")
    SW.confirm(who, confirm_word("confirm"))
    gone = grants.pop(args.number - 1)
    data["grant"] = grants
    SW.change("grants-remove", who, "remove grant " + _one_line(gone), {"grant": gone},
              lambda: save(data, {"event": "grants-remove", "grant": gone, "via": who["via"]}))
    print("Removed. %d grant%s left." % (len(grants), "" if len(grants) == 1 else "s"))
    return 0


def _checked_grant(u) -> dict:
    """The grant an undo row names, rebuilt through build_grant so a damaged or forged row can't write a grant
    the add command would not have written."""
    g = u.get("grant") if isinstance(u, dict) else None
    if not isinstance(g, dict):
        raise C.CommandError("that log row names no grant, so it can't be undone")
    try:
        same = build_grant(g.get("from"), list(g.get("to") or []), list(g.get("except") or []),
                           list(g.get("actions") or []), list(g.get("agents") or ["claude"]))
    except (ValueError, TypeError, AttributeError) as e:
        raise C.CommandError("the grant in that log row is not valid (%s), so it can't be undone" % e) from None
    if same != g:
        raise C.CommandError("the grant in that log row is not in the form the grants command writes, so it can't "
                             "be undone")
    return g


def undo_add(u, who) -> str:
    g = _checked_grant(u)
    _loaded, data = _writable()
    grants = list(data.get("grant") or [])
    if g not in grants:
        raise C.CommandError("that grant is no longer in the file (it was removed or changed since), so there is "
                             "nothing to undo")
    grants.remove(g)
    data["grant"] = grants
    save(data, {"event": "grants-remove", "grant": g, "via": who["via"], "undo": True})
    return "removed grant " + _one_line(g)


def undo_remove(u, who) -> str:
    g = _checked_grant(u)
    _loaded, data = _writable()
    grants = list(data.get("grant") or [])
    if g in grants:
        raise C.CommandError("that grant is in the file again already, so there is nothing to undo")
    data["grant"] = grants + [g]
    save(data, {"event": "grants-add", "grant": g, "via": who["via"], "undo": True})
    return "added grant " + _one_line(g) + " back"


# ---- Claude Code's own deny rules ------------------------------------------------------------------
def _rule_path(path: str) -> str:
    """A path as a Claude Code permission rule writes it: ~/ under the home folder, else //absolute."""
    p = G.resolve(path)
    home = G.resolve(os.path.expanduser("~"))
    if G.norm(p).startswith(G.norm(home).rstrip("/") + "/"):
        return "~/" + p[len(home.rstrip("/")) + 1:]
    if len(p) > 1 and p[1] == ":":
        p = "/" + p[0].lower() + p[2:]
    return "/" + p if p.startswith("/") else "//" + p


SESSION_COMMANDS = ("claude --bg", "claude stop", "claude kill", "claude rm", "claude attach", "claude respawn")


def deny_rules() -> list:
    """Edits to the grants file, and the session commands an agent would otherwise type into a shell
    itself: session-dispatch runs them after checking the grants, so a tool call never needs to."""
    rp = _rule_path(G.grants_path())
    return (["Edit(%s)" % rp, "Write(%s)" % rp]
            + ["%s(%s *)" % (tool, c) for tool in ("Bash", "PowerShell") for c in SESSION_COMMANDS])


def cmd_deny_rules(_args) -> int:
    print_deny_rules()
    return 0


def print_deny_rules() -> None:
    rules = deny_rules()
    print("Claude Code can refuse these itself: an edit to the grants file, and a session command typed straight "
          "into a shell (session-dispatch runs those after checking the grants). Add these lines to permissions.deny "
          "in your user settings (~/.claude/settings.json), or with /permissions in a terminal session. Gnomonkit "
          "never edits settings files for you:\n")
    print('  "permissions": {\n    "deny": [\n%s\n    ]\n  }' % ",\n".join('      "%s"' % r for r in rules))
    print("\nNone of this is a sandbox: an agent with an unrestricted shell can still reach the file by means no "
          "rule foresees. The rules and the guard hook stop the plain cases; the terminal rule makes a deliberate "
          "change need you; the audit log (%s) shows what happened." % G.audit_path())


# ---- gnomonkit setup security ----------------------------------------------------------------------
INTRO = """\
== Orchestration grants: Gnomonkit's check, on top of Claude Code ==

Plain Claude Code lets a session start, message or stop any other session. Gnomonkit adds a check: when
an agent (not you) asks to start a session, hand off to a fresh one, message one or stop one, the check
looks at where the asking session's project is and where the other session's project is, and refuses
unless a grant here allows it. A refusal always says it comes from Gnomonkit's grants check.

  spawn    start a session in a project         handoff  start a fresh session seeded with a handoff
  message  comment on, block or hold a session  stop     stop a session

The default Gnomonkit offers, and uses until you choose (when it knows your projects folder):

  from <projects folder>/**  to <projects folder>/**   all four actions
      any session in any project under your projects folder, at any depth (group folders and projects
      you add later included), may act in any other project there; nothing outside it.

Stricter choices: a session acts only in its own project; only some of the four actions; some projects
off limits; or nothing at all (every request from a session refused).

Run by you in a plain terminal, nothing is checked. An agent may not change grants: the guard hook
blocks it and these commands need your terminal.
"""


def _ask(prompt: str, default: str = "") -> str:
    shown = " [%s]" % default if default else ""
    sys.stdout.write("%s%s: " % (prompt, shown))
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise C.CommandError("no answer (end of input); nothing was changed")
    return line.strip() or default


def _yes(prompt: str, default: bool = False) -> bool:
    while True:
        a = _ask(prompt + (" (y/N)" if not default else " (Y/n)")).lower()
        if not a:
            return default
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False
        print("  Answer y or n.")


def _roots() -> list:
    default = G.default_root() or ""
    while True:
        raw = _ask("Which folders hold your projects? Absolute paths, separated by ';' (empty: none)", default)
        if not raw:
            return []
        roots, bad = [], []
        for r in (x.strip() for x in raw.split(";")):
            if not r:
                continue
            p = os.path.expanduser(r)
            if os.path.isabs(p) and os.path.isdir(p):
                roots.append(G.resolve(p))
            else:
                bad.append(r)
        if not bad and roots:
            return roots
        print("  Not an existing folder (give absolute paths): %s" % ", ".join(bad or [raw]))


def _actions() -> list:
    names = ", ".join("%d %s" % (i, a) for i, a in enumerate(G.ACTIONS, 1))
    while True:
        raw = _ask("Which actions? Numbers or names, separated by ',' (%s)" % names, "all")
        picked = []
        for x in _split(raw):
            x = x.lower()
            if x == "all":
                picked = list(G.ACTIONS)
                break
            if x.isdigit() and 1 <= int(x) <= len(G.ACTIONS):
                x = G.ACTIONS[int(x) - 1]
            if x not in G.ACTIONS:
                picked = []
                break
            picked.append(x)
        if picked:
            return [a for a in G.ACTIONS if a in picked]
        print("  Choose from: %s, or all." % names)


def _off_limits(roots: list) -> list:
    while True:
        raw = _ask("Is any project off limits (no session may act in it)? Folder names under those folders, or "
                   "paths, separated by ',' (empty: none)")
        out, missing = [], []
        for x in _split(raw):
            p = os.path.expanduser(x)
            if os.path.isabs(p):
                out.append(G.resolve(p))
                continue
            hits = [G.resolve(os.path.join(r, x)) for r in roots if os.path.isdir(os.path.join(r, x))]
            out += hits
            if not hits:
                missing.append(x)
        if not missing:
            return sorted(set(out), key=out.index)
        print("  Not found under %s: %s. Give a folder name that exists there, or a path."
              % (" or ".join(roots), ", ".join(missing)))


def plan_grants(roots: list, cross: bool, actions: list, off_limits: list, orchestrator: str = "") -> list:
    """The grants setup writes: one per projects folder, `/**` on both sides so projects in group folders
    and projects added later are covered without another grant. With `orchestrator` (a project folder) and
    cross-project grants, one more: that project to every projects folder's `/**`, which is what names it as
    the orchestrator project (gk_grants.orchestrator_from_grants) and keeps a project added later covered."""
    to = [G.pattern_text(r, "descendants") for r in roots] if cross else [G.SAME_PROJECT]
    grants = [build_grant(G.pattern_text(r, "descendants"), to, off_limits, actions) for r in roots]
    if cross and orchestrator:
        grants.append(build_grant(G.pattern_text(orchestrator, "exact"), to, off_limits, actions))
    return grants


def _orchestrator_default(roots: list) -> str:
    """The project setup proposes as the orchestrator: the one picked on the board, else the project this
    terminal is in, when it sits under one of the projects folders; "" when neither does."""
    cands = []
    try:
        import gk_usage as U
        cands.append(U.orchestrator_project()[0])
    except Exception:  # noqa: BLE001 - no pick readable: fall through to the folder
        pass
    cands.append(G.repo_root(os.getcwd()))
    for c in cands:
        if c and _project_under(c, roots):
            return G.resolve(c)
    return ""


def _project_under(path: str, roots: list) -> bool:
    p = G.norm(G.resolve(path))
    return os.path.isdir(path) and any(p != G.norm(r) and G._under(p, G.norm(r)) for r in roots)


def _orchestrator(roots: list, off_limits: list) -> str:
    """Ask which project is the orchestrator (empty: none), until the answer is a project under a projects
    folder that is not off limits."""
    default = _orchestrator_default(roots)
    if default and G.norm(default) in {G.norm(o) for o in off_limits}:
        default = ""
    while True:
        raw = _ask("Which project is your orchestrator, the one whose sessions start and message the others? "
                   "A path, or a folder name under those folders (empty: none)", default)
        if not raw:
            return ""
        p = os.path.expanduser(raw)
        if not os.path.isabs(p):
            hits = [os.path.join(r, raw) for r in roots if os.path.isdir(os.path.join(r, raw))]
            p = hits[0] if hits else p
        if os.path.isabs(p) and _project_under(p, roots) and G.norm(G.resolve(p)) not in {G.norm(o) for o in off_limits}:
            return G.resolve(p)
        print("  Not a project under %s (and not off limits): give a path or a folder name that exists there."
              % " or ".join(roots))


def _write(loaded, grants: list, event: dict) -> int:
    data = dict(loaded.data) if loaded.ok else {"version": G.VERSION}
    data["grant"] = grants
    print("\nThis will be %s:\n" % loaded.path)
    print(render(data))
    C.require_tty(confirm_word("allow"))
    path = save(data, event)
    print("Written: %s\n" % path)
    with open(path, encoding="utf-8") as fh:
        print(fh.read())
    print_deny_rules()
    return 0


def _none(loaded) -> int:
    """Record "nothing allowed": a file with no grants, so a missing file's default never applies."""
    print("Every request from a session will be refused until you add a grant.")
    return _write(loaded, [], {"event": "grants-setup", "choice": "none"})


def security_setup(_args) -> int:
    if not C.is_terminal():
        raise C.CommandError("refused: the grants questions are answered by a person who types them. Nothing was "
                             "changed. " + C.OWNER_ROUTE)
    print(INTRO)
    loaded = G.load()
    if loaded.status not in ("ok", "missing"):
        print("Your grants file has a problem, so everything is refused until it is fixed:")
        for p in loaded.problems:
            print("  - " + p)
        print("Fix %s in an editor, or move it aside and run this again. Grants unchanged." % loaded.path)
        print_deny_rules()
        return 0
    if loaded.ok and loaded.grants:
        print("Your grants now (%s):" % loaded.path)
        for g in loaded.grants:
            print("\n".join(_grant_lines(g)))
        if not _yes("Replace them with new answers?"):
            print("Grants unchanged.\n")
            print_deny_rules()
            return 0
    elif loaded.ok:
        print("Your grants file has no grants: every request from a session is refused.\n")
    elif loaded.default:
        print("You have no grants file yet, so the default grant applies to %s/**.\n" % loaded.default)
    else:
        print("You have no grants file and no projects folder is set, so every request from a session is "
              "refused.\n")
    roots = _roots()
    if not roots:
        if _yes("No projects folder given. Record that every request from a session is refused?", True):
            return _none(loaded)
        print("Grants unchanged.\n")
        print_deny_rules()
        return 0
    shown = " and ".join("%s/**" % r.rstrip("/") for r in roots)
    if _yes("Approve the default: sessions in any project under %s may start, hand off to, message and stop "
            "sessions in any other project there?" % shown, True):
        cross, actions, off = True, list(G.ACTIONS), _off_limits(roots)
    elif _yes("Choose something stricter? (no: refuse every request from a session)", True):
        cross = _yes("May a session in one project start or steer sessions in your OTHER projects? "
                     "(no: only in its own project)", False)
        actions = _actions()
        off = _off_limits(roots)
    else:
        return _none(loaded)
    try:
        grants = plan_grants(roots, cross, actions, off, _orchestrator(roots, off) if cross else "")
    except ValueError as e:
        raise C.CommandError("those answers don't make a valid grant (%s); nothing was changed" % e) from None
    return _write(loaded, grants, {"event": "grants-setup", "cross_project": cross, "actions": actions,
                                   "orchestrator": len(grants) > len(roots)})
