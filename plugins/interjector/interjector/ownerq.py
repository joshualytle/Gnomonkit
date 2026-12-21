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


def run_core(cwd, *argv: str, timeout: float = CALL_TIMEOUT_S) -> tuple:
    """(returncode, stdout, message) of `gnomonkit work <argv>` in `cwd`. Never raises. The GitHub pace inside core
    waits at most a third of `timeout` for its turn, so the call ends on its own answer, not on the time limit."""
    script = core_script()
    if script is None:
        return 1, "", "Gnomonkit core's gnomonkit command was not found (install core for your user)"
    env = dict(os.environ)
    try:
        asked = float((env.get("GNOMONKIT_GH_PACE_MAX_WAIT") or "").strip())
    except ValueError:
        asked = -1.0
    if asked >= 0:
        # A wait the caller set is honoured as given, the repository lookup included (a refusal names this very
        # variable); the time limit grows to hold it.
        timeout = max(timeout, asked + CALL_TIMEOUT_S)
    else:
        env["GNOMONKIT_GH_PACE_MAX_WAIT"] = str(int(max(1.0, timeout / 3.0)))
    try:
        r = subprocess.run([sys.executable, str(script), "work", *argv], cwd=str(cwd) if cwd else None,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=NO_WINDOW, env=env)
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


# A lookup that failed because GitHub could not be asked now (a rate limit, a timeout, offline), as opposed to one
# refused for good (a public repository, not a repository): only the first leaves a read not whole.
_NOT_NOW = re.compile(r"rate limit|rate-limit|timed out|did not answer|could not run|offline|could not resolve host|"
                      r"error connecting|connection (?:refused|reset|timed out)|HTTP 5\d\d|HTTP 429", re.I)


def _json(cwd, *argv, runner=run_core, why: list | None = None):
    rc, out, msg = runner(cwd, *argv, "--json")
    if rc != 0:
        try:                      # `owner list` exits 3 when nothing could be read; its JSON still names what
            data = json.loads(out or "")
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("unread"):
            return data           # ... and `complete` comes out False from its `unread`
        if why is not None and _NOT_NOW.search(str(msg or "") + " " + str(out or "")):
            why.append(msg)
        return None
    try:
        return json.loads(out)
    except ValueError:
        if why is not None:
            why.append("not JSON")
        return None


def _shared_path() -> Path:
    home = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return Path(home) / "dispatch" / "owner-queue-cache.json"


def _shared_off() -> bool:
    """GNOMONKIT_GH_PACE=off: the queue is read whole every time and nothing is kept (the tests run so)."""
    return os.environ.get("GNOMONKIT_GH_PACE", "").strip().lower() in ("off", "0", "false", "no")


def _shared_get(key: str, max_age: float):
    if _shared_off():
        return None
    try:
        data = json.loads(_shared_path().read_text(encoding="utf-8"))
        ent = data.get(key) if isinstance(data, dict) else None
        if isinstance(ent, dict) and 0 <= time.time() - float(ent["at"]) < max_age and isinstance(ent["out"], dict):
            return ent["out"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _shared_put(key: str, out: dict) -> None:
    if _shared_off():
        return
    p = _shared_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with _file_lock(p):             # read, change, replace as one: a concurrent writer keeps its entry
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                data = {}
            now = time.time()
            data = {k: v for k, v in data.items() if isinstance(v, dict) and now - float(v.get("at") or 0) < 3600}
            data[key] = {"at": now, "out": out}
            tmp = p.with_name("%s.%d.%d.tmp" % (p.name, os.getpid(), threading.get_ident()))
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, p)
    except (OSError, ValueError, TypeError):
        pass


def _file_lock(path):
    """The shared pace's file lock (hooks/gk_ghpace.py) for a read-modify-write; a do-nothing context without it."""
    try:
        import gk_ghpace as PACE
        return PACE.locked(path)
    except (ImportError, AttributeError):
        import contextlib
        return contextlib.nullcontext()


