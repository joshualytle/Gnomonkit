"""One read of a repository's open issues, shared by every view that lists them, through REST conditional requests.

The board and the scripted poll ask three views of each repository (`work owner list`, `work list`, `work roadmap`),
and sessions ask them again, each a GitHub GraphQL list of its own. They all list the same open issues, with
different labels. This module reads a repository's open issues once, keeps the answer on disk for a few minutes
(`github.list_cache_seconds`, default 300) and lets each view take the issues with its label from it:

- the read goes through GitHub's REST API (`gh api`) with a conditional request: each page's ETag is kept, and the
  next read sends it as If-None-Match. GitHub answers 304 Not Modified when nothing changed, and a 304 does not
  count against the hourly budget. The comments of an issue are read only when the issue changed since the last
  snapshot (its updated time moved; a new comment moves it), again conditionally;
- the snapshot is reused for `list_cache_seconds`, unless a write through the shared pace went to that repository
  since it was read (a claim, a comment, a close from any session on this machine): then the next read asks
  GitHub, conditionally. A caller that needs fresh data says so (`fresh=True`: a claim, a merge, a close, filing an
  ask) and always asks GitHub, still conditionally;
- one process builds a repository's snapshot at a time: a process that finds another one building it waits for that
  answer instead of asking GitHub the same thing.

The issues come back in the shape `gh issue list --json ...` gives (number, title, body, state, labels, url,
createdAt, updatedAt, closedAt, milestone, comments with author, body, createdAt, url), so callers need no change.
Off (callers then read as before, through gh's own commands) with the shared pace off, without the pace, and for
an Azure DevOps project. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import _work_source as W

MAX_PAGES = 5               # 500 open issues; a repository with more is read the old way
COMMENT_PAGES = 10          # 1000 comments on one issue
BUILD_WAIT_S = 90.0         # how long a process waits for another one's build of the same snapshot
BUILD_STALE_S = 180.0       # a build mark older than this is a crashed builder's
KEEP_S = 86400.0            # a kept page or snapshot no read used for a day is deleted
SWEEP_EVERY_S = 3600.0      # how often a build looks for such files
LEFTOVER_S = 600.0          # a half-written file (`*.tmp`) older than this is a crashed writer's
COMMENT_WORKERS = 4
API_PREFIX = re.compile(r"^https?://[^/]+/(?:api/v3/)?")


def _pace():
    return W._pace()


def enabled(repo: str | None = None) -> bool:
    """Whether the snapshot is used: the shared pace is there and on, and the repository is a GitHub one."""
    if repo is not None and (W.is_ado(repo) or not W._REPO.match(str(repo))):
        return False
    P = _pace()
    try:
        return P is not None and bool(P.settings()["on"])
    except Exception:  # noqa: BLE001 - a broken pace: read the old way
        return False


def ttl() -> float:
    P = _pace()
    try:
        return float(P.settings()["list_cache_seconds"]) if P is not None else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _home() -> str:
    P = _pace()
    return P.home() if P is not None else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def _login() -> str:
    """Which login the answers belong to (as the pace's cache key has it): two logins never share a copy."""
    return hashlib.sha256(("%s|%s" % (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "",
                                      os.environ.get("GH_CONFIG_DIR") or "")).encode("utf-8")).hexdigest()[:12]


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "__", name.lower())


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write(path: str, data, sleep=time.sleep) -> None:
    """Write `data` as JSON through a temporary file. The file is created readable by this user only (0600 on
    POSIX; on Windows the mode sets no ACL, and the profile folder's own permissions apply): it can hold the text
    of a private repository's issues. Windows refuses the replace while a reader has the file open, so it is tried
    a few times; a write that still fails is only not kept."""
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        for i in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == 4:
                    raise
                sleep(0.02 * (i + 1))
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _touch(path: str) -> None:
    """Mark a kept page as used (a 304 answer served it), so the sweep keeps it."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def sweep(now: float | None = None, force: bool = False) -> int:
    """Keep the cache folders bounded: delete kept pages (gh-etag) and snapshots no read used for KEEP_S, and
    half-written files a crashed writer left. Runs at most once per SWEEP_EVERY_S unless `force`. Returns how many
    files went. Never raises."""
    now = time.time() if now is None else now
    stamp = os.path.join(_home(), "gh-etag", ".swept")
    try:
        if not force and now - os.path.getmtime(stamp) < SWEEP_EVERY_S:
            return 0
    except OSError:
        pass
    gone = 0
    for folder in ("gh-etag", "gh-snapshot"):
        d = os.path.join(_home(), folder)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            try:
                age = now - os.path.getmtime(p)
                if (n.endswith(".tmp") and age > LEFTOVER_S) or (n.endswith(".json") and age > KEEP_S):
                    os.unlink(p)
                    gone += 1
            except OSError:
                pass
    try:
        os.makedirs(os.path.dirname(stamp), exist_ok=True)
        with open(stamp, "w", encoding="utf-8") as fh:
            fh.write("%d" % now)
        os.utime(stamp, (now, now))
    except OSError:
        pass
    return gone


# ---- conditional REST reads --------------------------------------------------------------------------------
def etag_path(path: str, params: dict) -> str:
    key = hashlib.sha256(json.dumps([_login(), path, sorted((str(k), str(v)) for k, v in params.items())])
                         .encode("utf-8")).hexdigest()
    return os.path.join(_home(), "gh-etag", key + ".json")


def _split_response(out: str) -> tuple:
    """(status, {header: value}, body text) of `gh api -i` output: the status line and headers, a blank line, the
    body."""
    # Carriage returns go first: gh writes the headers with CRLF, and a console in text mode may double them. JSON
    # never holds a raw one (it escapes it inside strings).
    text = (out or "").replace("\r", "")
    m = re.search(r"\n\n", text)
    head, body = (text[:m.start()], text[m.end():]) if m else (text, "")
    lines = head.splitlines()
    status = 0
    if lines:
        sm = re.match(r"HTTP/[\d.]+\s+(\d{3})", lines[0])
        status = int(sm.group(1)) if sm else 0
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers, body


def next_link(link: str | None):
    """[path, {param: value}] of the `rel="next"` page in a Link header, without the API host; None when there is
    none. The query is given back as fields (`gh api -X GET PATH -f k=v`): no `&` ever reaches a command line, where
    a shell wrapper around gh would cut it."""
    for part in str(link or "").split(","):
        m = re.match(r'\s*<([^>]+)>\s*;\s*rel="?next"?', part)
        if m:
            rest = API_PREFIX.sub("", m.group(1))
            path, _q, query = rest.partition("?")
            return [path.lstrip("/"), dict(urllib.parse.parse_qsl(query, keep_blank_values=True))]
    return None


_FIELD_VALUE = re.compile(r"^[A-Za-z0-9_.:,=+/-]*$")


def conditional_get(path: str, params: dict, cwd: str | None = None) -> tuple:
    """(parsed JSON body, next page as [path, params] or None) of a GET of the REST `path` with `params`. The page's
    ETag is kept; the next read of the same page sends it, and a 304 answer (no budget spent) is served from the
    kept copy. GhError as gh's own calls raise it."""
    params = {str(k): str(v) for k, v in params.items()}
    if not all(_FIELD_VALUE.match(k) and _FIELD_VALUE.match(v) for k, v in params.items()):
        raise W.GhError("gh api %s: a page link with characters it does not send" % path)
    where = etag_path(path, params)
    kept = _read(where)
    kept = kept if isinstance(kept, dict) and kept.get("etag") and "body" in kept else None
    args = ["api", "-i", "-X", "GET", path]
    for k, v in sorted(params.items()):
        args += ["-f", "%s=%s" % (k, v)]
    if kept:
        args += ["-H", "If-None-Match: %s" % kept["etag"]]
    try:
        out = W.gh(args, cwd=cwd)
    except W.GhError as e:
        if kept is not None and re.search(r"\bHTTP 304\b", str(e)):
            _touch(where)
            return kept["body"], kept.get("next")
        raise
    status, headers, body = _split_response(out)
    if status == 304 and kept is not None:
        _touch(where)
        return kept["body"], kept.get("next")
    try:
        data = json.loads(body or "null")
    except ValueError:
        raise W.GhError("gh api %s returned something that is not JSON (HTTP %s, %d characters)"
                        % (path, status or "?", len(body or ""))) from None
    nxt = next_link(headers.get("link"))
    if headers.get("etag"):
        _write(where, {"etag": headers["etag"], "body": data, "next": nxt, "at": time.time()})
    return data, nxt


