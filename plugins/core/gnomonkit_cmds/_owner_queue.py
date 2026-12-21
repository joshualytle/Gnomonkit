"""gnomonkit work owner: the owner queue, one place for the steps only a person can take.

    gnomonkit work owner file --title TEXT [--body-file F | --body TEXT] [--command TEXT] [--where phone|pc]
                              [--as NAME]
    gnomonkit work owner list [--repo OWNER/NAME ...] [--all]
    gnomonkit work owner reclassify [--repo OWNER/NAME ...] [--apply]
    gnomonkit work owner settle [--repo OWNER/NAME ...] [--apply]
    gnomonkit work owner done REF [--note TEXT]

A step that physically needs the owner (a login, a click in a settings page, a decision only they
can make) is filed as an issue labelled gk:owner in a private repository. Asking again for the same
step (same title, still open) adds a comment to the same issue, one comment per occurrence, each
naming the session that asked and ending with the exact command to run; `list` counts the distinct
sessions blocked on each item. Closing the issue, or `done`, clears it.

The queue triages itself before the owner sees it: an ask whose linked pull requests and items have all
merged or closed, or that a newer ask says it replaces, is settled. `list` hides settled asks (--all
shows them); `settle` names them with the reason, and `settle --apply` closes them with that reason.

Every step says where it can be done, `where`: `phone` (a tap, a link, an answer) or `pc` (a command, a script,
a file on a drive). `file --where` says it; without it the rule in `classify_where` decides from the step, and
when unsure the answer is `pc`. The word is kept as a label on the issue; an item without one is classified
when it is read, so nothing needs rewriting, and `reclassify --apply` writes the label once.

It reuses the work-item plumbing: the same `gh` calls, the same secret scrubbing of every word sent,
the same session marker in each comment. Public repositories are always refused here, whatever the
profile's work.allow_public says: the queue holds what the owner must do by hand, and that is not
for the public.
"""
from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import _common as C
from . import _work_source as W

OWNER_LABEL = "gk:owner"
OWNER_COLOUR, OWNER_DESC = "d93f0b", "A step only the owner can take (gnomonkit work owner)"
OWNER_NOTE = "<!-- gk:owner: one issue per step; each comment below is one session asking. -->"
LIST_FIELDS = "number,title,state,labels,url,createdAt,updatedAt,closedAt,comments,body"
WHERE_VALUES = ("phone", "pc")
WHERE_LABEL = {"phone": "gk:where-phone", "pc": "gk:where-pc"}
WHERE_COLOUR = "0e8a16"
WHERE_TITLE = {"phone": "on the phone", "pc": "at the computer"}
MAX_TEXT = 6000
MAX_BODY = 20000          # the issue body a row carries; past this the row says it was cut and links to the issue


def register(ps, work) -> None:
    """Add `owner` to the work subparsers `ps`; `work` is the work module (shared plumbing)."""
    q = ps.add_parser("owner", help="the owner queue: steps only a person can take")
    qs = q.add_subparsers(dest="owner_cmd", metavar="<file|list|reclassify|settle|done>")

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
    s.add_argument("--where", choices=WHERE_VALUES, help="where the step can be done: phone (a tap, a link, an "
                   "answer) or pc (a command, a script, a file on a drive). Default: decided from the step; "
                   "unsure means pc. Never file a command or script as phone")
    s = sub("reclassify", lambda a: cmd_reclassify(a, work), "give every open step without a `where` the one the "
            "rule decides (a dry run unless --apply)")
    s.add_argument("--repo", action="append", default=[], metavar="OWNER/NAME",
                   help="a repository to read (repeat for several; default: the project's own, else the work repo)")
    s.add_argument("--apply", action="store_true", help="write the label on each (default: only show them)")
    s = sub("list", lambda a: cmd_list(a, work), "the open steps, the most-blocked first")
    s.add_argument("--repo", action="append", default=[], metavar="OWNER/NAME",
                   help="a repository to read (repeat for several; default: the project's own, else the work repo)")
    s.add_argument("--all", action="store_true", help="also show settled asks (their links merged or closed)")
    s = sub("settle", lambda a: cmd_settle(a, work), "asks that no longer need the owner, and why")
    s.add_argument("--repo", action="append", default=[], metavar="OWNER/NAME",
                   help="a repository to read (repeat for several; default: the project's own, else the work repo)")
    s.add_argument("--apply", action="store_true", help="close each settled ask with its reason")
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