def fetch(folders, with_work: bool = False, runner=run_core, repo_of=None, max_age: float = 0.0) -> dict:
    """{"owner": [rows], "work": [rows], "complete": bool}: the open owner steps (most-blocked first) and,
    with_work, the open work items, over the repositories of `folders` plus core's default repository.
    `complete` is False when a lookup failed or a repository could not be read (a rate limit, a timeout): then
    the rows are what could be read, not the whole queue. `max_age` (seconds): a whole read of the same
    repositories that any process on this machine made that recently is reused instead of asking GitHub again
    (a session list run every few seconds would otherwise read every repository's queue each time)."""
    empty = {"owner": [], "work": []}
    if not enabled():
        return empty
    repos = repos_for(folders, repo_of)
    key = json.dumps([sorted(r.lower() for r in repos), bool(with_work)])
    if max_age > 0:
        hit = _shared_get(key, max_age)
        if hit is not None:
            return hit
    cwd = next((str(f) for f in folders if f and os.path.isdir(str(f))), None)
    jobs = [("owner", ["owner", "list", "--repo", r]) for r in repos] + [("owner", ["owner", "list"])]
    if with_work:
        jobs += [("work", ["list", "--repo", r]) for r in repos]
    not_now: list = []
    with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
        results = list(pool.map(lambda j: (j[0], _json(cwd, *j[1], runner=runner, why=not_now)), jobs))
    out = {"owner": [], "work": [], "complete": not not_now and not any(isinstance(d, dict) and d.get("unread")
                                                                        for _k, d in results)}
    # The repositories whose work list was read: a work item elsewhere is not known to be closed.
    out["work_repos"] = sorted(r.lower() for (kind, data), r in zip(results[len(repos) + 1:], repos)
                               if kind == "work" and isinstance(data, dict)
                               and len(data.get("items") or []) < WORK_LIST_LIMIT)
    seen = {"owner": set(), "work": set()}
    for kind, data in results:
        for item in (data or {}).get("items") or []:
            ref = str(item.get("ref") or "")
            if isinstance(item, dict) and ref.lower() not in seen[kind]:
                seen[kind].add(ref.lower())
                out[kind].append(item)
    out["owner"].sort(key=lambda r: (-int(r.get("blocked") or 0), r.get("last_asked") or 0, str(r.get("ref"))))
    if out["complete"]:
        _shared_put(key, out)            # a whole read only: a part read is never reused
    return out


DEFAULT_TTL_S = 60.0
WORK_LIST_LIMIT = 200          # core's list limit: a list that long may be cut, so its repository is not "read"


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


# ---- the roadmap and the week (core's `work roadmap --all --json` and `work week --json`, docs/ROADMAP.md) ----
PLANS_TIMEOUT_S = 120
PLANS_TTL_S = 120.0
PLAN_KINDS = {"roadmap": ["roadmap", "--all"], "week": ["week"]}


def _plans_runner(cwd, *argv):
    return run_core(cwd, *argv, timeout=PLANS_TIMEOUT_S)


def fetch_plans(kinds=("roadmap", "week"), runner=_plans_runner, cwd=None) -> dict:
    """{"roadmap": ..., "week": ...}: core's JSON for each kind asked, None where it could not be read
    (no core, an old core without the command, or GNOMONKIT_OWNER_QUEUE=off). Never raises."""
    out = {k: None for k in PLAN_KINDS}
    if not enabled():
        return out
    kinds = [k for k in kinds if k in PLAN_KINDS]
    if not kinds:
        return out
    with ThreadPoolExecutor(max_workers=len(kinds)) as pool:
        got = list(pool.map(lambda k: _json(cwd, *PLAN_KINDS[k], runner=runner), kinds))
    for k, data in zip(kinds, got):
        out[k] = data if isinstance(data, dict) else None
    return out


class CachedPlans:
    """The roadmap and the week for the board server, stale-while-revalidate like CachedQueue: `get()`
    returns the last good copy at once and starts one background refresh when it is older than `ttl`.
    `invalidate()` makes the next `get()` refresh (after a Pick or Unpick)."""

    def __init__(self, ttl: float = PLANS_TTL_S, fetcher=fetch_plans, clock=time.monotonic):
        self.ttl = ttl
        self._fetch, self._clock = fetcher, clock
        self._lock = threading.Lock()
        self._data = None
        self._at = 0.0
        self._error = None
        self._thread = None
        self._stale = False

    def _refresh(self) -> None:
        try:
            data, err = self._fetch(), None
        except Exception as e:    # a refresh must never take the server down
            data, err = None, e.__class__.__name__
        with self._lock:
            if data is not None:
                keep = self._data or {}
                # A kind that failed this time keeps its last good copy.
                self._data = {k: data.get(k) if data.get(k) is not None else keep.get(k) for k in PLAN_KINDS}
                self._error = None if all(data.get(k) is not None for k in PLAN_KINDS) else "not all read"
            else:
                self._error = err
            self._at = self._clock()
            self._thread = None

    def invalidate(self) -> None:
        with self._lock:
            self._stale = True

    def get(self) -> dict:
        with self._lock:
            stale = self._stale or self._data is None or self._clock() - self._at >= self.ttl
            if stale and self._thread is None and enabled():
                self._stale = False
                self._thread = threading.Thread(target=self._refresh, daemon=True)
                self._thread.start()
            have = self._data or {}
            return {"roadmap": have.get("roadmap"), "week": have.get("week"),
                    "loading": self._data is None and enabled(), "error": self._error}

    def wait(self, timeout: float = 5.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)


