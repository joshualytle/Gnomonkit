"""The user's GitHub repositories for the board's pick-lists (board.json `repos` and `repos_state`).

A client (the owner's phone app) offers them in "new project from an existing repository" instead of a typed
owner/name. The list comes from one `gh api --paginate user/repos` call through the GitHub pace every session on
this machine shares (roles.gh, hooks/gk_ghpace.py), and is kept in a private file beside the board's token:
`<interjector home>/board-repos.json`. A board request never calls GitHub: it reads that file. Only the board
server's RepoCache starts a refresh, in the background, one at a time, when the copy is older than the time to
live (GNOMONKIT_DISPATCH_BOARD_REPOS_TTL, seconds, default six hours) and no attempt was made in the last
RETRY_S seconds (a failed call, no GitHub login or a rate limit, waits that long before the next try, including
across a server restart, since the attempt is written to the file). When the file can't be written (a read-only or
full home), the server keeps the attempt and its result in memory, so it still waits RETRY_S, not one call per
request.

At most MAX_REPOS names are kept (sorted by name); `repos_state.truncated` is true when the list was cut there.

Only names (`owner/name`) are kept and served: what `gh` already knows for the signed-in login.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

DEFAULT_TTL_S = 6 * 3600.0
RETRY_S = 30 * 60.0
MAX_REPOS = 1000
GH_TIMEOUT_S = 60
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,38}/[A-Za-z0-9._-]{1,100}$")
API = ["api", "--paginate", "user/repos?per_page=100&affiliation=owner,collaborator,organization_member",
       "--jq", ".[].full_name"]


def ttl() -> float:
    try:
        return max(60.0, float(os.environ.get("GNOMONKIT_DISPATCH_BOARD_REPOS_TTL", "")))
    except ValueError:
        return DEFAULT_TTL_S


def cache_path() -> Path:
    import ij_store as S
    return S.home() / "board-repos.json"


def read(path: Path | None = None) -> dict:
    """The kept copy: {"repos": [names], "fetched": epoch or None, "tried": epoch or None, "error": text or None,
    "truncated": bool}. A missing or broken file is an empty copy that was never fetched."""
    out = {"repos": [], "fetched": None, "tried": None, "error": None, "truncated": False}
    try:
        with open(path or cache_path(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return out
    if not isinstance(d, dict):
        return out
    names = d.get("repos") if isinstance(d.get("repos"), list) else []
    valid = [n for n in names if isinstance(n, str) and _NAME.match(n)]
    out["repos"] = valid[:MAX_REPOS]
    out["truncated"] = d.get("truncated") is True or len(valid) > MAX_REPOS
    for k in ("fetched", "tried"):
        v = d.get(k)
        out[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    out["error"] = str(d["error"])[:300] if isinstance(d.get("error"), str) and d["error"] else None
    return out


def _write(data: dict, path: Path | None = None) -> None:
    p = Path(path or cache_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, p)


def _why(rc: int, err: str) -> str:
    low = (err or "").lower()
    if rc == 127:
        return "gh, GitHub's command-line tool, was not found"
    if "auth login" in low or "not logged" in low or "authentication" in low:
        return "no GitHub login: gh is not signed in"
    if "rate limit" in low:
        return "GitHub's rate limit refused the call; it is tried again later"
    tail = (err or "").strip().splitlines()[-1:] or [""]
    return ("gh api exited %d: %s" % (rc, tail[0][:200])).rstrip(": ")


def fetch(gh=None) -> tuple:
    """(names, error): one paced `gh api --paginate user/repos` call, every name (refresh() cuts the list at
    MAX_REPOS). Never raises."""
    if gh is None:
        from interjector import roles as R
        gh = R.gh
    try:
        rc, out, err = gh(list(API), timeout=GH_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 - a failed lookup is an answer with the reason
        return None, "the repository list could not be read (%s)" % e.__class__.__name__
    if rc != 0:
        return None, _why(rc, err)
    names, seen = [], set()
    for line in (out or "").splitlines():
        n = line.strip()
        if _NAME.match(n) and n.lower() not in seen:
            seen.add(n.lower())
            names.append(n)
    return sorted(names, key=str.lower), None


def refresh(gh=None, path: Path | None = None, now: float | None = None) -> dict:
    """Fetch once and write the file: a failure keeps the last good list and records the error and the try. The
    answer carries "saved": whether the file was written (the caller keeps it in memory when it was not)."""
    now = time.time() if now is None else now
    have = read(path)
    names, err = fetch(gh)
    if names is not None:
        repos, fetched, cut = names[:MAX_REPOS], now, len(names) > MAX_REPOS
    else:
        repos, fetched, cut = have["repos"], have["fetched"], have["truncated"]
    data = {"repos": repos, "fetched": fetched, "tried": now, "error": err, "truncated": cut}
    try:
        _write(data, path)
        saved = True
    except OSError:
        saved = False
    return dict(data, saved=saved)


def due(copy: dict, now: float, ttl_s: float | None = None) -> bool:
    """Whether a refresh is due: the copy is older than the time to live (or was never fetched) and no attempt
    was made in the last RETRY_S seconds."""
    ttl_s = ttl() if ttl_s is None else ttl_s
    fresh = copy.get("fetched") is not None and now - copy["fetched"] < ttl_s
    tried = copy.get("tried") is not None and now - copy["tried"] < min(RETRY_S, ttl_s)
    return not fresh and not tried


def view(copy: dict, loading: bool = False) -> tuple:
    """(repos, repos_state) as board.json sends them."""
    return ([{"full_name": n} for n in copy.get("repos") or []],
            {"fetched": copy.get("fetched"), "error": copy.get("error"), "loading": bool(loading),
             "truncated": bool(copy.get("truncated"))})


class RepoCache:
    """For the board server: `get()` reads the kept copy and, when a refresh is due, starts one background
    refresh (never more than one at a time). It never waits on GitHub. The last refresh is also kept in memory,
    and wins over the file when it is newer: a file that can't be written then still holds back the next call."""

    def __init__(self, gh=None, path: Path | None = None, clock=time.time, ttl_s: float | None = None):
        self._gh, self._path, self._clock, self._ttl = gh, path, clock, ttl_s
        self._lock = threading.Lock()
        self._thread = None
        self._mem = None

    def _run(self) -> None:
        started = self._clock()
        try:
            data = refresh(self._gh, self._path, started)
        except Exception as ex:  # noqa: BLE001 - a refresh must never take the server down
            data = dict(read(self._path), tried=started,
                        error="the repository list could not be refreshed (%s)" % ex.__class__.__name__)
        data.pop("saved", None)
        with self._lock:
            self._mem = data
            self._thread = None

    def get(self) -> tuple:
        copy = read(self._path)
        with self._lock:
            mem = self._mem
            if mem is not None and (copy.get("tried") is None or mem["tried"] > copy["tried"]):
                copy = mem
            if self._thread is None and due(copy, self._clock(), self._ttl):
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()
            loading = self._thread is not None
        return view(copy, loading)

    def wait(self, timeout: float = 5.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)
