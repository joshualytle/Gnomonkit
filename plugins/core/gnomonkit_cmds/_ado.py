"""Azure DevOps Boards as a backend for work items and corrections, over its REST API.

A tracker setting (corrections_repo, work_repo, the profile's corrections.repo and work.repo) normally
names a GitHub repository, owner/name. A value shaped dev.azure.com/<org>/<project> names an Azure
DevOps project instead, and everything that would have been a `gh` call is one REST call here:

    privacy gate     GET  {org}/_apis/projects/{project}           visibility must be "private"
    list             POST {org}/{project}/_apis/wit/wiql           one exact tag, then a batch GET of the ids
    create           POST {org}/{project}/_apis/wit/workitems/$T   json-patch: title, description, tags
    comment          PATCH {org}/{project}/_apis/wit/workitems/N   adds System.History (a Discussion comment)
    read comments    GET  {org}/{project}/_apis/wit/workItems/N/comments   (a preview API; see COMMENTS_API)
    close, labels    PATCH System.State / System.Tags              labels are tags, created on first use

The work item type and the closed state are read from the project (`workitemtypes` and its `states`:
the first state in the Completed category), never guessed; the settings ado.work_item_type and
ado.closed_state override them when a process needs it. The text of an item is markdown that the work
commands rewrite, so it is stored HTML-escaped inside one <pre> element and read back unchanged.

Auth is a personal access token with the Work Items "Read & write" scope, sent as HTTP Basic with an
empty username. It comes from GNOMONKIT_ADO_TOKEN, else from `git credential fill` for dev.azure.com
(the credential `git push` already uses). Nothing here stores or logs it. Standard library only.
GNOMONKIT_ADO_URL replaces https://dev.azure.com (https, or http to a loopback host, for tests).
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = "https://dev.azure.com"
API = "7.1"
COMMENTS_API = "7.1-preview.4"      # comments have no GA version yet
TIMEOUT_S = 60
BATCH = 200                          # work items per batch GET
HOST = "dev.azure.com"
# Tried in this order against the types the project really has; the first present one is used.
PREFERRED_TYPES = ("Issue", "Task", "User Story", "Product Backlog Item", "Requirement")
FIELDS = ("System.Id,System.Title,System.State,System.Tags,System.Description,System.CommentCount,"
          "System.CreatedDate,System.ChangedDate,System.WorkItemType,System.TeamProject")
_FORM = re.compile(r"^(?:https?://)?(?:[^/@\s]+@)?dev\.azure\.com/([A-Za-z0-9][A-Za-z0-9._-]*)/([^/#?\s]+)"
                   r"(?:/_[^#?\s]*)?/?$", re.I)
_PRE = re.compile(r"^\s*<pre\b[^>]*>(.*)</pre>\s*$", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")


class AdoError(Exception):
    """A call that did not succeed. kind: missing | auth | offline | not-found | failed."""

    def __init__(self, message: str, kind: str = "failed"):
        super().__init__(message)
        self.kind = kind


# ---- naming ------------------------------------------------------------------------------------
def parse(value) -> tuple | None:
    """(org, project) for dev.azure.com/<org>/<project> (also with https://, a user@ part or a trailing
    /_git/... or /_workitems/... path); None for anything else, GitHub owner/name included."""
    m = _FORM.match(str(value or "").strip())
    return (m.group(1), m.group(2)) if m else None


def is_ado(value) -> bool:
    return parse(value) is not None


def canonical(value) -> str:
    org, project = parse(value) or ("", "")
    return "%s/%s/%s" % (HOST, org, project)


def item_url(value, n) -> str:
    org, project = parse(value)
    return "https://%s/%s/%s/_workitems/edit/%s" % (HOST, org, project, n)


def _setting(name: str):
    """ado.<name>: the plugin option, then GNOMONKIT_ADO_<NAME>, then the personal profile."""
    env = "ADO_" + name.upper()
    for prefix in ("CLAUDE_PLUGIN_OPTION_", "GNOMONKIT_"):
        v = (os.environ.get(prefix + env) or "").strip()
        if v:
            return v
    try:
        from . import _common
        v = _common.checked_profile_value("ado." + name)
        return str(v).strip() if v else None
    except Exception:  # noqa: BLE001 - the profile is optional
        return None


# ---- text <-> the HTML fields ----------------------------------------------------------------------
def to_html(text: str) -> str:
    return '<pre style="white-space:pre-wrap;font-family:inherit">%s</pre>' % html.escape(text or "", quote=False)


def from_html(value) -> str:
    """Text written by to_html, back as it was; for HTML someone else wrote, the readable text."""
    s = str(value or "")
    m = _PRE.match(s)
    if m and "<pre" not in m.group(1).lower():
        return html.unescape(m.group(1))
    s = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6])>", "\n", s)
    return html.unescape(_TAG.sub("", s)).strip()


def tags_of(value) -> list:
    return [t.strip() for t in str(value or "").split(";") if t.strip()]


# ---- the HTTP client ---------------------------------------------------------------------------------
def base_url() -> str:
    raw = (os.environ.get("GNOMONKIT_ADO_URL") or DEFAULT_BASE).strip().rstrip("/")
    u = urllib.parse.urlsplit(raw)
    loopback = u.hostname in ("127.0.0.1", "localhost", "::1")
    if not (u.scheme == "https" or (u.scheme == "http" and loopback)):
        raise AdoError("GNOMONKIT_ADO_URL must be https (or http to a loopback host)")
    return raw


def token() -> str:
    t = (os.environ.get("GNOMONKIT_ADO_TOKEN") or "").strip()
    if t:
        return t
    host = urllib.parse.urlsplit(base_url()).hostname or HOST
    try:
        r = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=%s\n\n" % host,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never"),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        r = None
    for line in (r.stdout.splitlines() if r is not None and r.returncode == 0 else []):
        if line.startswith("password=") and line[9:].strip():
            return line[9:].strip()
    raise AdoError("no Azure DevOps token: `git credential fill` has none for %s. Sign in with git (the "
                   "credential must carry the Work Items 'Read & write' scope) or set GNOMONKIT_ADO_TOKEN" % host,
                   "auth")


def request(method: str, url: str, body=None, content_type: str = "application/json"):
    """One call; the parsed JSON answer. AdoError, with a kind the caller can act on."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Basic " + base64.b64encode((":" + token()).encode("utf-8")).decode("ascii"),
        "Accept": "application/json", "Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            ctype, raw = resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = str(json.loads(e.read().decode("utf-8", "replace")).get("message") or "")
        except (ValueError, AttributeError, OSError):
            pass
        detail = re.sub(r"\s+", " ", detail)[:300]
        if e.code in (401, 403):
            raise AdoError("Azure DevOps refused the token (HTTP %d): it needs the Work Items 'Read & write' "
                           "scope, and access to this organization%s" % (e.code, ": " + detail if detail else ""),
                           "auth") from None
        if e.code == 404:
            raise AdoError("Azure DevOps has no such project or work item, or this token can't see it"
                           + (": " + detail if detail else ""), "not-found") from None
        raise AdoError("Azure DevOps %s failed (HTTP %d)%s" % (method, e.code, ": " + detail if detail else ""))
    except urllib.error.URLError as e:
        raise AdoError("Azure DevOps can't be reached (%s); offline?" % type(e.reason).__name__, "offline") from None
    except (OSError, ValueError) as e:
        raise AdoError("Azure DevOps did not answer (%s)" % type(e).__name__, "offline") from None
    if "json" not in ctype.lower():           # an unauthenticated call is answered with a sign-in page
        raise AdoError("Azure DevOps answered with a sign-in page, not data: the token is missing or lacks "
                       "the Work Items 'Read & write' scope", "auth")
    try:
        return json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        raise AdoError("Azure DevOps returned something that is not JSON") from None


