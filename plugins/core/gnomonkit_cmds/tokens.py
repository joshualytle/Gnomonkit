"""gnomonkit tokens: which stored tokens which projects' sessions may read, and a way to use one without reading it.

    gnomonkit tokens list [--json]                          the entries, the session variables, the op variable
    gnomonkit tokens check --var NAME [--project DIR]       would a session in DIR be allowed NAME? (changes nothing)
    gnomonkit tokens run --var NAME [--var ...] -- COMMAND  run COMMAND with NAME in its environment, never printed
    gnomonkit tokens allow --var NAME --project PATTERN...  let those projects' sessions use NAME      the owner's
    gnomonkit tokens revoke N                               remove entry N                              the owner's
    gnomonkit tokens session-vars add|remove NAME           variables dispatch hands every session      the owner's
    gnomonkit tokens op-var NAME|none                       the variable the `op` guard expects         the owner's

You store a service token as a user-level environment variable so sessions can do work over an API. A session
that reads it itself is refused or prompts you. Instead `run` fetches it for the one command: the variable is
read from the process environment, or from your Windows user-level variables (set after the session started),
put into that command's environment only, and any copy of it in the command's output is replaced by `***`.

The file is ~/.gnomonkit/token-access.toml (GNOMONKIT_HOME moves it). Default deny: with no file, a file with
a problem, or no entry that matches the session's project, `run` refuses and names the command you run. A
PATTERN is an absolute folder, `<dir>/*` (any folder directly under it), `<dir>/**` (any depth), or `*` (every
project); a worktree counts as the project it was made from.

`allow`, `revoke`, `session-vars` and `op-var` are the owner's: from the board (Switches: token access, on the
phone; --from-board with the board server's token) or at a terminal where you type the word shown on screen. An
agent's shell is neither, so it gets exit 2 and nothing changes. Each change is logged in the switch log with
an Undo. The
core guard hook also blocks agents from running them or editing the file. They keep the previous file as
token-access.toml.bak and log the change (names only, never a value) to ~/.gnomonkit/tokens/audit.jsonl.
`list`, `check` and `run` are open to agents: `run` is the way a session uses a token it is allowed.

Two settings ride in the same file. `session-vars` names variables dispatch copies from your user-level
variables into every session it starts or revives, when the session's own environment lacks them. `op-var` names
the variable holding your 1Password service account token: with it set, an `op` call in a session that has no
such variable is refused with the one-line fix instead of opening the desktop app's approval prompt.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_grants as G  # noqa: E402
import gk_tokens as T  # noqa: E402

HEADER = ("Gnomonkit token access: which stored tokens which projects' sessions may read.\n"
          "Default deny: no file, a problem in it, or no matching entry means refused.\n"
          "Only you change this file: on the board (Switches: token access) or with `gnomonkit tokens`.\n"
          "Comments are not kept; the previous version is saved beside this file as token-access.toml.bak.")
LAYOUT = [("", ["version", "session_vars", "op_var"]), ("token", ["variable", "projects"])]
MASK = "***"


def register(sub) -> None:
    p = sub.add_parser("tokens", help="which stored tokens which projects' sessions may use, and a way to use one "
                       "without reading it", description=__doc__.split("\n\n")[0])
    ts = p.add_subparsers(dest="tokens_cmd", metavar="<list|check|run|allow|revoke|session-vars|op-var>")
    q = ts.add_parser("list", help="the entries, the session variables and the op variable")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_list)
    q = ts.add_parser("check", help="would a session in a project be allowed a variable? (changes nothing)")
    q.add_argument("--var", required=True, metavar="NAME")
    q.add_argument("--project", metavar="DIR", help="the session's folder (default: here)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_check)
    q = ts.add_parser("run", help="run a command with allowed variables in its environment, never printed",
                      description="Usage: gnomonkit tokens run --var NAME [--var NAME ...] -- COMMAND [ARGS...]")
    q.add_argument("--var", action="append", required=True, metavar="NAME", help="repeat for more")
    q.add_argument("command", nargs="*", help="after `--`: the command and its arguments")
    q.set_defaults(func=cmd_run)
    q = ts.add_parser("allow", help="let projects' sessions use a variable (the owner's)")
    q.add_argument("--var", required=True, metavar="NAME")
    q.add_argument("--project", action="append", required=True, metavar="PATTERN",
                   help="a folder, <dir>/*, <dir>/** or * (repeat for more)")
    _board_flag(q)
    q.set_defaults(func=cmd_allow)
    q = ts.add_parser("revoke", help="remove entry N, as numbered by `list` (the owner's)")
    q.add_argument("number", type=int)
    q.add_argument("--expect", default="", metavar="VAR",
                   help="refuse unless entry N is still for this variable")
    _board_flag(q)
    q.set_defaults(func=cmd_revoke)
    q = ts.add_parser("session-vars", help="variables dispatch copies into every session it starts "
                      "(the owner's)")
    q.add_argument("action", choices=("add", "remove"))
    q.add_argument("name")
    _board_flag(q)
    q.set_defaults(func=cmd_session_vars)
    q = ts.add_parser("op-var", help="the variable holding your 1Password service account token, or `none` "
                      "(the owner's)")
    q.add_argument("name")
    _board_flag(q)
    q.set_defaults(func=cmd_op_var)
    p.set_defaults(func=cmd_list, json=False)


def _prog() -> str:
    return C.command_line()


def _board_flag(q) -> None:
    import argparse
    q.add_argument("--from-board", action="store_true", help=argparse.SUPPRESS)


WHERE = "Switches: token access"


# ---- reading -------------------------------------------------------------------------------------
def _status_line(loaded) -> str:
    if loaded.status == "missing":
        return "not created yet, so every session is refused until you run `%s`" % _allow_example("<NAME>", "<folder>")
    if not loaded.ok:
        return "%s, so every session is refused until it is fixed:" % loaded.status
    return "%d entr%s" % (len(loaded.entries), "y" if len(loaded.entries) == 1 else "ies")


def _allow_example(var: str, project: str) -> str:
    return "%s tokens allow --var %s --project %s" % (_prog(), var, project)


def cmd_list(args) -> int:
    loaded = T.load()
    if getattr(args, "json", False):
        print(json.dumps({"path": loaded.path, "status": loaded.status, "problems": loaded.problems,
                          "tokens": [{"number": e.index, "variable": e.variable,
                                      "projects": [p.raw for p in e.projects]} for e in loaded.entries],
                          "session_vars": loaded.session_vars, "op_var": loaded.op_var}, indent=1))
        return 0
    print("Token access file: %s" % loaded.path)
    print("Status:            %s" % _status_line(loaded))
    for problem in (loaded.problems if loaded.status not in ("ok", "missing") else []):
        print("  - " + problem)
    for e in loaded.entries:
        print("%2d. %s may be read by sessions in: %s" % (e.index, e.variable, ", ".join(p.raw for p in e.projects)))
    print("Handed to every dispatched session: %s" % (", ".join(loaded.session_vars) or "nothing"))
    print("`op` guard variable: %s" % (loaded.op_var or "not set (the guard is off)"))
    print("Values are never shown. Run outside a Claude Code session (a person at a terminal), nothing is checked.")
    return 0


def _project(raw) -> str:
    return G.repo_root(os.path.abspath(os.path.expanduser(raw or os.getcwd())))


def refusal(d, prog: str | None = None) -> str:
    prog = prog or _prog()
    return ("refused: %s. Sessions in %s may not read %s. The owner allows it on the board (Switches: token "
            "access, on the phone); file that step with session-dispatch's `dispatch.py needs-owner --title "
            "\"allow %s for %s\" --command \"%s tokens allow --var %s --project %s\"` rather than pasting a "
            "command at the user.\n"
            "Nothing was read or printed. Don't look for another way to read the variable."
            % (d.reason, d.project or "this project", d.variable, d.variable, d.project or "<folder>", prog,
               d.variable, d.project or "<folder>"))


def cmd_check(args) -> int:
    d = T.decide(args.var, _project(args.project))
    if args.json:
        print(json.dumps(d.as_dict(), indent=1))
    elif d.allowed:
        print("allowed (%s): a session in %s may use %s through `%s tokens run`" % (d.reason, d.project, d.variable,
                                                                                 _prog()))
    else:
        print(refusal(d))
    return 0 if d.allowed else 2


# ---- run -----------------------------------------------------------------------------------------
def _audit(event: str, **fields) -> None:
    """Names, folders and decisions only: never a value."""
    G.audit_append(dict(event=event, **fields), G.audit_path("tokens"))


def _mask(blob: bytes, secrets_: list) -> bytes:
    for s in sorted({x for x in secrets_ if x}, key=len, reverse=True):
        blob = blob.replace(s.encode("utf-8"), MASK.encode())
    return blob


def cmd_run(args) -> int:
    argv = list(args.command)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        raise C.CommandError("no command to run: `%s tokens run --var NAME -- COMMAND [ARGS...]`" % _prog())
    project = _project(None)
    names = list(dict.fromkeys(args.var))
    for n in names:
        d = T.decide(n, project)
        if not d.allowed:
            _audit("tokens-run-refused", variable=n, project=project, reason=d.reason)
            print(refusal(d), file=sys.stderr)
            return 2
    env, values = dict(os.environ), []
    for n in names:
        v = T.user_value(n)
        if not v:
            raise C.CommandError("%s is not set in this environment or in your user-level variables, so there is "
                                 "nothing to hand to the command. Set it first (the owner does this); it was not "
                                 "read or printed." % n)
        env[n] = v
        values.append(v)
    exe = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
    _audit("tokens-run", variables=names, project=project, command=os.path.basename(argv[0]))
    try:
        r = subprocess.run([exe, *argv[1:]], env=env, stdin=subprocess.DEVNULL, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        raise C.CommandError("could not start %s (%s)" % (os.path.basename(argv[0]), e.__class__.__name__)) from None
    sys.stdout.flush()
    sys.stdout.buffer.write(_mask(r.stdout, values))
    sys.stdout.buffer.flush()
    sys.stderr.flush()
    sys.stderr.buffer.write(_mask(r.stderr, values))
    sys.stderr.buffer.flush()
    return r.returncode


# ---- writing -------------------------------------------------------------------------------------
def _owner(args, what: str) -> dict:
    from . import switches as SW
    return SW.owner(args, "tokens " + what, WHERE)


def _confirm(who: dict, word: str) -> None:
    from . import switches as SW
    SW.confirm(who, word)


def _change(kind: str, who: dict, summary: str, undo, apply, loosened: bool = False) -> None:
    from . import switches as SW
    SW.change(kind, who, summary, undo, apply, loosened=loosened)


def _writable() -> tuple:
    loaded = T.load()
    if loaded.status == "missing":
        return loaded, {"version": T.VERSION}
    if not loaded.ok:
        raise C.CommandError("%s is %s, so it is left as it is: %s. Fix it in an editor, or move it aside and run "
                             "the command again." % (loaded.path, loaded.status, "; ".join(loaded.problems)))
    return loaded, dict(loaded.data)


def render(data: dict) -> str:
    out = {k: v for k, v in data.items() if not (k in ("token", "session_vars") and not v) and v is not None}
    out["version"] = T.VERSION
    return C.dumps(out, LAYOUT, HEADER)


def save(data: dict, event: dict) -> str:
    path = T.tokens_path()
    text = render(data)
    status, problems, *_ = T.check(G.parse_toml(text))
    if status != "ok":      # never write a file the readers would refuse
        raise C.CommandError("the new file would not pass the check (%s); nothing was changed" % "; ".join(problems))
    try:
        with open(path, "rb") as fh:
            old = fh.read()
    except FileNotFoundError:
        old = None
    if old is not None:
        C.atomic_write(path + ".bak", old)
    C.atomic_write(path, text)
    if not G.audit_append(dict(event, entries=len(data.get("token") or [])), G.audit_path("tokens")):
        print("gnomonkit: the change was made but could not be logged to %s" % G.audit_path("tokens"),
              file=sys.stderr)
    return path


def confirm_word(kind: str = "allow") -> str:
    """A word to type, new each time, so a script that pipes in a fixed answer doesn't fit."""
    return "%s-%04d" % (kind, secrets.randbelow(10000))


