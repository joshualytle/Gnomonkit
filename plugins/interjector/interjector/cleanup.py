"""Session-lifecycle cleanup: what session-dispatch's `close` and `sweep` do with what a sub leaves behind.

Every leftover gets one class:

  safe      acted on (`close`, `sweep --apply`, and a sub settling when dispatch.cleanup is `safe`):
              - the sub itself, stopped with `claude stop` (never deleted) once it has settled;
              - a worktree labelled for it that is clean and whose commits are all on the target branch
                (`git cherry <target> <head>` lists none with "+"), moved to the holding area, so it can be
                put back, then `git worktree prune`;
              - that worktree's local branch (`git branch -D`, only after the same check), and its remote
                branch when the sub's pull request merged;
              - scratch folders whose .gnomonkit-made.json names the sub, once it settled, and expired
                scratch folders nobody live owns (to holding);
              - the interjector's own state for the sub ($GNOMONKIT_HOME/interjector/<session id>).
  handoff   unfinished, so kept and handed to the project's primary: a dirty or unmerged worktree, an
              open pull request, a sub that stopped before it reported done. The handoff is a short brief
              in $GNOMONKIT_HOME/dispatch/handoffs/, delivered as an interjector note to a running primary
              (after the `message` grant), else recorded as pending and shown to the project's next session
              at SessionStart. Each item is handed over once (dispatch/handoffs.json).
  review    kept and listed for the user: anything of a primary, an interactive session, a busy session or
              one waiting on the user; an unlabelled worktree or one labelled for a session dispatch has no
              record of; anything whose state git could not read.

Transcripts are never touched. Every action goes to the dispatch audit log. Standard library only.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import gk_grants as GR  # noqa: E402
import ij_labels as L  # noqa: E402
import ij_naming as N  # noqa: E402
import ij_store as S  # noqa: E402
from interjector import roles as R  # noqa: E402

SAFE, HANDOFF, REVIEW, HANDED = "safe", "handoff", "review", "handed"
CLASSES = (SAFE, HANDOFF, HANDED, REVIEW)
GIT_TIMEOUT_S = 60
FETCH_TIMEOUT_S = 60
MARKER = ".gnomonkit-made.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NUDGE_EVERY_S = 86400


# ---- files under $GNOMONKIT_HOME/dispatch ------------------------------------------------------
def dispatch_dir() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch"


def ledger_path() -> Path:
    return dispatch_dir() / "handoffs.json"


def leftovers_path() -> Path:
    return dispatch_dir() / "leftovers.json"


def nudge_path() -> Path:
    return dispatch_dir() / "nudge.json"


def _read_json(path: Path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def _write_json(path: Path, data) -> bool:
    try:
        GR._private_dir(str(path.parent))
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def mode() -> str:
    """dispatch.cleanup: off (report only, the default), safe, or ask."""
    return R.setting("cleanup")


# ---- git ---------------------------------------------------------------------------------------
def git(cwd, *args, timeout: float = GIT_TIMEOUT_S) -> tuple:
    """(returncode, stdout, stderr); (1, "", why) when git can't run."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return 1, "", e.__class__.__name__
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def dirty(path) -> int | None:
    """How many uncommitted or untracked paths a worktree has; None when git can't say."""
    rc, out, _ = git(path, "status", "--porcelain")
    return len([x for x in out.splitlines() if x.strip()]) if rc == 0 else None


def unmerged(repo, target: str, head: str) -> int | None:
    """Commits of `head` with no equivalent on `target` (git cherry's "+" lines); None when git can't say."""
    rc, out, _ = git(repo, "cherry", target, head)
    return len([x for x in out.splitlines() if x.startswith("+")]) if rc == 0 else None


def _ref_exists(repo, ref: str) -> bool:
    return git(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}")[0] == 0


def upstream(repo, branch: str) -> tuple | None:
    """(remote, branch name there) of a local branch's upstream, or None."""
    rc, out, _ = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", branch + "@{upstream}")
    if rc != 0 or "/" not in out:
        return None
    remotes = git(repo, "remote")[1].split()
    for r in sorted(remotes, key=len, reverse=True):
        if out.startswith(r + "/"):
            return r, out[len(r) + 1:]
    return None


# ---- where things are --------------------------------------------------------------------------
def scratch_root() -> str:
    """The same folder make_scratch.py uses: the core option, GNOMONKIT_SCRATCH_ROOT, the profile's
    paths.scratch_root, else $GNOMONKIT_HOME/scratch."""
    raw = (os.environ.get("CLAUDE_PLUGIN_OPTION_SCRATCH_ROOT") or os.environ.get("GNOMONKIT_SCRATCH_ROOT")
           or N.profile_table("paths").get("scratch_root") or "")
    raw = raw if isinstance(raw, str) else ""
    return os.path.expanduser(raw.strip()) if raw.strip() else os.path.join(GR.gnomonkit_home(), "scratch")


def worktree_roots() -> list:
    """Folders swept for worktrees: dispatch.worktrees_root, else the projects root."""
    raw = R.setting("worktrees_root") or os.environ.get("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT") \
        or os.environ.get("GNOMONKIT_PROJECTS_ROOT") or ""
    raw = os.path.expanduser(str(raw).strip())
    return [raw] if raw and os.path.isdir(raw) else []