def attach(rows: list, items: list, name_key: str = "name", id_key: str = "id") -> None:
    """Give each session row an `owner_items` list of the refs it is blocked on."""
    for r in rows:
        r["owner_items"] = items_for(r.get(name_key) or "", r.get(id_key) or "", items)


WHERE_TITLE = {"phone": "on the phone", "pc": "at the computer"}


def where_of(item: dict) -> str:
    """Where an owner step can be done, `phone` or `pc`: core says it on every row (`where`); a row from an older
    core, or with a word we do not know, is `pc` (when unsure, the computer). A decision carries
    `phone_answerable` (always true) instead: a client treats it as `where` == `phone` (docs/WHAT-NEEDS-YOU.md)."""
    w = str(item.get("where") or "").lower()
    if w in WHERE_TITLE:
        return w
    return "phone" if item.get("phone_answerable") is True else "pc"


def counts(items: list) -> dict:
    out = {"phone": 0, "pc": 0}
    for it in items:
        out[where_of(it)] += 1
    return out


def summary_line(items: list) -> str:
    blocked = len({s for it in items for s in it.get("sessions") or []})
    c = counts(items)
    return (f"Needs you: {len(items)} step{'s' if len(items) != 1 else ''}, "
            f"{blocked} session{'s' if blocked != 1 else ''} blocked: "
            f"{c['phone']} {WHERE_TITLE['phone']}, {c['pc']} {WHERE_TITLE['pc']}") if items else ""


def stale_line(stale: list) -> str:
    """One line for the asks the tick marked stale (interjector/ownerstale.py), folded out of "Needs you"."""
    n = len(stale)
    return (f"{n} stale ask{'s' if n != 1 else ''} not shown (its work item closed or every session that asked is "
            "gone); `dispatch.py needs-owner list` shows every open ask") if n else ""


def text_lines(items: list) -> list:
    """The queue for a terminal, the most-blocked first. Asks the tick marked stale are one line at the end."""
    from interjector import ownerstale as OS
    items, stale = OS.split(items)
    if not items:
        return ["  " + stale_line(stale)] if stale else []
    out = [summary_line(items)]
    for w in ("phone", "pc"):            # the phone first: what can be done now, then what waits for the computer
        group = [it for it in items if where_of(it) == w]
        if not group:
            continue
        out.append(f"  {WHERE_TITLE[w]} ({len(group)})")
        for it in group:
            who = ", ".join(it.get("sessions") or []) or "a session"
            out.append(f"    {it.get('ref')}  {it.get('blocked', 1)} blocked  {str(it.get('title') or '')[:80]}  ({who})")
            if it.get("command"):
                out.append(f"        run: {it['command']}")
    out.append("  clear one: dispatch.py needs-owner done <ref>")
    if stale:
        out.append("  " + stale_line(stale))
    return out


# ---- `dispatch needs-owner` ------------------------------------------------------------------------
def needs_owner(words, args, own_name=None, folder=None, runner=run_core) -> int:
    """`needs-owner` (file), `needs-owner list` and `needs-owner done REF`: core's `work owner`, with this
    session's name on what it files. Returns the exit code; core's words are printed as they come."""
    words = list(words or [])
    verb = words.pop(0) if words and words[0] in ("file", "list", "done", "flush", "reclassify") else "file"
    if verb == "flush":
        lines = flush_outbox(runner, force=True)
        print("\n".join("needs-owner: " + x for x in lines) or "needs-owner: nothing is queued")
        return 0
    argv = ["owner", verb]
    if verb == "file":
        if words or not args.title:
            print('needs-owner: say what the owner must do: --title "..." [--body-file F] [--command "..."] '
                  "[--repo owner/name]", file=sys.stderr)
            return 2
        argv += ["--title", args.title]
        for flag, val in (("--body", args.body), ("--body-file", args.body_file), ("--command", args.command),
                          ("--where", getattr(args, "where", None))):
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
    elif verb == "reclassify" and not words:
        if getattr(args, "apply", False):
            argv += ["--apply"]
    elif words:
        print("needs-owner list takes no arguments (use --repo)", file=sys.stderr)
        return 2
    if args.repo:
        argv += ["--repo", args.repo]
    if args.json:
        argv += ["--json"]
    for line in flush_outbox(runner):   # what an earlier refusal left waiting goes first, then this call
        print("needs-owner: " + line, file=sys.stderr)
    rc, out, err = (runner(folder, *argv, timeout=FILE_TIMEOUT_S) if verb == "file" and runner is run_core
                    else runner(folder, *argv))
    if rc == 0:
        print(out.rstrip("\n"))
        return 0
    if verb == "file" and _NOT_NOW.search(str(err or "") + " " + str(out or "")):
        queued = queue_filing(argv, folder)
        if queued:
            print("needs-owner: GitHub refused the filing for its rate limit, so it is QUEUED, not lost (%s). It is "
                  "retried on the next needs-owner call, by the orchestrator's poll, or now with `needs-owner "
                  "flush`. The owner does not see it until it is filed." % queued, file=sys.stderr)
            return 0
    print(err or out.strip() or "needs-owner failed", file=sys.stderr)
    return 2


