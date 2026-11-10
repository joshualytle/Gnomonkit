"""The owner queue as dispatch and the board see it.

Core keeps the queue (`gnomonkit work owner`: issues labelled gk:owner in a private repository, one
comment per ask). This module reads it for every repository the sessions in view work in, so
`dispatch list`, `dispatch board` and `board --json` show what each session needs from the owner,
the most-blocked step first. It shells out to core's gnomonkit command and never imports core.

Every lookup fails soft: no `gh`, no core, offline or a public repository means no rows, not an
error. GNOMONKIT_OWNER_QUEUE=off skips the lookup altogether (nothing is called).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CALL_TIMEOUT_S = 30
MAX_DIRS = 8
_REMOTE = re.compile(r"github\.com[:/](?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")


def enabled() -> bool:
    return os.environ.get("GNOMONKIT_OWNER_QUEUE", "").strip().lower() not in ("off", "0", "false", "no")


def core_script() -> Path | None:
    """Core's gnomonkit.py: the core plugin beside this one (a checkout), else core's user-scope install."""
    beside = Path(__file__).resolve().parents[2] / "core" / "gnomonkit.py"
    if beside.is_file():
        return beside
    cfg = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude"
    try:
        plugins = json.loads((cfg / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins")
        keys = sorted((k for k in plugins or {} if k.split("@", 1)[0] == "core"),
                      key=lambda k: (k != "core@gnomonkit", k))
    except (OSError, ValueError, AttributeError):
        return None
    for key in keys:
        for entry in plugins.get(key) if isinstance(plugins.get(key), list) else []:
            if isinstance(entry, dict) and entry.get("scope") == "user" and isinstance(entry.get("installPath"), str):
                script = Path(entry["installPath"]) / "gnomonkit.py"
                if script.is_file():
                    return script
    return None


def run_core(cwd, *argv: str) -> tuple:
    """(returncode, stdout, message) of `gnomonkit work <argv>` in `cwd`. Never raises."""
    script = core_script()
    if script is None:
        return 1, "", "Gnomonkit core's gnomonkit command was not found (install core for your user)"
    try:
        r = subprocess.run([sys.executable, str(script), "work", *argv], cwd=str(cwd) if cwd else None,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=CALL_TIMEOUT_S, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", f"gnomonkit work could not run ({e.__class__.__name__})"
    return r.returncode, r.stdout, re.sub(r"^gnomonkit: ", "", (r.stderr or r.stdout or "").strip())[-400:]


def github_repo(folder) -> str | None:
    """owner/name from the origin remote of the git folder, or None."""
    try:
        r = subprocess.run(["git", "remote", "get-url", "origin"], cwd=str(folder), capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _REMOTE.search(r.stdout.strip()) if r.returncode == 0 else None
    return m.group("repo") if m else None


def repos_for(folders, repo_of=None) -> list:
    """The distinct GitHub repositories of `folders` (None stands for 'whatever core picks by default')."""
    out, seen = [], set()
    for f in list(folders)[:MAX_DIRS * 4]:
        if not f or not os.path.isdir(str(f)):
            continue
        repo = (repo_of or github_repo)(f)
        if repo and repo.lower() not in seen:
            seen.add(repo.lower())
            out.append(repo)
    return out[:MAX_DIRS]


def _json(cwd, *argv, runner=run_core):
    rc, out, _ = runner(cwd, *argv, "--json")
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def fetch(folders, with_work: bool = False, runner=run_core, repo_of=None) -> dict:
    """{"owner": [rows], "work": [rows]}: the open owner steps (most-blocked first) and, with_work, the open
    work items, over the repositories of `folders` plus core's default repository."""
    empty = {"owner": [], "work": []}
    if not enabled():
        return empty
    repos = repos_for(folders, repo_of)
    cwd = next((str(f) for f in folders if f and os.path.isdir(str(f))), None)
    jobs = [("owner", ["owner", "list", "--repo", r]) for r in repos] + [("owner", ["owner", "list"])]
    if with_work:
        jobs += [("work", ["list", "--repo", r]) for r in repos]
    with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
        results = list(pool.map(lambda j: (j[0], _json(cwd, *j[1], runner=runner)), jobs))
    out = {"owner": [], "work": []}
    seen = {"owner": set(), "work": set()}
    for kind, data in results:
        for item in (data or {}).get("items") or []:
            ref = str(item.get("ref") or "")
            if isinstance(item, dict) and ref.lower() not in seen[kind]:
                seen[kind].add(ref.lower())
                out[kind].append(item)
    out["owner"].sort(key=lambda r: (-int(r.get("blocked") or 0), r.get("last_asked") or 0, str(r.get("ref"))))
    return out


DEFAULT_TTL_S = 60.0


def cache_ttl() -> float:
    """Seconds a served queue is reused before a background refresh (GNOMONKIT_DISPATCH_BOARD_QUEUE_TTL)."""
    try:
        return max(1.0, float(os.environ.get("GNOMONKIT_DISPATCH_BOARD_QUEUE_TTL", "")))
    except ValueError:
        return DEFAULT_TTL_S


