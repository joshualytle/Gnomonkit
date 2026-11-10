"""The board over HTTP, on this machine only: `dispatch board --serve [--port N]`.

Serves the board page and `/board.json` (the JSON documented in docs/WHAT-NEEDS-YOU.md) on 127.0.0.1.
The owner reaches it through their own private tunnel; the server itself binds the loopback address and
nothing else, and refuses every request that does not carry the token.

The token is the `dispatch.board_token` setting (GNOMONKIT_DISPATCH_BOARD_TOKEN or the profile's
[dispatch] table); when none is set one is generated on first run and kept in a private file next to the
board. A GET sends it as `?token=` or in the `X-Board-Token` header; a POST only in the header, which a
cross-site form cannot set.

Write actions (POST /api/<action>, a JSON body), each logged to the audit log without the token:

    done     {ref}                                    clear a needs-you item
    message  {session, text}                          queue a note for a session (its next step)
    spawn    {project, role, task, work, host}        dispatch spawn
    stop     {id}                                     stop a sub
    archive  {id}                                     archive a finished sub

Nothing is done here itself: each action is handed to the injected `run(kind, argv)` (dispatch.py runs its
own commands in a child process), so the server is tested with a fake and never widens what dispatch allows.
Every value is checked first and none may start with "-", so a request cannot add an option.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))

import gk_grants as GR  # noqa: E402
import ij_store as S  # noqa: E402

from interjector import board as B  # noqa: E402
from interjector import roles as R  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY = 64 * 1024
MAX_TEXT = 4000
_WORD = re.compile(r"[^\s-][^\r\n]{0,199}$")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.@/#-]{0,199}$")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.#/:-]{0,199}$")


def token_path() -> Path:
    return S.home() / "board_token"


def get_token() -> str:
    """The token: the dispatch.board_token setting, else the one generated on first run (and kept)."""
    set_ = str(R.setting("board_token") or "").strip()
    if set_:
        return set_
    p = token_path()
    try:
        have = p.read_text(encoding="utf-8").strip()
        if have:
            return have
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(tok)
    return tok


class BadRequest(ValueError):
    pass


def _field(body: dict, name: str, rx=_WORD, required: bool = False, limit: int = 200) -> str:
    v = body.get(name)
    if v is None or v == "":
        if required:
            raise BadRequest(f"{name} is required")
        return ""
    if not isinstance(v, str) or len(v) > limit or not rx.match(v):
        raise BadRequest(f"{name} is not valid")
    return v


def build(action: str, body: dict) -> tuple:
    """(kind, argv) for one action, or BadRequest. kind is "dispatch" (a dispatch.py command) or "say"
    (python -m interjector say)."""
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    if action == "done":
        return "dispatch", ["needs-owner", "done", _field(body, "ref", _REF, True), "--note", "cleared from the board"]
    if action == "message":
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise BadRequest("text is required (up to %d characters)" % MAX_TEXT)
        return "say", ["say", "--session", _field(body, "session", _ID, True), text]
    if action == "spawn":
        argv = ["spawn", _field(body, "project", _WORD, True)]
        role = _field(body, "role")
        if role and role not in R.ROLES:
            raise BadRequest("role must be one of: " + ", ".join(R.ROLES))
        for opt, name in (("--role", "role"), ("--task", "task"), ("--work", "work"), ("--host", "host")):
            v = role if name == "role" else _field(body, name, _WORD, limit=300 if name == "task" else 200)
            if v:
                argv += [opt, v]
        if "--work" not in argv:
            argv += ["--no-work", "started from the board"]
        if "--task" not in argv and "--work" not in argv:
            raise BadRequest("give a task or a work item")
        return "dispatch", argv
    if action == "stop":
        return "dispatch", ["stop", _field(body, "id", _ID, True)]
    if action == "archive":
        return "dispatch", ["archive", "--apply", "--finished", "--only", _field(body, "id", _ID, True)]
    raise BadRequest(f"unknown action: {action}")


class Handler(BaseHTTPRequestHandler):
    server_version = "GnomonkitBoard"
    protocol_version = "HTTP/1.0"

    def log_message(self, *a) -> None:    # the audit log is the record; no access log on the console
        pass

    # -- plumbing
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authed(self, header_only: bool) -> bool:
        have = self.headers.get("X-Board-Token") or ""
        if not have and not header_only:
            have = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
        return bool(have) and hmac.compare_digest(have.encode("utf-8"), self.server.token.encode("utf-8"))

    def _refuse(self) -> None:
        self._json(401, {"ok": False, "error": "a valid token is required"})

    # -- routes
    def do_GET(self) -> None:
        if not self._authed(header_only=False):
            return self._refuse()
        path = urlparse(self.path).path
        board = self.server.collect()
        if path == "/board.json":
            return self._json(200, board)
        if path in ("/", "/board", "/board.html"):
            page = B.render(board, live=self.server.token)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if not self._authed(header_only=True):
            return self._refuse()
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            return self._json(404, {"ok": False, "error": "not found"})
        action = path[len("/api/"):]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise BadRequest("the body is too large")
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            kind, argv = build(action, body)
        except (BadRequest, ValueError) as e:
            return self._json(400, {"ok": False, "error": str(e)})
        rc, out = self.server.run(kind, argv)
        GR.audit_append({"event": "board-action", "action": action, "kind": kind,
                         "args": [a for a in argv if a != body.get("text")][:12],
                         "text_chars": len(body.get("text") or ""), "exit": rc})
        self._json(200 if rc == 0 else 502, {"ok": rc == 0, "exit": rc, "output": (out or "")[-2000:]})


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, token: str, run, collect=None):
        super().__init__((HOST, port), Handler)
        self.token = token
        self.run = run
        if collect is None:
            from interjector import ownerq as Q
            cache = Q.CachedQueue()
            collect = lambda: B.collect(queue_cache=cache)    # noqa: E731
        self.collect = collect


def make_server(port: int, run, token: str | None = None, collect=None) -> BoardServer:
    """The server, bound to 127.0.0.1 only (port 0 picks a free one). Refuses an empty token."""
    tok = token or get_token()
    if not tok:
        raise ValueError("no token")
    return BoardServer(port, tok, run, collect)


def serve(port: int, run, announce=print) -> int:
    srv = make_server(port, run)
    announce(f"board: http://{HOST}:{srv.server_address[1]}/?token={srv.token}")
    announce("board: loopback only; reach it through your own private tunnel. Ctrl+C stops it.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