# ---- filings the pacing refused -------------------------------------------------------------------------------
FILE_TIMEOUT_S = 90                    # a filing may wait up to a third of this for its turn
OUTBOX_MAX = 50


def outbox_dir() -> Path:
    base = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    return (Path(os.path.expanduser(base)) if base else Path.home() / ".gnomonkit") / "owner-outbox"


def queue_filing(argv, folder) -> str | None:
    """Keep a filing GitHub's rate refused, to try again; its body file is read now so it may go. The name of the
    saved entry, or None when it could not be saved (then the caller reports the failure as before)."""
    argv = list(argv)
    if "--body-file" in argv:
        i = argv.index("--body-file")
        try:
            text = Path(argv[i + 1]).read_text(encoding="utf-8", errors="replace")
        except (OSError, IndexError):
            return None
        argv[i:i + 2] = ["--body", text]
    d = outbox_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
        if len(list(d.glob("*.json"))) >= OUTBOX_MAX:
            return None
        # Exclusive create with a sequence: two filings in the same millisecond of one process must not share a name
        # (the second would silently overwrite the first), and the sequence keeps them in the order they were queued.
        stamp = int(time.time() * 1000)
        payload = json.dumps({"argv": argv, "folder": str(folder) if folder else None})
        for seq in range(1000):
            name = "%d-%d-%03d.json" % (stamp, os.getpid(), seq)
            try:
                with open(d / name, "x", encoding="utf-8") as fh:
                    fh.write(payload)
            except FileExistsError:
                continue
            return name
        return None
    except OSError:
        return None


def _cooling_down() -> bool:
    """GitHub's shared cool-down (written by the pace) has not ended."""
    base = (os.environ.get("GNOMONKIT_HOME") or "").strip()
    p = (Path(os.path.expanduser(base)) if base else Path.home() / ".gnomonkit") / "gh-pace.json"
    try:
        return float(json.loads(p.read_text(encoding="utf-8")).get("cool_until") or 0) > time.time()
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def flush_outbox(runner=run_core, force: bool = False) -> list:
    """File what an earlier refusal queued, oldest first, while GitHub accepts it; stops at the first refusal and
    leaves that entry for later. Skipped during the shared cool-down unless `force`. Returns one line per entry
    handled. Never raises."""
    d = outbox_dir()
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return []
    if not files or (not force and _cooling_down()):
        return []
    lines = []
    for f in files:
        try:
            entry = json.loads(f.read_text(encoding="utf-8"))
            argv, folder = list(entry["argv"]), entry.get("folder")
        except (OSError, ValueError, KeyError, TypeError):
            continue
        rc, out, err = (runner(folder, *argv, timeout=FILE_TIMEOUT_S) if runner is run_core
                        else runner(folder, *argv))
        if rc == 0:
            try:
                f.unlink()
            except OSError:
                pass
            lines.append("filed the queued owner step %s" % f.stem)
            continue
        if _NOT_NOW.search(str(err or "") + " " + str(out or "")):
            lines.append("the queued owner step %s waits: GitHub still refuses it" % f.stem)
            break
        try:
            f.rename(f.with_suffix(".failed"))      # refused for good: kept for a person to read, not retried
        except OSError:
            pass
        lines.append("the queued owner step %s was refused for good (%s); kept as %s.failed" % (
            f.stem, (err or out or "no reason").strip()[-120:], f.stem))
    return lines