def _worktree_candidates(root: str) -> list:
    """Linked-worktree folders by the forms folder-placement uses: `<root>/<repo>.worktrees/<name>`,
    `<root>/<repo>/.claude/worktrees/<name>`, and a root that is itself a `.worktrees` folder."""
    pats = [os.path.join(root, "*.worktrees", "*"), os.path.join(root, "*", ".claude", "worktrees", "*"),
            os.path.join(root, "*")]
    out = []
    for pat in pats:
        for p in glob.glob(pat):
            if os.path.isfile(os.path.join(p, ".git")):     # a linked worktree has a .git file, not a folder
                out.append(p)
    return out


RECENT_S = 900      # a transcript or notes written this recently means the session is still at work


def listed_alive(e) -> bool:
    """A listed session counts as running while it has a process (a pid or a status), whatever its state says:
    an idle background session whose turn ended is marked `done` but is still open."""
    if not isinstance(e, dict):
        return False
    if e.get("pid") or e.get("status"):
        return True
    return R._state(e) != "ended"


def _recently_active(ids, cwd: str, states, now: float | None = None) -> bool:
    """The backstop when the session list says a session is gone: its transcript or the interjector's notes
    for it changed in the last RECENT_S seconds."""
    now = time.time() if now is None else now
    paths = list(states)
    for sid in ids:
        try:
            tp = R.transcript_path(sid, cwd or None)
        except Exception:  # noqa: BLE001 - no transcript to go by
            tp = None
        if tp:
            paths.append(Path(tp))
    for path in paths:
        try:
            mt = path.stat().st_mtime
            if path.is_dir():
                mt = max([mt] + [c.stat().st_mtime for c in path.iterdir()])
        except OSError:
            continue
        if now - mt < RECENT_S:
            return True
    return False


class Ctx:
    """One pass: the session list, the roles store, and caches of what git and gh said."""

    def __init__(self, entries=None, store=None, check_pr=None, alive=None, stop=None, fetch: bool = True,
                 by: str = "sweep"):
        self.entries = [e for e in entries or () if isinstance(e, dict)]
        self.store = store if store is not None else R.load()
        self._check_pr = check_pr or R.pr_state
        self.alive = alive or listed_alive
        self.stop_fn = stop                 # (session id, folder) -> error text or None
        self.fetch = fetch
        self.by = by
        self._prs: dict = {}
        self._targets: dict = {}
        self._wts: dict = {}
        self._scratch = None
        self._all = None
        self.ledger = _read_json(ledger_path(), {})
        _NORMS.clear()                      # paths are remembered for one pass only

    def prefetch_prs(self, jobs) -> None:
        """Ask gh about several pull requests at once: (pr, where) pairs not yet known."""
        todo = sorted({j for j in jobs if j[0] and j not in self._prs}, key=str)
        if len(todo) < 2:
            return
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
            for job, (st, _err) in zip(todo, pool.map(lambda j: self._check_pr(*j), todo)):
                self._prs[job] = st

    def pr(self, rec: dict, cwd=None):
        pr = rec.get("pr")
        if not pr:
            return None
        where = rec.get("pr_dir") or cwd or rec.get("project")
        if (pr, where) not in self._prs:
            st, _err = self._check_pr(pr, where)
            self._prs[(pr, where)] = st
        return self._prs[(pr, where)]

    def target(self, repo: str) -> str | None:
        """The branch a worktree's commits must be on: origin's default branch (fetched first when
        `fetch`), else the local main or master."""
        key = _norm(repo)
        if key in self._targets:
            return self._targets[key]
        ref = None
        rc, out, _ = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
        if rc == 0 and out:
            ref = out
        else:
            for cand in ("origin/main", "origin/master"):
                if _ref_exists(repo, cand):
                    ref = cand
                    break
        if ref and self.fetch:
            git(repo, "fetch", "--quiet", "origin", ref.split("/", 1)[1], timeout=FETCH_TIMEOUT_S)
        if ref is None:
            for cand in ("main", "master"):
                if _ref_exists(repo, cand):
                    ref = cand
                    break
        self._targets[key] = ref
        return ref

    def worktrees(self, repo: str) -> list:
        key = _norm(repo)
        if key not in self._wts:
            rows = []
            for wt in L.linked_worktrees(repo):
                if wt["main"] or wt.get("bare"):
                    continue
                wt["repo"] = repo
                wt["label"] = None if wt["missing"] else L.read(wt["path"])
                rows.append(wt)
            self._wts[key] = rows
        return self._wts[key]

    def repos(self) -> list:
        seen, out = set(), []
        folders = [r.get("project") for r in self.store.values() if isinstance(r, dict) and r.get("project")]
        for root in worktree_roots():
            folders += _worktree_candidates(root)
        for f in folders:
            if not f or not os.path.isdir(str(f)):
                continue
            if _norm(GR.worktree_home(GR.resolve(f))) in seen:   # a worktree of a repo already found
                continue
            repo = GR.repo_root(f)
            if repo and _norm(repo) not in seen and os.path.isdir(repo):
                seen.add(_norm(repo))
                out.append(repo)
        return out

    def all_worktrees(self) -> list:
        if self._all is None:
            seen, rows = set(), []
            for repo in self.repos():
                for wt in self.worktrees(repo):
                    k = _norm(wt["path"])
                    if k not in seen:
                        seen.add(k)
                        rows.append(wt)
            self._all = rows
        return self._all

    def scratch(self) -> list:
        if self._scratch is None:
            root, rows = scratch_root(), []
            try:
                names = sorted(os.listdir(root))
            except OSError:
                names = []
            for n in names:
                p = os.path.join(root, n)
                m = _read_json(Path(p) / MARKER, {}) if os.path.isdir(p) else {}
                if m:
                    rows.append({"path": p, "marker": m})
            self._scratch = rows
        return self._scratch

    def owner(self, session: str | None) -> str | None:
        """The roles.json key of the session a label names."""
        s = str(session or "").strip()
        if not s:
            return None
        if s in self.store:
            return s
        for k, r in self.store.items():
            if isinstance(r, dict) and s == str(r.get("sessionId") or ""):
                return k
        return None