def ensure_label(work, repo: str, name: str = OWNER_LABEL, colour: str = OWNER_COLOUR, desc: str = OWNER_DESC) -> None:
    data = work._gh_json(["label", "list", "--repo", repo, "--limit", "500", "--json", "name"])
    if any(str(x.get("name") or "").lower() == name for x in data or [] if isinstance(x, dict)):
        return
    try:
        W.gh(["label", "create", name, "--repo", repo, "--color", colour, "--description", desc])
    except W.GhError as e:
        if "already exists" not in str(e).lower():
            raise C.CommandError(str(e)) from None


# ---- reading ----------------------------------------------------------------------------------------
def norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", str(title or "")).strip().lower()


def owner_issues(repo: str, state: str = "open", fresh: bool = False) -> list:
    """The owner asks in `repo`. A list for display may be minutes old: the open asks come from the repository's
    shared snapshot (_gh_snapshot, the read `work list` and the roadmap share), others from the pace's shared read
    cache; `fresh` (filing an ask, closing settled ones: a write rests on it) always asks GitHub."""
    if state == "open":
        from . import _gh_snapshot as S
        got = S.open_issues(repo, OWNER_LABEL, fresh=fresh)
        if got is not None:
            return got[:W.LIST_LIMIT]
    data = W.gh_json(["issue", "list", "--repo", repo, "--label", OWNER_LABEL, "--state", state, "--limit",
                      str(W.LIST_LIMIT), "--json", LIST_FIELDS], cache=not fresh)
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
    return command, re.sub(r"\n{3,}", "\n\n", rest).strip()      # whole: a step is never cut mid-way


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


_URL = re.compile(r"^https?://\S+$", re.I)
_PATHISH = re.compile(r"(?:^|[\s(`])(?:[A-Za-z]:[\\/]|\\\\|~?/[\w.-]+/|\.{1,2}[\\/])|\.(?:ps1|sh|bat|cmd|py)\b")


def classify_where(command: str, title: str = "", detail: str = "") -> str:
    """Where the step can be done, from the step itself: `phone` or `pc`.
    A command, a script path or a path on a drive is `pc`. Only web links, or no step at all in a plain
    question, is `phone`. A link beside a command, a fenced block or a path in the words, or anything
    unclear, is `pc`: a step filed as phone that needs a computer is worse than the other way round."""
    cmd = str(command or "").strip()
    if cmd:
        return "phone" if all(_URL.match(t) for t in cmd.split()) else "pc"
    words = "%s\n%s" % (title or "", detail or "")
    return "pc" if "```" in words or _PATHISH.search(words) else "phone"


def where_label(issue: dict) -> str | None:
    """The `where` an issue was given (its label), else None."""
    names = W.label_names(issue)
    return next((w for w in WHERE_VALUES if WHERE_LABEL[w] in names), None)


