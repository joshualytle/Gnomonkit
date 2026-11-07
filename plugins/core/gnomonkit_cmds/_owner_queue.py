"""gnomonkit work owner: the owner queue, one place for the steps only a person can take.

    gnomonkit work owner file --title TEXT [--body-file F | --body TEXT] [--command TEXT] [--as NAME]
    gnomonkit work owner list [--repo OWNER/NAME ...]
    gnomonkit work owner done REF [--note TEXT]

A step that physically needs the owner (a login, a click in a settings page, a decision only they
can make) is filed as an issue labelled gk:owner in a private repository. Asking again for the same
step (same title, still open) adds a comment to the same issue, one comment per occurrence, each
naming the session that asked and ending with the exact command to run; `list` counts the distinct
sessions blocked on each item. Closing the issue, or `done`, clears it.

It reuses the work-item plumbing: the same `gh` calls, the same secret scrubbing of every word sent,
the same session marker in each comment. Public repositories are always refused here, whatever the
profile's work.allow_public says: the queue holds what the owner must do by hand, and that is not
for the public.
"""
from __future__ import annotations

import re
import time

from . import _common as C
from . import _work_source as W

OWNER_LABEL = "gk:owner"
OWNER_COLOUR, OWNER_DESC = "d93f0b", "A step only the owner can take (gnomonkit work owner)"
OWNER_NOTE = "<!-- gk:owner: one issue per step; each comment below is one session asking. -->"
LIST_FIELDS = "number,title,state,labels,url,createdAt,updatedAt,closedAt,comments"
MAX_TEXT = 6000


def register(ps, work) -> None:
    """Add `owner` to the work subparsers `ps`; `work` is the work module (shared plumbing)."""
    q = ps.add_parser("owner", help="the owner queue: steps only a person can take")
    qs = q.add_subparsers(dest="owner_cmd", metavar="<file|list|done>")

    def sub(name, fn, hlp):
        s = qs.add_parser(name, help=hlp)
        s.add_argument("--json", action="store_true", help="machine-readable output")
        s.set_defaults(func=fn)
        return s

    s = sub("file", lambda a: cmd_file(a, work), "file a step for the owner, or add an occurrence to the open one")
    s.add_argument("--repo", metavar="OWNER/NAME", help="the private repository (default: the project's own, "
                   "else the work repository)")
    s.add_argument("--title", required=True, help="the step, one line (the same title adds to the same item)")
    s.add_argument("--body", help="what the owner needs to know")
    s.add_argument("--body-file", metavar="F", help="read what the owner needs to know from this file")
    s.add_argument("--command", help="the exact command to run, or the link to open")
    s.add_argument("--as", dest="name", metavar="NAME", help="the asking session's name (default: <repo>:<id>)")
    s = sub("list", lambda a: cmd_list(a, work), "the open steps, the most-blocked first")
    s.add_argument("--repo", action="append", default=[], metavar="OWNER/NAME",
                   help="a repository to read (repeat for several; default: the project's own, else the work repo)")
    s = sub("done", lambda a: cmd_done(a, work), "the owner took the step: comment and close the issue")
    s.add_argument("ref", metavar="REF", help="issue number, owner/name#N or the issue URL")
    s.add_argument("--repo", metavar="OWNER/NAME", help="the repository (default: the one in REF)")
    s.add_argument("--note", help="what was done, as the closing comment")
    q.set_defaults(func=lambda a: (q.print_help(), 0)[1])


# ---- repository -------------------------------------------------------------------------------------
def private_repo(work, explicit: str | None) -> str:
    """The repository for the queue: always private. `explicit` or the work module's default order."""
    class _A:
        repo = explicit
    name = explicit.strip() if explicit else None
    if name:
        if W.is_ado(name):
            raise C.CommandError("the owner queue is kept in GitHub repositories for now; %s is an Azure DevOps "
                                 "project. Use a private GitHub repository (--repo owner/name)" % name)
        if not C._REPO.match(name):
            raise C.CommandError("%r is not a repository; write owner/name" % name)
        canonical, vis = work._view_repo(name)
    else:
        canonical = work.resolve_repo(_A())
        canonical, vis = work._view_repo(canonical)
    if W.is_ado(canonical):
        raise C.CommandError("the owner queue is kept in GitHub repositories for now; %s is an Azure DevOps "
                             "project. Use a private GitHub repository (--repo owner/name)" % canonical)
    if vis == "PUBLIC":
        raise C.CommandError("%s is public, so its issues are public: the owner queue holds the steps only you can "
                             "take and is kept in private repositories only. Use a private one (--repo, or "
                             "`gnomonkit profile set work.repo=owner/name`)" % canonical)
    return canonical


