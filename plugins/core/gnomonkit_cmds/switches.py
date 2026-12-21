"""gnomonkit switches: the owner's changes to the protected switches, each logged with Undo.

    gnomonkit switches [list] [--json]   the latest changes, newest first (changes nothing)
    gnomonkit switches undo ID           put one change back (the owner's: the board, or a terminal)
    gnomonkit switches seen ID|all       stop flagging a change the orchestrator made on the owner's order

The switches are the ones only the owner changes: the orchestration grants (`grants add|remove`), folder trust
(`trust sync`, `trust owner-add`, `trust ignore`), token access (`tokens allow|revoke|session-vars|op-var`), CI-runner answers (`ci allow|deny`), the
agent jobs' spend cap (`agent-jobs cap`), the guard switches (`blocks set`) and the paused projects (`paused set`). Each takes the owner's proof the
way the usage limits do: `--from-board` with the board server's token in GNOMONKIT_BOARD_ACTION (the phone), or a
terminal where the owner types the word shown. The orchestrator session may also add or remove a grant on the
owner's order (`--order "<the owner's words>"`); that change is flagged on the board until the owner presses Seen.

Every change is written to ~/.gnomonkit/switches/audit.jsonl before it is made, with what Undo needs to put it
back; a change whose write then fails is marked failed and is never undoable. Undo refuses when a later change
has replaced what it would put back. The core guard keeps agents from writing that log.
"""
from __future__ import annotations

import hmac
import importlib
import json
import os
import sys
import uuid

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_grants as G  # noqa: E402

AREA = "switches"
ORDER_MAX = G.FIELD_MAX     # the owner's words an order quotes: no more than the log keeps
# kind -> (module, function) that puts the change back: function(undo_payload, via) -> one line of what it did.
UNDO = {
    "grants-add": ("grants", "undo_add"),
    "grants-remove": ("grants", "undo_remove"),
    "tokens-allow": ("tokens", "undo_allow"),
    "tokens-revoke": ("tokens", "undo_revoke"),
    "tokens-session-vars": ("tokens", "undo_session_vars"),
    "tokens-op-var": ("tokens", "undo_op_var"),
    "ci-answer": ("ci", "undo_answer"),
    "agent-jobs-cap": ("agentjobs", "undo_cap"),
    "blocks-set": ("blocks", "undo_set"),
    "trust-owner-add": ("trust", "undo_owner_add"),
    "paused-set": ("paused", "undo_set"),
}


