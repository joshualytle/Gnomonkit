#!/usr/bin/env python3
"""Pace the GitHub CLI calls Gnomonkit's own commands make, across every session on this machine.

Several sessions signed in with one GitHub login share one set of GitHub limits. Each session on its own
stays well inside the hourly budget, but together they can trip GitHub's secondary (burst) limit, and then
every call fails with a rate-limit message until GitHub lets go, while the sessions retry and make it worse.

This module sits under the two `gh` wrappers (core's work commands and the interjector's dispatch) and does
three things:

- a token bucket shared through a small file under the Gnomonkit home: a call takes a token first; with none
  left it waits for one (`per_minute` refill, `burst` at most), so many sessions together stay under a steady
  pace;
- a shared cool-down: a call that comes back rate-limited sets a cool-down every session respects, growing
  with each strike (15 s, 30 s, 60 s, ... capped at 5 min) with jitter so the sessions do not all come back at
  once; a call that succeeds clears the strikes. The call is retried after the cool-down, at most `attempts`
  times in all;
- one line on stderr when a call waits, so the person (or the agent) reading the output knows it is pacing and
  not hung. A wait longer than `max_wait` seconds is not made: the call fails at once with a line that says how
  long it would have had to wait, gives the command that waits that long, and says never to loop.

It also tells GitHub's two kinds of refusal apart. A secondary (burst) limit sets the cool-down above. A spent
hourly budget (the primary limit: "API rate limit exceeded", remaining 0) is not retried: the pace reads
`gh api rate_limit` (free) for when that budget resets and records it, so until then every session's calls of that
kind (GraphQL, REST or search) are refused at once with the reset time, while calls of the other kinds still go.

Two more things cut the calls themselves:

- a shared read cache: a read (`pr list/view/checks`, `issue list/view`, `repo view`, a GET `gh api`, a GraphQL
  query) that another session or pass made with the same arguments in the same folder within
  `read_cache_seconds` (default 60) is answered from the cache, without a call, when its caller asks for that
  (`cache=True`: reads for lists and views, never one a decision rests on); any write through the pace (a
  comment, an edit, a merge) empties the cache, and a priority call (a merge) always asks GitHub;
- answers that do not change with the work (`repo view`: the name, the default branch, the merge methods) are
  kept for `stable_cache_seconds` (default one hour), for every caller that takes the cache, a merge included;
  a write to the repository's own settings (`repo edit`, a PATCH of `repos/OWNER/NAME`, through the pace or typed
  in a shell) drops them; a read that asks for the visibility is never kept that long (it gates what is shown);
- a record of every call (`gh-calls.jsonl` under the Gnomonkit home, rotated at a few MB): when, which command
  made it (`dispatch.py poll`, `gnomonkit.py work list`), the pass that started it (GNOMONKIT_GH_CALLER) and the
  session role, the gh command words, the API family, and how it ended (ok, cached, unchanged, secondary, primary,
  refused, failed). `unchanged` is a conditional REST read GitHub answered 304 Not Modified: it reached GitHub but
  spent no budget. `gnomonkit github usage` sums it up.

Every write through the pace also notes the repository it went to (`gh-cache/writes.json`), so a reader that
keeps its own copy for minutes (core's repository snapshot) knows when this machine changed that repository since.

A priority call (a merge) waits up to `priority_max_wait` instead, and while it waits it holds a short-lived
mark in the shared state: a routine call that sees a live mark takes a token only when one is left over for
each waiting priority call, so polling sessions cannot keep taking the token a merge is waiting for. Every call
still takes its token from the same bucket, so a priority call never raises the total rate.

Settings: GNOMONKIT_GH_PACE=off turns it off; GNOMONKIT_GH_PACE_PER_MINUTE (default 30),
GNOMONKIT_GH_PACE_BURST (default 10) from the environment; the longest wait in seconds from
GNOMONKIT_GH_PACE_MAX_WAIT, else `[github] pace_max_wait` in the personal profile (default 90), and for a
priority call GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT, else `[github] pace_priority_max_wait` (default 600, longer
than the longest cool-down); the read cache's lifetime from GNOMONKIT_GH_CACHE_SECONDS, else `[github]
read_cache_seconds` (0 turns the cache off). Fails open: a state file that cannot be read or written means the call is made
unpaced, and a profile that cannot be read gives the defaults. Standard library only; the interjector carries a
byte-identical copy (a test keeps them identical), so this module imports nothing of its own.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import subprocess
import sys
import time

DEFAULTS = {"per_minute": 30.0, "burst": 10.0, "max_wait": 90.0, "priority_max_wait": 600.0,
            "read_cache_seconds": 60.0, "stable_cache_seconds": 3600.0, "list_cache_seconds": 300.0}
LOG_MAX_BYTES = 4_000_000      # the call record rolls over to gh-calls.jsonl.1 past this
CACHE_MAX_BYTES = 2_000_000    # a read answer longer than this is not cached
CACHE_MAX_FILES = 400          # past this many cached answers, the expired ones are swept on the next write
PRIORITY_MARK_S = 5.0          # how long a priority call's mark outlives the wait it announced
REFUSAL_MARGIN_S = 30          # added to the wait a refusal names, so the setting it gives is enough
RERUN_WORDS = 3                # how many leading words of the command a refusal repeats
HOLD_STEP_S = 1.0              # how often a routine call held back by a waiting merge looks again
ATTEMPTS = 3
BACKOFF_BASE_S = 15.0
BACKOFF_MAX_S = 300.0
# The furthest ahead a real mark can expire: the longest cool-down with its jitter, or one token at the slowest
# pace (one a minute), plus the mark's own margin. A mark further ahead is stale and dropped.
MARK_MAX_S = BACKOFF_MAX_S * 1.2 + 60.0 + PRIORITY_MARK_S
LOCK_STALE_S = 10.0
LOCK_WAIT_S = 3.0
PREFIX = "gnomonkit: "

# What gh prints when GitHub refuses a call for its rate: the secondary (burst) limit, the primary (hourly)
# limit once spent, abuse detection, and HTTP 429.
_LIMITED = re.compile(r"secondary rate limit|rate limit (?:already )?exceeded|API rate limit|abuse detection|"
                      r"HTTP 429|too many requests|was submitted too quickly", re.I)


_SECONDARY = re.compile(r"secondary rate limit|abuse detection|HTTP 429|too many requests|was submitted too quickly",
                        re.I)


def rate_limited(text) -> bool:
    """Whether gh's output says GitHub refused the call for its rate."""
    return bool(_LIMITED.search(str(text or "")))