def _session_ids(key: str, rec: dict, entry) -> set:
    ids = {key, str(rec.get("sessionId") or "")}
    if entry:
        ids |= {str(entry.get("id") or ""), str(entry.get("sessionId") or "")}
    return {i for i in ids if i and not i.startswith(R.PENDING)}


def _norm(p) -> str:
    """GR.norm, remembered for the pass: a sweep compares the same few hundred paths thousands of times."""
    key = str(p)
    v = _NORMS.get(key)
    if v is None:
        v = _NORMS[key] = GR.norm(key)
    return v


_NORMS: dict = {}


def _item(kind: str, cls: str, reason: str, owner: str | None, name: str | None, project: str | None,
          **kw) -> dict:
    ident = "|".join(str(x) for x in (kind, kw.get("path") or "", kw.get("branch") or "", kw.get("pr") or "",
                                      kw.get("repo") or "", owner or ""))
    it = {"id": hashlib.sha1(ident.encode("utf-8")).hexdigest()[:8], "kind": kind, "class": cls, "reason": reason,
          "owner": owner, "owner_name": name, "project": project}
    it.update(kw)
    return it


# ---- programs still running for a worktree -----------------------------------------------------
# An editor window and the language servers it starts (an analysis server, a TypeScript or Python server) keep
# running after the worktree they analyse is removed, and on Windows they hold files in it, so the move to
# holding fails. A removal names them; it never stops them (closing the editor window is the clean way).
LANG_SERVER = re.compile(r"language[-_]?server|analysis[-_]server|--lsp\b|\blsp\b|tsserver|pyright|pylance|"
                         r"jedi|gopls|rust-analyzer|clangd|sourcekit", re.I)
EDITORS = ("code", "code - insiders", "codium", "cursor", "windsurf", "idea64", "studio64", "devenv")
_PS_PROCS = ("Get-CimInstance Win32_Process | Select-Object ProcessId,Name,"
             "@{n='Cmd';e={if($_.CommandLine){$_.CommandLine.Substring(0,[Math]::Min(2000,$_.CommandLine.Length))}"
             "else{''}}} | ConvertTo-Json -Compress")


