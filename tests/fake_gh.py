"""A synthetic `gh` for the work-item tests: a tiny GitHub kept in one JSON file.

install(folder) writes a `gh` shim (gh.cmd on Windows, a script elsewhere) that runs this file, and
returns a FakeGitHub to seed repositories and issues, set a failure, and read back every call. The
shim goes first on PATH, so nothing reaches the real GitHub: a command this fake doesn't know exits 3
and says so. All names in the seeded data are made up by the tests.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class FakeGitHub:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.bindir = self.folder / "bin"
        self.state = self.folder / "github.json"
        self.log = self.folder / "gh-calls.jsonl"

    # ---- seeding ------------------------------------------------------------------------------
    def load(self) -> dict:
        if self.state.exists():
            return json.loads(self.state.read_text(encoding="utf-8"))
        return {"repos": {}, "cwd": {}, "fail": None, "next_comment": 1}

    def save(self, data: dict) -> None:
        self.state.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def repo(self, name: str, visibility: str = "PRIVATE", labels=(), cwd=None) -> None:
        d = self.load()
        d["repos"][name] = {"visibility": visibility, "labels": [{"name": x} for x in labels], "issues": {}}
        if cwd:
            d["cwd"][os.path.normcase(os.path.abspath(str(cwd)))] = name
        self.save(d)

    def issue(self, repo: str, number: int, title: str, body: str = "", labels=(), state: str = "OPEN",
              comments=(), updated: str | None = None) -> None:
        d = self.load()
        r = d["repos"][repo]
        for lab in labels:
            if not any(x["name"] == lab for x in r["labels"]):
                r["labels"].append({"name": lab})
        cs = []
        for c in comments:
            cs.append(_comment(d, repo, number, c["body"], c.get("createdAt") or _now(), c.get("login")))
        r["issues"][str(number)] = {
            "number": number, "title": title, "body": body, "state": state, "labels": [{"name": x} for x in labels],
            "url": "https://github.com/%s/issues/%d" % (repo, number), "createdAt": updated or _now(),
            "updatedAt": updated or (cs[-1]["createdAt"] if cs else _now()), "closedAt": None, "comments": cs}
        self.save(d)

    def fail(self, kind, times=None) -> None:
        """Make every call fail as `kind` (auth, offline, rate-limit); `times` limits it to that many calls."""
        d = self.load()
        d["fail"] = kind
        d["fail_times"] = times
        self.save(d)

    # ---- reading back -------------------------------------------------------------------------
    def get(self, repo: str, number: int) -> dict:
        return self.load()["repos"][repo]["issues"][str(number)]

    def labels_of(self, repo: str, number: int) -> set:
        return {x["name"] for x in self.get(repo, number)["labels"]}

    def calls(self) -> list:
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def writes(self) -> list:
        return [c["args"] for c in self.calls()
                if c["args"][:2] in (["issue", "create"], ["issue", "edit"], ["issue", "comment"], ["issue", "close"],
                                     ["label", "create"])]

    def env(self) -> dict:
        return {"FAKE_GH_DIR": str(self.folder)}


def install(folder) -> FakeGitHub:
    fake = FakeGitHub(Path(folder))
    fake.bindir.mkdir(parents=True, exist_ok=True)
    me = os.path.abspath(__file__)
    if os.name == "nt":
        (fake.bindir / "gh.cmd").write_text('@"%s" "%s" %%*\r\n' % (sys.executable, me), encoding="utf-8")
    else:
        exe = fake.bindir / "gh"
        exe.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, me), encoding="utf-8")
        exe.chmod(0o755)
    fake.save(fake.load())
    return fake


# ---- the executable ---------------------------------------------------------------------------------
_VALUED = {"--repo", "--json", "--label", "--state", "--limit", "--search", "--title", "--body-file",
           "--add-label", "--remove-label", "--color", "--description", "--comment", "--body", "-R", "-X",
           "--input", "--head", "--base", "-L", "--milestone", "-f"}
_REST_ISSUE = re.compile(r"^repos/([^/]+/[^/]+)/issues(?:/(\d+))?(/comments)?$")
_REST_LABELS = re.compile(r"^repos/([^/]+/[^/]+)/labels$")


def _from_rest(folder: Path, argv):
    """The gh command a REST call of core's (`gh api -X M repos/...`, _work_source.rest_call) stands for, as
    (argv, kind), so the fake keeps one record per issue and writes() still names the write; None for any other
    call. The body a REST call sends in --input is written to a file the gh form reads."""
    if argv[:2] != ["api", "-X"] or len(argv) < 4:
        return None
    method, path = argv[2], argv[3]
    pos, o = _parse(argv[4:])
    payload = {}
    if o.get("--input"):
        payload = json.loads(Path(o["--input"][-1]).read_text(encoding="utf-8"))

    def body_file():
        f = folder / ("rest-body-%d.md" % os.getpid())
        f.write_text(payload.get("body") or "", encoding="utf-8")
        return str(f)
    m = _REST_ISSUE.match(path)
    if m and method == "POST" and m.group(2) and m.group(3):
        return ["issue", "comment", m.group(2), "--repo", m.group(1), "--body-file", body_file()], "comment"
    if m and method == "PATCH" and m.group(2) and not m.group(3) and payload == {"state": "closed"}:
        return ["issue", "close", m.group(2), "--repo", m.group(1)], "close"
    if m and method == "POST" and not m.group(2):
        out = ["issue", "create", "--repo", m.group(1), "--title", payload.get("title") or "", "--body-file", body_file()]
        return out + (["--label", ",".join(payload["labels"])] if payload.get("labels") else []), "create"
    m = _REST_LABELS.match(path)
    if m and method == "GET":
        page = next((int(v.split("=", 1)[1]) for v in o.get("-f") or [] if v.startswith("page=")), 1)
        return ["label", "list", "--repo", m.group(1), "--json", "name,color,description"], "labels-%d" % page
    if m and method == "POST":
        return (["label", "create", payload.get("name") or "", "--repo", m.group(1), "--color",
                 payload.get("color") or "", "--description", payload.get("description") or ""], "label")
    return None


def _parse(argv):
    pos, opts, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in _VALUED:
            opts.setdefault(a, []).append(argv[i + 1])
            i += 2
        else:
            pos.append(a)
            i += 1
    return pos, opts


def _comment(d, repo, number, body, created, login=None):
    cid = d.get("next_comment", 1)
    d["next_comment"] = cid + 1
    return {"id": "IC_fake%d" % cid, "author": {"login": login or "synthetic-user"}, "body": body,
            "createdAt": created, "url": "https://github.com/%s/issues/%d#issuecomment-%d" % (repo, number, cid)}


def _die(msg, code=1):
    sys.stderr.write(msg + "\n")
    sys.exit(code)


def _milestone(r, title):
    found = next((x for x in r.get("milestones", []) if x["title"] == title), None)
    if found is None:
        _die("could not add to milestone '%s': '%s' not found" % (title, title))
    return {"number": found["number"], "title": found["title"]}


def _pick(issue, fields):
    return {f: issue.get(f) for f in fields.split(",")}


def _split(values):
    out = []
    for v in values or []:
        out += [x for x in v.split(",") if x]
    return out


_REST_READ = re.compile(r"^repos/([^/]+/[^/]+)/(?:issues(?:/(\d+)/comments)?|(milestones))$")


def _rest_issue(repo, issue) -> dict:
    ms = issue.get("milestone")
    return {"number": issue["number"], "node_id": "I_fake%d" % issue["number"], "title": issue["title"],
            "body": issue.get("body") or "", "state": issue["state"].lower(),
            "labels": [{"name": x["name"], "node_id": "LA_" + x["name"]} for x in issue["labels"]],
            "html_url": issue["url"], "created_at": issue["createdAt"], "updated_at": issue["updatedAt"],
            "closed_at": issue.get("closedAt"), "comments": len(issue.get("comments") or []),
            "user": {"login": "synthetic-user"},
            "milestone": {"number": ms.get("number"), "title": ms.get("title")} if isinstance(ms, dict) else None}


def _rest_comment(c) -> dict:
    return {"node_id": c["id"], "id": int(re.sub(r"[^0-9]", "", c["id"]) or 0), "user": {"login": c["author"]["login"]},
            "body": c["body"], "created_at": c["createdAt"], "updated_at": c["createdAt"], "html_url": c["url"]}


def _rest_read(fake, d, argv) -> int:
    """`gh api -i -X GET repos/R/issues|issues/N/comments|milestones -f k=v ... [-H If-None-Match: E]`: the REST
    list, a page at a time, with an ETag; 304 (gh exits 1, `gh: HTTP 304`) when the ETag still matches."""
    import hashlib
    rest = argv[2:]
    pos, o, headers, i = [], {}, [], 0
    while i < len(rest):
        if rest[i] in ("-X", "-f"):
            o.setdefault(rest[i], []).append(rest[i + 1])
            i += 2
        elif rest[i] == "-H":
            headers.append(rest[i + 1])
            i += 2
        else:
            pos.append(rest[i])
            i += 1
    f = dict(v.split("=", 1) for v in o.get("-f") or [])
    m = _REST_READ.match(pos[0] if pos else "")
    if not m or (o.get("-X") or ["GET"])[-1] != "GET":
        _die("fake gh: unsupported REST read %s" % " ".join(pos), 3)
    r = d["repos"].get(m.group(1))
    if r is None:
        _die("gh: Not Found (HTTP 404)")
    if m.group(3):
        rows = r.get("milestones", [])
    elif m.group(2):
        issue = r["issues"].get(m.group(2))
        if issue is None:
            _die("gh: Not Found (HTTP 404)")
        rows = [_rest_comment(c) for c in issue.get("comments") or []]
    else:
        state, label = f.get("state", "open"), f.get("labels")
        rows = [_rest_issue(m.group(1), x) for x in sorted(r["issues"].values(), key=lambda x: -x["number"])
                if (state == "all" or x["state"].lower() == state)
                and (not label or label in {y["name"] for y in x["labels"]})]
        rows += [dict(x, pull_request={"url": "fake"}) for x in r.get("rest_pulls", [])]
    per, page = int(f.get("per_page", 30)), int(f.get("page", 1))
    chunk = rows[(page - 1) * per:page * per]
    body = json.dumps(chunk)
    etag = 'W/"%s"' % hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    if any(h.split(":", 1)[0].strip().lower() == "if-none-match" and h.split(":", 1)[1].strip() == etag
           for h in headers if ":" in h):
        _raw("HTTP/2.0 304 Not Modified\r\nEtag: %s\r\n\r\n" % etag)
        sys.stderr.write("gh: HTTP 304\n")
        return 1
    link = ""
    if len(rows) > page * per:
        q = dict(f, page=str(page + 1))
        link = 'Link: <https://api.github.com/%s?%s>; rel="next"\r\n' % (
            pos[0], "&".join("%s=%s" % kv for kv in sorted(q.items())))
    _raw("HTTP/2.0 200 OK\r\nEtag: %s\r\n%s\r\n%s\n" % (etag, link, body))
    return 0


def _raw(text: str) -> None:
    """Bytes as gh writes them (CRLF headers kept as they are: a text-mode stdout would double them on Windows)."""
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def main(argv) -> int:
    folder = Path(os.environ["FAKE_GH_DIR"])
    fake = FakeGitHub(folder)
    if argv[:2] == ["api", "-i"]:
        with open(fake.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"args": argv, "cwd": os.getcwd(), "rest": True, "read": True,
                                 "prompt_disabled": os.environ.get("GH_PROMPT_DISABLED")}) + "\n")
        d = fake.load()
        if d.get("fail") in ("auth", "rate-limit", "offline"):
            argv = ["issue", "list"]          # the same failure the gh form gives, below
        else:
            return _rest_read(fake, d, argv)
    rest = _from_rest(folder, argv)
    rest_kind = None
    if rest is not None:
        argv, rest_kind = rest
    with open(fake.log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"args": argv, "cwd": os.getcwd(), "rest": rest_kind is not None,
                             "prompt_disabled": os.environ.get("GH_PROMPT_DISABLED")}) + "\n")
    d = fake.load()
    if d.get("fail") == "auth":
        _die("To get started with GitHub CLI, please run:  gh auth login", 4)
    if d.get("fail") == "rate-limit" and argv[:2] == ["api", "rate_limit"]:
        res = {"core": {"limit": 60, "remaining": 0, "reset": int(time.time()) + (20 if d.get("fail_times") else 3600)}}
        print(json.dumps({"resources": res}))
        return 0
    if d.get("fail") == "rate-limit":
        if d.get("fail_times") is not None:
            d["fail_times"] -= 1
            if d["fail_times"] <= 0:
                d["fail"] = None
            fake.save(d)
        _die("GraphQL: API rate limit already exceeded for user ID 1. (HTTP 403)", 1)
    if d.get("fail") == "offline":
        _die("error connecting to api.github.com", 1)
    if d.get("fail") == "graphql-limit" and rest_kind is None and argv[:1] != ["api"]:
        _die("GraphQL: API rate limit already exceeded for user ID 1.", 1)
    if rest_kind is not None:
        return _rest(fake, d, argv, rest_kind)
    return _gh_form(fake, d, argv)


def _gh_form(fake, d, argv) -> int:
    pos, o = _parse(argv)
    one = lambda k: (o.get(k) or [None])[-1]  # noqa: E731
    repo = one("--repo") or one("-R")
    if pos[:1] in (["api"], ["pr"]) or pos[:2] in (["repo", "create"], ["repo", "clone"]):
        import fake_gh_repos
        return fake_gh_repos.handle(fake, d, pos, one)
    if pos[:2] == ["repo", "view"]:
        name = pos[2] if len(pos) > 2 else d["cwd"].get(os.path.normcase(os.path.abspath(os.getcwd())))
        if name is None:
            _die("no git remotes found")
        r = d["repos"].get(name)
        if r is None:
            _die("GraphQL: Could not resolve to a Repository with the name '%s'. (repository)" % name)
        print(json.dumps({"nameWithOwner": name, "isPrivate": r["visibility"] != "PUBLIC",
                          "visibility": r["visibility"]}))
        return 0
    r = d["repos"].get(repo or "")
    if r is None:
        _die("GraphQL: Could not resolve to a Repository with the name '%s'. (repository)" % repo)
    if pos[:2] == ["label", "list"]:
        print(json.dumps(r["labels"]))
        return 0
    if pos[:2] == ["label", "create"]:
        have = [x for x in r["labels"] if x["name"] == pos[2]]
        if have and "--force" in pos:
            have[0].update(color=one("--color"), description=one("--description"))
            fake.save(d)
            return 0
        if have:
            _die("label with name \"%s\" already exists; use `--force` to update its color and description" % pos[2])
        r["labels"].append({"name": pos[2], "color": one("--color"), "description": one("--description")})
        fake.save(d)
        return 0
    if pos[:2] == ["issue", "list"]:
        want_state = (one("--state") or "open").upper()
        label = one("--label")
        since, order = None, lambda i: -i["number"]  # noqa: E731
        for term in (one("--search") or "").split():
            if term == "sort:updated-asc":
                order = lambda i: (i["updatedAt"], i["number"])  # noqa: E731
                continue
            assert term.startswith("updated:") and term.endswith("..*"), term
            since = term[len("updated:"):-3]
        out = []
        for issue in sorted(r["issues"].values(), key=order):
            if want_state != "ALL" and issue["state"] != want_state:
                continue
            if label and label not in {x["name"] for x in issue["labels"]}:
                continue
            if since and issue["updatedAt"] < since:
                continue
            out.append(_pick(issue, one("--json")))
        print(json.dumps(out[: int(one("--limit") or 30)]))
        return 0
    if pos[:2] == ["issue", "create"]:
        names = _split(o.get("--label"))
        for n in names:
            if not any(x["name"] == n for x in r["labels"]):
                _die("could not add label: '%s' not found" % n)
        number = max([int(k) for k in r["issues"]] + [0]) + 1
        body = Path(one("--body-file")).read_text(encoding="utf-8")
        r["issues"][str(number)] = {
            "number": number, "title": one("--title"), "body": body, "state": "OPEN",
            "labels": [{"name": x} for x in names], "url": "https://github.com/%s/issues/%d" % (repo, number),
            "createdAt": _now(), "updatedAt": _now(), "closedAt": None, "comments": []}
        if one("--milestone"):
            r["issues"][str(number)]["milestone"] = _milestone(r, one("--milestone"))
        fake.save(d)
        print("https://github.com/%s/issues/%d" % (repo, number))
        return 0
    issue = r["issues"].get(pos[2] if len(pos) > 2 else "")
    if issue is None:
        _die("GraphQL: Could not resolve to an issue or pull request with the number of %s. (repository.issue)"
             % (pos[2] if len(pos) > 2 else "?"))
    if pos[:2] == ["issue", "view"]:
        print(json.dumps(_pick(issue, one("--json"))))
        return 0
    if pos[:2] == ["issue", "edit"]:
        have = [x["name"] for x in issue["labels"]]
        for n in _split(o.get("--remove-label")):
            if n not in have:
                _die("fake gh: removing a label the issue does not have: %s" % n, 5)
            have.remove(n)
        for n in _split(o.get("--add-label")):
            if not any(x["name"] == n for x in r["labels"]):
                _die("'%s' not found" % n)
            if n not in have:
                have.append(n)
        issue["labels"] = [{"name": x} for x in have]
        if one("--body-file"):
            issue["body"] = Path(one("--body-file")).read_text(encoding="utf-8")
        issue["updatedAt"] = _now()
        fake.save(d)
        print(issue["url"])
        return 0
    if pos[:2] == ["issue", "comment"]:
        c = _comment(d, repo, issue["number"], Path(one("--body-file")).read_text(encoding="utf-8"), _now())
        issue["comments"].append(c)
        issue["updatedAt"] = _now()
        fake.save(d)
        print(c["url"])
        return 0
    if pos[:2] == ["issue", "close"]:
        issue["state"], issue["closedAt"], issue["updatedAt"] = "CLOSED", _now(), _now()
        fake.save(d)
        return 0
    _die("fake gh: unsupported command %s" % " ".join(pos[:2]), 3)
    return 3


def _rest(fake, d, argv, kind) -> int:
    """Run the gh form of a REST call (main, on argv) with its output captured, then answer as REST does: the
    new issue's or comment's JSON with its html_url, the label page, a 422 for a label that exists."""
    import contextlib
    import io
    if kind.startswith("labels-") and kind != "labels-1":
        print("[]")
        return 0
    buf, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        try:
            code = _gh_form(fake, d, argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    if code:
        text = err.getvalue()
        if "already exists" in text:
            text = 'gh: Validation Failed (HTTP 422) {"resource":"Label","code":"already_exists","field":"name"}\n'
        sys.stderr.write(text)
        return code
    out = buf.getvalue().strip()
    if kind in ("create", "comment"):
        print(json.dumps({"html_url": out.splitlines()[-1] if out else ""}))
    elif kind == "labels-1":
        print(out or "[]")
    else:
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