def _store_pattern(raw: str) -> str:
    s = str(raw).strip()
    if s == T.ANYWHERE:
        return s
    t = s.replace("\\", "/")
    suffix = ""
    for end in ("/**", "/*"):
        if t.endswith(end):
            suffix, t = end, t[:-len(end)] or "/"
            break
    if not os.path.isabs(os.path.expanduser(t)) and not (len(t) == 2 and t[1] == ":"):
        raise ValueError("%r is not an absolute folder" % s)
    stored = G.resolve(t if not (len(t) == 2 and t[1] == ":") else t + "/")
    stored = stored.rstrip("/") + suffix if suffix else stored
    G.parse_pattern(stored, "projects")
    return stored


def _toml_block(entry: dict) -> str:
    return C.dumps({"token": [entry]}, [("token", ["variable", "projects"])]).strip()


def cmd_allow(args) -> int:
    who = _owner(args, "allow")
    why = T.valid_name(args.var)
    if why:
        raise C.CommandError(why)
    try:
        projects = [_store_pattern(p) for p in args.project]
    except ValueError as e:
        raise C.CommandError(str(e)) from None
    loaded, data = _writable()
    entry = {"variable": args.var, "projects": projects}
    print("This entry will be added to %s:\n" % loaded.path)
    print(_toml_block(entry) + "\n")
    print("Sessions in those projects can then run commands with %s in their environment through `tokens run`; "
          "they never see the value." % args.var)
    _confirm(who, confirm_word("allow"))
    data["token"] = list(data.get("token") or []) + [entry]
    paths = []
    _change("tokens-allow", who, "let %s be used in %s" % (args.var, ", ".join(projects)), {"entry": entry},
            lambda: paths.append(save(data, {"event": "tokens-allow", "variable": args.var, "projects": projects,
                                             "via": who["via"]})), loosened=True)
    print("Added as entry %d in %s." % (len(data["token"]), paths[0]))
    return 0