def ensure_label(work, repo: str) -> None:
    data = work._gh_json(["label", "list", "--repo", repo, "--limit", "500", "--json", "name"])
    if any(str(x.get("name") or "").lower() == OWNER_LABEL for x in data or [] if isinstance(x, dict)):
        return
    try:
        W.gh(["label", "create", OWNER_LABEL, "--repo", repo, "--color", OWNER_COLOUR, "--description", OWNER_DESC])
    except W.GhError as e:
        if "already exists" not in str(e).lower():
            raise C.CommandError(str(e)) from None


# ---- reading ----------------------------------------------------------------------------------------
def norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", str(title or "")).strip().lower()


def owner_issues(repo: str, state: str = "open") -> list:
    data = W.gh_json(["issue", "list", "--repo", repo, "--label", OWNER_LABEL, "--state", state, "--limit",
                      str(W.LIST_LIMIT), "--json", LIST_FIELDS])
    return [i for i in data if isinstance(i, dict) and isinstance(i.get("number"), int)] if isinstance(data, list) \
        else []


_RUN = re.compile(r"^Run:\s*\n+\s*(`{3,})text\n(.*?)\n\s*\1[ \t]*$", re.S | re.M)
_FOOTER = re.compile(r"<sub>.*?</sub>", re.S)


def split_occurrence(body) -> tuple:
    """(command, detail) from a comment `cmd_file` wrote: the fenced command, and the free text."""
    text = W.MARKER.sub("", str(body or ""))
    m = _RUN.search(text)
    command = m.group(2).strip() if m else ""
    rest = _RUN.sub("", text) if m else text
    rest = _FOOTER.sub("", rest)
    rest = re.sub(r"^Needs the owner\. Asked by session `[^`]*`\.?\s*", "", rest.strip())
    rest = re.sub(r"^Run:\s*$", "", rest, flags=re.M)
    return command[:500], re.sub(r"\n{3,}", "\n\n", rest).strip()[:600]


def occurrences(issue: dict) -> list:
    """[{session, machine, at}] for each owner-kind comment, oldest first."""
    out = []
    for c in issue.get("comments") or []:
        if not isinstance(c, dict):
            continue
        m = W.parse_marker(c.get("body"))
        if m and m.get("kind") == "owner":
            command, detail = split_occurrence(c.get("body"))
            out.append({"session": m.get("session") or "", "machine": m.get("machine") or "",
                        "at": W.parse_time(c.get("createdAt")), "command": command, "detail": detail})
    out.sort(key=lambda o: o["at"] or 0)
    return out