def row(repo: str, issue: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    occ = occurrences(issue)
    sessions = list(dict.fromkeys(o["session"] for o in occ if o["session"]))
    newest = occ[-1] if occ else {}      # the current ask: its command and words, never an older ask's
    body = W.scrub_or_withhold(str(issue.get("body") or ""), "body")
    last = max([o["at"] for o in occ if o["at"]] or [W.parse_time(issue.get("updatedAt")) or 0]) or None
    return {"repo": repo, "number": issue["number"], "ref": "%s#%d" % (repo, issue["number"]),
            "title": W.scrub_or_withhold(issue.get("title") or "", "title"), "url": issue.get("url"),
            "sessions": sessions, "blocked": len(sessions) or 1, "asks": len(occ),
            "command": W.scrub_or_withhold(newest.get("command") or "", "comment"),
            "detail": W.scrub_or_withhold(newest.get("detail") or "", "comment"),
            "body": body[:MAX_BODY], "body_cut": len(body) > MAX_BODY,
            "where": where_label(issue) or classify_where(newest.get("command") or "", issue.get("title") or "",
                                                          newest.get("detail") or ""),
            "where_set": where_label(issue) is not None,
            "last_asked_age": W.age(now - last) if last else None, "last_asked": last}


def cache_path() -> str:
    return os.path.join(C.gnomonkit_home(), "work", "owner-cache.json")


def _cache_load() -> dict:
    try:
        with open(cache_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _cache_save(data: dict) -> None:
    p = cache_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
    except OSError:
        pass                    # no copy kept: a later failed read then says so without a list


def queue(repos: list, now: float | None = None, settle: bool = True, lookup=None, unread: list | None = None,
          cached: dict | None = None, fresh: bool = False) -> list:
    """Rows for every open owner item in `repos` (private ones), the most-blocked first, then the longest waiting.
    A repository that cannot be read now (a rate limit, a timeout) is named in `unread` when a list is given, and
    its rows come from the last good read, kept on this machine: a failed read never empties the queue. Each such
    repository's last good read time goes in `cached` ({repo: epoch}, None when there is no copy). With `settle`,
    each row carries `settled`: why the ask no longer needs the owner (see settled_reasons), else None."""
    def read(repo):
        try:
            return owner_issues(repo, fresh=True) if fresh else owner_issues(repo)
        except W.GhError:
            return None

    rows, issues = [], []
    repos = list(repos)
    if not repos:
        return rows
    with ThreadPoolExecutor(max_workers=min(LINK_WORKERS, len(repos))) as pool:   # many repositories, one wait
        found = list(pool.map(read, repos))
    copy = _cache_load()
    fresh = False
    for repo, got in zip(repos, found):
        if got is None:
            if unread is not None:
                unread.append(repo)
            kept = copy.get(repo) if isinstance(copy.get(repo), dict) else None
            if cached is not None:
                cached[repo] = kept.get("at") if kept else None
            if not kept:
                continue
            got = [i for i in kept.get("issues") or [] if isinstance(i, dict) and isinstance(i.get("number"), int)]
        else:
            copy[repo] = {"at": time.time(), "issues": got}
            fresh = True
        rows += [row(repo, i, now) for i in got]
        issues += [(repo, i) for i in got]
    if settle:
        why = settled_reasons(issues, lookup=lookup, now=now)
        for r in rows:
            r["settled"] = why.get(r["ref"])
    rows.sort(key=lambda r: (-r["blocked"], r["last_asked"] or 0, r["ref"]))
    if fresh:
        _cache_save(copy)
    return rows


# ---- settled asks -----------------------------------------------------------------------------------
# An ask is settled, and no longer needs the owner, when every pull request or work item it links has
# merged or closed, or when a newer open ask says it replaces this one. Links are read from the title and
# the newest ask only (an older ask's links are history): a GitHub URL to an issue or pull request, owner/name#N, or #N (in the ask's repository).
# Settled asks are hidden from `list` (and so from dispatch and the board) unless --all; `settle --apply`
# closes them with the reason. Nothing is settled while a link's state cannot be read.
_LINK = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:pull|issues)/(\d+)"
                   r"|(?<![\w/#&])(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)\b")
_REPLACES = re.compile(r"\b(?:replaces|supersedes)\s+(?:the\s+ask\s+)?((?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+|"
                       r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+)", re.I)
LINK_TTL_S = 600          # an open link's state is read again after this long; merged and closed are final
LINK_WORKERS = 6