def pages(path: str, query: dict, max_pages: int, cwd: str | None = None) -> tuple:
    """(rows, complete): every row of a paged REST list, page by page through conditional_get. complete is False when
    the list goes on past `max_pages`."""
    page = [path, dict(query)]
    rows = []
    for _ in range(max(1, max_pages)):
        data, nxt = conditional_get(page[0], page[1], cwd)
        if not isinstance(data, list):
            raise W.GhError("gh api %s returned no list" % path)
        rows += [r for r in data if isinstance(r, dict)]
        if not nxt:
            return rows, True
        page = nxt
    return rows, False


# ---- REST rows in the shape gh's --json gives --------------------------------------------------------------
def _login_of(u) -> dict:
    return {"login": str((u or {}).get("login") or "")} if isinstance(u, dict) else {"login": ""}


def milestone(m) -> dict | None:
    if not isinstance(m, dict):
        return None
    return {"number": m.get("number"), "title": m.get("title") or "", "description": m.get("description") or "",
            "dueOn": m.get("due_on")}


def comment(c: dict) -> dict:
    return {"id": c.get("node_id") or str(c.get("id") or ""), "author": _login_of(c.get("user")),
            "authorAssociation": c.get("author_association") or "", "body": c.get("body") or "",
            "createdAt": c.get("created_at"), "updatedAt": c.get("updated_at"), "url": c.get("html_url") or ""}