def _q(s) -> str:
    return urllib.parse.quote(str(s), safe="")


class Project:
    """The calls against one project. Reads of the process (types, states) are cached per instance."""

    def __init__(self, ref: str):
        parsed = parse(ref)
        if not parsed:
            raise AdoError("%r is not an Azure DevOps project; write dev.azure.com/<org>/<project>" % ref, "not-found")
        self.org, self.project = parsed[0], urllib.parse.unquote(parsed[1])
        self.ref = canonical(ref)
        self._cache: dict = {}

    # urls
    def _org(self, path: str, api: str = API, **query) -> str:
        qs = urllib.parse.urlencode(dict(query, **{"api-version": api}), safe=",$")
        return "%s/%s/%s?%s" % (base_url(), _q(self.org), path, qs)

    def _proj(self, path: str, api: str = API, **query) -> str:
        return self._org("%s/%s" % (_q(self.project), path), api, **query)

    # the project and its process
    def visibility(self) -> str:
        d = request("GET", self._org("_apis/projects/" + _q(self.project)))
        return str((d or {}).get("visibility") or "").lower()

    def types(self) -> list:
        if "types" not in self._cache:
            d = request("GET", self._proj("_apis/wit/workitemtypes"))
            self._cache["types"] = [str(t.get("name")) for t in (d or {}).get("value") or [] if t.get("name")]
        return self._cache["types"]

    def work_item_type(self) -> str:
        have = self.types()
        want = _setting("work_item_type")
        if want:
            if want.lower() not in {t.lower() for t in have}:
                raise AdoError("ado.work_item_type %r is not a work item type in %s (it has: %s)"
                               % (want, self.ref, ", ".join(have)))
            return next(t for t in have if t.lower() == want.lower())
        for t in PREFERRED_TYPES:
            if t.lower() in {h.lower() for h in have}:
                return next(h for h in have if h.lower() == t.lower())
        raise AdoError("can't tell which work item type to use in %s (it has: %s); set ado.work_item_type"
                       % (self.ref, ", ".join(have) or "none"))

    def states(self, wtype: str) -> list:
        key = "states:" + wtype
        if key not in self._cache:
            d = request("GET", self._proj("_apis/wit/workitemtypes/%s/states" % _q(wtype)))
            self._cache[key] = [(str(s.get("name")), str(s.get("category") or "")) for s in (d or {}).get("value") or []
                                if s.get("name")]
        return self._cache[key]

    def done_states(self, wtype: str) -> list:
        return [n for n, cat in self.states(wtype) if cat in ("Completed", "Removed")]

    def closed_state(self, wtype: str) -> str:
        want = _setting("closed_state")
        states = self.states(wtype)
        if want:
            if want.lower() not in {n.lower() for n, _c in states}:
                raise AdoError("ado.closed_state %r is not a state of %s (it has: %s)"
                               % (want, wtype, ", ".join(n for n, _c in states)))
            return next(n for n, _c in states if n.lower() == want.lower())
        for n, cat in states:
            if cat == "Completed":
                return n
        raise AdoError("%s has no state in the Completed category; set ado.closed_state" % wtype)

    # work items
    def wiql(self, tag: str, state: str = "open", since: str | None = None, oldest_first: bool = False,
             limit: int = 200, wtype: str | None = None) -> list:
        """Ids of the items in this project carrying exactly `tag`. Tags match whole tags, so a prefix
        would match nothing: callers query each tag they want. ORDER BY has to come last."""
        if not re.fullmatch(r"[A-Za-z0-9:_. -]{1,60}", tag):
            raise AdoError("%r is not a tag this backend queries" % tag)
        where = ["[System.TeamProject] = @project", "[System.Tags] CONTAINS '%s'" % tag]
        if state != "all":
            done = self.done_states(wtype or self.work_item_type())
            if done:
                where.append("[System.State] %s (%s)" % ("NOT IN" if state == "open" else "IN",
                                                          ", ".join("'%s'" % d.replace("'", "''") for d in done)))
        if since and re.match(r"\d{4}-\d{2}-\d{2}", since):
            where.append("[System.ChangedDate] >= '%s'" % since[:10])      # a day: over-reads, never misses
        order = "[System.ChangedDate] %s" % ("ASC" if oldest_first else "DESC")
        q = "SELECT [System.Id] FROM WorkItems WHERE %s ORDER BY %s" % (" AND ".join(where), order)
        d = request("POST", self._proj("_apis/wit/wiql", **{"$top": int(limit)}), {"query": q})
        return [w["id"] for w in (d or {}).get("workItems") or [] if isinstance(w.get("id"), int)]

    def items(self, ids: list) -> list:
        out = []
        for i in range(0, len(ids), BATCH):
            chunk = ids[i:i + BATCH]
            d = request("GET", self._org("_apis/wit/workitems", ids=",".join(str(x) for x in chunk), fields=FIELDS))
            out += [w for w in (d or {}).get("value") or [] if isinstance(w, dict)]
        return out

    def item(self, n: int) -> dict:
        d = request("GET", self._proj("_apis/wit/workitems/%d" % n, fields=FIELDS))
        proj = str(((d or {}).get("fields") or {}).get("System.TeamProject") or "")
        if not isinstance(d, dict) or not isinstance(d.get("id"), int) or proj.lower() != self.project.lower():
            raise AdoError("work item %s is not in %s" % (n, self.ref), "not-found")
        return d

    def comments(self, n: int) -> list:
        out, token_ = [], None
        for _page in range(20):
            extra = {"$top": 200}
            if token_:
                extra["continuationToken"] = token_
            d = request("GET", self._proj("_apis/wit/workItems/%d/comments" % n, COMMENTS_API, **extra))
            out += [c for c in (d or {}).get("comments") or [] if isinstance(c, dict)]
            token_ = (d or {}).get("continuationToken")
            if not token_:
                break
        out.sort(key=lambda c: str(c.get("createdDate") or ""))
        return out

    def patch(self, n: int, ops: list) -> dict:
        return request("PATCH", self._proj("_apis/wit/workitems/%d" % n), ops, "application/json-patch+json")

    def create(self, fields: dict, wtype: str | None = None) -> dict:
        ops = [{"op": "add", "path": "/fields/" + k, "value": v} for k, v in fields.items()]
        return request("POST", self._proj("_apis/wit/workitems/$" + _q(wtype or self.work_item_type())), ops,
                       "application/json-patch+json")

    def comment(self, n: int, text: str) -> None:
        self.patch(n, [{"op": "add", "path": "/fields/System.History", "value": to_html(text)}])

    def close(self, n: int) -> None:
        self.patch(n, [{"op": "add", "path": "/fields/System.State",
                        "value": self.closed_state(self.work_item_type())}])

    # ---- the gh-shaped view the work commands read -----------------------------------------------
    def as_issue(self, wi: dict, comments: list | None = None) -> dict:
        f = wi.get("fields") or {}
        n = wi.get("id")
        done = {d.lower() for d in self.done_states(str(f.get("System.WorkItemType") or self.work_item_type()))}
        return {"number": n, "title": str(f.get("System.Title") or ""), "body": from_html(f.get("System.Description")),
                "state": "CLOSED" if str(f.get("System.State") or "").lower() in done else "OPEN",
                "labels": [{"name": t} for t in tags_of(f.get("System.Tags"))],
                "url": item_url(self.ref, n), "createdAt": f.get("System.CreatedDate"),
                "updatedAt": f.get("System.ChangedDate"), "closedAt": None,
                "commentCount": f.get("System.CommentCount") or 0,
                "comments": [{"id": c.get("id"), "body": from_html(c.get("text")), "createdAt": c.get("createdDate"),
                              "author": {"login": str((c.get("createdBy") or {}).get("displayName") or "")},
                              "url": item_url(self.ref, n)} for c in comments or []]}


