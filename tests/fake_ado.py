"""A synthetic Azure DevOps for the backend tests: a small REST server on a loopback port.

start() returns a FakeAdo (use it as a context manager). It knows the calls the backend makes
(project, work item types and states, WIQL, batch GET, create, PATCH, comments) and keeps work items
in memory. It refuses what the real service refuses: an ORDER BY that is not last, a state the type
does not have, a tag prefix matching anything (tags match whole tags), a missing token. Every request is
logged. All names are made up by the tests; no real organization is involved.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

PAT_VALUE = "-".join(["synthetic", "ado", "value"])
PROCESS = {  # type -> [(state, category)]
    "Issue": [("To Do", "Proposed"), ("Doing", "InProgress"), ("Done", "Completed")],
    "Epic": [("To Do", "Proposed"), ("Doing", "InProgress"), ("Done", "Completed")],
}
AGILE = {"User Story": [("New", "Proposed"), ("Active", "InProgress"), ("Resolved", "Resolved"),
                        ("Closed", "Completed"), ("Removed", "Removed")], "Task": [("New", "Proposed"),
                                                                                  ("Closed", "Completed")]}


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())


class FakeAdo:
    def __init__(self):
        self.projects = {}      # (org, project) -> {"visibility", "process", "items": {id: item}}
        self.requests = []      # (method, path, query, body)
        self.token = PAT_VALUE
        self.signin_page = False
        self.next_id = 1
        self.httpd = None

    # ---- seeding ----------------------------------------------------------------------------
    def project(self, org, name, visibility="private", process=None):
        self.projects[(org, name)] = {"visibility": visibility, "process": process or PROCESS, "items": {}}

    def item(self, org, project, title, tags=(), state=None, body="", wtype=None, comments=()):
        p = self.projects[(org, project)]
        wtype = wtype or next(iter(p["process"]))
        n = self.next_id
        self.next_id += 1
        it = {"id": n, "fields": {"System.Title": title, "System.State": state or p["process"][wtype][0][0],
                                  "System.Tags": "; ".join(tags), "System.Description": body,
                                  "System.WorkItemType": wtype, "System.TeamProject": project,
                                  "System.CreatedDate": now(), "System.ChangedDate": now(), "System.CommentCount": 0},
              "comments": []}
        p["items"][n] = it
        for text in comments:
            self._comment(it, text)
        return n

    def get(self, org, project, n):
        return self.projects[(org, project)]["items"][n]

    def writes(self):
        return [r for r in self.requests if r[0] in ("PATCH", "POST") and "wiql" not in r[1]]

    def _comment(self, it, text):
        it["comments"].append({"id": len(it["comments"]) + 1, "text": text, "createdDate": now(),
                               "createdBy": {"displayName": "Sample Person"}})
        it["fields"]["System.CommentCount"] = len(it["comments"])

    # ---- the server -------------------------------------------------------------------------
    def __enter__(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, data, ctype="application/json"):
                raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _go(self, method):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else None
                path = unquote(u.path)
                fake.requests.append((method, path, q, body))
                auth = self.headers.get("Authorization", "")
                want = "Basic " + base64.b64encode((":" + fake.token).encode()).decode()
                if fake.signin_page and auth != want:
                    return self._send(203, b"<html>Sign in</html>", "text/html")
                if auth != want:
                    return self._send(401, {"message": "TF400813: not authorized"})
                try:
                    code, data = fake.route(method, path, q, body, self.headers.get("Content-Type", ""))
                except KeyError:
                    code, data = 404, {"message": "not found"}
                self._send(code, data)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

            def do_PATCH(self):
                self._go("PATCH")

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        return self

    def __exit__(self, *a):
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---- the routes -------------------------------------------------------------------------
    def route(self, method, path, q, body, ctype):
        parts = [p for p in path.split("/") if p]
        org = parts[0]
        if parts[1:3] == ["_apis", "projects"]:
            return 200, {"name": parts[3], "visibility": self.projects[(org, parts[3])]["visibility"]}
        if parts[1:3] == ["_apis", "wit"] and parts[3] == "workitems" and method == "GET":
            ids = [int(i) for i in q["ids"].split(",") if i]
            assert "$expand" not in q, "fields and $expand can't be combined"
            out = [self._view(org, i, q.get("fields")) for i in ids]
            return 200, {"count": len(out), "value": out}
        proj = parts[1]
        p = self.projects[(org, proj)]
        rest = parts[2:]
        if rest[:3] == ["_apis", "wit", "workitemtypes"]:
            if len(rest) == 3:
                return 200, {"value": [{"name": t} for t in p["process"]]}
            if rest[4] == "states":
                return 200, {"value": [{"name": s, "category": c} for s, c in p["process"][rest[3]]]}
        if rest[:3] == ["_apis", "wit", "wiql"]:
            return self._wiql(p, proj, body["query"])
        if rest[:3] == ["_apis", "wit", "workitems"] and method == "POST":
            wtype = rest[3].lstrip("$")
            assert ctype.startswith("application/json-patch+json"), ctype
            assert wtype in p["process"], "invalid work item type"
            f = {op["path"][len("/fields/"):]: op["value"] for op in body}
            n = self.item(org, proj, f["System.Title"], tags=[t for t in f.get("System.Tags", "").split("; ") if t],
                          body=f.get("System.Description", ""), wtype=wtype)
            return 200, self._view(org, n)
        if rest[:3] == ["_apis", "wit", "workitems"]:
            it = p["items"][int(rest[3])]
            if method == "GET":
                return 200, self._view(org, it["id"])
            assert ctype.startswith("application/json-patch+json"), ctype
            for op in body:
                name = op["path"][len("/fields/"):]
                if name == "System.History":
                    self._comment(it, op["value"])
                elif name == "System.State":
                    states = [s for s, _c in p["process"][it["fields"]["System.WorkItemType"]]]
                    if op["value"] not in states:
                        return 400, {"message": "TF401347: invalid state %r" % op["value"]}
                    it["fields"][name] = op["value"]
                else:
                    it["fields"][name] = op["value"]
            it["fields"]["System.ChangedDate"] = now()
            return 200, self._view(org, it["id"])
        if rest[:3] == ["_apis", "wit", "workItems"] and rest[4] == "comments":
            it = p["items"][int(rest[3])]
            assert q["api-version"].startswith("7.1-preview"), "comments are a preview API"
            return 200, {"totalCount": len(it["comments"]), "comments": it["comments"]}
        raise KeyError(path)

    def _view(self, org, n, fields=None):
        for (o, _proj), p in self.projects.items():
            if o == org and n in p["items"]:
                it = p["items"][n]
                f = it["fields"]
                if fields:
                    f = {k: v for k, v in f.items() if k in fields.split(",")}
                return {"id": n, "fields": dict(f)}
        raise KeyError(n)

    def _wiql(self, p, proj, query):
        m = re.fullmatch(r"SELECT \[System\.Id\] FROM WorkItems WHERE (.*?)( ORDER BY .*)?", query)
        assert m and (m.group(2) or "").count("ORDER BY") <= 1, "ORDER BY must come last: %s" % query
        where = m.group(1)
        assert "ORDER BY" not in where, "ORDER BY must come last: %s" % query
        tag = re.search(r"\[System\.Tags\] CONTAINS '([^']*)'", where).group(1)
        states = re.search(r"\[System\.State\] (NOT IN|IN) \((.*?)\)", where)
        names = re.findall(r"'((?:[^']|'')*)'", states.group(2)) if states else []
        out = []
        for n, it in p["items"].items():
            tags = [t.strip() for t in it["fields"]["System.Tags"].split(";") if t.strip()]
            if tag not in tags:                     # whole tags only: a prefix matches nothing
                continue
            if states and (it["fields"]["System.State"] in names) != (states.group(1) == "IN"):
                continue
            out.append(it)
        if m.group(2) and "DESC" in m.group(2):
            out.reverse()
        return 200, {"workItems": [{"id": it["id"]} for it in out]}
