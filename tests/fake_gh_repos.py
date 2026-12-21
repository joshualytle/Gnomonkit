"""The repository half of the synthetic `gh`: repo create / clone, `gh api` and pr create.

A local bare git repository stands in for each created GitHub repository, so `git clone`, `push` and
`fetch` in the tests are real while nothing reaches the network. Called from fake_gh.main.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
from pathlib import Path


def _die(msg, code=1):
    sys.stderr.write(msg + "\n")
    sys.exit(code)


def handle(fake, d, pos, one) -> int:
    if pos[:2] == ["repo", "create"]:
        name = pos[2]
        if name in d["repos"]:
            _die("GraphQL: Name already exists on this account (createRepository)")
        bare = fake.folder / "remotes" / (name.replace("/", "__") + ".git")
        subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
        d["repos"][name] = new_repo(bare)
        fake.save(d)
        return 0
    if pos[:2] == ["repo", "clone"]:
        r = d["repos"].get(pos[2])
        if r is None or "bare" not in r:
            _die("GraphQL: Could not resolve to a Repository with the name '%s'. (repository)" % pos[2])
        subprocess.run(["git", "clone", "-q", r["bare"], pos[3]], check=True, capture_output=True)
        return 0
    if pos[:2] == ["pr", "create"]:
        r = d["repos"][one("-R")]
        r["prs"].append({"head": one("--head"), "base": one("--base"), "title": one("--title"),
                         "body": one("--body")})
        fake.save(d)
        print("https://github.com/%s/pull/%d" % (one("-R"), len(r["prs"])))
        return 0
    path = pos[1].split("?")[0]
    fields = {}
    for k, v in zip(pos[2:], pos[3:]):
        if k in ("-f", "-F") and "=" in v:
            fields[v.split("=", 1)[0]] = v.split("=", 1)[1]
    if path == "user":
        print(json.dumps({"login": "synthetic-user", "id": 42}))
        return 0
    m = re.match(r"repos/([^/]+/[^/]+)(?:/(.*))?$", path)
    r = d["repos"].get(m.group(1)) if m else None
    if r is None:
        _die("gh: Not Found (HTTP 404)")
    rest, method = m.group(2) or "", (one("-X") or "GET").upper()
    body = json.loads(Path(one("--input")).read_text(encoding="utf-8")) if one("--input") else None
    if rest == "milestones" or rest.startswith("milestones/"):
        ms = r.setdefault("milestones", [])
        fields = dict(fields, **(body or {}))
        if rest == "milestones" and fields.get("title"):
            made = {"number": len(ms) + 1, "title": fields["title"], "description": fields.get("description", ""),
                    "state": "open"}
            ms.append(made)
            fake.save(d)
            print(json.dumps(made))
            return 0
        if rest == "milestones":
            print(json.dumps(ms))
            return 0
        found = next((x for x in ms if x["number"] == int(rest.split("/")[1])), None)
        if found is None:
            _die("gh: Not Found (HTTP 404)")
        found.update(fields)
        fake.save(d)
        print(json.dumps(found))
        return 0
    if rest == "":
        if method == "PATCH":
            r["settings"].update(body)
            fake.save(d)
            return 0
        print(json.dumps(dict(r["settings"], default_branch="main")))
        return 0
    if rest == "rulesets":
        if method == "POST":
            r["rulesets"].append(dict(body, id=len(r["rulesets"]) + 1))
            fake.save(d)
            return 0
        print(json.dumps([{"id": x["id"], "name": x["name"]} for x in r["rulesets"]]))
        return 0
    if rest.startswith("rulesets/"):
        print(json.dumps(r["rulesets"][int(rest.split("/")[1]) - 1]))
        return 0
    if re.match(r"branches/[^/]+/protection$", rest):
        if method == "PUT":
            r["protection"] = body
            fake.save(d)
            return 0
        if r["protection"] is None:
            _die("gh: Branch not protected (HTTP 404)")
        print(json.dumps(r["protection"]))
        return 0
    if rest.startswith("contents/"):
        want = rest[len("contents/"):]
        if want in r["files"]:
            print(json.dumps({"type": "file", "encoding": "base64", "path": want,
                              "content": base64.b64encode(r["files"][want].encode()).decode()}))
            return 0
        kids = [{"path": k, "type": "file"} for k in r["files"] if k.startswith(want + "/")]
        if kids:
            print(json.dumps(kids))
            return 0
        _die("gh: Not Found (HTTP 404)")
    m2 = re.match(r"issues/(\d+)$", rest)
    if m2 and method == "GET":                      # an issue or a pull request, as the REST issues API shows it
        n = m2.group(1)
        pr = (r.get("pulls") or {}).get(n)
        if pr is not None:
            print(json.dumps({"number": int(n), "state": pr.get("state", "open"),
                              "pull_request": {"merged_at": pr.get("merged_at")}}))
            return 0
        issue = (r.get("issues") or {}).get(n)
        if issue is None:
            _die("gh: Not Found (HTTP 404)")
        print(json.dumps({"number": int(n), "state": str(issue.get("state", "OPEN")).lower()}))
        return 0
    _die("fake gh: unsupported api path %s" % path, 3)
    return 3


def new_repo(bare=None, visibility="PRIVATE") -> dict:
    r = {"visibility": visibility, "labels": [{"name": "bug", "color": "d73a4a", "description": "Something broke"}],
         "issues": {}, "settings": {}, "rulesets": [], "protection": None, "files": {}, "prs": []}
    if bare is not None:
        r["bare"] = str(bare)
    return r
