#!/usr/bin/env python3
"""What plugins/core/.mcp.json runs for web-search: the relay to the machine's shared copy when Gnomonkit has
one set up, else this session's own copy.

web_search keeps nothing per session (the key it holds is the same for every session), so one process can
answer them all. When $GNOMONKIT_HOME/mcp.toml lists [servers.web-search], or the shared copy already answers
its health check, this runs `gnomonkit mcp relay web-search` through the launcher ($GNOMONKIT_HOME/bin/
gnomonkit_launch.py), which starts the shared copy when none is up and falls back to a private one. Otherwise
it runs web_search_mcp.py in this process. Either way a session costs one Python process. The same choice
as the local plugin's ask-local entry; docs/WEB-SEARCH.md shows the mcp.toml entry.

Nothing is written: this reads the launcher's presence, mcp.toml, the record and one loopback HTTP answer.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import runpy
import sys

NAME = "web-search"
HEALTH_TIMEOUT_S = 1.5
HERE = os.path.dirname(os.path.abspath(__file__))


def gnomonkit_home() -> str:
    raw = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return os.path.abspath(os.path.expanduser(raw)) if raw else os.path.join(os.path.expanduser("~"), ".gnomonkit")


def launcher() -> str | None:
    path = os.path.join(gnomonkit_home(), "bin", "gnomonkit_launch.py")
    return path if os.path.isfile(path) else None


def shared_up(timeout: float = HEALTH_TIMEOUT_S) -> bool:
    try:
        with open(os.path.join(gnomonkit_home(), "mcp", NAME + ".json"), encoding="utf-8") as fh:
            rec = json.load(fh)
        port, token = int(rec["port"]), str(rec["token"])
    except (OSError, ValueError, TypeError, KeyError):
        return False
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        conn.request("GET", "/health", headers={"Authorization": "Bearer " + token})
        r = conn.getresponse()
        data = json.loads(r.read() or b"{}")
        conn.close()
        return r.status == 200 and isinstance(data, dict) and bool(data.get("alive"))
    except (OSError, ValueError, http.client.HTTPException):
        return False


LISTED_RX = re.compile(r"""^[ \t]*\[[ \t]*servers[ \t]*\.[ \t]*(?:web-search|"web-search"|'web-search')[ \t]*\]""",
                       re.MULTILINE)


def listed() -> bool:
    try:
        with open(os.path.join(gnomonkit_home(), "mcp.toml"), encoding="utf-8") as fh:
            return bool(LISTED_RX.search(fh.read()))
    except (OSError, ValueError):
        return False


def route() -> tuple:
    """("relay", argv) or ("own", argv): the script to run in this process and its argv."""
    la = launcher()
    if la and (listed() or shared_up()):
        return "relay", [la, "mcp", "relay", NAME]
    return "own", [os.path.join(HERE, "web_search_mcp.py")]


def main() -> int:
    which, argv = route()
    sys.argv = argv
    sys.stderr.write("web-search: %s\n" % ("relaying to the shared copy" if which == "relay" else "own copy"))
    runpy.run_path(argv[0], run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