def limit_kind(text) -> str | None:
    """Which refusal gh's output shows: "secondary" (a burst limit, or a 429), "primary" (an hourly budget spent),
    or None when it is not a rate refusal at all."""
    text = str(text or "")
    if not rate_limited(text):
        return None
    return "secondary" if _SECONDARY.search(text) else "primary"


# ---- what a call is ----------------------------------------------------------------------------------------
# gh's own commands for pull requests, issues, repositories, labels and projects ask GitHub's GraphQL API;
# these ask its REST API. `gh api PATH` is REST, `gh api graphql` is GraphQL, `gh api rate_limit` is free.
_REST_TOP = {"run", "workflow", "release", "secret", "variable", "cache", "gist", "ruleset", "attestation",
             "ssh-key", "gpg-key", "codespace"}
_READ_SUBS = {"pr": {"list", "view", "checks", "diff", "status"}, "issue": {"list", "view", "status"},
              "repo": {"view", "list"}, "label": {"list"}, "run": {"list", "view"}, "release": {"list", "view"},
              "workflow": {"list", "view"}, "search": None}       # None: every subcommand reads
_UNCACHEABLE = {"--watch", "--web", "-w", "--interval", "-i", "--include", "--log", "--log-failed"}
_FIELD_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input"}
_METHOD_FLAGS = {"-X", "--method"}
_API_FLAGS_WITH_VALUE = _FIELD_FLAGS | _METHOD_FLAGS | {"-H", "--header", "-q", "--jq", "-t", "--template",
                                                        "--hostname", "--cache", "-p", "--preview"}


def _words(cmd) -> list:
    return [str(c) for c in list(cmd or [])[1:]]


def _api_path(args: list) -> str | None:
    """The PATH of `gh api PATH ...`: the first word after `api` that is not a flag or a flag's value."""
    skip = False
    for a in args[1:]:
        if skip:
            skip = False
            continue
        if a in _API_FLAGS_WITH_VALUE:
            skip = True
            continue
        if a.startswith("-"):
            continue
        return a
    return None


def _api_method(args: list) -> str:
    for i, a in enumerate(args):
        if a in _METHOD_FLAGS and i + 1 < len(args):
            return args[i + 1].upper()
        for f in ("--method=", "-X"):
            if a.startswith(f) and len(a) > len(f):
                return a[len(f):].lstrip("=").upper()
    return "POST" if any(a in _FIELD_FLAGS or a.split("=", 1)[0] in _FIELD_FLAGS for a in args) else "GET"


def family(cmd) -> str:
    """Which of GitHub's budgets a gh command line spends: "graphql", "rest", "search" or "free"."""
    args = _words(cmd)
    top = next((a for a in args if not a.startswith("-")), "")
    if top == "api":
        path = (_api_path(args) or "").lstrip("/")
        if path == "graphql":
            return "graphql"
        if path.split("?", 1)[0] == "rate_limit":
            return "free"
        return "search" if path.startswith("search/") else "rest"
    if top == "search":
        return "search"
    if top in ("auth", "config", "alias", "extension", "help", "version", "completion", ""):
        return "free"
    return "rest" if top in _REST_TOP else "graphql"


def is_read(cmd) -> bool:
    """Whether the command only reads from GitHub. A `gh api` call is a read when it is a GET, or a GraphQL query
    with no mutation in it; a gh command when its subcommand is one that lists or shows."""
    args = _words(cmd)
    pos = [a for a in args if not a.startswith("-")]
    if not pos:
        return False
    if pos[0] == "api":
        if (_api_path(args) or "").lstrip("/") == "graphql":
            # A read only when the query is written inline and holds no mutation: a query from a file (`@`) or
            # `--input` cannot be seen, so it counts as a write.
            if any(a in ("--input",) or a.startswith("--input=") for a in args):
                return False
            fields = [a for a in args if "=" in a]
            if any(a.split("=", 1)[1].startswith("@") for a in fields):
                return False
            return any(a.split("=", 1)[0] == "query" for a in fields) and not any("mutation" in a for a in args)
        return _api_method(args) == "GET"
    subs = _READ_SUBS.get(pos[0], ())
    return subs is None or (len(pos) > 1 and pos[1] in subs)