def issue(r: dict, comments: list | None) -> dict:
    out = {"number": r.get("number"), "title": r.get("title") or "", "body": r.get("body") or "",
           "state": str(r.get("state") or "").upper(), "author": _login_of(r.get("user")),
           "labels": [{"id": x.get("node_id") or "", "name": x.get("name") or "", "description": x.get("description")
                       or "", "color": x.get("color") or ""} for x in r.get("labels") or [] if isinstance(x, dict)],
           "url": r.get("html_url") or "", "createdAt": r.get("created_at"), "updatedAt": r.get("updated_at"),
           "closedAt": r.get("closed_at"), "milestone": milestone(r.get("milestone"))}
    if comments is not None:
        out["comments"] = comments
    return out


def _issue_rows(rows: list) -> list:
    """REST's issue list holds pull requests too; gh's does not."""
    return [r for r in rows if isinstance(r.get("number"), int) and not r.get("pull_request")]


# ---- the snapshot ------------------------------------------------------------------------------------------
def snapshot_path(repo: str) -> str:
    return os.path.join(_home(), "gh-snapshot", "%s.%s.json" % (_safe(repo), _login()))


def _usable(snap, repo: str, now: float, fresh: bool) -> bool:
    if fresh or not isinstance(snap, dict) or not isinstance(snap.get("issues"), list):
        return False
    at, life = float(snap.get("at") or 0), ttl()
    if life <= 0 or not (0 <= now - at < life):
        return False
    P = _pace()
    return P is not None and not P.written_since(repo, at)


def _build(repo: str, old, cwd: str | None) -> dict:
    started = time.time()
    rows, complete = pages("repos/%s/issues" % repo, {"state": "open", "per_page": 100}, MAX_PAGES, cwd)
    prev = {i.get("number"): i for i in (old or {}).get("issues") or [] if isinstance(i, dict)}
    rows = _issue_rows(rows)
    known, need = {}, []
    for r in rows:
        p = prev.get(r["number"])
        count = r.get("comments")
        if not isinstance(count, int) or isinstance(count, bool):
            count = None                              # unknown: read the comments, never trust the kept ones
        kept = p.get("comments") if p is not None else None
        # updated_at has one-second resolution, so a comment added in the same second as the last snapshot
        # leaves it unchanged: the listing's comment count must match the kept comments too.
        if (p is not None and p.get("updatedAt") == r.get("updated_at") and isinstance(kept, list)
                and count is not None and count == len(kept)):
            known[r["number"]] = kept                 # unchanged since the last snapshot: no read at all
        elif count == 0:
            known[r["number"]] = []
        else:
            need.append(r["number"])

    def read_comments(n):
        got, _done = pages("repos/%s/issues/%d/comments" % (repo, n), {"per_page": 100}, COMMENT_PAGES, cwd)
        return n, [comment(c) for c in got]
    if need:
        with ThreadPoolExecutor(max_workers=min(COMMENT_WORKERS, len(need))) as pool:
            for n, cs in pool.map(read_comments, need):
                known[n] = cs
    snap = {"repo": repo.lower(), "at": started, "complete": complete,
            "issues": [issue(r, known.get(r["number"], [])) for r in rows]}
    _write(snapshot_path(repo), snap)
    return snap