def register(sub) -> None:
    p = sub.add_parser("switches", help="the owner's changes to protected switches, with undo",
                       description=__doc__.split("\n\n")[0])
    ss = p.add_subparsers(dest="switches_cmd", metavar="<list|undo|seen>")
    q = ss.add_parser("list", help="the latest changes (changes nothing)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_list)
    q = ss.add_parser("undo", help="put one change back (the owner's)")
    q.add_argument("id")
    q.add_argument("--from-board", action="store_true", help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_undo)
    q = ss.add_parser("seen", help="stop flagging a change the orchestrator made (the owner's)")
    q.add_argument("id")
    q.add_argument("--from-board", action="store_true", help=__import__("argparse").SUPPRESS)
    q.set_defaults(func=cmd_seen)
    p.set_defaults(func=cmd_list, json=False)


def log_path() -> str:
    return G.audit_path(AREA)


# ---- who is asking -------------------------------------------------------------------------------
def board_proof() -> bool:
    """True only with the board server's token (kept from the entry point, which removed it from the environment):
    the same proof the usage limits and the week picks take. The token never appears on a command line."""
    return G.board_proven()


def at_terminal() -> bool:
    """The owner typing: the one caller check (gk_grants.who, process ancestry): a real terminal and no Claude
    session among this process's ancestors. A process an agent starts has one, console or not."""
    return G.at_terminal() and G.who()["via"] == "terminal"


def owner(args, what: str, where: str) -> dict:
    """{"via": "board"} with the board server's token, {"via": "terminal"} for the owner at a terminal (the
    caller then asks for the typed word), else a refusal naming the board section `where`."""
    if getattr(args, "from_board", False):
        if not board_proof():
            raise C.CommandError("refused: `%s --from-board` needs the board server's token. Nothing was changed."
                                 % what)
        return {"via": "board"}
    if at_terminal():
        return {"via": "terminal"}
    raise C.CommandError("refused: `%s` is the owner's switch, on the board (%s, on the phone); tell the owner in "
                         "chat what to change and why. Nothing was changed." % (what, where))


def owner_or_order(args, what: str, where: str) -> dict:
    """owner(), or the session holding the orchestrator role (found by process ancestry, gk_grants.caller)
    carrying out the owner's order, quoted with --order: {"via": "order", "session", "order", "project"}
    (`project` is the orchestrator's; the command bounds what an order may change). Grant orders are decided by
    role alone; the usage-orders switch is about usage limits and does not gate them. The owner at a terminal
    who passes --order makes the change as their own (the words are kept in the log)."""
    order = " ".join(str(getattr(args, "order", "") or "").split())
    if len(order) > ORDER_MAX:
        raise C.CommandError("--order is at most %d characters; quote the part that orders the change" % ORDER_MAX)
    terminal = not getattr(args, "from_board", False) and at_terminal()
    if terminal:
        return dict({"via": "terminal"}, **({"order": order} if order else {}))
    if getattr(args, "from_board", False) or not order:
        if not getattr(args, "from_board", False):
            raise C.CommandError("refused: `%s` is the owner's switch, on the board (%s, on the phone). The "
                                 "orchestrator session may change it on the owner's order, quoted with --order "
                                 "\"<the owner's words>\"; any other session reports the order to it. Nothing was "
                                 "changed." % (what, where))
        return owner(args, what, where)
    c = G.caller(terminal=C.is_terminal())
    if not c["session"]:
        raise C.CommandError("refused: `%s` on an order, and the session running it can't be told (%s). Report the "
                             "order to the orchestrator session. Nothing was changed."
                             % (what, c["problem"] or "no session started it"))
    import gk_usage as U
    o = U.orchestrator(c["session"], switch=False)
    if not o["ok"]:
        raise C.CommandError("refused: `%s` on an order is the orchestrator session's. %s Nothing was changed."
                             % (what, U.refusal(o)))
    return {"via": "order", "session": c["session"], "order": order, "project": o["project"]}


def confirm(who: dict, word: str) -> None:
    """The typed word at a terminal; the board's form asks twice itself, and an order carries the owner's words."""
    if who["via"] == "terminal":
        C.require_tty(word)


# ---- the log -------------------------------------------------------------------------------------
def _fits(v) -> bool:
    return G._cap(v) == v


def change(kind: str, who: dict, summary: str, undo, apply, loosened: bool = False) -> dict:
    """Log the change, then make it with apply(). A change whose row can't be written is refused; one whose
    write fails after its row is marked failed (never shown as made, never undoable). `undo` is what the
    kind's UNDO function needs, or None when the change can't be undone. An undo the log would cut short is
    refused with the change: nothing is logged that its Undo could not put back."""
    ev = {"event": "switch-change", "id": uuid.uuid4().hex[:12], "kind": kind, "via": who["via"],
          "what": summary[:300]}
    for k in ("session", "order"):
        if who.get(k):
            ev[k] = who[k]
    if loosened:
        ev["loosened"] = True
    if undo is not None and kind in UNDO:
        if not _fits(undo):
            raise C.CommandError("refused: this change is too long for the switch log to keep what its Undo "
                                 "puts back, so it was not made. Nothing was changed.")
        ev["undo"] = undo
    if not G.audit_append(ev, log_path()):
        raise C.CommandError("refused: the change could not be logged to %s, so it was not made. Nothing was "
                             "changed." % log_path())
    try:
        apply()
    except BaseException:
        G.audit_append({"event": "switch-failed", "of": ev["id"]}, log_path())
        raise
    return ev


def rows() -> list:
    try:
        with open(log_path(), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def view(limit: int = 12) -> dict:
    """The latest changes and every unseen order, newest first: {"changes": [...], "unseen": n}."""
    rs = rows()
    failed = {str(r.get("of")) for r in rs if r.get("event") == "switch-failed"}
    undone = {str(r.get("of")) for r in rs if r.get("event") == "switch-undo" and str(r.get("id")) not in failed}
    seen = {str(x) for r in rs if r.get("event") == "switch-seen" for x in (r.get("of") or [])}
    made = [r for r in rs if r.get("event") in ("switch-change", "switch-undo") and str(r.get("id")) not in failed]

    def unseen(r):
        return r.get("via") == "order" and str(r.get("id")) not in seen and str(r.get("id")) not in undone

    recent = made[-limit:]
    shown = [r for r in made if any(r is x for x in recent) or unseen(r)]
    out = []
    for r in shown[::-1]:
        rid = str(r.get("id") or "")
        out.append({"id": rid, "when": str(r.get("time") or ""), "kind": str(r.get("kind") or ""),
                    "what": str(r.get("what") or ""), "via": str(r.get("via") or ""),
                    "order": str(r.get("order") or ""), "loosened": r.get("loosened") is True,
                    "undo": r.get("event") == "switch-undo", "undone": rid in undone, "unseen": unseen(r),
                    "undoable": r.get("event") == "switch-change" and isinstance(r.get("undo"), dict)
                    and rid not in undone})
    return {"changes": out, "unseen": sum(1 for r in made if unseen(r))}


# ---- commands ------------------------------------------------------------------------------------
def cmd_list(args) -> int:
    v = view()
    if getattr(args, "json", False):
        print(json.dumps(v, indent=1))
        return 0
    if not v["changes"]:
        print("No switch changes logged yet.")
        return 0
    for x in v["changes"]:
        flag = " [not seen]" if x["unseen"] else ""
        state = " (undone)" if x["undone"] else " (undo: %s)" % x["id"] if x["undoable"] else ""
        words = " order: \"%s\"" % x["order"] if x["order"] else ""
        print("%s  %s  %s  by %s%s%s%s" % (x["when"], x["kind"], x["what"], x["via"], words, flag, state))
    return 0


def cmd_undo(args) -> int:
    who = owner(args, "switches undo", "Switches")
    want = args.id.strip()
    rs = rows()
    row = next((r for r in reversed(rs) if r.get("event") == "switch-change" and str(r.get("id")) == want), None)
    if row is None or not isinstance(row.get("undo"), dict) or row.get("kind") not in UNDO:
        raise C.CommandError("no switch change %s in the log that can be undone" % want)
    failed = {str(r.get("of")) for r in rs if r.get("event") == "switch-failed"}
    if want in failed:
        raise C.CommandError("change %s was never made (its write failed), so there is nothing to undo" % want)
    # An undo that was refused or failed (its own id marked failed) does not count: the change is still there.
    if any(r.get("event") == "switch-undo" and str(r.get("of")) == want and str(r.get("id")) not in failed
           for r in rs):
        raise C.CommandError("change %s was already undone" % want)
    mod, fn = UNDO[row["kind"]]
    handler = getattr(importlib.import_module("gnomonkit_cmds." + mod), fn)
    if who["via"] == "terminal":
        print("Undo %s: %s" % (row["kind"], row.get("what") or ""))
        C.require_tty("confirm")
    ev = {"event": "switch-undo", "id": uuid.uuid4().hex[:12], "of": want, "kind": row["kind"], "via": who["via"],
          "what": "undo: %s" % str(row.get("what") or "")[:280]}
    if not G.audit_append(ev, log_path()):
        raise C.CommandError("refused: the undo could not be logged to %s, so it was not made" % log_path())
    try:
        done = handler(row["undo"], who)
    except BaseException:
        G.audit_append({"event": "switch-failed", "of": ev["id"]}, log_path())
        raise
    print("Undone: %s" % done)
    return 0


def cmd_seen(args) -> int:
    who = owner(args, "switches seen", "Switches")
    orders = [str(r["id"]) for r in rows() if r.get("event") == "switch-change" and r.get("via") == "order"
              and r.get("id")]
    ids = orders if args.id.strip().lower() == "all" else [args.id.strip()]
    if not set(ids) <= set(orders):
        raise C.CommandError("no change by the orchestrator %s in the switch log" % args.id)
    if who["via"] == "terminal":
        print("Mark as seen: %s" % ", ".join(ids))
        C.require_tty("confirm")
    if not G.audit_append({"event": "switch-seen", "of": ids, "via": who["via"]}, log_path()):
        raise C.CommandError("refused: the seen mark could not be logged to %s, so %s stays unseen. "
                             "Nothing was changed." % (log_path(), ", ".join(ids) or "nothing"))
    print("Marked as seen: %s." % ", ".join(ids) if ids else "Nothing to mark.")
    return 0
