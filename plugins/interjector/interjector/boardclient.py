"""A caller of the board server that says why it was refused.

An old board server (one started before the installed version) can refuse every caller with HTTP 401 once the
token file has been rewritten: it reads the token at its start only. Nothing in the refusal says so, so the
owner queue went stale with no reason. `get` answers a 401 with the cause when it can tell: the server's
record (interjector/servers.py) names a version that is not the installed one, or the refusal itself names the
server's version (a current server does).

    status, body, why = get("/board.json", token, port)
        why is "" unless the answer was a 401, then the plain words for it, naming the route.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

OLD = "the board server is running an older version; restart it"


def why_refused(route: str, body: dict | None, port: int) -> str:
    """Plain words for a 401 on `route`: an older server (restart it), else the token is wrong."""
    from interjector import servers as SV
    installed = SV.installed_version()
    shown = str((body or {}).get("server_version") or "")
    recorded = ""
    for rec in SV.running():
        if rec.get("name") == "board" and rec.get("port") in (None, port):
            recorded = str(rec.get("version") or "")
    ran = shown or recorded
    if installed and ran != installed:
        return (f"{OLD} (it runs {ran or 'a version that did not say'}, {installed} is installed): "
                f"the board refused {route} with HTTP 401. {_restart()}")
    return (f"the board refused {route} with HTTP 401: the token is not the one in the board's token file. "
            f"The server runs the installed version ({installed or 'unknown'}), so the caller's copy of the token is stale.")


def _restart() -> str:
    from interjector import boardserver as BS
    return BS.RESTART_HINT[0].upper() + BS.RESTART_HINT[1:] + "."


def get(route: str, token: str, port: int, timeout: float = 10.0, host: str = "127.0.0.1") -> tuple:
    """(status, parsed body or None, why). A refusal is returned, not raised."""
    req = urllib.request.Request(f"http://{host}:{port}{route}", headers={"X-Board-Token": token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # a local server, never a proxy
    try:
        with opener.open(req, timeout=timeout) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        body = None
    why = why_refused(route, body if isinstance(body, dict) else None, port) if code == 401 else ""
    return code, body, why


def cmd_check(port: int) -> int:
    """`board --serve --check`: ask the running server for /board.json with the token file's token."""
    from interjector import boardserver as BS
    try:
        token = BS.token_path().read_text(encoding="utf-8").strip()
    except OSError:
        print("board: there is no token file yet, so nothing can be asked of the server")
        return 1
    try:
        code, _body, why = get("/board.json", token, port)
    except OSError as e:
        print(f"board: no server answers on port {port} ({e.__class__.__name__})")
        return 1
    print(f"board: /board.json answered HTTP {code}" + (f". {why}" if why else ""))
    return 0 if code == 200 else 1