def describe(cmd) -> str:
    """The gh command in a few words for the record: `pr view`, `api GET repos/o/r/pulls`. A `gh api` path keeps
    no query string; other commands keep only their first two words, never a title or a body."""
    args = _words(cmd)
    pos = [a for a in args if not a.startswith("-")]
    if pos and pos[0] == "api":
        path = (_api_path(args) or "").split("?", 1)[0].lstrip("/")
        return "api %s %s" % ("GRAPHQL" if path == "graphql" else _api_method(args), path)
    return " ".join(pos[:2])


_REPO_FLAGS = ("--repo", "-R")
_REPO_RE = re.compile(r"^(?:https?://[^/]+/)?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_REPO_SETTINGS_SUBS = {"edit", "rename", "archive", "unarchive", "delete", "set-default"}
_PRIVACY_FIELDS = ("visibility", "isPrivate")


def repo_of(cmd, env=None) -> str | None:
    """The repository a gh command line is pointed at, lower case `owner/name`: its --repo/-R value, the
    `repos/OWNER/NAME/...` path of a `gh api` call, a `repo view|edit OWNER/NAME` argument, else GH_REPO. None when
    the command does not say (it then acts on its folder's repository)."""
    args = _words(cmd)
    for i, a in enumerate(args):
        val = None
        if a in _REPO_FLAGS and i + 1 < len(args):
            val = args[i + 1]
        elif a.startswith("--repo="):
            val = a[len("--repo="):]
        if val:
            m = _REPO_RE.match(val.strip())
            return m.group(1).lower() if m else None
    pos = [a for a in args if not a.startswith("-")]
    if pos and pos[0] == "api":
        parts = (_api_path(args) or "").split("?", 1)[0].lstrip("/").split("/")
        if len(parts) >= 3 and parts[0] == "repos" and parts[1] and parts[2]:
            return ("%s/%s" % (parts[1], parts[2])).lower()
        return None
    if len(pos) >= 3 and pos[0] == "repo" and pos[1] in ({"view"} | _REPO_SETTINGS_SUBS):
        m = _REPO_RE.match(pos[2])
        if m:
            return m.group(1).lower()
    raw = ((env or os.environ).get("GH_REPO") or "").strip()
    m = _REPO_RE.match(raw) if raw else None
    return m.group(1).lower() if m else None


def is_stable(cmd) -> bool:
    """A read whose answer does not change with the work: `repo view` (name, visibility, default branch, merge
    methods). Kept for `stable_cache_seconds`; a write to the repository's settings drops it. A read that asks for
    the visibility is not one: a privacy gate rests on it, so it takes the ordinary read cache."""
    args = _words(cmd)
    pos = [a for a in args if not a.startswith("-")]
    return pos[:2] == ["repo", "view"] and not any(f in a for a in args for f in _PRIVACY_FIELDS)


def touches_settings(cmd) -> bool:
    """A write that can change what a stable read answered: `repo edit/rename/...`, or a `gh api` write to the
    repository itself (`repos/OWNER/NAME`, nothing after it)."""
    args = _words(cmd)
    pos = [a for a in args if not a.startswith("-")]
    if len(pos) >= 2 and pos[0] == "repo" and pos[1] in _REPO_SETTINGS_SUBS:
        return True
    if pos and pos[0] == "api" and _api_method(args) != "GET":
        parts = [p for p in (_api_path(args) or "").split("?", 1)[0].strip("/").split("/") if p]
        return len(parts) == 3 and parts[0] == "repos"
    return False


def not_modified(r) -> bool:
    """gh's answer to a conditional request GitHub answered 304 Not Modified (gh exits 1 and says `HTTP 304`)."""
    if getattr(r, "returncode", 0) == 0:
        return False
    text = "%s\n%s" % (getattr(r, "stderr", "") or "", getattr(r, "stdout", "") or "")
    return bool(re.search(r"\bHTTP 304\b|^HTTP/[\d.]+ 304\b", text, re.M))


# ---- the call record ----------------------------------------------------------------------------------------
def log_path() -> str:
    return os.path.join(home(), "gh-calls.jsonl")


def record(cmd, outcome: str, ms: float = 0.0, waited: float = 0.0, key: str | None = None,
           clock=time.time, watch: bool = False) -> None:
    """Append one line about a call to the record (not with the pace off). Never raises: the record is for
    counting, not for the call."""
    try:
        if os.environ.get("GNOMONKIT_GH_PACE", "").strip().lower() in ("off", "0", "false", "no"):
            return
        entry = {"t": round(clock(), 3), "by": rerun_command() or "?",
                 "via": (os.environ.get("GNOMONKIT_GH_CALLER") or "").strip()[:40] or None,
                 "role": (os.environ.get("GNOMONKIT_DISPATCH_ROLE") or "").strip()[:20] or None,
                 "gh": describe(cmd)[:160], "fam": family(cmd), "read": is_read(cmd), "out": outcome,
                 "ms": int(ms), "wait": round(waited, 1)}
        if key:
            entry["k"] = key[:16]
        if watch:
            entry["watch"] = True
        p = log_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            if os.path.getsize(p) > LOG_MAX_BYTES:
                os.replace(p, p + ".1")
        except OSError:
            pass
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except Exception:  # noqa: BLE001 - the record never stops or slows a call
        pass


def read_log(since: float = 0.0) -> list:
    """The record's entries at or after `since` (epoch seconds), oldest first, from the rolled-over file too."""
    out = []
    for p in (log_path() + ".1", log_path()):
        try:
            with open(p, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and float(e.get("t") or 0) >= since:
                        out.append(e)
        except (OSError, ValueError):
            continue
    return out


# ---- the shared read cache ----------------------------------------------------------------------------------
def cache_dir() -> str:
    return os.path.join(home(), "gh-cache")


def cache_key(cmd, kw: dict) -> str | None:
    """The cache key of a read: its arguments, its folder and the repository gh is pointed at. None when the
    call cannot be cached (not a read, a watch or a browser, input on stdin, bytes rather than text)."""
    if not is_read(cmd) or family(cmd) == "free":
        return None
    args = _words(cmd)
    if any(a in _UNCACHEABLE or a.split("=", 1)[0] in _UNCACHEABLE for a in args):
        return None
    if kw.get("input") is not None or not (kw.get("text") or kw.get("encoding") or kw.get("universal_newlines")):
        return None
    env = kw.get("env") or os.environ
    cwd = kw.get("cwd")
    where = os.path.normcase(os.path.abspath(str(cwd))) if cwd else os.path.normcase(os.getcwd())
    import hashlib
    # The login is part of the key: two sessions signed in differently in one folder never share an answer.
    login = hashlib.sha256(("%s|%s" % (env.get("GH_TOKEN") or env.get("GITHUB_TOKEN") or "",
                                       env.get("GH_CONFIG_DIR") or "")).encode("utf-8")).hexdigest()[:12]
    # A read that names its repository answers the same in any folder: the folder is left out of its key, so
    # sessions in different folders share it.
    named = repo_of(cmd, {}) is not None
    raw = json.dumps([None if named else where, args, env.get("GH_REPO") or "", env.get("GH_HOST") or "", login])
    # A stable read's key starts with "s": a write leaves it, and only a write to the repository's settings drops it.
    return ("s" if is_stable(cmd) else "") + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cache_gen() -> str:
    """The cache's generation: a write replaces it, and an answer is good only in the generation it was read in.
    So a read that was on its way while a write went out never lands in the cache, and an answer whose file could
    not be deleted (a reader had it open) is never served."""
    try:
        with open(os.path.join(cache_dir(), "generation"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def stable_gen() -> str:
    """The generation of the stable answers (`repo view`): moved on only by a write to a repository's settings."""
    try:
        with open(os.path.join(cache_dir(), "generation-stable"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _gen_of(key: str) -> str:
    return stable_gen() if key.startswith("s") else cache_gen()


def cache_get(key: str, ttl: float, now: float):
    """The cached answer (returncode, stdout, stderr) for `key` if it is younger than `ttl` and of the current
    generation, else None."""
    if not key or ttl <= 0:
        return None
    try:
        with open(os.path.join(cache_dir(), key + ".json"), encoding="utf-8") as fh:
            d = json.load(fh)
        if 0 <= now - float(d["at"]) < ttl and str(d.get("gen") or "") == _gen_of(key):
            return int(d["rc"]), str(d["out"]), str(d.get("err") or "")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def cache_put(key: str, r, now: float, gen: str, ttl: float) -> None:
    """Keep a read's answer, unless the cache is off (`ttl` 0: nothing is written to disk) or a write went out
    since the read started (the generation moved on)."""
    out = getattr(r, "stdout", "") or ""
    if not key or ttl <= 0 or not isinstance(out, str) or len(out) > CACHE_MAX_BYTES or _gen_of(key) != gen:
        return
    d = cache_dir()
    tmp = None
    try:
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "%s.%d.tmp" % (key, os.getpid()))
        with open_private(tmp) as fh:
            json.dump({"at": now, "gen": gen, "rc": 0, "out": out, "err": getattr(r, "stderr", "") or ""}, fh)
        replace_retry(tmp, os.path.join(d, key + ".json"))
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def open_private(path: str):
    """A new text file for writing that only this user may read (0600 on POSIX; on Windows the mode sets no ACL, and
    the profile folder's own permissions apply): cached answers can hold the text of a private repository's
    issues."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8")


def replace_retry(tmp: str, path: str, tries: int = 5, sleep=time.sleep) -> None:
    """os.replace, tried again a few times when Windows refuses it because a reader has the file open. Raises the
    last OSError."""
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            sleep(0.02 * (i + 1))


def cache_clear(stable: bool = False) -> None:
    """A write went out: every cached read may be out of date. A new generation makes all of them unusable at once
    (the files are then deleted as far as they can be). The stable answers (`repo view`) stay, unless `stable`: the
    write went to a repository's settings."""
    d = cache_dir()
    for name in ("generation",) + (("generation-stable",) if stable else ()):
        tmp = os.path.join(d, "%s.%d.tmp" % (name, os.getpid()))
        try:
            os.makedirs(d, exist_ok=True)   # even with nothing cached yet: a read on its way must not land after this
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("%d-%08x" % (time.time_ns(), random.getrandbits(32)))
            os.replace(tmp, os.path.join(d, name))
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        if n.endswith(".json") and n != "writes.json" and (stable or not n.startswith("s")):
            try:
                os.unlink(os.path.join(d, n))
            except OSError:
                pass


def writes_path() -> str:
    return os.path.join(cache_dir(), "writes.json")


def note_write(cmd, env=None, now: float | None = None) -> None:
    """Record that a write went to the command's repository (or, when it does not say, to some repository: "*"),
    so a reader holding its own copy of that repository knows it changed. Never raises."""
    now = time.time() if now is None else now
    repo = repo_of(cmd, env) or "*"
    p = writes_path()
    tmp = "%s.%d.tmp" % (p, os.getpid())
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with _Lock(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    data = json.load(fh)
                data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                data = {}
            data = {k: v for k, v in data.items() if now - _num(v) < 86400}
            data[repo] = now
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, p)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def written_since(repo: str | None, since: float) -> bool:
    """Whether a write through the pace went to `repo` (or to a repository it could not name) at or after `since`.
    True when the record exists but cannot be read (when unsure, read again)."""
    try:
        with open(writes_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True
    keys = ["*"] + ([str(repo).lower()] if repo else [])
    return any(_num(data.get(k)) >= since for k in keys)


def _cache_sweep(ttl: float, now: float, rand=random.random) -> None:
    """Keep the folder small: past CACHE_MAX_FILES answers, and now and then in any case, the expired ones go."""
    try:
        names = os.listdir(cache_dir())
        if len(names) <= CACHE_MAX_FILES and rand() > 0.05:
            return
        for n in names:
            if not n.endswith(".json") or n == "writes.json" or n.startswith("s"):
                continue
            p = os.path.join(cache_dir(), n)
            if now - os.path.getmtime(p) > max(ttl, 60.0):
                os.unlink(p)
    except OSError:
        pass


# ---- a spent hourly budget ----------------------------------------------------------------------------------
_RESOURCE_FAMILY = {"core": "rest", "graphql": "graphql", "search": "search"}


def _probe_limits(cmd, kw: dict):
    """GitHub's own counters, from `gh api rate_limit` (which does not count against any budget): the parsed
    `resources` table, or None when it cannot be read."""
    try:
        r = subprocess.run([str(cmd[0]), "api", "rate_limit"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=20, env=kw.get("env"),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(r.stdout) if r.returncode == 0 else None
        res = data.get("resources") if isinstance(data, dict) else None
        return res if isinstance(res, dict) else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def mark_spent(resources, now: float) -> dict:
    """Record each budget GitHub says is used up (remaining 0) with its reset time, in the shared state; returns
    {family: reset}. An empty result means GitHub shows no spent budget (then it was a burst limit after all)."""
    spent = {}
    for name, fam in _RESOURCE_FAMILY.items():
        v = (resources or {}).get(name)
        try:
            if isinstance(v, dict) and int(v.get("remaining")) <= 0 and now < float(v.get("reset")) <= now + 3700:
                spent[fam] = float(v["reset"])
        except (TypeError, ValueError):
            continue
    if spent:
        with _Lock():
            s = _load()
            old = s.get("spent") if isinstance(s.get("spent"), dict) else {}
            s["spent"] = dict({k: v for k, v in old.items() if _num(v) > now}, **spent)
            _save(s)
    return spent


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def spent_until(fam: str, now: float) -> float | None:
    """When this family's spent hourly budget resets, if it is spent now (at most an hour and a bit ahead: a
    later time is a bad write and is ignored)."""
    s = _load()
    v = _num((s.get("spent") or {}).get(fam) if isinstance(s.get("spent"), dict) else None)
    return v if now < v <= now + 3700 else None


_FAMILY_WORDS = {"graphql": "GraphQL", "rest": "REST", "search": "search"}


def spent_refusal(fam: str, until: float, now: float) -> str:
    when = time.strftime("%H:%M UTC", time.gmtime(until))
    mins = max(1, int((until - now) / 60) + 1)
    other = ", ".join(w for f, w in _FAMILY_WORDS.items() if f != fam)
    return (PREFIX + "GitHub's hourly %s API rate limit for this login is used up until %s (in about %d min), so this "
            "call was not made. %s calls still go. Do other work and try it once after %s; do not retry it in a "
            "loop." % (_FAMILY_WORDS.get(fam, fam), when, mins, other[0].upper() + other[1:], when))


def _env_float(name: str, default: float, least: float) -> float:
    try:
        v = float(os.environ.get(name, "").strip())
    except ValueError:
        return default
    return v if v >= least else default


def profile_path() -> str:
    """The personal profile, found in the order core's reader uses (gk_prefs.profile_path): the plugin option;
    the option as the profile hook recorded it in the onboarding record; GNOMONKIT_PERSONAL_PROFILE; then
    <home>/personal.toml."""
    p = (os.environ.get("CLAUDE_PLUGIN_OPTION_PERSONAL_PROFILE") or "").strip()
    if p:
        return os.path.expanduser(p)
    try:
        with open(os.path.join(home(), "onboarding.json"), encoding="utf-8") as fh:
            rec = json.load(fh)
        rec = rec.get("profile_option") if isinstance(rec, dict) else None
        if isinstance(rec, str) and rec.strip():
            return os.path.expanduser(rec.strip())
    except (OSError, ValueError):
        pass
    p = (os.environ.get("GNOMONKIT_PERSONAL_PROFILE") or "").strip()
    return os.path.expanduser(p) if p else os.path.join(home(), "personal.toml")


def _profile_github() -> dict:
    """The profile's [github] table; {} when there is none or the file cannot be read (fail to the defaults)."""
    try:
        import tomllib
        with open(profile_path(), "rb") as fh:
            t = tomllib.load(fh).get("github")
        return t if isinstance(t, dict) else {}
    except Exception:  # noqa: BLE001 - no tomllib, no file, a broken file: the defaults stand
        return {}


def _wait_setting(env_name: str, key: str, prof) -> float:
    """A longest wait: the environment, else the profile's [github] value, else the default."""
    raw = os.environ.get(env_name, "").strip()
    if raw:
        try:
            v = float(raw)
            if v >= 0:
                return v
        except ValueError:
            pass
    v = prof().get(key)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
        return float(v)
    return DEFAULTS[key.replace("pace_", "")]


def settings() -> dict:
    cache = []

    def prof():                                    # read the profile at most once, and only when needed
        if not cache:
            cache.append(_profile_github())
        return cache[0]
    return {"on": os.environ.get("GNOMONKIT_GH_PACE", "").strip().lower() not in ("off", "0", "false", "no"),
            "per_minute": _env_float("GNOMONKIT_GH_PACE_PER_MINUTE", DEFAULTS["per_minute"], 1.0),
            "burst": _env_float("GNOMONKIT_GH_PACE_BURST", DEFAULTS["burst"], 1.0),
            "max_wait": _wait_setting("GNOMONKIT_GH_PACE_MAX_WAIT", "pace_max_wait", prof),
            "priority_max_wait": _wait_setting("GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT", "pace_priority_max_wait",
                                               prof),
            "read_cache_seconds": _wait_setting("GNOMONKIT_GH_CACHE_SECONDS", "read_cache_seconds", prof),
            "stable_cache_seconds": _wait_setting("GNOMONKIT_GH_STABLE_CACHE_SECONDS", "stable_cache_seconds", prof),
            "list_cache_seconds": _wait_setting("GNOMONKIT_GH_LIST_CACHE_SECONDS", "list_cache_seconds", prof)}


def home() -> str:
    return os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")


def state_path() -> str:
    return os.path.join(home(), "gh-pace.json")


class _Lock:
    """A lock file next to the state (O_EXCL), or next to `path` when one is given; a lock older than LOCK_STALE_S
    is a crashed holder's and is taken over. Gives up after LOCK_WAIT_S: then the caller goes on unlocked (fail
    open)."""

    def __init__(self, path: str | None = None):
        self.path = str(path or state_path()) + ".lock"
        self.held = False

    def __enter__(self):
        end = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                self.held = True
                return self
            except FileExistsError:
                if self._stale():
                    continue
            except PermissionError:
                # On Windows this is the last holder's delete still pending: held, so wait. Elsewhere it means
                # the folder cannot be written, and waiting would only slow every call: go on unlocked.
                if os.name != "nt":
                    return self
                if self._stale():
                    continue
            except OSError:
                return self
            if time.monotonic() >= end:
                return self
            time.sleep(0.02)

    def _stale(self) -> bool:
        """True when a crashed holder's lock (older than LOCK_STALE_S) was removed, so the next try may take it."""
        try:
            if time.time() - os.path.getmtime(self.path) > LOCK_STALE_S:
                os.unlink(self.path)
                return True
        except OSError:
            pass
        return False

    def __exit__(self, *exc):
        if self.held:
            try:
                os.unlink(self.path)
            except OSError:
                pass


def _load() -> dict:
    try:
        with open(state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    p = state_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, p)
    except OSError:
        try:
            os.unlink(tmp)
        except (OSError, NameError):
            pass


def _marks(s: dict, now: float) -> dict:
    """The live priority marks in the state {id: expires}; expired and malformed ones are dropped, and so is one
    that expires further ahead than any real wait could announce (a bad write, the clock set back), so a stale
    mark always lapses."""
    out = {}
    raw = s.get("prio")
    for k, v in (raw.items() if isinstance(raw, dict) else ()):
        try:
            if now < float(v) <= now + MARK_MAX_S:
                out[str(k)] = float(v)
        except (TypeError, ValueError):
            pass
    return out


def take(now: float, cfg: dict | None = None, priority: bool = False, me: str | None = None) -> tuple:
    """(seconds to wait, why) before this call may go: (0, None) when a token was taken. Updates the shared
    state under the lock. A priority call (`me` names it) that must wait leaves a mark that lasts the wait
    plus PRIORITY_MARK_S; a routine call takes a token only when one is left for every other live mark."""
    cfg = cfg or settings()
    rate, burst = cfg["per_minute"] / 60.0, cfg["burst"]
    with _Lock():
        s = _load()
        marks = _marks(s, now)
        marks.pop(me, None)
        cool = float(s.get("cool_until") or 0)
        if cool > now:
            if priority and me:
                s["prio"] = dict(marks, **{me: cool + PRIORITY_MARK_S})
                _save(s)
            return cool - now, "GitHub rate-limited a recent call; every session waits out the cool-down"
        at = float(s.get("at") or now)
        tokens = min(burst, float(s.get("tokens", burst)) + max(0.0, now - at) * rate)
        # A routine call leaves a token for each waiting priority call, as many as the bucket can hold beside its
        # own. Marks beyond that (always, at burst 1) hold routine calls back by time instead: the call looks again
        # every HOLD_STEP_S until those priority calls have taken their tokens or their marks have lapsed, so it
        # never waits for tokens the bucket cannot hold, and a merge that died holds it at most until its mark ends.
        reserve = 0 if priority else min(len(marks), max(0, int(burst) - 1))
        held = not priority and len(marks) > reserve
        if tokens >= 1.0 + reserve and not held:
            s.update(tokens=tokens - 1.0, at=now, prio=marks)
            _save(s)
            return 0.0, None
        need = max(0.0, (1.0 + reserve - tokens) / rate)
        if held:
            need = max(need, min(HOLD_STEP_S, min(marks.values()) - now))
        if priority and me:
            marks[me] = now + need + PRIORITY_MARK_S
        s.update(tokens=tokens, at=now, prio=marks)
        _save(s)
        if held or (reserve and tokens >= 1.0):
            return need, "a merge from another session is waiting for its turn and goes first"
        return need, "GitHub calls from every session on this machine are paced"


def locked(path) -> "_Lock":
    """A lock for a read-modify-write of `path` (a small shared JSON file), so two processes writing at once do
    not drop each other's entries: `with locked(p): read, change, replace`."""
    return _Lock(str(path))


def release(me: str | None) -> None:
    """A priority call gave up: its mark goes, so routine calls stop yielding to it."""
    if not me:
        return
    with _Lock():
        s = _load()
        marks = s.get("prio")
        if isinstance(marks, dict) and me in marks:
            del marks[me]
            _save(s)


def strike(now: float, rand=random.random, sent: float | None = None) -> float:
    """Record a rate-limited call: the shared cool-down grows with each strike, with jitter. Returns it. A call
    `sent` before the current cool-down began was already on its way when another call struck: it waits the
    cool-down out but does not grow it, so many sessions refused at once count as one strike."""
    with _Lock():
        s = _load()
        if sent is not None and float(s.get("limited_at") or 0) >= sent and float(s.get("cool_until") or 0) > now:
            return float(s["cool_until"]) - now
        n = int(s.get("strikes") or 0)
        wait = min(BACKOFF_MAX_S, BACKOFF_BASE_S * (2 ** n)) * (0.8 + 0.4 * rand())
        s.update(strikes=n + 1, cool_until=max(float(s.get("cool_until") or 0), now + wait), limited_at=now)
        _save(s)
        return wait


def clear() -> None:
    """A call went through: the strikes start over (written only when there were any)."""
    with _Lock():
        s = _load()
        if s.get("strikes"):
            s["strikes"] = 0
            _save(s)


_RERUN_WORD = re.compile(r"[a-z][a-z-]{0,30}|\d{1,10}")


def rerun_command(argv=None) -> str | None:
    """Which command this was, to name it in a refusal (`dispatch.py merge 9`): the script's file name, no folder
    and no interpreter, then up to RERUN_WORDS words that read as subcommands or numbers, stopping at the first
    other word, so free text such as a `--body` or a title is never echoed; `...` marks the rest. A hint to
    recognise the command by, not a line to paste. None when it cannot be told (`python -c`)."""
    argv = [str(a) for a in (sys.argv if argv is None else argv)]
    if not argv or not argv[0] or argv[0] in ("-c", "-"):
        return None
    words = []
    for a in argv[1:1 + RERUN_WORDS]:
        if not _RERUN_WORD.fullmatch(a):
            break
        words.append(a)
    rest = " ..." if len(argv) > 1 + len(words) else ""
    return " ".join([os.path.basename(argv[0].replace("\\", "/")), *words]) + rest


def refusal(waited: float, need: float, max_wait: float, priority: bool = False, own_limit: bool = False,
            argv=None) -> str:
    """The line a call the pace will not make prints: how long it would have had to wait in all, and the
    command that waits that long (the setting named on the command line, set for that one run)."""
    total = int(math.ceil(waited + need))
    var = "GNOMONKIT_GH_PACE_PRIORITY_MAX_WAIT" if priority else "GNOMONKIT_GH_PACE_MAX_WAIT"
    head = (PREFIX + "GitHub is rate-limiting this machine's calls: this call would have had to wait %d s in all "
            "(%d s more after the %d s it waited), past the most it waits, %d s" % (total, int(math.ceil(need)),
                                                                                   int(waited), int(max_wait)))
    if own_limit:
        return head + " (its own time limit), so it was not made. Try it again later, once; do not retry it in a loop."
    again = "%s=%d" % (var, total + REFUSAL_MARGIN_S)
    cmd = rerun_command(argv)
    how = "To wait that long, set %s for one run of the same command" % again
    how += " (`%s`)" % cmd if cmd else ""
    return head + " (%s), so it was not made. %s; do not retry it in a loop." % (var, how)


def run(cmd: list, runner=None, clock=time.time, sleep=time.sleep, say=None, attempts: int = ATTEMPTS,
        max_wait: float | None = None, priority: bool = False, cache: bool = False, ttl: float | None = None, **kw):
    """Run `cmd` (a gh command line) through the pace: wait for a token, run it, and on a rate-limit answer set
    the shared cool-down and try again, at most `attempts` times. Returns what `runner` returns, or a
    CompletedProcess with returncode 1 and the reason on stderr when the wait would pass the longest wait:
    `max_wait` when the caller gives one (its own time limit), else the setting, the priority one for a
    `priority` call (a merge), which routine calls yield to while it waits. Exceptions from `runner` (a timeout,
    gh missing) pass through untouched.

    `cache`: the caller accepts a read answered from the shared cache. Only reads that feed a list or a view ask
    for it; a read that a decision rests on (merge, close, delete a branch, call a session finished) never does,
    so it always asks GitHub. Every successful read still refreshes the cache, so cache-taking readers get the
    freshest answer any session had. `ttl`: how old a cached answer this caller takes, in seconds, in place of
    `read_cache_seconds` (a board or a poll takes minutes). A stable read (`repo view`) takes
    `stable_cache_seconds` instead, and a priority call may take it too: its answer does not change with the work."""
    runner = runner or subprocess.run              # looked up now, so a patched subprocess.run is the one used
    cfg = settings()
    if not cfg["on"]:
        return runner(cmd, **kw)
    own = max_wait is not None
    limit = max_wait if own else cfg["priority_max_wait" if priority else "max_wait"]
    me = "%d-%08x" % (os.getpid(), random.getrandbits(32)) if priority else None
    say = say or (lambda line: print(line, file=sys.stderr, flush=True))
    fam = family(cmd)
    key = None
    stable = False
    try:
        key = cache_key(cmd, kw)
        stable = bool(key) and key.startswith("s")
        # read_cache_seconds 0 turns the shared cache off, whatever lifetime a caller asks for.
        life = cfg["stable_cache_seconds"] if stable else (0.0 if cfg["read_cache_seconds"] <= 0 else
                                                            cfg["read_cache_seconds"] if ttl is None else
                                                            max(0.0, float(ttl)))
        hit = None if (priority and not stable) or not cache or key is None else cache_get(key, life, clock())
    except Exception:  # noqa: BLE001 - a broken cache means a real call
        hit = None
    if hit is not None:
        record(cmd, "cached", key=key, clock=clock)
        return subprocess.CompletedProcess(cmd, hit[0], hit[1], hit[2])
    waited, told, r = 0.0, False, None
    until = spent_until(fam, clock()) if fam != "free" else None
    if until is not None:
        need = until - clock()
        if waited + need > limit:
            record(cmd, "refused", waited=waited, key=key, clock=clock)
            return subprocess.CompletedProcess(cmd, 1, "", spent_refusal(fam, until, clock()))
        say(PREFIX + "GitHub's hourly %s budget for this login resets in %d s; waiting before `gh %s`."
            % (_FAMILY_WORDS.get(fam, fam), max(1, int(need + 0.999)), " ".join(str(c) for c in cmd[1:3])))
        sleep(need + 0.05)
        waited += need + 0.05
        told = True
    for attempt in range(max(1, attempts)):
        while True:
            try:
                need, why = take(clock(), cfg, priority=priority, me=me)
            except Exception:  # noqa: BLE001 - the pace never stops a call it cannot keep
                need, why = 0.0, None
            if need <= 0:
                break
            if waited + need > limit:
                try:
                    release(me)
                except Exception:  # noqa: BLE001
                    pass
                record(cmd, "refused", waited=waited, key=key, clock=clock)
                if r is not None:
                    return r                       # the last real answer says more than the refusal would
                return subprocess.CompletedProcess(cmd, 1, "", refusal(waited, need, limit, priority, own))
            if not told:
                say(PREFIX + "%s; waiting %d s before `gh %s`." % (why, max(1, int(need + 0.999)),
                                                                     " ".join(str(c) for c in cmd[1:3])))
                told = True
            step = need + 0.05
            sleep(step)
            waited += step
        sent = clock()
        gen = _gen_of(key) if key is not None else ""
        t0 = time.monotonic()
        r = runner(cmd, **kw)
        ms = (time.monotonic() - t0) * 1000.0
        text = "%s\n%s" % (getattr(r, "stderr", "") or "", getattr(r, "stdout", "") or "")
        kind = limit_kind(text) if getattr(r, "returncode", 0) != 0 else None
        if kind == "primary" and fam != "free":
            # An hourly budget spent: retrying cannot help until it resets. Ask GitHub which budget and when (the
            # read is free); with an answer, every session's calls of that kind wait for the reset and the rest go.
            try:
                gone = mark_spent(_probe_limits(cmd, kw), clock())
            except Exception:  # noqa: BLE001
                gone = {}
            if gone:
                record(cmd, "primary", ms=ms, waited=waited, key=key, clock=clock)
                return r
            kind = "secondary"                     # GitHub shows nothing spent: treat it as a burst limit
        if kind:
            record(cmd, kind, ms=ms, waited=waited, key=key, clock=clock)
            try:
                strike(clock(), sent=sent)
            except Exception:  # noqa: BLE001
                pass
            continue
        if fam != "free" and not_modified(r):
            # A conditional read GitHub answered 304: nothing changed, and it cost no budget. Not a failure.
            try:
                clear()
            except Exception:  # noqa: BLE001
                pass
            record(cmd, "unchanged", ms=ms, waited=waited, key=key, clock=clock)
            return r
        ok = getattr(r, "returncode", 1) == 0
        if ok:
            try:
                clear()
            except Exception:  # noqa: BLE001
                pass
        try:
            if key is not None:
                if ok:
                    # Kept as long as the longest-lived reader takes it; each reader still asks for its own age.
                    cache_put(key, r, clock(), gen, cfg["stable_cache_seconds"] if stable else
                              0.0 if cfg["read_cache_seconds"] <= 0 else
                              max(cfg["read_cache_seconds"], cfg["list_cache_seconds"]))
                    _cache_sweep(max(cfg["read_cache_seconds"], cfg["list_cache_seconds"]), clock())
            elif not is_read(cmd):
                # A write (or an unknown command): cached reads may be stale, and a reader keeping its own copy of
                # the repository is told it changed.
                cache_clear(stable=touches_settings(cmd))
                note_write(cmd, kw.get("env"))
        except Exception:  # noqa: BLE001
            pass
        record(cmd, "ok" if ok else "failed", ms=ms, waited=waited, key=key, clock=clock)
        return r
    return r
