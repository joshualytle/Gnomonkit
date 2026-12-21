"""gnomonkit login: when the Claude Code sign-in ends, and whether any session looks signed out.

    gnomonkit login [status] [--json]   days left, the end date in local time, the lapse on record, and the
                                        sessions the orchestrator's last poll saw signed out (changes nothing;
                                        exit 0 fine or not applicable, 3 within the warning days, 1 urgent,
                                        lapsed or sessions still signed out)

The date comes from Claude Code itself (`claude auth status`, v2.1.318 or later), else from the one number for
it in Claude Code's credentials file; nothing else is read from either (hooks/gk_loginwatch.py). The sessions
come from the scripted poll's last pass (`dispatch.py poll`, session-dispatch), which also warns daily from
dispatch.login_warn_days before the end, files the owner item and, after a lapse, has every stopped session
woken. With an API key, a long-lived token or a cloud provider the login does not apply, and it says so.
"""
from __future__ import annotations

import json
import os
import sys

from . import _common as C

_HOOKS = os.path.join(C.core_dir(), "hooks")
if _HOOKS not in sys.path:
    sys.path.insert(0, _HOOKS)

import gk_loginwatch as LW  # noqa: E402


def register(sub) -> None:
    p = sub.add_parser("login", help="when the Claude Code sign-in ends, and whether any session looks signed out",
                       description=__doc__.split("\n\n")[0])
    ls = p.add_subparsers(dest="login_cmd", metavar="<status>")
    q = ls.add_parser("status", help="days left, the date, and sessions signed out (changes nothing)")
    q.add_argument("--json", action="store_true", help="machine-readable output")
    q.set_defaults(func=cmd_status)
    p.set_defaults(func=cmd_status, json=False)


def view(now: float | None = None, runner=None, env=None, path=None) -> dict:
    """A fresh read of the date (saves nothing) beside the poll's last pass (sessions, recovery, lapses)."""
    st = LW.load_state()
    last = st.get("result") if isinstance(st.get("result"), dict) else {}
    work = {k: st.get(k) for k in ("lapse", "lapses") if k in st}
    r = LW.check(now=now, state=work, save=False, runner=runner, env=env, path=path, fresh=True)
    rec = last.get("recovery") if isinstance(last.get("recovery"), dict) else {}
    r["recovery"] = rec
    r["poll_ran"] = last.get("ran")
    r["signed_out_sessions"] = list(rec.get("signed_out") or []) + list(rec.get("still_signed_out") or []) \
        + list(rec.get("unverified") or [])
    return r


def exit_code(r: dict) -> int:
    if r.get("state") in (LW.URGENT, LW.EXPIRED) or r.get("lapse") or r.get("signed_out_sessions"):
        return 1
    return 3 if r.get("state") == LW.WARN else 0


def lines(r: dict) -> list:
    out = [r["text"]]
    if r.get("days_left") is not None and r.get("state") not in (LW.NA, LW.EXPIRED):
        out.append("  days left: %.1f (before %s); Claude Code may end it from then until %s"
                   % (r["days_left"], r.get("earliest_local"), r.get("expires_local")))
    if r.get("source"):
        out.append("  read from: %s" % r["source"])
    if r.get("lapse"):
        out.append("  lapsed since %s" % LW.local_when(r["lapse"].get("start")))
    for x in (r.get("lapses") or [])[-1:]:
        out.append("  last lapse: from %s to %s (%s down)" % (LW.local_when(x.get("start")), LW.local_when(x.get("end")),
                                                            x.get("down")))
    if r.get("poll_ran"):
        names = r.get("signed_out_sessions") or []
        out.append("  sessions signed out at the last poll (%s): %s" % (LW.local_when(r["poll_ran"]),
                                                                       ", ".join(map(str, names)) or "none"))
        c = (r.get("recovery") or {}).get("counts") or {}
        if c.get("delivered"):
            out.append("  recovery: %d delivered, %d verified awake, %d with no answer yet, %d still signed out"
                       % (c.get("delivered", 0), c.get("verified_awake", 0), c.get("no_answer_yet", 0),
                          c.get("still_signed_out", 0)))
    else:
        out.append("  sessions: not known (no recent poll; `dispatch.py poll` checks them)")
    out += ["  " + s for s in r.get("steps") or []]
    return out


def cmd_status(args) -> int:
    r = view()
    if getattr(args, "json", False):
        keep = ("state", "applies", "source", "why", "earliest", "expires_at", "earliest_local", "expires_local",
                "days_left", "warn_days", "urgent_days", "lapse", "lapses", "text", "steps", "poll_ran",
                "signed_out_sessions", "recovery")
        print(json.dumps({k: r.get(k) for k in keep}, ensure_ascii=False, indent=2))
    else:
        print("\n".join(lines(r)))
    return exit_code(r)