def cmd_revoke(args) -> int:
    who = _owner(args, "revoke")
    loaded, data = _writable()
    entries = list(data.get("token") or [])
    if not 1 <= args.number <= len(entries):
        raise C.CommandError("there is no entry %d (%d in the file; `tokens list` numbers them)"
                             % (args.number, len(entries)))
    if args.expect and str(entries[args.number - 1].get("variable")) != args.expect.strip():
        raise C.CommandError("entry %d is no longer for %s (the list changed since it was read); reload it and try "
                             "again. Nothing was changed." % (args.number, args.expect))
    print("This entry will be removed from %s:\n" % loaded.path)
    print(_toml_block(entries[args.number - 1]) + "\n")
    _confirm(who, confirm_word("confirm"))
    gone = entries.pop(args.number - 1)
    data["token"] = entries
    _change("tokens-revoke", who, "stop %s being used in %s" % (gone.get("variable"),
                                                              ", ".join(gone.get("projects") or [])),
            {"entry": gone}, lambda: save(data, {"event": "tokens-revoke", "variable": gone.get("variable"),
                                                 "via": who["via"]}))
    print("Removed. %d entr%s left." % (len(entries), "y" if len(entries) == 1 else "ies"))
    return 0


def cmd_session_vars(args) -> int:
    who = _owner(args, "session-vars")
    why = T.valid_name(args.name)
    if why:
        raise C.CommandError(why)
    loaded, data = _writable()
    names = list(data.get("session_vars") or [])
    if args.action == "add":
        if args.name in names:
            print("%s is already handed to every session." % args.name)
            return 0
        names.append(args.name)
    else:
        if args.name not in names:
            raise C.CommandError("%s is not in session_vars" % args.name)
        names.remove(args.name)
    print("Dispatch will hand these variables to every session it starts or revives (names only; values are "
          "read from your user-level variables when the session starts): %s" % (", ".join(names) or "none"))
    _confirm(who, confirm_word("allow"))
    data["session_vars"] = names
    _change("tokens-session-vars", who, "%s %s %s every session's variables" % (
        args.action, args.name, "to" if args.action == "add" else "from"), {"action": args.action, "name": args.name},
        lambda: save(data, {"event": "tokens-session-vars-" + args.action, "variable": args.name, "via": who["via"]}),
        loosened=args.action == "add")
    print("Saved.")
    return 0


