"""gnomonkit profile: show and change the personal profile, every value checked against one schema.

    gnomonkit profile show [--json] [--file PATH]
    gnomonkit profile set KEY=VALUE [KEY=VALUE ...] [--file PATH]
    gnomonkit profile unset KEY [KEY ...] [--file PATH]

`set` checks every value before writing anything: one bad value and nothing is written (exit 2, with
the valid choices). It keeps the previous file as <file>.bak, writes the new one atomically in a fixed
layout and prints what changed. Comments are not kept; keys the schema doesn't know are.

Most keys live in the personal profile (see `profile show` for where that is). Some go elsewhere:
machine.shell (checked against the shells found here) and machine.kind (personal, work or unknown) to
~/.gnomonkit/machine.toml, because one person can have both kinds of machine, and plan.* (label,
monthly_usd, bill_day, api_credit_usd) to the plan status file (hooks/gk_planstatus.py, `gnomonkit plan`).
This is the only way an agent should change these files: it never writes the TOML itself.
"""
from __future__ import annotations

import copy
import difflib
import json
import os
import sys
import time

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_grants as G  # noqa: E402
import gk_planstatus as PS  # noqa: E402


_GUARDED = ("blocks.", "projects.root")


def _guarded_refusal(keys, verb: str) -> None:
    """Refuse a change to a guarded key unless the owner is the caller (the one owner path: a terminal or the board)."""
    hit = [str(k).strip() for k in keys if str(k).strip().startswith(_GUARDED)]
    if not hit or G.is_owner(G.who()):
        return
    if any(k.startswith("projects.root") for k in hit):
        raise C.CommandError("refused: projects.root moves where sessions start, so only the owner changes it, and it has no board "
                             "route yet. Tell the orchestrator or the owner through session-dispatch's `say`. Nothing was changed.")
    raise C.CommandError("refused: the blocks.* keys switch checks off, so only the owner %s them: on the board's Switches "
                         "section (a session asks the owner through session-dispatch's `say`). Nothing was changed." % verb)


def register(sub) -> None:
    p = sub.add_parser("profile", help="show or change your personal profile (checked against the schema)",
                       description=__doc__.split("\n\n")[0])
    ps = p.add_subparsers(dest="profile_cmd", metavar="<show|set|unset>")
    for name, fn, hlp in (("show", cmd_show, "every setting: its value, where it comes from, and the choices"),
                          ("set", cmd_set, "set KEY=VALUE pairs; nothing is written if any value is invalid"),
                          ("unset", cmd_unset, "remove keys from the profile so their defaults apply")):
        q = ps.add_parser(name, help=hlp)
        q.add_argument("--file", help="the profile file to use (default: the one the session hook reads)")
        if name == "show":
            q.add_argument("--json", action="store_true", help="machine-readable output")
        elif name == "set":
            q.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
        else:
            q.add_argument("keys", nargs="+", metavar="KEY")
        q.set_defaults(func=fn)
    p.set_defaults(func=lambda a: (p.print_help(), 0)[1])


# ---- files ---------------------------------------------------------------------------------------
def _target(args) -> tuple:
    if getattr(args, "file", None):
        return os.path.abspath(os.path.expanduser(args.file)), "--file"
    return C.personal_profile_path()


def _load_strict(path: str) -> dict:
    """The file's tables; {} when it doesn't exist. A file that exists but can't be read is never
    overwritten: that would lose whatever is in it."""
    if not os.path.exists(path):
        return {}
    try:
        return C.load_toml(path)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise C.CommandError("can't read %s (%s). Fix or move it first; nothing was written." % (path, e)) from None


def _machine_path() -> str:
    return os.path.join(C.gnomonkit_home(), "machine.toml")


# plan.* keys -> the plan status file's user fields
PLAN_FIELDS = {"label": "name", "monthly_usd": "monthly_usd", "bill_day": "bill_day", "api_credit_usd": "credit_usd"}