class CachedQueue:
    """The owner queue for a long-running server: `get(folders)` never blocks on a lookup. It returns the last
    good copy at once (stale-while-revalidate); a copy older than `ttl` starts one background refresh. Before
    the first refresh lands the queue is empty and `loading` is true. A failed refresh keeps the last good
    copy and records `error`. The git remote of each folder is looked up once per process."""

    def __init__(self, ttl: float | None = None, fetcher=fetch, clock=time.monotonic):
        self.ttl = cache_ttl() if ttl is None else ttl
        self._fetch, self._clock = fetcher, clock
        self._lock = threading.Lock()
        self._data = None
        self._at = 0.0
        self._error = None
        self._thread = None
        self._repos = {}

    def _repo_of(self, folder):
        key = str(folder)
        if key not in self._repos:
            self._repos[key] = github_repo(folder)
        return self._repos[key]

    def _refresh(self, folders) -> None:
        try:
            data = self._fetch(folders, with_work=True, repo_of=self._repo_of)
            err = None
        except Exception as e:    # a refresh must never take the server down
            data, err = None, e.__class__.__name__
        with self._lock:
            if data is not None:
                self._data, self._error = data, None
            else:
                self._error = err
            self._at = self._clock()
            self._thread = None

    def get(self, folders) -> dict:
        folders = list(folders)
        with self._lock:
            stale = self._data is None or self._clock() - self._at >= self.ttl
            if stale and self._thread is None and enabled():
                self._thread = threading.Thread(target=self._refresh, args=(folders,), daemon=True)
                self._thread.start()
            have = self._data
            return {"owner": list((have or {}).get("owner") or []), "work": list((have or {}).get("work") or []),
                    "loading": have is None and enabled(), "error": self._error}

    def wait(self, timeout: float = 5.0) -> None:
        """Block until the running refresh (if any) ends. For tests and scripted checks."""
        t = self._thread
        if t is not None:
            t.join(timeout)


def items_for(session_name: str, session_id: str, items: list) -> list:
    """Refs of the owner steps `session_name` (or a name ending in its first 8 id characters) asked for."""
    sid8 = str(session_id or "")[:8]
    refs = []
    for it in items:
        for who in it.get("sessions") or []:
            if (session_name and who == session_name) or (sid8 and who.endswith(":" + sid8)):
                refs.append(it.get("ref"))
                break
    return refs


def attach(rows: list, items: list, name_key: str = "name", id_key: str = "id") -> None:
    """Give each session row an `owner_items` list of the refs it is blocked on."""
    for r in rows:
        r["owner_items"] = items_for(r.get(name_key) or "", r.get(id_key) or "", items)


def summary_line(items: list) -> str:
    blocked = len({s for it in items for s in it.get("sessions") or []})
    return (f"Needs you: {len(items)} step{'s' if len(items) != 1 else ''}, "
            f"{blocked} session{'s' if blocked != 1 else ''} blocked") if items else ""


def text_lines(items: list) -> list:
    """The queue for a terminal, the most-blocked first."""
    if not items:
        return []
    out = [summary_line(items)]
    for it in items:
        who = ", ".join(it.get("sessions") or []) or "a session"
        out.append(f"  {it.get('ref')}  {it.get('blocked', 1)} blocked  {str(it.get('title') or '')[:80]}  ({who})")
        if it.get("command"):
            out.append(f"      run: {it['command']}")
    out.append("  clear one: dispatch.py needs-owner done <ref>")
    return out


# ---- `dispatch needs-owner` ------------------------------------------------------------------------
def needs_owner(words, args, own_name=None, folder=None, runner=run_core) -> int:
    """`needs-owner` (file), `needs-owner list` and `needs-owner done REF`: core's `work owner`, with this
    session's name on what it files. Returns the exit code; core's words are printed as they come."""
    words = list(words or [])
    verb = words.pop(0) if words and words[0] in ("file", "list", "done") else "file"
    argv = ["owner", verb]
    if verb == "file":
        if words or not args.title:
            print('needs-owner: say what the owner must do: --title "..." [--body-file F] [--command "..."] '
                  "[--repo owner/name]", file=sys.stderr)
            return 2
        argv += ["--title", args.title]
        for flag, val in (("--body", args.body), ("--body-file", args.body_file), ("--command", args.command)):
            if val:
                argv += [flag, val]
        name = args.name or own_name
        if name:
            argv += ["--as", name]
    elif verb == "done":
        if len(words) != 1:
            print("needs-owner done: give the item, e.g. needs-owner done owner/name#12", file=sys.stderr)
            return 2
        argv += [words[0]]
        if args.note:
            argv += ["--note", args.note]
    elif words:
        print("needs-owner list takes no arguments (use --repo)", file=sys.stderr)
        return 2
    if args.repo:
        argv += ["--repo", args.repo]
    if args.json:
        argv += ["--json"]
    rc, out, err = runner(folder, *argv)
    if rc == 0:
        print(out.rstrip("\n"))
        return 0
    print(err or out.strip() or "needs-owner failed", file=sys.stderr)
    return 2