# ---- operations the callers use (all take the project reference) ----------------------------------------
def tagged(ref: str, tag: str, state: str = "open", since: str | None = None, limit: int = 200,
           oldest_first: bool = False, comments: str = "none") -> list:
    """gh-shaped items carrying `tag`. comments: none | active (items tagged gk:active) | all."""
    p = Project(ref)
    ids = p.wiql(tag, state, since, oldest_first, limit)
    out = []
    for wi in p.items(ids):
        tags = tags_of((wi.get("fields") or {}).get("System.Tags"))
        want = comments == "all" or (comments == "active" and "gk:active" in tags)
        out.append(p.as_issue(wi, p.comments(wi["id"]) if want else []))
    if oldest_first:
        out.sort(key=lambda i: str(i.get("updatedAt") or ""))
    return out


def edit(ref: str, n: int, body: str | None = None, add=(), remove=()) -> None:
    p = Project(ref)
    wi = p.item(n)
    ops = []
    if body is not None:
        ops.append({"op": "add", "path": "/fields/System.Description", "value": to_html(body)})
    if add or remove:
        have = tags_of((wi.get("fields") or {}).get("System.Tags"))
        drop = {r.lower() for r in remove}
        new = [t for t in have if t.lower() not in drop] + [a for a in add if a.lower() not in {h.lower() for h in have}]
        ops.append({"op": "add", "path": "/fields/System.Tags", "value": "; ".join(new)})
    if ops:
        p.patch(n, ops)


def create(ref: str, title: str, body: str, tags) -> str:
    p = Project(ref)
    wi = p.create({"System.Title": title, "System.Description": to_html(body), "System.Tags": "; ".join(tags)})
    return item_url(p.ref, wi.get("id"))