def _claim_build(path: str) -> bool:
    mark = path + ".building"
    try:
        os.makedirs(os.path.dirname(mark), exist_ok=True)
        fd = os.open(mark, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return True
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(mark) > BUILD_STALE_S:
                os.unlink(mark)
                return _claim_build(path)
        except OSError:
            pass
        return False
    except OSError:
        return True           # the folder cannot be written: build without the mark


def _release_build(path: str) -> None:
    try:
        os.unlink(path + ".building")
    except OSError:
        pass


def snapshot(repo: str, fresh: bool = False, cwd: str | None = None, sleep=time.sleep) -> dict:
    """{"repo", "at", "complete", "issues"}: the repository's open issues, from the kept snapshot while it is young
    and nothing was written to the repository since, else read again (conditionally). `fresh`: always read again.
    GhError when GitHub cannot be read."""
    path = snapshot_path(repo)
    asked = time.time()
    old = _read(path)
    if _usable(old, repo, asked, fresh):
        return old
    deadline = time.monotonic() + BUILD_WAIT_S
    base = float(old.get("at") or 0) if isinstance(old, dict) else 0.0
    while not _claim_build(path):
        # Another process is reading this repository now: its answer, once written, is newer than the one we had
        # (a fresh caller takes only one read after it asked).
        if time.monotonic() >= deadline:
            break
        sleep(0.2)
        got = _read(path)
        at = float(got.get("at") or 0) if isinstance(got, dict) else 0.0
        if isinstance(got, dict) and isinstance(got.get("issues"), list) and at > base and (not fresh or at >= asked):
            P = _pace()
            if P is None or not P.written_since(repo, float(got["at"])):
                return got
    try:
        return _build(repo, _read(path) or old, cwd)
    finally:
        _release_build(path)
        sweep()


def has_label(i: dict, label: str) -> bool:
    return any(isinstance(x, dict) and x.get("name") == label for x in i.get("labels") or [])


def open_issues(repo: str, label: str, fresh: bool = False, cwd: str | None = None) -> list | None:
    """The open issues of `repo` with `label` (gh's --json shape, comments included), from the shared snapshot;
    None when the snapshot is not used here (pace off, Azure DevOps) or the repository has more open issues than
    it reads, so the caller reads the old way."""
    if not enabled(repo):
        return None
    snap = snapshot(repo, fresh=fresh, cwd=cwd)
    if not snap.get("complete"):
        return None
    return [i for i in snap["issues"] if has_label(i, label)]


def closed_issues(repo: str, label: str, limit: int, cwd: str | None = None) -> list | None:
    """The most recently created closed issues of `repo` with `label`, up to `limit`, without comments (as gh's
    `issue list --state closed` orders them); None when not used here."""
    if not enabled(repo):
        return None
    rows, _complete = pages("repos/%s/issues" % repo, {"state": "closed", "labels": label, "sort": "created",
                                                       "direction": "desc", "per_page": 100},
                            max(1, (int(limit) + 99) // 100), cwd)
    return [issue(r, None) for r in _issue_rows(rows)][:int(limit)]


def milestones(repo: str, cwd: str | None = None) -> list | None:
    """Every milestone of `repo`, open and closed, as REST gives them; None when not used here."""
    if not enabled(repo):
        return None
    rows, _complete = pages("repos/%s/milestones" % repo, {"state": "all", "per_page": 100}, 1, cwd)
    return rows