def _session_profile():
    hooks = os.path.join(C.core_dir(), "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    import session_profile
    return session_profile


# ---- show ----------------------------------------------------------------------------------------
def _fmt(v) -> str:
    if v is None:
        return "(not set)"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return "; ".join(v) if v else "(empty list)"
    return str(v)


def _shells_here() -> str:
    """The shells found on this machine, which are machine.shell's choices (setup asks only when there are several)."""
    try:
        sp = _session_profile()
        return " | ".join(sp.detect_shells(sp.detect_os())) or "(none found)"
    except Exception:
        return "a shell found here"


def _choices(s: C.Setting) -> str:
    if s.choices:
        return " | ".join(s.choices)
    if s.store == "machine":   # machine.shell; machine.kind has fixed choices
        return _shells_here()
    return {"int": "a whole number, 0 = off" if "0 = off" in s.label else "a whole number",
            "number": "a number", "bool": "true | false", "list": "items separated by commas",
            "text": "one line of text", "path": "a folder path", "repo": "owner/name", "tracker": "owner/name or dev.azure.com/org/project",
            "choice": "a shell found here"}.get(s.kind, s.kind)


def collect(path: str, data: dict | None) -> list:
    """[{key, value, source, default, choices, group}] with the precedence the hooks use."""
    rows = []
    machine = C.read_toml(_machine_path()) or {}
    plan = PS.read()
    for s in C.SCHEMA:
        value, source = None, "default"
        if s.store == "machine":
            value = machine.get(s.name)
            source = "machine profile" if value else "not set"
        elif s.store == "plan":
            value = PS.user_value(plan, PLAN_FIELDS[s.name])
            source = ("plan status file" if plan.get("written_at") else "subscription file (imported on the first "
                      "write)") if value is not None else "not set"
            ov = (plan.get("plan") or {}).get("overridden")
            if value is not None and isinstance(ov, dict) and PLAN_FIELDS[s.name] in ("name", "monthly_usd"):
                source += "; overridden by the plan Claude Code reports (%s)" % plan["plan"].get("name")
        else:
            if s.option:
                for name in ("CLAUDE_PLUGIN_OPTION_" + s.option, "GNOMONKIT_" + s.option):
                    raw = (os.environ.get(name) or "").strip()
                    if raw:
                        value, source = raw, "plugin option" if name.startswith("CLAUDE_") else name
                        break
            if source == "default":
                v = C.lookup(data, s.key)
                if v is not None:
                    value, source = v, "profile"
                else:
                    value = s.default
        rows.append({"key": s.key, "value": value, "source": source, "default": s.default,
                     "choices": _choices(s), "group": s.group, "label": s.label})
    return rows


def _unknown(data: dict | None) -> list:
    out = []
    if not isinstance(data, dict):
        return out
    known_tables = {s.table for s in C.SCHEMA if s.store == "personal"}
    for t, v in data.items():
        if t not in known_tables:
            out.append(t)
        elif isinstance(v, dict):
            out += ["%s.%s" % (t, k) for k in v if "%s.%s" % (t, k) not in C.SCHEMA_BY_KEY]
    return out


def cmd_show(args) -> int:
    path, source = _target(args)
    exists = os.path.isfile(path)
    data, error = None, None
    if exists:
        try:
            data = C.load_toml(path)
        except (OSError, ValueError, UnicodeDecodeError) as e:
            error = str(e)
    rows = collect(path, data)
    problems = C.validate_profile(data) if data is not None else []
    if args.json:
        print(json.dumps({"personal": {"path": path, "source": source, "exists": exists, "error": error},
                          "machine": _machine_path(), "plan_status": PS.path(),
                          "settings": rows, "unknown_keys": _unknown(data), "problems": problems},
                         indent=1, default=str))
        return 0
    print("Personal profile: %s" % path)
    print("  from: %s; %s" % (source, "exists" if exists else "not created yet (`profile set` creates it)"))
    if error:
        print("  CAN'T READ IT: %s" % error)
    print("  Written by `gnomonkit profile set`, which doesn't keep comments: the previous version is kept as "
          "%s.bak." % os.path.basename(path))
    print("Machine profile:  %s" % _machine_path())
    print("Plan status:      %s" % PS.path())
    width = max(len(r["key"]) for r in rows) + 1
    swidth = max(len(r["source"]) for r in rows) + 1
    print("\n  %-*s %-28s %-*s %s" % (width, "key", "value", swidth, "from", "choices"))
    for group, title in (("default", "Default set"), ("advanced", "Advanced"), ("record", "Recorded by setup")):
        print("\n" + title)
        for r in (r for r in rows if r["group"] == group):
            print("  %-*s %-28s %-*s %s" % (width, r["key"], _fmt(r["value"])[:28], swidth, r["source"],
                                           r["choices"]))
    unknown = _unknown(data)
    if unknown:
        print("\nKept, not in the schema: %s" % ", ".join(unknown))
    if problems:
        print("\nProblems (the hooks ignore these values):")
        for p in problems:
            print("  - " + p)
    print("\nPlugin options (context_budget, max_compactions, manual_compactions, scratch_root, corrections_repo) win over the profile. "
          "They reach hooks but not this shell, so one set with `claude plugin configure core@gnomonkit` may "
          "override a value shown here as coming from the profile.")
    return 0


# ---- set / unset ---------------------------------------------------------------------------------
def _unknown_key(key: str) -> str:
    near = difflib.get_close_matches(key, list(C.SCHEMA_BY_KEY), n=1, cutoff=0.6)
    return "unknown key %s%s (`gnomonkit profile show` lists every key)" % (
        key, "; did you mean %s?" % near[0] if near else "")


def _write_personal(path: str, current: dict, new: dict) -> str | None:
    """Back up and replace the file. Returns the backup path, or None when there was no old file."""
    backup = None
    if os.path.exists(path):
        with open(path, "rb") as fh:
            old = fh.read()
        backup = path + ".bak"
        C.atomic_write(backup, old)
    C.atomic_write(path, C.dumps(new, C.personal_layout(), C.PERSONAL_HEADER))
    return backup


def _set_nested(d: dict, key: str, value) -> None:
    table, name = key.split(".", 1)
    if not isinstance(d.get(table), dict):
        d[table] = {}
    d[table][name] = value


def cmd_set(args) -> int:
    path, _source = _target(args)
    errors, personal, plan, machine = [], {}, {}, {}
    sp = None
    _guarded_refusal([str(p).split("=", 1)[0] for p in args.pairs], "set")
    for pair in args.pairs:
        if "=" not in pair:
            errors.append("%r: write KEY=VALUE" % pair)
            continue
        key, raw = pair.split("=", 1)
        key = key.strip()
        s = C.SCHEMA_BY_KEY.get(key)
        if s is None:
            errors.append(_unknown_key(key))
            continue
        try:
            if s.store == "machine":
                sp = sp or _session_profile()
                machine[s.name] = C.coerce(s, raw, choices=None if s.choices else sp.detect_shells(sp.detect_os()))
            elif s.store == "plan":
                v = C.coerce(s, raw)
                if s.name == "bill_day" and not 1 <= v <= 31:
                    raise ValueError("plan.bill_day must be a whole number from 1 to 31")
                plan[PLAN_FIELDS[s.name]] = v
            else:
                personal[key] = C.coerce(s, raw)
        except ValueError as e:
            errors.append(str(e))
    current = _load_strict(path) if personal else {}
    if errors:
        raise C.CommandError("\n  ".join(["nothing was written:"] + errors))

    changes = []
    if personal:
        new = copy.deepcopy(current)
        for key, v in personal.items():
            old = C.lookup(current, key)
            if old != v:
                changes.append("%s: %s -> %s" % (key, _fmt(old), _fmt(v)))
            _set_nested(new, key, v)
        if new != current:
            backup = _write_personal(path, current, new)
            print("saved %s%s" % (path, " (previous version: %s)" % backup if backup else ""))
    if plan:
        try:
            res = PS.set_user(**plan)
        except PS.NewerFormat as e:
            raise C.CommandError(str(e)) from None
        changes += ["plan.%s: %s" % (k, v) for k, v in sorted(plan.items())]
        if res.get("finding"):
            changes.append("plan changed from %s to %s (queued for you in the owner queue)" % (
                res["finding"]["from"], res["finding"]["to"]))
        print("saved %s" % PS.path())
    if machine:
        rc = sp.write_machine(machine.get("shell"), kind=machine.get("kind"))
        if rc:
            return rc
        changes += ["machine.%s: %s" % (k, machine[k]) for k in ("shell", "kind") if k in machine]
    for c in changes:
        print("  " + c)
    if not changes:
        print("no change: %s already holds these values" % path)
    return 0


def cmd_unset(args) -> int:
    path, _source = _target(args)
    _guarded_refusal(args.keys, "change")
    errors = []
    for key in args.keys:
        s = C.SCHEMA_BY_KEY.get(key)
        if s is None:
            errors.append(_unknown_key(key))
        elif s.store != "personal":
            errors.append("%s is not kept in the personal profile; %s" % (
                key, "edit %s instead" % _machine_path() if s.store == "machine"
                else "clear it with `gnomonkit plan set` and an empty value (it lives in %s)" % PS.path()))
    if errors:
        raise C.CommandError("\n  ".join(["nothing was written:"] + errors))
    current = _load_strict(path)
    new = copy.deepcopy(current)
    removed = []
    for key in args.keys:
        table, name = key.split(".", 1)
        if isinstance(new.get(table), dict) and name in new[table]:
            del new[table][name]
            removed.append(key)
            if not new[table]:
                del new[table]
    if not removed:
        print("no change: none of those keys is set in %s" % path)
        return 0
    backup = _write_personal(path, current, new)
    print("saved %s%s" % (path, " (previous version: %s)" % backup if backup else ""))
    for key in removed:
        print("  %s: removed (default: %s)" % (key, _fmt(C.SCHEMA_BY_KEY[key].default)))
    return 0
