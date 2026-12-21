"""Interjector command line.

    python -m interjector sessions                                  recent sessions, pending notes
    python -m interjector say   --session ID|latest "text"          comment at the next tool boundary
    python -m interjector block --session ID|latest --match RE "why"   refuse the next matching tool call
    python -m interjector hold  --session ID|latest "text"          don't let the turn end; continue with this
    python -m interjector watch [--session ID] [--once]             run the watcher's rules
    python -m interjector board [--html [FILE]] [--watch N] [--json]   every open session on one page, with
                                                                    the owner queue (--out is the same as --html)

ID is a full session id, the 8-character id `dispatch.py list` and the board show, a session title, or a
project's folder name (its running primary). A note for a primary that a handoff retired goes to its
project's current primary and says it was redirected.

Notes written here are labelled as coming from the user when delivered. Run from the plugin folder
(or with it on PYTHONPATH).

Run from inside a Claude Code session (CLAUDECODE set), say, block and hold first ask the orchestration
grants (~/.gnomonkit/grants.toml) whether a session in this project may message a session in the
target's project; the target's folder comes from `claude agents`, and one it doesn't show is refused.
Refused: exit 2, nothing queued. Run by the user at a plain terminal, nothing is checked. Each checked
decision goes to ~/.gnomonkit/dispatch/audit.jsonl (never the note's text).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import ij_store as S  # noqa: E402


def _sessions() -> list[tuple[float, str]]:
    root = S.home()
    out = []
    if root.is_dir():
        for d in root.iterdir():
            ev = d / "events.jsonl"
            if ev.is_file():
                out.append((ev.stat().st_mtime, d.name))
    return sorted(out, reverse=True)


_ENTRIES: list | None = None


def _entries() -> list:
    """The session list (`claude agents`), read once and only when an id needs it. Empty when unavailable."""
    global _ENTRIES
    if _ENTRIES is None:
        from interjector import board as B
        _ENTRIES = B.fetch_agents()[0] or []
    return _ENTRIES


def _by_title(entries, title: str) -> str | None:
    """The session id of the session titled `title`: the newest running one, else the newest at all."""
    hits = [e for e in entries if isinstance(e, dict) and str(e.get("name") or "").strip() == title
            and e.get("sessionId")]
    if not hits:
        return None
    from interjector import board as B
    hits.sort(key=lambda e: (B._state(e) != "ended", e.get("startedAt") or 0), reverse=True)
    return str(hits[0]["sessionId"])


def _resolve(session: str) -> str | None:
    """A session id from what the user typed: `latest`, a full session id, the 8-character id `list` and the
    board show (a unique prefix), or a session title."""
    import gk_grants as GR
    known = _sessions()
    session = (session or "").strip()
    if session == "latest":
        return known[0][1] if known else None
    if any(sid == session for _, sid in known):
        return session
    if len(session) >= 8:
        hits = {sid for _, sid in known if sid.startswith(session)}
        if len(hits) == 1:
            return hits.pop()
        if len(hits) > 1:
            return None
    e = GR.session_entry(_entries(), session)
    if e is not None and e.get("sessionId"):
        return str(e["sessionId"])
    return _by_title(_entries(), session) or _by_project(_entries(), session)


def _by_project(entries, project: str) -> str | None:
    """The session id of the running primary of the project named `project` (its folder's name, any case),
    so a relay needs no lookup of the primary's current, versioned title. None when no recorded primary of
    a project by that name runs, or when two different folders share the name."""
    from interjector import roles as R
    want = (project or "").strip().strip("/\\").lower()
    if not want or any(c in want for c in "/\\:"):
        return None
    store = R.load()
    folders = {}
    for rec in store.values():
        p = str((rec or {}).get("project") or "")
        if (rec or {}).get("role") == R.PRIMARY and p and Path(p).name.lower() == want:
            folders[_project_key(p)] = p
    if len(folders) != 1:
        return None
    live = [x for x in R.open_primaries(entries, store, next(iter(folders.values()))) if x.get("sessionId")]
    if not live:
        return None
    live.sort(key=lambda x: x.get("startedAt") or 0, reverse=True)
    return str(live[0]["sessionId"])


def _project_key(p: str) -> str:
    """A project folder as one comparable key, a worktree counting as its project."""
    import gk_grants as GR
    return GR.norm(GR.worktree_home(GR.resolve(p)))


def _successor(sid: str) -> tuple[str | None, str | None]:
    """(session id to deliver to, why it was redirected). A primary a handoff retired no longer reads notes
    meant for its project: they go to the project's current primary. (None, reason) when there is none."""
    from interjector import roles as R
    store = R.load()
    rec = store.get(sid) or next((r for r in store.values() if r.get("sessionId") == sid), None)
    if not rec or rec.get("role") != R.PRIMARY or not rec.get("retired") or not rec.get("project"):
        return sid, None
    live = [e for e in R.open_primaries(_entries(), store, rec["project"], exclude=[sid]) if e.get("sessionId")]
    if not live:
        return None, (f"{sid} is a retired primary and its project has no running primary to take the message; "
                      "nothing was queued")
    live.sort(key=lambda e: e.get("startedAt") or 0, reverse=True)
    new = str(live[0]["sessionId"])
    return new, f"redirected from {sid[:8]} ({rec.get('name') or 'retired primary'}), retired by a handoff"


def _write(args, kind: str) -> int:
    sid = _resolve(args.session)
    if not sid:
        print(f"no such session: {args.session} (see `python -m interjector sessions`)", file=sys.stderr)
        return 2
    sid, why = _successor(sid)
    if sid is None:
        print(why, file=sys.stderr)
        return 2
    from interjector import relay     # the grant check dispatch's announcements go through too
    text = f"{args.text}\n\n({why}: this project's current primary is you.)" if why else args.text
    import os
    import gk_grants as GR
    # A note typed at a plain terminal is the owner's; one sent from inside a Claude Code session is a peer's.
    me = GR.who()
    peer = not GR.is_owner(me)
    mine = me.get("session") or None
    sender = S.sender_source(mine) if peer else "user"
    from interjector import roles as R
    refused = relay.send(sid, text, sender, kind, match=getattr(args, "match", None),
                         sender_name=R.session_name(mine) if peer and mine else None)
    if refused:
        print(refused, file=sys.stderr)
        return 2
    print(f"{kind} queued for {sid}" + (f", {why}" if why else "") + "; it is delivered at the session's next step")
    return 0


def _list() -> int:
    for mtime, sid in _sessions()[:20]:
        d = S.home() / sid
        events = sum(1 for _ in open(d / "events.jsonl", encoding="utf-8"))
        pend = len(list((d / "inbox").glob("*.json")))
        print(f"{sid}  last {time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))}  "
              f"{events} events  {pend} pending")
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m interjector")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sessions")
    for name in ("say", "hold"):
        p = sub.add_parser(name)
        p.add_argument("--session", required=True)
        p.add_argument("text")
    b = sub.add_parser("block")
    b.add_argument("--session", required=True)
    b.add_argument("--match", required=True, help="regex matched against '<tool> <command or path>'")
    b.add_argument("text")
    w = sub.add_parser("watch")
    w.add_argument("--session")
    w.add_argument("--once", action="store_true")
    w.add_argument("--interval", type=float, default=5.0)
    g = sub.add_parser("guesses", help="predict-then-confirm guesses paired with your replies (hit rate)")
    g.add_argument("--html", help="write a review page where you mark each guess Right or Wrong")
    bd = sub.add_parser("board", help="every open Claude Code session on one local page, waiting on you first")
    bd.add_argument("--out", "--html", nargs="?", const="", metavar="PATH",
                    help="where to write the page (default: board.html in the Interjector's folder)")
    bd.add_argument("--watch", type=float, metavar="N", help="rewrite the page every N seconds; it reloads itself")
    bd.add_argument("--json", action="store_true", help="print the board as JSON instead of writing the page")
    bd.add_argument("--all", action="store_true", help="also show empty sessions and finished, stopped subs")
    return ap


def main(argv=None) -> int:
    import gk_grants as GR
    GR.settle_proof()         # first: no child of this process inherits the board's proof
    args = parser().parse_args(argv)
    if args.cmd == "sessions":
        return _list()
    if args.cmd == "say":
        return _write(args, "comment")
    if args.cmd == "block":
        return _write(args, "block")
    if args.cmd == "hold":
        return _write(args, "hold")
    if args.cmd == "board":
        from interjector import board as B
        if args.watch is not None and args.watch <= 0:
            print("--watch needs a number of seconds above 0", file=sys.stderr)
            return 2
        try:
            return B.run(out=Path(args.out) if args.out else None, watch=args.watch, as_json=args.json,
                         include_all=args.all)
        except KeyboardInterrupt:
            return 0
    if args.cmd == "guesses":
        from interjector import guesses as G
        pairs = G.collect()
        print(G.summary(pairs))
        if args.html:
            print(f"review page: {G.render_html(pairs, Path(args.html))}")
        return 0
    from interjector.watch import run as watch_run
    return watch_run(session=args.session, once=args.once, interval=args.interval)


if __name__ == "__main__":
    sys.exit(main())