def _texts(issue: dict) -> list:
    """The title and the newest ask: an older ask's links are not the owner's step any more."""
    out = [str(issue.get("title") or "")]
    asks = []
    for c in issue.get("comments") or []:
        if isinstance(c, dict):
            m = W.parse_marker(c.get("body"))
            if m and m.get("kind") == "owner":
                text = _FOOTER.sub("", W.MARKER.sub("", str(c.get("body") or "")))
                asks.append((W.parse_time(c.get("createdAt")) or 0, len(asks), text))
    if asks:
        out.append(max(asks)[2])
    return out


def _ref(repo: str, n) -> str:
    return "%s#%d" % (repo, int(n))


def _match_ref(m, repo: str) -> str:
    return _ref(m.group(1), m.group(2)) if m.group(1) else _ref(m.group(3) or repo, m.group(4))


def _mixed(text: str, repo: str) -> bool:
    """Whether the text names another repository: a bare #N beside such a name could mean either."""
    for m in _LINK.finditer(text):
        named = m.group(1) or m.group(3)
        if named and named.lower() != repo.lower():
            return True
    return False


def _refs(text: str, repo: str) -> list:
    """[(ref, unsure)] for each link in `text`; unsure is a bare #N in a text that names another repository."""
    mixed = _mixed(text, repo)
    return [(_match_ref(m, repo), mixed and not (m.group(1) or m.group(3))) for m in _LINK.finditer(text)]


def links(repo: str, issue: dict) -> list:
    """The pull requests and items an ask links, as owner/name#N refs, without the ask itself."""
    own = _ref(repo, issue["number"]).lower()
    found = []
    for text in _texts(issue):
        for ref, doubt in _refs(text, repo):
            if not doubt and ref.lower() != own and ref not in found:
                found.append(ref)
    return found


def unsure(repo: str, issue: dict) -> bool:
    """Whether the ask has a bare #N beside another repository's name: never matched across repositories,
    and the ask is not settled on a guess."""
    return any(doubt for text in _texts(issue) for _r, doubt in _refs(text, repo))


def replaced(repo: str, issue: dict) -> list:
    """Refs this ask says it replaces ("replaces #N", "supersedes owner/name#N")."""
    out = []
    for text in _texts(issue):
        for m in _REPLACES.finditer(text):
            lm = _LINK.search(m.group(1))
            if lm and not (_mixed(text, repo) and not (lm.group(1) or lm.group(3))):
                out.append(_match_ref(lm, repo))
    return out


def _cache_path() -> str:
    return os.path.join(C.gnomonkit_home(), "owner", "link-state.json")


def _load_cache() -> dict:
    try:
        with open(_cache_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict) -> None:
    p = _cache_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
        os.replace(p + ".tmp", p)
    except OSError:
        pass                    # a lost cache means one more lookup, never a wrong answer


def link_state(ref: str) -> str | None:
    """merged, closed or open for a pull request or issue ref; None when it cannot be read."""
    repo, _, n = ref.rpartition("#")
    try:
        data = W.gh_json(["api", "repos/%s/issues/%s" % (repo, n)])
    except W.GhError:
        return None
    if not isinstance(data, dict):
        return None
    pr = data.get("pull_request")
    if isinstance(pr, dict) and pr.get("merged_at"):
        return "merged"
    return "closed" if str(data.get("state") or "").lower() == "closed" else "open"


def link_states(refs, lookup=None, now: float | None = None) -> dict:
    """{ref: state} for `refs`, through a cache: merged and closed are kept for good, open for LINK_TTL_S."""
    now = time.time() if now is None else now
    cache = _load_cache()
    out, todo = {}, []
    for ref in dict.fromkeys(refs):
        hit = cache.get(ref)
        if isinstance(hit, dict) and (hit.get("state") in ("merged", "closed")
                                      or now - float(hit.get("at") or 0) < LINK_TTL_S):
            out[ref] = hit.get("state")
        else:
            todo.append(ref)
    if todo:
        with ThreadPoolExecutor(max_workers=min(LINK_WORKERS, len(todo))) as pool:
            for ref, state in zip(todo, pool.map(lookup or link_state, todo)):
                out[ref] = state
                if state:
                    cache[ref] = {"state": state, "at": now}
        _save_cache(cache)
    return out