def cmd_op_var(args) -> int:
    who = _owner(args, "op-var")
    clear = args.name.strip().lower() in ("none", "off", "")
    if not clear:
        why = T.valid_name(args.name)
        if why:
            raise C.CommandError(why)
    loaded, data = _writable()
    print("The `op` guard will %s." % ("be off" if clear else "refuse an `op` call in a session without %s" % args.name))
    _confirm(who, confirm_word("allow"))
    old, new = data.get("op_var") or None, None if clear else args.name
    data["op_var"] = new
    _change("tokens-op-var", who, "op variable %s -> %s" % (old or "none", new or "none"), {"old": old, "new": new},
            lambda: save(data, {"event": "tokens-op-var", "variable": new, "via": who["via"]}),
            loosened=new is None and old is not None)
    print("Saved.")
    return 0


# ---- undo (gnomonkit switches undo) ----------------------------------------------------------------
def _checked_entry(u) -> dict:
    """The entry an undo row names, in the form `allow` writes, or a refusal: a damaged or forged row must not
    write an entry the allow command would not have written."""
    e = u.get("entry") if isinstance(u, dict) else None
    if not isinstance(e, dict) or set(e) != {"variable", "projects"} or T.valid_name(str(e.get("variable"))) \
            or not isinstance(e.get("projects"), list) or not e["projects"]:
        raise C.CommandError("that log row names no well-formed token entry, so it can't be undone")
    try:
        same = [_store_pattern(p) for p in e["projects"]]
    except (ValueError, TypeError) as x:
        raise C.CommandError("the entry in that log row is not valid (%s), so it can't be undone" % x) from None
    if same != e["projects"]:
        raise C.CommandError("the entry in that log row is not in the form `tokens allow` writes, so it can't be "
                             "undone")
    return e