def row(repo: str, issue: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    occ = occurrences(issue)
    sessions = list(dict.fromkeys(o["session"] for o in occ if o["session"]))
    last = max([o["at"] for o in occ if o["at"]] or [W.parse_time(issue.get("updatedAt")) or 0]) or None
    return {"repo": repo, "number": issue["number"], "ref": "%s#%d" % (repo, issue["number"]),
            "title": W.scrub_or_withhold(issue.get("title") or "", "title"), "url": issue.get("url"),
            "sessions": sessions, "blocked": len(sessions) or 1, "asks": len(occ),
            "command": W.scrub_or_withhold(next((o["command"] for o in reversed(occ) if o["command"]), ""), "comment"),
            "detail": W.scrub_or_withhold(next((o["detail"] for o in reversed(occ) if o["detail"]), ""), "comment"),
            "last_asked_age": W.age(now - last) if last else None, "last_asked": last}


def queue(repos: list, now: float | None = None) -> list:
    """Rows for every open owner item in `repos` (private ones; a repository that cannot be read is
    skipped), the most-blocked first, then the longest waiting."""
    rows = []
    for repo in repos:
        try:
            rows += [row(repo, i, now) for i in owner_issues(repo)]
        except W.GhError:
            continue
    rows.sort(key=lambda r: (-r["blocked"], r["last_asked"] or 0, r["ref"]))
    return rows


# ---- commands ---------------------------------------------------------------------------------------
def _text(args) -> str:
    if args.body_file:
        try:
            with open(args.body_file, encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError as e:
            raise C.CommandError("can't read %s (%s)" % (args.body_file, type(e).__name__)) from None
    return (args.body or "").strip()


def occurrence_text(name: str, body: str, command: str) -> str:
    parts = ["Needs the owner. Asked by session `%s`." % name]
    if command:
        tick = "```" if "```" not in command else "````"
        parts += ["", "Run:", "", "%stext\n%s\n%s" % (tick, command, tick)]
    if body:
        parts += ["", body]
    return "\n".join(parts)


def cmd_file(args, work) -> int:
    repo = private_repo(work, args.repo)
    title = re.sub(r"\s+", " ", work._outgoing(args.title)).strip()[:200]
    if not title:
        raise C.CommandError("an owner step needs a title")
    body, command = _text(args), re.sub(r"[\r\n]+", " ", args.command or "").strip()
    name = work.session_name(args.name)
    ensure_label(work, repo)
    same = [i for i in owner_issues(repo) if norm_title(i.get("title")) == norm_title(title)]
    created = not same
    if created:
        out = work._with_file(work._outgoing(OWNER_NOTE + "\n\nA step only the owner can take. Each comment below is "
                                             "one session asking for it; `dispatch needs-owner done N` clears it."),
                              lambda f: work._gh(["issue", "create", "--repo", repo, "--title", title, "--body-file",
                                                  f, "--label", OWNER_LABEL]))
        m = re.search(r"/issues/(\d+)", (out or "").strip().splitlines()[-1] if (out or "").strip() else "")
        if not m:
            raise C.CommandError("gh created the issue but returned no number")
        n = int(m.group(1))
    else:
        n = same[0]["number"]
    text = work._outgoing(occurrence_text(name, body, command))[:MAX_TEXT] + work._footer("owner", name)
    work._with_file(text, lambda f: work._gh(["issue", "comment", str(n), "--repo", repo, "--body-file", f]))
    verb = "filed" if created else "added to"
    return work._emit(args, {"repo": repo, "number": n, "ref": "%s#%d" % (repo, n), "created": created},
                      "%s owner step %s#%d: %s" % (verb, repo, n, title))


def cmd_list(args, work) -> int:
    repos = [private_repo(work, r) for r in args.repo] or [private_repo(work, None)]
    rows = queue(list(dict.fromkeys(repos)))
    if args.json:
        return work._emit(args, {"items": rows}, "")
    if not rows:
        print("nothing needs the owner in %s" % ", ".join(repos))
        return 0
    for r in rows:
        who = ", ".join(r["sessions"]) or "a session"
        print("%s  %d blocked  %s  (%s; last asked %s ago)" % (r["ref"], r["blocked"], r["title"][:90], who,
                                                                 r["last_asked_age"] or "?"))
    return 0


def cmd_done(args, work) -> int:
    ref_repo, n = work.parse_ref(args.ref)
    repo = private_repo(work, ref_repo or args.repo)
    try:
        issue = W.view_issue(repo, n)
    except W.GhError as e:
        raise C.CommandError(str(e)) from None
    if OWNER_LABEL not in W.label_names(issue):
        raise C.CommandError("%s#%d is not an owner step (it has no %s label)" % (repo, n, OWNER_LABEL))
    if W.state_of(issue) == "closed":
        return work._emit(args, {"repo": repo, "number": n, "state": "closed", "already": True},
                          "%s#%d is already cleared" % (repo, n))
    note = (args.note or "").strip()
    work._comment(repo, n, "owner-done", "Cleared. %s" % note if note else "Cleared.")
    work._gh(["issue", "close", str(n), "--repo", repo])
    return work._emit(args, {"repo": repo, "number": n, "state": "closed"}, "cleared %s#%d" % (repo, n))