def settled_reasons(issues: list, lookup=None, now: float | None = None) -> dict:
    """{ask ref: why it is settled} for the open asks in `issues` ([(repo, issue)])."""
    why = {}
    asks = {_ref(repo, i["number"]).lower(): _ref(repo, i["number"]) for repo, i in issues}
    for repo, i in issues:
        me = _ref(repo, i["number"])
        for old in replaced(repo, i):
            key = asks.get(old.lower())
            if key and key != me:
                why[key] = "replaced by %s" % me
    linked = {_ref(repo, i["number"]): [x for x in links(repo, i) if x.lower() not in asks] for repo, i in issues}
    doubtful = {_ref(repo, i["number"]) for repo, i in issues if unsure(repo, i)}
    states = link_states([x for refs in linked.values() for x in refs], lookup=lookup, now=now)
    for ref, refs in linked.items():
        if ref in why or not refs or ref in doubtful:
            continue
        got = [states.get(x) for x in refs]
        if all(s in ("merged", "closed") for s in got):
            why[ref] = "; ".join("%s %s" % (x, s) for x, s in zip(refs, got))
    return why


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
    same = [i for i in owner_issues(repo, fresh=True) if norm_title(i.get("title")) == norm_title(title)]
    created = not same
    if created:
        out = work._with_file(work._outgoing(OWNER_NOTE + "\n\nA step only the owner can take. Each comment below is "
                                             "one session asking for it; `dispatch needs-owner done N` clears it."),
                              lambda f: work._gh(["issue", "create", "--repo", repo, "--title", title, "--body-file",
                                                  f, "--label", OWNER_LABEL]))
        m = re.search(r"/issues/(\d+)", (out or "").strip().splitlines()[-1] if (out or "").strip() else "")
        if not m:
            raise C.CommandError("gh created the issue but returned no number")
        n, have = int(m.group(1)), set()
    else:
        n, have = same[0]["number"], W.label_names(same[0])
    text = work._outgoing(occurrence_text(name, body, command))[:MAX_TEXT] + work._footer("owner", name)
    work._with_file(text, lambda f: work._gh(["issue", "comment", str(n), "--repo", repo, "--body-file", f]))
    where = getattr(args, "where", None)      # a caller that builds its own arguments (ci.py) may not set it
    if where:
        set_where(work, repo, n, where, have)
    verb = "filed" if created else "added to"
    return work._emit(args, {"repo": repo, "number": n, "ref": "%s#%d" % (repo, n), "created": created,
                             "where": where},
                      "%s owner step %s#%d: %s" % (verb, repo, n, title))


def set_where(work, repo: str, n: int, where: str, have: set) -> None:
    """Label issue n with where (and take the other word off): the one place `where` is written."""
    other = WHERE_LABEL["pc" if where == "phone" else "phone"]
    ensure_label(work, repo, WHERE_LABEL[where], WHERE_COLOUR, "Where an owner step can be done: " + WHERE_TITLE[where])
    argv = ["issue", "edit", str(n), "--repo", repo]
    if WHERE_LABEL[where] not in have:
        argv += ["--add-label", WHERE_LABEL[where]]
    if other in have:
        argv += ["--remove-label", other]
    if len(argv) > 5:
        work._gh(argv)