def undo_allow(u, who) -> str:
    e = _checked_entry(u)
    _loaded, data = _writable()
    entries = list(data.get("token") or [])
    if e not in entries:
        raise C.CommandError("that entry is no longer in the file, so there is nothing to undo")
    entries.remove(e)
    data["token"] = entries
    save(data, {"event": "tokens-revoke", "variable": e["variable"], "via": who["via"], "undo": True})
    return "%s may no longer be used in %s" % (e["variable"], ", ".join(e["projects"]))


def undo_revoke(u, who) -> str:
    e = _checked_entry(u)
    _loaded, data = _writable()
    entries = list(data.get("token") or [])
    if e in entries:
        raise C.CommandError("that entry is in the file again already, so there is nothing to undo")
    data["token"] = entries + [e]
    save(data, {"event": "tokens-allow", "variable": e["variable"], "projects": e["projects"], "via": who["via"],
                "undo": True})
    return "%s may be used in %s again" % (e["variable"], ", ".join(e["projects"]))


def undo_session_vars(u, who) -> str:
    action, name = (u or {}).get("action"), str((u or {}).get("name") or "")
    if action not in ("add", "remove") or T.valid_name(name):
        raise C.CommandError("that log row is not a well-formed session-vars change, so it can't be undone")
    _loaded, data = _writable()
    names = list(data.get("session_vars") or [])
    if action == "add":
        if name not in names:
            raise C.CommandError("%s is no longer in session_vars, so there is nothing to undo" % name)
        names.remove(name)
    else:
        if name in names:
            raise C.CommandError("%s is in session_vars again already, so there is nothing to undo" % name)
        names.append(name)
    data["session_vars"] = names
    save(data, {"event": "tokens-session-vars-" + ("remove" if action == "add" else "add"), "variable": name,
                "via": who["via"], "undo": True})
    return "%s %s every session's variables" % (name, "taken out of" if action == "add" else "put back in")


def undo_op_var(u, who) -> str:
    old, new = (u or {}).get("old"), (u or {}).get("new")
    for v in (old, new):
        if v is not None and (not isinstance(v, str) or T.valid_name(v)):
            raise C.CommandError("that log row is not a well-formed op-var change, so it can't be undone")
    _loaded, data = _writable()
    now = data.get("op_var") or None
    if now != new:
        raise C.CommandError("the op variable has changed since (it is now %s, not %s), so undoing it would "
                             "overwrite the later change" % (now or "none", new or "none"))
    data["op_var"] = old
    save(data, {"event": "tokens-op-var", "variable": old, "via": who["via"], "undo": True})
    return "op variable back to %s" % (old or "none")