def processes() -> list:
    """[{pid, name, cmd, cwd}] for this user's processes (cwd only where the platform shows it: /proc); [] when
    they cannot be read. Replaced in tests."""
    try:
        if os.name == "nt":
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_PROCS],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                               stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            data = json.loads(r.stdout or "[]")
            data = data if isinstance(data, list) else [data]
            return [{"pid": int(d.get("ProcessId") or 0), "name": str(d.get("Name") or ""),
                     "cmd": str(d.get("Cmd") or ""), "cwd": ""} for d in data if isinstance(d, dict)]
        out = []
        for d in glob.glob("/proc/[0-9]*"):
            try:
                cmd = Path(d, "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
                cwd = os.readlink(os.path.join(d, "cwd"))
            except OSError:
                continue
            out.append({"pid": int(os.path.basename(d)), "name": os.path.basename(cmd.split(" ")[0]) if cmd else "",
                        "cmd": cmd, "cwd": cwd})
        if out or not shutil.which("ps"):
            return out
        r = subprocess.run(["ps", "-axo", "pid=,comm=,args="], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, stdin=subprocess.DEVNULL)
        for line in (r.stdout or "").splitlines():
            parts = line.split(None, 2)
            if len(parts) >= 2 and parts[0].isdigit():
                out.append({"pid": int(parts[0]), "name": os.path.basename(parts[1]),
                            "cmd": parts[2] if len(parts) > 2 else "", "cwd": ""})
        return out
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def _base(name: str) -> str:
    n = str(name or "").strip().lower()
    return n[:-4] if n.endswith(".exe") else n


def _mentions(text: str, path: str) -> bool:
    """Does a command line name this folder (or something inside it)? Slash direction ignored, and case on
    Windows; the next character must end the path, so `wt-1` does not match `wt-10`."""
    if not text or not path:
        return False
    p = os.path.normpath(str(path)).rstrip("\\/")
    hay, needles = text, {p, p.replace("\\", "/"), p.replace("/", "\\")}
    if os.name == "nt":
        hay, needles = hay.lower(), {n.lower() for n in needles}
    for n in needles:
        start = hay.find(n)
        while start != -1:
            end = start + len(n)
            if end == len(hay) or hay[end] in "\\/\"' ;,=:":
                return True
            start = hay.find(n, end)
    return False


def _inside(folder: str, path: str) -> bool:
    if not folder:
        return False
    f, p = GR.norm(folder).rstrip("/"), _norm(path).rstrip("/")
    return f == p or f.startswith(p + "/")


def running_for(path: str, procs: list) -> list:
    """The editor windows and language servers that are about this worktree: their command line names it, or
    (where the platform shows it) their working folder is inside it. [{pid, name, what}]."""
    out = []
    for p in procs:
        name, cmd = _base(p.get("name")), str(p.get("cmd") or "")
        if name in EDITORS and _mentions(cmd, path):
            out.append({"pid": p["pid"], "name": name, "what": "editor window"})
        elif LANG_SERVER.search(cmd) and (_inside(p.get("cwd") or "", path) or _mentions(cmd, path)):
            out.append({"pid": p["pid"], "name": name, "what": "language server"})
    return out


def stop_hint(found: list) -> str:
    """One line naming what still runs for a removed worktree, and how the user stops it."""
    names = ", ".join(f"{f['what']} {f['name']} (pid {f['pid']})" for f in found)
    pids = [str(f["pid"]) for f in found]
    how = ("taskkill /PID " + " /PID ".join(pids)) if os.name == "nt" else ("kill " + " ".join(pids))
    return f"still running for it: {names}; close the editor window opened on it, or stop it yourself: {how}"


HELD_HINT = ("a running program holds a file in it, usually an editor window or a language server opened on it; "
             "close that window, then sweep again")


def note_running(items: list, procs=None) -> list:
    """For a dry run: adds `running` (running_for) to each worktree a run would remove (SAFE), reading the
    process list once and only when there is one. Returns the items."""
    wts = [i for i in items if i.get("kind") == "worktree" and i.get("path") and i.get("class") == SAFE]
    if not wts:
        return items
    procs = processes() if procs is None else procs
    for it in wts:
        found = running_for(it["path"], procs)
        if found:
            it["running"] = found
    return items


# ---- the plan for one session ------------------------------------------------------------------
def _keep_reason(rec: dict, entry, live: bool, state: str) -> str | None:
    role = rec.get("role")
    if role == R.PRIMARY:
        return "belongs to a primary"
    if role != R.SUB:
        return "not a sub dispatch started"
    if (entry is not None and entry.get("kind") != "background") or R.is_opened(rec) or not rec.get("bg") \
            or rec.get("client") == "vscode":
        return "an interactive session"
    if live:
        if state == "busy":
            return "busy"
        if state == "waiting" or entry.get("waitingFor"):
            return "waiting on the user"
        if state != "idle":
            return f"state {state}"
        try:
            asked = R.asks_user(entry)
        except Exception:  # noqa: BLE001 - unreadable transcript: be careful, keep it
            asked = "its transcript could not be read"
        if asked:
            return "its last message asks the user"
    return None


def plan_session(ctx: Ctx, key: str, rec: dict, explicit: bool = False, stopped: bool = False) -> dict:
    """What closing this session would do: {key, name, role, live, stop, settled, items, why}. `explicit`:
    asked for by name (`close`), so an idle sub that has not finished is still stopped and its work handed
    on. `stopped`: dispatch has just stopped it."""
    name = rec.get("name") or key
    project = rec.get("project")
    entry = R.entry_for(ctx.entries, key, rec)
    state = "ended" if stopped else (R._state(entry) if entry else "ended")
    live = (not stopped) and ctx.alive(entry)
    ids = _session_ids(key, rec, entry)
    plan = {"key": key, "name": name, "role": rec.get("role"), "live": live, "stop": False, "settled": False,
            "items": [], "entry": entry, "project": project}
    wts = [w for w in ctx.all_worktrees() if w.get("label") and ctx.owner(w["label"].get("session")) == key]
    cwd = str((entry or {}).get("cwd") or "")
    if cwd:                         # the worktree the session ran in, when nobody labelled it
        for w in ctx.all_worktrees():
            if not w.get("label") and not w["missing"] and _norm(w["path"]) == _norm(cwd) and w not in wts:
                wts.append(w)
    scratch = [s for s in ctx.scratch() if str(s["marker"].get("session") or "") in ids]
    states = [S.home() / S._sid(i) for i in sorted(ids) if (S.home() / S._sid(i)).is_dir()]

    why = _keep_reason(rec, entry, live, state)
    if not why and not live and not stopped and not explicit and _recently_active(ids, cwd, states):
        why = "active in the last 15 minutes"
    if why:
        plan["why"] = why
        for w in wts:
            plan["items"].append(_item("worktree", REVIEW, why, key, name, project, path=w["path"],
                                       branch=w.get("branch"), repo=w["repo"]))
        for s in scratch:
            plan["items"].append(_item("scratch", REVIEW, why, key, name, project, path=s["path"]))
        return plan

    pr_state = ctx.pr(rec, cwd or None)
    settled = bool(rec.get("done") or rec.get("merged") or pr_state == "MERGED")
    plan["settled"], plan["pr_state"] = settled, pr_state
    if live:
        if not explicit:                    # a sweep never stops a running session; `close` by name does
            plan["why"] = ("still running, though it reported done: `close` stops it" if settled else
                           "idle, but it has not reported done and its pull request has not merged")
            for w in wts:
                plan["items"].append(_item("worktree", REVIEW, plan["why"], key, name, project, path=w["path"],
                                           branch=w.get("branch"), repo=w["repo"]))
            return plan
        plan["stop"] = True
        plan["items"].append(_item("stop", SAFE, "settled: " + ("reported done" if rec.get("done") else
                                                                "its pull request merged") if settled
                                   else "closed by name before it finished", key, name, project,
                                   session=_sid_of(entry, key)))

    handoffs = 0
    for w in wts:
        for it in _plan_worktree(ctx, w, key, name, project, pr_state, ids):
            handoffs += it["class"] == HANDOFF
            plan["items"].append(it)
    for s in scratch:
        if settled:
            plan["items"].append(_item("scratch", SAFE, "made for it, and it has settled", key, name, project,
                                       path=s["path"]))
        else:
            plan["items"].append(_item("scratch", REVIEW, "made for it; kept with its unfinished work", key, name,
                                       project, path=s["path"]))
    for d in states:
        plan["items"].append(_item("state", SAFE, "the interjector's notes for a session that is closed", key,
                                   name, project, path=str(d)))
    if not settled:
        if pr_state == "OPEN":
            handoffs += 1
            plan["items"].append(_item("pr", HANDOFF, "its pull request is still open", key, name, project,
                                       pr=rec.get("pr")))
        elif pr_state == "CLOSED":
            plan["items"].append(_item("pr", REVIEW, "its pull request was closed without merging", key, name,
                                       project, pr=rec.get("pr")))
        if not handoffs:
            plan["items"].append(_item("session", HANDOFF, "it stopped before it reported done", key, name,
                                       project, brief=rec.get("brief"), task=rec.get("task")))
    for it in plan["items"]:                   # handed over by an earlier run: not to do again
        prev = ctx.ledger.get(handoff_key(it)) if it["class"] == HANDOFF else None
        if isinstance(prev, dict):
            it["class"] = HANDED
            it["reason"] += f"; handed {'to ' + str(prev['to']) if prev.get('to') else 'over, ' + str(prev.get('status'))}" \
                            f" {prev.get('at')}, brief {prev.get('brief')}"
    return plan


def _sid_of(entry, key: str) -> str:
    return str((entry or {}).get("id") or (entry or {}).get("sessionId") or key)


def _plan_worktree(ctx: Ctx, w: dict, key, name, project, pr_state, ids) -> list:
    repo, path, branch = w["repo"], w["path"], w.get("branch")
    if w["missing"]:
        out = [_item("prune", SAFE, "registered with git, folder already gone", key, name, project, path=path,
                     repo=repo)]
    else:
        others = [e for e in ctx.entries if ctx.alive(e) and e.get("cwd")
                  and not ({str(e.get("id") or ""), str(e.get("sessionId") or "")} & ids)
                  and (_norm(e["cwd"]) == _norm(path) or GR._under(_norm(e["cwd"]), _norm(path)))]
        if others:
            return [_item("worktree", REVIEW, "another running session works in it", key, name, project, path=path,
                          branch=branch, repo=repo)]
        d = dirty(path)
        target = ctx.target(repo)
        u = unmerged(repo, target, w.get("head") or "HEAD") if target and w.get("head") else None
        if d is None or u is None:
            why = "no target branch to compare with" if not target else "git could not read its state"
            return [_item("worktree", REVIEW, why, key, name, project, path=path, branch=branch, repo=repo)]
        if d or u:
            parts = ([f"{d} uncommitted change(s)"] if d else []) + ([f"{u} commit(s) not on {target}"] if u else [])
            return [_item("worktree", HANDOFF, ", ".join(parts), key, name, project, path=path, branch=branch,
                          repo=repo, target=target, dirty=d, unmerged=u, head=w.get("head"))]
        out = [_item("worktree", SAFE, f"clean, every commit on {target}", key, name, project, path=path,
                     branch=branch, repo=repo, target=target, head=w.get("head"))]
    if branch and branch not in ("main", "master") and _ref_exists(repo, "refs/heads/" + branch):
        target = ctx.target(repo)
        u = unmerged(repo, target, "refs/heads/" + branch) if target else None
        if u == 0:
            out.append(_item("branch", SAFE, f"every commit on {target}", key, name, project, branch=branch,
                             repo=repo, target=target))
            up = upstream(repo, branch)
            if up and pr_state == "MERGED":
                out.append(_item("remote-branch", SAFE, "its pull request merged", key, name, project,
                                 branch=up[1], remote=up[0], repo=repo))
    return out


def plan_orphans(ctx: Ctx, claimed: set, now: float | None = None) -> list:
    """Worktrees no recorded session owns, and expired scratch folders, for `sweep`."""
    now = time.time() if now is None else now
    out = []
    for w in ctx.all_worktrees():
        if _norm(w["path"]) in claimed:
            continue
        lab = w.get("label")
        if w["missing"]:
            out.append(_item("prune", SAFE, "registered with git, folder already gone", None, None, w["repo"],
                             path=w["path"], repo=w["repo"]))
        elif lab:
            out.append(_item("worktree", REVIEW, f"labelled for session {lab.get('name') or lab.get('session')}, "
                             "which dispatch has no record of", None, None, w["repo"], path=w["path"],
                             branch=w.get("branch"), repo=w["repo"]))
        else:
            out.append(_item("worktree", REVIEW, "unlabelled: no session claims it", None, None, w["repo"],
                             path=w["path"], branch=w.get("branch"), repo=w["repo"]))
    for s in ctx.scratch():
        if _norm(s["path"]) in claimed:
            continue
        m = s["marker"]
        exp = m.get("expires")
        if not isinstance(exp, (int, float)) or exp > now:
            continue
        owner = ctx.owner(m.get("session"))
        rec = ctx.store.get(owner) if owner else None
        e = R.entry_for(ctx.entries, owner, rec) if rec else None
        if rec and rec.get("role") == R.PRIMARY:
            out.append(_item("scratch", REVIEW, "expired, but it belongs to a primary", owner, rec.get("name"),
                             rec.get("project"), path=s["path"]))
        elif e is not None and ctx.alive(e):
            out.append(_item("scratch", REVIEW, "expired, but the session it was made for still runs", owner,
                             rec.get("name"), rec.get("project"), path=s["path"]))
        else:
            out.append(_item("scratch", SAFE, "expired " + time.strftime("%Y-%m-%d", time.localtime(exp)),
                             owner, (rec or {}).get("name"), (rec or {}).get("project"), path=s["path"]))
    return out


# ---- the holding area (the same layout as core's local_cleanup.py, so its restore works) ---------
def holding_root(path: str) -> str:
    home_drive = os.path.splitdrive(os.path.abspath(os.path.expanduser("~")))[0].lower()
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if os.name != "nt" or drive.lower() == home_drive:
        return os.path.join(GR.gnomonkit_home(), "holding")
    return os.path.join(drive + os.sep, ".gnomonkit-holding")


class Holder:
    def __init__(self):
        self.id = time.strftime("%Y%m%d-%H%M%S")
        self.entries: list = []

    def hold(self, path: str) -> str:
        dest_dir = os.path.join(holding_root(path), self.id)
        base = os.path.basename(path.rstrip("\\/")) or "item"
        dest, n = os.path.join(dest_dir, base), 1
        while os.path.exists(dest):
            n += 1
            dest = os.path.join(dest_dir, "%s~%d" % (base, n))
        os.makedirs(dest_dir, exist_ok=True)
        os.rename(path, dest)            # same drive: a rename, never a copy and delete
        self.entries.append({"from": path, "to": dest, "at": time.time()})
        mine = [e for e in self.entries if os.path.dirname(e["to"]) == dest_dir]
        with open(os.path.join(dest_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"batch": self.id, "items": mine}, f, indent=1)
        return dest


# ---- acting ------------------------------------------------------------------------------------
def _audit(it: dict, result: str, **kw) -> None:
    rec = {"event": "cleanup", "action": it["kind"], "class": it["class"], "session": it.get("owner"),
           "name": it.get("owner_name"), "path": it.get("path"), "branch": it.get("branch"), "result": result}
    rec.update(kw)
    GR.audit_append(rec)


def _act(ctx: Ctx, it: dict, holder: Holder) -> str:
    """Do one SAFE item, re-checking what it depends on first. Returns what happened."""
    kind, path, repo = it["kind"], it.get("path"), it.get("repo")
    if kind == "worktree":
        d = dirty(path)
        u = unmerged(repo, it["target"], it.get("head") or "HEAD") if it.get("target") else None
        if d != 0 or u != 0:
            return "kept: it changed since the plan (uncommitted or unmerged work)"
        dest = holder.hold(path)
        git(repo, "worktree", "prune")
        return "moved to " + dest
    if kind == "prune":
        rc, _, err = git(repo, "worktree", "prune")
        return "pruned" if rc == 0 else "error: " + err[:200]
    if kind == "branch":
        if unmerged(repo, it["target"], "refs/heads/" + it["branch"]) != 0:
            return "kept: it has commits that are not on " + it["target"]
        rc, _, err = git(repo, "branch", "-D", it["branch"])
        return "deleted" if rc == 0 else "error: " + err[:200]
    if kind == "remote-branch":
        rc, _, err = git(repo, "push", it["remote"], "--delete", it["branch"], timeout=FETCH_TIMEOUT_S)
        return "deleted" if rc == 0 else "error: " + err[:200]
    if kind == "scratch":
        return "moved to " + holder.hold(path)
    if kind == "state":
        p = Path(path).resolve()
        if p.parent != S.home().resolve():
            return "refused: not an interjector session folder"
        shutil.rmtree(p)
        return "deleted"
    return "skipped"


def _do(ctx: Ctx, it: dict, holder: Holder, procs: list) -> None:
    """_act on one SAFE item, audited. Before a worktree moves, the process list (read once, and again after a
    stop; `procs` is that cache) says whether an editor window or language server still runs for it: the result
    names them, and a move that failed because one holds a file says so."""
    found = []
    if it["kind"] == "worktree" and it.get("path"):
        if not procs:
            procs.append(processes())
        found = running_for(it["path"], procs[0])
        if found:
            it["running"] = found
    try:
        it["result"] = _act(ctx, it, holder)
    except OSError as e:
        it["result"] = f"error: {e.__class__.__name__}: {e}"[:200]
        if it["kind"] == "worktree" and not found and isinstance(e, PermissionError):
            it["result"] += "; " + HELD_HINT
    if found:
        it["result"] += "; " + stop_hint(found)
    _audit(it, it["result"], by=ctx.by, batch=holder.id)


def execute(ctx: Ctx, plans: list, orphans: list, only=None, holder: Holder | None = None) -> list:
    """Act on the SAFE items and deliver the handoffs; REVIEW items are left. `only`: item ids to act on.
    Returns every item with a `result`."""
    holder = holder or Holder()
    want = {str(x) for x in only} if only else None
    done, procs = [], []
    for plan in plans:
        blocked = None
        for it in plan["items"]:
            if want is not None and it["id"] not in want:
                it["result"] = "not selected"
            elif it["class"] == REVIEW:
                it["result"] = "kept for you"
            elif it["class"] == HANDED:
                prev = ctx.ledger.get(handoff_key(it)) or {}
                it["result"] = f"already handed over ({prev.get('status')}, {prev.get('at')})"
            elif blocked:
                it["result"] = blocked
            elif it["kind"] == "stop":
                err = ctx.stop_fn(it["session"], plan["entry"]) if ctx.stop_fn else "no way to stop sessions here"
                it["result"] = "stopped" if not err else "error: " + err
                _audit(it, it["result"], by=ctx.by)
                if err:
                    blocked = "kept: the session could not be stopped"
                else:
                    R.update(plan["key"], stopped=R.now_iso(), stopped_by="close")
                    procs.clear()           # what that session started may have ended: read the list again
            elif plan["live"] and not any(x["kind"] == "stop" and x.get("result") == "stopped" for x in plan["items"]):
                it["result"] = "kept: the session still runs"
            elif it["class"] == HANDOFF:
                it["result"] = hand_off(ctx, it)
            else:
                _do(ctx, it, holder, procs)
            done.append(it)
        if any(x.get("result") in ("stopped",) or (x["class"] == SAFE and str(x.get("result", "")).startswith(
                ("moved", "deleted", "pruned"))) for x in plan["items"]):
            try:
                R.update(plan["key"], closed=R.now_iso(), closed_by=ctx.by)
            except OSError:
                pass
    for it in orphans:
        if want is not None and it["id"] not in want:
            it["result"] = "not selected"
        elif it["class"] != SAFE:
            it["result"] = "kept for you"
        else:
            _do(ctx, it, holder, procs)
        done.append(it)
    return done


# ---- handing unfinished work to the primary ----------------------------------------------------
def handoff_key(it: dict) -> str:
    if it["kind"] == "worktree":
        return "worktree:" + _norm(it["path"]) + ":" + str(it.get("branch") or "")
    if it["kind"] == "pr":
        return "pr:" + str(it.get("pr"))
    return "session:" + str(it.get("owner"))


def _brief_text(it: dict) -> str:
    lines = ["# Unfinished work handed to this project's primary", "",
             f"A sub-session, `{it.get('owner_name') or it.get('owner')}`, was closed with this left unfinished. "
             "It is yours now: carry it on, or tell the user what it is and ask whether to drop it. Nothing here "
             "has been deleted.", "",
             f"- What: {it['kind']} ({it['reason']})"]
    if it.get("path"):
        lines.append(f"- Worktree: {it['path']}")
    if it.get("branch"):
        lines.append(f"- Branch: {it['branch']}")
    if it.get("repo") and it.get("head"):
        rc, out, _ = git(it["repo"], "log", "-1", "--format=%h %s", it["head"])
        if rc == 0 and out:
            lines.append(f"- Last commit: {out[:200]}")
    if it.get("pr"):
        lines.append(f"- Pull request: {it['pr']}")
    if it.get("brief"):
        lines.append(f"- The sub's brief: {it['brief']}")
    if it.get("task"):
        lines.append(f"- Its task: {it['task']}")
    lines += ["", "Once it is dealt with, `dispatch.py sweep` shows what is left."]
    return "\n".join(lines) + "\n"


def _write_brief(it: dict) -> Path:
    d = dispatch_dir() / "handoffs"
    GR._private_dir(str(d))
    stem = re.sub(r"[^A-Za-z0-9-]+", "-", str(it.get("owner_name") or it.get("owner") or "item")).strip("-")[:50]
    p = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{stem or 'item'}-{it['id']}.md"
    p.write_text(_brief_text(it), encoding="utf-8")
    return p


def hand_off(ctx: Ctx, it: dict) -> str:
    """Write the item's brief and give it to the project's running primary (an interjector note, after the
    message grant), else record it as pending for the project's next session. Never twice for one item."""
    ledger = _read_json(ledger_path(), {})
    key = handoff_key(it)
    if key in ledger:
        prev = ledger[key]
        return f"already handed over ({prev.get('status')}, {prev.get('at')})"
    brief = _write_brief(it)
    project = it.get("project") or it.get("repo")
    status, to, why = "pending", None, "no primary of the project is running"
    prims = R.open_primaries(ctx.entries, ctx.store, project) if project else []
    if prims:
        p = prims[0]
        psid = str(p.get("sessionId") or p.get("id") or "")
        d = GR.authorize("message", p.get("cwd") or project, entries=ctx.entries, session=psid, target=p,
                         via="handoff")
        if d.allowed and psid:
            S.write_note(psid, "comment", f"Unfinished work from the closed sub {it.get('owner_name')} is yours "
                         f"now; the handoff is in {brief}. Read it and carry on, or ask the user about it.",
                         "orchestrator")
            status, to, why = "delivered", p.get("name") or psid, None
        else:
            why = "the grants refused the message: " + d.reason
    ledger[key] = {"status": status, "to": to, "at": R.now_iso(), "brief": str(brief), "project": project,
                   "item": it["id"], "kind": it["kind"], "from": it.get("owner_name")}
    _write_json(ledger_path(), ledger)
    GR.audit_append({"event": "handoff", "item": it["id"], "kind": it["kind"], "session": it.get("owner"),
                     "name": it.get("owner_name"), "project": project, "status": status, "to": to,
                     "brief": str(brief), "reason": why})
    return f"handed to {to}" if status == "delivered" else f"handoff pending ({why}); brief {brief}"


def pickup(session_id: str, cwd: str) -> list:
    """Pending handoffs for the project `cwd` is in, marked delivered to `session_id`: the SessionStart step."""
    ledger = _read_json(ledger_path(), {})
    pending = [(k, v) for k, v in ledger.items() if isinstance(v, dict) and v.get("status") == "pending"]
    if not pending:
        return []
    here = GR.repo_root(cwd)
    out = []
    for k, v in pending:
        if v.get("project") and R.same_project(v["project"], here):
            v.update(status="delivered", to=session_id, delivered=R.now_iso(), via="session-start")
            out.append(v)
            GR.audit_append({"event": "handoff", "status": "delivered", "to": session_id, "brief": v.get("brief"),
                             "via": "session-start"})
    if out:
        _write_json(ledger_path(), ledger)
    return out


# ---- the report the nudge reads ----------------------------------------------------------------
def counts(items: list) -> dict:
    return {c: sum(1 for i in items if i["class"] == c) for c in CLASSES}


def record_leftovers(items: list, scope: str = "sweep", owner: str | None = None) -> None:
    """Write what is left to dispatch/leftovers.json. A sweep replaces it; a close replaces one session's rows."""
    keep = [i for i in items if not str(i.get("result", "")).startswith(("moved", "deleted", "pruned", "stopped",
                                                                         "handed", "handoff", "already"))]
    rows = [{k: i.get(k) for k in ("id", "kind", "class", "reason", "owner", "owner_name", "path", "branch", "pr")}
            for i in keep]
    if scope != "sweep":
        old = _read_json(leftovers_path(), {}).get("items") or []
        rows = [r for r in old if isinstance(r, dict) and r.get("owner") != owner] + rows
    _write_json(leftovers_path(), {"at": time.time(), "counts": counts(rows), "items": rows})


def nudge(now: float | None = None) -> str | None:
    """At most once a day, when SAFE leftovers exceed dispatch.cleanup_threshold: one line for SessionStart.
    Reads two small files; no git, no network."""
    now = time.time() if now is None else now
    n = (_read_json(leftovers_path(), {}).get("counts") or {}).get(SAFE) or 0
    if n <= R.setting("cleanup_threshold"):
        return None
    last = _read_json(nudge_path(), {}).get("last")
    if isinstance(last, (int, float)) and not isinstance(last, bool) and 0 <= now - last < NUDGE_EVERY_S:
        return None
    _write_json(nudge_path(), {"last": now})
    return f"{n} leftovers: run dispatch sweep"


# ---- formatting --------------------------------------------------------------------------------
WHAT = {"stop": "stop", "worktree": "remove worktree", "prune": "prune worktree record", "branch": "delete branch",
        "remote-branch": "delete remote branch", "scratch": "remove scratch folder", "state": "delete notes",
        "pr": "pull request", "session": "session"}


def describe(it: dict) -> str:
    what = WHAT.get(it["kind"], it["kind"])
    if it["class"] == HANDOFF:
        what = "hand off " + it["kind"]
    elif it["class"] == REVIEW:
        what = "keep " + it["kind"]
    target = it.get("path") or (f"{it.get('remote')}/{it['branch']}" if it["kind"] == "remote-branch"
                                else it.get("branch") or it.get("pr") or it.get("session") or "")
    who = f" [{it['owner_name']}]" if it.get("owner_name") else ""
    running = f" ({stop_hint(it['running'])})" if it.get("running") and not it.get("result") else ""
    return f"{what} {target}{who} -- {it['reason']}{running}"


def report(items: list, script: str, applied: bool) -> str:
    heads = {SAFE: "SAFE", HANDOFF: "HAND OFF (unfinished: kept, handed to the project's primary)",
             HANDED: "HANDED OFF (unfinished, already given to a primary: kept)",
             REVIEW: "REVIEW (kept, for you to decide)"}
    lines, n = [], 0
    for cls in CLASSES:
        rows = [i for i in items if i["class"] == cls]
        if not rows:
            continue
        lines.append(f"{heads[cls]}: {len(rows)}")
        for it in rows:
            n += 1
            tail = f"  => {it['result']}" if applied and it.get("result") else ""
            cmd = "" if applied or cls in (REVIEW, HANDED) else f"  (one: \"{sys.executable}\" \"{script}\" sweep --apply --only {it['id']})"
            lines.append(f"  {n}. [{it['id']}] {describe(it)}{tail}{cmd}")
    if not lines:
        return "nothing left over"
    return "\n".join(lines)