def cmd_reclassify(args, work) -> int:
    repos = list(dict.fromkeys([private_repo(work, r) for r in args.repo] or [private_repo(work, None)]))
    unread = []
    rows = [r for r in queue(repos, settle=False, unread=unread) if not r["where_set"]]
    done = []
    if args.apply:
        for r in rows:
            if r["repo"] in unread:
                continue                    # read from an old copy: nothing is written on a guess about its state
            set_where(work, r["repo"], r["number"], r["where"], set())
            done.append(r["ref"])
    items = [{"ref": r["ref"], "title": r["title"], "where": r["where"]} for r in rows]
    if args.json:
        return work._emit(args, {"applied": bool(args.apply), "items": items, "written": done, "unread": unread}, "")
    for r in rows:
        print("%s%s  %s  (%s)" % ("labelled " if r["ref"] in done else "", r["ref"], r["title"][:90],
                                  WHERE_TITLE[r["where"]]))
    for repo in unread:
        print("could not read %s now: nothing was written there" % repo)
    if not rows:
        print("every open step already says where it can be done")
    elif not args.apply:
        print("%d step(s) would be labelled; --apply writes it" % len(rows))
    return 0


def grouped(rows: list) -> dict:
    return {w: [r for r in rows if r.get("where") == w] for w in WHERE_VALUES}


def cmd_list(args, work) -> int:
    repos = [private_repo(work, r) for r in args.repo] or [private_repo(work, None)]
    unread, cached = [], {}
    repos = list(dict.fromkeys(repos))
    rows = queue(repos, unread=unread, cached=cached)
    settled = [r for r in rows if r.get("settled")]
    shown = rows if args.all else [r for r in rows if not r.get("settled")]
    # Nothing read and no earlier copy to show: say it failed (exit 3), never an empty queue.
    blind = bool(unread) and len(unread) == len(repos) and not any(cached.get(r) for r in unread)
    if args.json:
        # `unread`: repositories that could not be read now (a rate limit, a timeout); their rows, if any, are the
        # last good read, from the time in `cached`.
        work._emit(args, {"items": shown, "counts": {w: len(g) for w, g in grouped(shown).items()},
                          "settled": settled, "unread": unread,
                          "cached": {r: cached.get(r) for r in unread}}, "")
        return 3 if blind else 0
    for repo in unread:
        at = cached.get(repo)
        print("could not read %s now (GitHub refused or did not answer); %s" % (
            repo, "showing it as read %s ago" % W.age(time.time() - at) if at else "no earlier copy to show: "
            "its asks are missing from this list, try again later"))
    if blind:
        return 3
    if not shown and not unread:
        print("nothing needs the owner in %s" % ", ".join(repos))
    for w, group in grouped(shown).items():     # the phone first: what can be done now, then what waits for a computer
        if not group:
            continue
        print("%s (%d)" % (WHERE_TITLE[w], len(group)))
        for r in group:
            who = ", ".join(r["sessions"]) or "a session"
            print("  %s  %d blocked  %s  (%s; last asked %s ago)%s" % (
                r["ref"], r["blocked"], r["title"][:90], who, r["last_asked_age"] or "?",
                "  [settled: %s]" % r["settled"] if r.get("settled") else ""))
    if settled and not args.all:
        print("%d settled ask(s) hidden; `gnomonkit work owner settle` names them, --apply closes them"
              % len(settled))
    return 0


def cmd_settle(args, work) -> int:
    repos = [private_repo(work, r) for r in args.repo] or [private_repo(work, None)]
    rows = [r for r in queue(list(dict.fromkeys(repos)), fresh=bool(args.apply)) if r.get("settled")]
    closed = []
    if args.apply:
        for r in rows:
            repo, _, n = r["ref"].rpartition("#")
            work._comment(repo, int(n), "owner-done", "Settled: %s." % r["settled"])
            work._gh(["issue", "close", n, "--repo", repo])
            closed.append(r["ref"])
    if args.json:
        return work._emit(args, {"settled": [{"ref": r["ref"], "title": r["title"], "why": r["settled"]}
                                             for r in rows], "closed": closed}, "")
    if not rows:
        print("no settled asks in %s" % ", ".join(repos))
    for r in rows:
        print("%s%s  %s  (%s)" % ("closed " if args.apply else "", r["ref"], r["title"][:90], r["settled"]))
    if rows and not args.apply:
        print("--apply closes these with the reason")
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
