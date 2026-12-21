"""Archiving old sessions: which finished dispatch-started sessions are old enough to leave the session list.

Dispatch's board and `list` already hide a finished sub, but the session behind it stays in
`claude agents` for good, so the list grows without bound. This module decides which sessions may be
archived; dispatch.py does the removal (`claude rm`) after the grants check, and keeps a copy of the
transcript first. Nothing here deletes anything.

A session qualifies only when ALL of these hold:

  - dispatch recorded it (roles.json): one it did not start, or an owner-opened one, has no record;
  - it is a background session in the list: `claude rm` takes no other kind (a retired tab is the user's
    to close);
  - nothing runs it: no process, no status, not busy, not waiting, and the caller's liveness test agrees;
  - it finished or was replaced:
      a sub that reported done or whose pull request merged;
      a sub or primary `spawn --replace` replaced, or a primary a handoff retired;
      a sub that ended without `done` (it exited, crashed, was stopped, or a usage limit ended it), once the
        sweep has handed its work to the project's primary or it left none;
      a primary nothing marked retired whose project has a newer primary record (superseded);
    the last two judge a session ended rather than finished, so they never touch a paused project;
  - it finished at least `days` ago, read from the record's own timestamps (done, merged, stopped, retired,
    closed; for a superseded primary, its successor's start), never from a file's date; a record without one
    is kept;
  - it left no unfinished work: the cleanup rules report no handoff and no review item for it (an
    unmerged worktree, an open pull request, a sub that stopped early and was not handed on yet).

The newest primary record of a project is never superseded, so each project keeps its primary.

A record whose session already left the list gives a `close` row when it finished and left no work (its
record is marked archived, nothing is removed), and no row at all once archived. With `unrecorded`, each
session in the list that no record names gets a row too (judge_unrecorded): kept with the way to clear it,
or archived under the same checks when the caller asked (`archive --unrecorded`), or, by the close-out pass
(`tick`), when it is titled as a sub and its work is saved and merged. Its work is read without any process in
its folder: from the checkout's files (gitfiles.py), its branch compared from the repository's main checkout,
and only for a repository dispatch already works in (known_repos); any other checkout keeps it unread.

Each row is {key, id, name, role, age_days, action, reason}; action is `archive`, `close` or `keep`. Standard
library only; nothing here raises on a missing or broken record.
"""
from __future__ import annotations

import json
import os
import stat
import time

from interjector import cleanup as C
from interjector import gitfiles as GF
from interjector import roles as R

DAY_S = 86400.0
DEFAULT_COMMAND_DAYS = 14             # the age `archive` uses when archive_after_days is 0 (off)
_STAMPS = ("done", "merged", "stopped", "retired", "closed")
# A record whose row is missing is closed only once it ended this long ago: a row can be missing for a moment
# (a start, a resume), and a session that just finished is no proof its row is gone for good.
CLOSE_AFTER_S = 10 * 60
# A session no record names is archived only once it has been quiet (started or last active) this long: it
# may be the user's own primary, which nothing protects as a project's newest.
UNRECORDED_QUIET_S = 24 * 3600
# One titled as a sub (is_sub_label) is not the user's own, so it waits only this long (or the grace, if longer).
SUB_QUIET_S = 60 * 60
LIST_EMPTY = "the session list came back empty, which is not trusted as every session gone: nothing closed"
ENDED_UNDONE = "ended without `done`, its work handed to the primary or none left"


def ended_at(rec: dict) -> float | None:
    """When the session finished or stopped, seconds since 1970: the latest recorded timestamp."""
    times = [R.epoch(rec.get(k)) for k in _STAMPS]
    times = [t for t in times if t is not None]
    return max(times) if times else None


def finished_record(rec: dict) -> str | None:
    """Why a record counts as finished, or None."""
    if rec.get("role") == R.SUB:
        if rec.get("done"):
            return "reported done"
        if rec.get("merged"):
            return "its pull request merged"
        if rec.get("stopped_by") == "replace":
            return "replaced by `spawn --replace`"
        return None
    if rec.get("role") == R.PRIMARY and rec.get("retired"):
        by = rec.get("retired_by")
        return ("replaced by `spawn --replace`" if by == "replace" else
                "superseded by a newer primary" if by == "superseded" else "retired by a handoff")
    return None


def _started(key: str, rec: dict, entries) -> float | None:
    t = R.epoch(rec.get("started"))
    if t is None:
        v = (R.entry_for(entries, key, rec) or {}).get("startedAt")
        if isinstance(v, (int, float)) and v > 0:
            t = v / 1000.0 if v > 1e11 else float(v)
    return t


def _current(key: str, rec: dict, entries) -> bool:
    """Whether a primary record can stand as its project's primary: not retired, archived or stopped on
    purpose, and still in the session list."""
    if rec.get("retired") or rec.get("archived") or rec.get("stopped"):
        return False
    return R.entry_for(entries, key, rec) is not None


def superseded(store: dict, entries) -> dict:
    """{key: (successor key, successor's start)}: each primary record nothing marked retired that has a newer
    primary record in the same project which can stand as its primary (_current). A project's newest primary
    is never in it, and an older one stays when every newer record is itself retired, archived or gone."""
    prims = [(k, r, _started(k, r, entries)) for k, r in (store or {}).items()
             if isinstance(r, dict) and r.get("role") == R.PRIMARY and r.get("project")]
    out = {}
    for k, r, t in prims:
        if r.get("retired") or t is None:
            continue
        newer = [(k2, t2) for k2, r2, t2 in prims if k2 != k and t2 is not None and t2 > t
                 and R.same_project(r2["project"], r["project"]) and _current(k2, r2, entries)]
        if newer:
            out[k] = max(newer, key=lambda x: x[1])
    return out


def judge(key: str, rec: dict, entry, days: float, alive, now: float, leftovers=None,
          finished: bool = False, successor=None, paused: str | None = None, hold: str | None = None,
          last_active=None, grace_s: float = 0.0) -> dict | None:
    """The row for one record. `alive(entry)` says whether anything runs it; `leftovers(key, rec)` returns the
    cleanup items that would remain (or None to skip that check). `successor`: (name, start) of the newer
    primary that supersedes this one (superseded()); `paused`: the paused_projects entry covering its project.
    The two rules that judge a session ended rather than finished (ended without `done`, superseded) also wait:
    while `hold` names a reason (revive has not run since the machine started), and until the session has been
    quiet for `grace_s` (`last_active(entry, rec)`: its last activity as an epoch, else None)."""
    name = rec.get("name") or key
    row = {"key": key, "id": str((entry or {}).get("id") or (entry or {}).get("sessionId") or ""), "name": name,
           "role": rec.get("role"), "age_days": None, "action": "keep", "reason": ""}
    if rec.get("role") not in R.ROLES:
        row["reason"] = "not started by dispatch"
        return row
    if entry is None:
        # The record outlived its session. One already archived is done with: not listed again. A finished one
        # that left no work is closed in place (no `claude rm`: there is no row to remove), so it is listed once.
        if rec.get("archived"):
            return None
        why = finished_record(rec)
        t = ended_at(rec)
        if why and t is not None and now - t >= CLOSE_AFTER_S and not (leftovers(key, rec) if leftovers else []):
            row.update(action="close", reason=f"{why}, and not in the session list any more: its record is closed")
        else:
            row["reason"] = "not in the session list"
        return row
    if entry.get("kind") != "background":
        row["reason"] = "an interactive session: close its tab yourself"
        return row
    # A background row with no process keeps the last state a restart left (blocked, working): not running.
    if alive(entry) or (R._state(entry) != "ended" and (entry.get("status") or entry.get("pid"))):
        row["reason"] = "still running"
        return row
    why = finished_record(rec)
    t = ended_at(rec)
    left = None
    ended_rule = not why and not paused and (
        (rec.get("role") == R.PRIMARY and successor) or (rec.get("role") == R.SUB and leftovers is not None))
    if ended_rule and rec.get("role") == R.SUB:
        left = leftovers(key, rec)
        if left:
            row["reason"] = ("not finished: it ended without `done`, and its work is not handed on yet: "
                             + "; ".join(left[:3]))
            return row
    if ended_rule and hold:
        row["reason"] = f"ended, but {hold}"
        return row
    if ended_rule and grace_s > 0:
        seen = [x for x in ((last_active(entry, rec) if last_active else None), R.epoch(rec.get("closed")))
                if x is not None]
        if seen and now - max(seen) < grace_s:
            row["reason"] = (f"ended, but active {(now - max(seen)) / 60:.0f} min ago (it waits "
                             f"{grace_s / 60:g} min: orphan_grace_minutes)")
            return row
    if not why and rec.get("role") == R.PRIMARY and successor and not paused:
        why = f"superseded by the newer primary {successor[0]}, with nothing marked retired"
        row["superseded_by"] = successor[0]
        t = max([x for x in (t, successor[1]) if x is not None], default=None)
    elif ended_rule:                        # a sub whose leftovers were all handed on (checked above)
        why = ENDED_UNDONE
        row["ended_undone"] = True
    if not why:
        if paused:
            row["reason"] = f"not finished, and its project is paused (paused_projects: {paused})"
        else:
            row["reason"] = "not finished" if rec.get("role") == R.SUB else \
                "its project's newest primary, which was not retired"
        return row
    if t is None and not finished:
        row["reason"] = f"{why}, but no recorded end time"
        return row
    age = (now - t) / DAY_S if t is not None else 0.0
    row["age_days"] = round(age, 1) if t is not None else None
    if age < days and not finished:
        row["reason"] = f"{why}, but only {age:.1f} days ago (the age is {days:g})"
        return row
    if left is None:
        left = leftovers(key, rec) if leftovers else []
    if left:
        row["reason"] = "unfinished work remains: " + "; ".join(left[:3])
        return row
    row.update(action="archive", reason=f"{why} {age:.1f} days ago" if t is not None else why)
    return row


def plan(ctx: "C.Ctx", days: float, now: float | None = None, finished: bool = False, paused=(),
         only=None, hold: str | None = None, grace_s: float | None = None, unrecorded=None,
         checks=None) -> list:
    """One row per recorded session, over the cleanup context's list and records. With `finished`, age does
    not matter: a sub that reported done or whose pull request merged qualifies at once (the other rules,
    including no unfinished work, still apply). `paused`: the paused_projects entries. `only`: judge just the
    records these ids, keys or names name (the rest of the store still decides who is superseded). `hold` and
    `grace_s` (default orphan_grace_minutes) as judge(). A record already archived whose session left the list
    gives no row. `unrecorded`: also a row per session in the list that no record names ("list": kept, with
    the way to clear it; "archive": judge_unrecorded may archive it; "tick": it may archive one titled as a sub).
    `checks`: the tick's cache of those sessions' git and GitHub checks (judge_unrecorded)."""
    from interjector import limitresume as LR
    now = time.time() if now is None else now

    def leftovers(key, rec):
        # A superseded primary is judged as retired: archive marks it retired as it goes.
        p = C.plan_session(ctx, key, rec, stopped=True, retired=key in sup)
        out = [C.describe(i) for i in p["items"] if i.get("class") in (C.HANDOFF, C.REVIEW)]
        if not out and rec.get("role") == R.SUB and p.get("why"):
            out = [p["why"]]                # kept for a reason (interactive, active lately): not settled
        return out

    sup = superseded(ctx.store, ctx.entries)
    grace = float(R.setting("orphan_grace_minutes")) * 60.0 if grace_s is None else float(grace_s)
    rows = []
    want = {str(x) for x in only} if only else None
    for key, rec in sorted(ctx.store.items()):
        if isinstance(rec, dict) and rec.get("role") in R.ROLES:
            if want is not None:
                e = R.entry_for(ctx.entries, key, rec) or {}
                names = {key, str(rec.get("sessionId") or ""), str(rec.get("name") or ""), str(e.get("id") or ""),
                         str(e.get("sessionId") or "")}
                if not want & names:
                    continue
            s = sup.get(key)
            succ = ((ctx.store.get(s[0]) or {}).get("name") or s[0], s[1]) if s else None
            row = judge(key, rec, R.entry_for(ctx.entries, key, rec), days, ctx.alive, now, leftovers,
                        finished, successor=succ, paused=LR.is_paused(rec.get("project"), list(paused)),
                        hold=hold, last_active=lambda e, r: R.last_active(e), grace_s=grace)
            if row is not None:
                rows.append(row)
    if unrecorded:
        for e in ctx.entries or ():
            if not isinstance(e, dict) or R.record_for(ctx.store, e)[0] is not None:
                continue
            ids = {str(e.get(k) or "") for k in ("id", "sessionId", "name")} - {""}
            if want is not None and not want & ids:
                continue
            mode = True if unrecorded == "archive" else "tick" if unrecorded == "tick" else False
            # A worktree anywhere counts as its repository's: paused when its main checkout is (#991).
            co = checkout_of(str(e.get("cwd") or "")) if e.get("cwd") and paused else None
            pz = LR.is_paused(e.get("cwd"), list(paused)) or (LR.is_paused(co[2], list(paused)) if co else None)
            row = judge_unrecorded(e, ctx, now, apply=mode, paused=pz,
                                   hold=hold, grace_s=grace, checks=checks)
            if row is not None:
                rows.append(row)
    if not ctx.entries:                  # an empty answer is not proof every session is gone
        for r in rows:
            if r["action"] == "close":
                r.update(action="keep", reason=LIST_EMPTY)
    return rows


UNRECORDED_HOW = "`archive --unrecorded --apply` removes it (transcript kept)"


def _started_s(entry: dict) -> float | None:
    v = entry.get("startedAt")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        return v / 1000.0 if v > 1e11 else float(v)
    return None


def _has_git_entry(path: str) -> bool:
    """Whether `path` or a folder above it holds a `.git` entry (a folder, or a worktree's file)."""
    p = os.path.abspath(path)
    while True:
        if os.path.lexists(os.path.join(p, ".git")):
            return True
        up = os.path.dirname(p)
        if up == p:
            return False
        p = up


UNCHECKED = "its folder could not be checked"
WALK_LIMIT = 20000                    # entries read under a session's folder before it is kept unread
WALK_BUDGET_S = 20.0                  # seconds the read of one session's folder may take before it is kept unread
_REPARSE = 0x400                      # FILE_ATTRIBUTE_REPARSE_POINT: a junction or another Windows link


def _is_link(path: str, st=None) -> bool:
    """A symlink, a Windows junction or any other reparse point: never followed, and a reason to keep."""
    try:
        st = st or os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) or 0) & _REPARSE:
        return True
    isj = getattr(os.path, "isjunction", None)
    return bool(isj and isj(path))


def _removed(cwd: str) -> str | None:
    """None when the folder is provably removed, else why that cannot be told. Provably: lstat says it does not
    exist (not a denied or failed lookup), the folder above it can be listed, holds other entries, does not
    list it, and is not a mount point (an unmounted share leaves an empty mount folder behind)."""
    try:
        os.lstat(cwd)
        return "it exists"
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as e:
        return f"it could not be looked up: {e.__class__.__name__}"
    parent = os.path.dirname(os.path.abspath(cwd))
    if not os.path.isdir(parent):
        return "neither it nor the folder above it exists: a drive may be missing"
    if os.path.ismount(parent):
        return "the folder above it is a mount point, which may be unmounted"
    try:
        names = os.listdir(parent)
    except OSError as e:
        return f"the folder above it could not be listed: {e.__class__.__name__}"
    if not names:
        return "the folder above it is empty, which may be an unmounted share"
    if os.path.basename(os.path.abspath(cwd)) in names:
        return "the folder above it still lists it"
    return None


def _folder_state(cwd: str, now: float, quiet_s: float, budget_s: float = WALK_BUDGET_S) -> list:
    """Why a session's folder may hold unfinished work, from plain file reads only. Archive's check never runs
    git (or anything else) in a session's folder: a folder can name a command for git in more places than any
    list can cover (its config, included files, a worktree's config, submodules, nested repositories). So any
    git checkout at or above the folder, any `.git` below it, any link or junction (never followed), anything
    changed within `quiet_s`, more than WALK_LIMIT entries, a read that takes longer than `budget_s`, or one
    that fails keeps the session; only a folder that is provably quiet and has no repository, or that is
    provably removed (_removed), gives []. Keeping too much is fine: this runs only on the owner's request."""
    if not cwd:
        return [f"{UNCHECKED} (none recorded)"]
    if not os.path.lexists(cwd):
        why = _removed(cwd)
        return [] if why is None else [f"{UNCHECKED} ({why})"]
    if _is_link(cwd) or not os.path.isdir(cwd):
        return [f"{UNCHECKED} (not a plain folder: a link, a junction or a file)"]
    if _has_git_entry(cwd):
        return [f"{UNCHECKED} (a git checkout, and archive never runs git in a session's folder: unsaved or "
                f"unpushed work cannot be ruled out)"]
    seen, stack = 0, [cwd]
    deadline = time.monotonic() + budget_s
    try:
        top = os.stat(cwd)
        if now - top.st_mtime < quiet_s:
            return [f"{UNCHECKED} (changed {(now - top.st_mtime) / 3600:.1f} h ago: {cwd})"]
        while stack:
            if time.monotonic() >= deadline:
                return [f"{UNCHECKED} (it could not be read in time: {budget_s:g} s)"]
            d = stack.pop()
            with os.scandir(d) as it:
                for e in it:
                    seen += 1
                    if seen > WALK_LIMIT:
                        return [f"{UNCHECKED} (more than {WALK_LIMIT} entries to read)"]
                    if time.monotonic() >= deadline:
                        return [f"{UNCHECKED} (it could not be read in time: {budget_s:g} s)"]
                    if e.name == ".git":
                        return [f"{UNCHECKED} (a git repository below it: {d})"]
                    st = e.stat(follow_symlinks=False)
                    if _is_link(e.path, st):
                        return [f"{UNCHECKED} (a link or junction below it, not followed: {e.path})"]
                    if now - st.st_mtime < quiet_s:
                        return [f"{UNCHECKED} (changed {(now - st.st_mtime) / 3600:.1f} h ago: {e.path})"]
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(e.path)
    except OSError as ex:
        return [f"{UNCHECKED} (it could not be read: {ex.__class__.__name__})"]
    return []


def _labelled_worktrees(ctx: "C.Ctx", ids: set) -> list:
    """Worktrees labelled for a session, found from files only (no git): the admin folders under each recorded
    project's `.git/worktrees`, and the linked worktrees under the worktree roots, whose `.git` file names
    their admin folder. Each label is a JSON file in that admin folder."""
    admins = set()
    for r in ctx.store.values():
        p = r.get("project") if isinstance(r, dict) else None
        wt_dir = os.path.join(str(p), ".git", "worktrees") if p else None
        if wt_dir and os.path.isdir(wt_dir):
            admins.update(os.path.join(wt_dir, n) for n in os.listdir(wt_dir))
    for root in C.worktree_roots():
        for cand in C._worktree_candidates(root):
            a = C.L._admin_from_file(cand)
            if a:
                admins.add(a)
    out = []
    for a in sorted(admins):
        try:
            with open(os.path.join(a, C.L.LABEL), encoding="utf-8") as fh:
                label = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(label, dict) and str(label.get("session") or "") in ids:
            where = a
            try:
                with open(os.path.join(a, "gitdir"), encoding="utf-8") as fh:
                    where = os.path.dirname(fh.readline().strip()) or a
            except OSError:
                pass
            out.append(where)
    return out


def known_repos(ctx: "C.Ctx") -> dict:
    """{normalised path: path} of the main checkouts dispatch already works in, found from files only: each
    project roles.json names, each main checkout right under a worktree root, and the repository of each linked
    worktree under the worktree roots (its `.git`
    file names its admin folder, whose `commondir` names the repository)."""
    out = {}
    folders = [r.get("project") for r in ctx.store.values() if isinstance(r, dict) and r.get("project")]
    for root in C.worktree_roots():
        folders += C._worktree_candidates(root)
        try:                                # the projects themselves: a main checkout right under the root
            folders += [e.path for e in os.scandir(root) if e.is_dir(follow_symlinks=False)
                        and os.path.isdir(os.path.join(e.path, ".git"))]
        except OSError:
            pass
    for f in folders:
        try:
            gd = GF.admin_of(str(f)) if f and os.path.isdir(str(f)) else None
            main = GF.main_checkout(gd) if gd else None
        except Exception:  # noqa: BLE001 - one unreadable folder never stops the rest
            main = None
        if main and os.path.isdir(main):
            out.setdefault(C._norm(main), main)
    return out


def checkout_of(cwd: str):
    """(top, git folder, main checkout) of the git checkout holding `cwd`, from files only, or None."""
    p = os.path.abspath(cwd)
    while True:
        if os.path.lexists(os.path.join(p, ".git")):
            gd = GF.admin_of(p)
            main = GF.main_checkout(gd) if gd else None
            return (p, gd, main) if gd and main else None
        up = os.path.dirname(p)
        if up == p:
            return None
        p = up


def known_checkout(ctx: "C.Ctx", cwd: str):
    """(top, git folder, main checkout) when `cwd` is in a checkout of a repository dispatch knows (known_repos),
    else None: then nothing about it is read with git at all."""
    found = checkout_of(cwd) if cwd else None
    return found if found and C._norm(found[2]) in known_repos(ctx) else None


def branch_pr(repo: str, branch: str, head: str | None = None, base: str | None = None) -> tuple:
    """(state, number) for the work on `branch` at commit `head`, from the pull requests whose head is that branch
    in this repository (`gh pr list --head <branch> --state all`, asked from the main checkout; one from a fork
    never counts). MERGED only when a pull request merged into `base` (the default branch; one merged into another
    branch of a stack does not count) and its head commit is `head` or holds it, so a reused branch name whose old
    pull request merged does not pass new commits; MERGED-OLDER when one merged but not that; OPEN, CLOSED, or
    (None, None) when there is none. ("?", why) when GitHub could not say."""
    rc, out, err = R.gh(["pr", "list", "--head", branch, "--state", "all", "--limit", "30", "--json",
                         "number,state,headRefOid,isCrossRepository,baseRefName"], cwd=repo,
                        timeout=R.GH_TIMEOUT_S)
    if rc != 0:
        return "?", (err.splitlines()[-1][:160] if err else f"gh exited {rc}")
    try:
        prs = [p for p in json.loads(out or "[]") if isinstance(p, dict) and not p.get("isCrossRepository")]
    except (ValueError, TypeError):
        return "?", "gh printed something that is not JSON"
    by = {}
    for p in prs:
        by.setdefault(str(p.get("state") or "").upper(), []).append(p)
    for p in by.get("MERGED", []):
        oid = str(p.get("headRefOid") or "")
        if not base or str(p.get("baseRefName") or "") != base:
            continue                        # merged into another branch (a stack): not on the default branch
        if head and oid and (oid == head or C.git(repo, "merge-base", "--is-ancestor", head, oid)[0] == 0):
            return "MERGED", p.get("number")
    if by.get("OPEN"):
        return "OPEN", by["OPEN"][0].get("number")
    if by.get("MERGED"):
        return "MERGED-OLDER", by["MERGED"][0].get("number")
    if by.get("CLOSED"):
        return "CLOSED", by["CLOSED"][0].get("number")
    return None, None


def checkout_left(ctx: "C.Ctx", main: str, top: str, git_dir: str, since: float | None = None,
                  pr_of=None) -> list:
    """Why a checkout of a known repository holds work that is not saved and handed on; [] when it holds none.

    Its own folder is read from files only (gitfiles.changes: never git there); in the project's main checkout
    itself (`top` is `main`), only what changed while the session ran counts (`since`). Its branch (read from its
    HEAD file) is then compared from OUTSIDE, in the main checkout, the way the sweep compares branches: settled
    when its commits are on the default branch, or a pull request from this repository merged its head; kept when
    its pull request is open, closed unmerged or merged an older head, its commits are not pushed, or it is pushed
    with no pull request. The main checkout's branch is checked the same way: a commit there that is not on the
    default branch keeps the session (whoever made it). `pr_of(repo, branch, head, base)` as branch_pr (a test passes
    its own)."""
    pr_of = pr_of or branch_pr
    shared = C._norm(top) == C._norm(main)
    where = f"the shared checkout {top}" if shared else f"the worktree {top}"
    if os.path.isdir(top):
        found, unsure = GF.changes(top, git_dir, since=since if shared else None)
        if unsure:
            return [f"{UNCHECKED} ({unsure}: {top})"]
        if found:
            return [f"{len(found)} uncommitted change(s) in {where}{', made while it ran' if shared else ''} "
                    f"(first: {found[0]})"]
    busy = GF.in_progress(git_dir)
    if busy:                                # a paused rebase on a merged commit would otherwise read as settled
        return [f"{where} has a {busy} in progress"]
    branch, sha = GF.head_of(git_dir)
    if not (branch or sha):
        return [f"{UNCHECKED} ({where} names no branch or commit)"]
    head = sha
    if branch:
        rc, out, _ = C.git(main, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
        if rc != 0 or not out:
            return [f"{UNCHECKED} (branch {branch} of {where} could not be read)"]
        head = out.strip()
    target = ctx.target(main)
    if not target:                          # nothing to compare with: absence of evidence is not "merged"
        return [f"{UNCHECKED} (the default branch of {main} could not be found)"]
    if C.unmerged(main, target, head) == 0:
        return chain_left(ctx, main, branch, head, target, on_target=True)
    goal = target
    if not branch:
        return [f"{where} is on a commit that is not on {goal} (no branch)"]
    state, num = pr_of(main, branch, head, target.split("/", 1)[-1])
    if state == "MERGED":
        return chain_left(ctx, main, branch, head, target, on_target=False)
    if state == "OPEN":
        return [f"its pull request #{num} (branch {branch}) is open: merge or close it"]
    if state == "MERGED-OLDER":
        return [f"branch {branch} has commits its merged pull request #{num} did not bring to {goal}"]
    if state == "CLOSED":
        return [f"its pull request #{num} (branch {branch}) was closed without merging, and the branch has "
                f"commits not on {goal}"]
    if state == "?":
        return [f"{UNCHECKED} (GitHub could not say whether branch {branch} has a pull request: {num})"]
    up = C.upstream(main, branch)
    if up is None:
        return [f"branch {branch} has commits that are not pushed and not on {goal}"]
    if C.git(main, "merge-base", "--is-ancestor", head, f"{up[0]}/{up[1]}")[0] != 0:
        return [f"branch {branch} has commits that are not pushed to {up[0]}/{up[1]}"]
    return [f"branch {branch} is pushed but has no pull request and is not on {goal}"]


def _stash_branches(main: str) -> set | None:
    """The branches the repository's stash entries were made on (`WIP on <b>:` / `On <b>:`), read from the main
    checkout; None when git could not say."""
    rc, out, _ = C.git(main, "--no-optional-locks", "stash", "list", "--format=%gs")
    if rc != 0:
        return None
    names = set()
    for ln in out.splitlines():
        for lead in ("WIP on ", "On "):
            if ln.startswith(lead) and ":" in ln:
                names.add(ln[len(lead):].split(":", 1)[0].strip())
    return names


def chain_left(ctx: "C.Ctx", main: str, branch: str | None, head: str, target: str, on_target: bool,
               open_prs=None) -> list:
    """What would break a chain of branches if the session behind `branch` (at `head`) went, [] when nothing:
    the owner's condition that unsynced local work and stacked branches always keep it. Read with git from the main
    checkout only. Kept when:

    - a stash entry was made on its branch;
    - an open pull request has its branch as its base (`open_prs(branch, repo)`, R.open_prs_on; unknown keeps);
    - its head is not on the default branch (its pull request merged a squash of it), and another local or remote
      branch holds its head and has commits not on the default branch (a branch stacked on it), or a local branch
      in its history is neither on the default branch nor in step with its upstream (no upstream is unsynced).

    The default branch itself is no one's stack: it is never checked as a base."""
    open_prs = open_prs or R.open_prs_on
    short = target.split("/", 1)[-1]
    left = []
    stashes = _stash_branches(main)
    if stashes is None:
        return [f"{UNCHECKED} (the stash of {main} could not be read)"]
    if branch and branch in stashes:
        left.append(f"a stash entry was made on branch {branch}")
    if branch and branch != short:
        n, err = open_prs(branch, main)
        if n is None:
            left.append(f"{UNCHECKED} (GitHub could not say whether a pull request is based on {branch}: {err})")
        elif n:
            left.append(f"{n} open pull request(s) are based on branch {branch}")
    if on_target or not branch:
        return left
    rc, out, _ = C.git(main, "for-each-ref", "--contains", head, "--format=%(refname)%00%(objectname)",
                       "refs/heads", "refs/remotes")
    if rc != 0:
        return left + [f"{UNCHECKED} (the branches built on {branch} could not be listed)"]
    for ln in out.splitlines():
        ref, _, tip = ln.partition("\0")
        if tip == head or ref.endswith("/HEAD") or ref in (f"refs/heads/{branch}", f"refs/remotes/{target}"):
            continue
        if C.unmerged(main, target, tip) != 0:
            left.append(f"branch {ref.split('/', 2)[-1]} is built on {branch} and is not on {target}")
            break
    rc, out, _ = C.git(main, "for-each-ref", "--merged", head, "--format=%(refname:short)%00%(upstream:short)",
                       "refs/heads")
    if rc != 0:
        return left + [f"{UNCHECKED} (the branches under {branch} could not be listed)"]
    for ln in out.splitlines():
        b, _, up = ln.partition("\0")
        if b in (branch, short) or C.unmerged(main, target, b) == 0:
            continue
        if not up:
            left.append(f"branch {b}, under {branch}, has commits not on {target} and no upstream")
        elif C.git(main, "merge-base", "--is-ancestor", f"refs/heads/{b}", up)[0] != 0:
            left.append(f"branch {b}, under {branch}, has commits not pushed to {up}")
    return left


def _labelled_admins(ctx: "C.Ctx", ids: set) -> list:
    """(worktree path, admin folder) of each worktree labelled for a session, from files only (as
    _labelled_worktrees)."""
    out = []
    for where in _labelled_worktrees(ctx, ids):
        gd = GF.admin_of(where) if os.path.isdir(where) else None
        if gd is None:                      # a removed worktree: find its admin folder by the gitdir it names
            for r in [r for r in ctx.store.values() if isinstance(r, dict) and r.get("project")] + [None]:
                base = os.path.join(str(r["project"]), ".git", "worktrees") if r else None
                if not base or not os.path.isdir(base):
                    continue
                for n in os.listdir(base):
                    try:
                        with open(os.path.join(base, n, "gitdir"), encoding="utf-8") as fh:
                            if C._norm(os.path.dirname(fh.readline().strip())) == C._norm(where):
                                gd = os.path.join(base, n)
                    except OSError:
                        continue
        out.append((where, gd))
    return out


def _unrecorded_leftovers(ctx: "C.Ctx", entry: dict, now: float, quiet_s: float, pr_of=None) -> list:
    """What a session with no record may leave unfinished. Its folder, when it is in a checkout of a repository
    dispatch knows (known_checkout), by checkout_left; any other folder by plain file reads only (_folder_state:
    a git checkout there is kept unread). Every worktree labelled for it counts too, checked the same way when its
    repository is known. No process ever runs in a session's folder. Anything that cannot be read means kept."""
    try:
        ids = {str(entry.get(k) or "") for k in ("id", "sessionId")} - {""}
        cwd = str(entry.get("cwd") or "")
        known = known_repos(ctx)
        found = checkout_of(cwd) if cwd and os.path.isdir(cwd) else None
        checked = set()
        if found and C._norm(found[2]) in known:
            top, gd, main = found
            left = checkout_left(ctx, main, top, gd, since=_started_s(entry), pr_of=pr_of)
            checked.add(C._norm(top))
        else:
            left = _folder_state(cwd, now, quiet_s)
        for where, gd in _labelled_admins(ctx, ids):
            if C._norm(where) in checked:
                continue
            main = GF.main_checkout(gd) if gd else None
            if main and C._norm(main) in known:
                checked.add(C._norm(where))
                left += checkout_left(ctx, main, where, gd, pr_of=pr_of)
            else:
                left.append(f"its work could not be checked (a worktree labelled for it: {where})")
        return left
    except Exception as e:  # noqa: BLE001 - unknown: keep it
        return [f"{UNCHECKED} ({e.__class__.__name__})"]


def is_sub_label(name) -> bool:
    """Whether a session's title is a sub's by the naming scheme (`sub:<parent>/<task>` by default): one the
    owner opened themselves carries a primary-style title or none."""
    try:
        return bool(R.sub_parent_label(str(name or "")))
    except Exception:  # noqa: BLE001 - not known: treated as the owner's
        return False


CHECK_CACHE_S = 30 * 60               # the tick reuses a kept session's git and GitHub check this long


def _checked_leftovers(ctx, entry, sid, now, quiet_s, checks, pr_of=None) -> list:
    """_unrecorded_leftovers, through `checks` ({sid: {at, left}}, the tick's cache) when one is given: a session
    kept for its work is checked again only every CHECK_CACHE_S, so a pass every few minutes stays cheap."""
    if checks is not None:
        c = checks.get(sid)
        if isinstance(c, dict) and isinstance(c.get("at"), (int, float)) and 0 <= now - c["at"] < CHECK_CACHE_S \
                and isinstance(c.get("left"), list) and c["left"]:
            return list(c["left"])
    left = _unrecorded_leftovers(ctx, entry, now, quiet_s, pr_of)
    if checks is not None:
        checks[sid] = {"at": now, "left": left}
    return left


def judge_unrecorded(entry: dict, ctx: "C.Ctx", now: float, apply=False,
                     paused: str | None = None, hold: str | None = None, grace_s: float = 0.0,
                     checks=None, pr_of=None) -> dict | None:
    """The row for a session in the list that no record names (one dispatch did not start, or whose record is
    gone). Listed so the list can reach empty, with the way to clear it. `apply`: True (from `archive
    --unrecorded`) archives any that pass the checks; "tick" (the close-out pass) archives only a sub by its title
    (is_sub_label), never one that could be the owner's own. The same protections as a recorded session: a
    background session only, no process, not in a paused project, not before revive's turn, quiet (a sub for the
    grace, anything else UNRECORDED_QUIET_S), and no unfinished work (_unrecorded_leftovers). Row extras: `sub`
    (titled as a sub) and `left` (what keeps it, when its work does)."""
    sid = str(entry.get("id") or entry.get("sessionId") or "")
    if not sid:
        return None
    sub = is_sub_label(entry.get("name"))
    row = {"key": sid, "id": sid, "name": entry.get("name") or sid, "role": None, "age_days": None,
           "action": "keep", "reason": "", "unrecorded": True, "sub": sub}
    if entry.get("kind") != "background":
        row["reason"] = "not started by dispatch, an interactive session: close its tab yourself"
        return row
    # Stricter than a recorded session: any state but ended (a row still starting has no pid yet) is running.
    if ctx.alive(entry) or entry.get("pid") or R._state(entry) != "ended":
        row["reason"] = "not started by dispatch, still running or starting"
        return row
    if paused:
        row["reason"] = f"not started by dispatch, and its project is paused (paused_projects: {paused})"
        return row
    if hold:
        row["reason"] = f"not started by dispatch, ended, but {hold}"
        return row
    seen = [x for x in (R.last_active(entry), _started_s(entry)) if x is not None]
    quiet = max(grace_s, SUB_QUIET_S) if sub else max(grace_s, UNRECORDED_QUIET_S)
    if not seen or now - max(seen) < quiet:
        ago = f"{(now - max(seen)) / 3600:.1f} h ago" if seen else "at an unknown time"
        row["reason"] = (f"not started by dispatch, ended, but started or active {ago} (a sub with no record waits "
                         f"{quiet / 60:g} min)" if sub else
                         f"not started by dispatch, ended, but started or active {ago} (one with no record waits "
                         f"{UNRECORDED_QUIET_S // 3600} h: it may be your own primary)")
        return row
    left = _checked_leftovers(ctx, entry, sid, now, UNRECORDED_QUIET_S, checks, pr_of)
    if left:
        row["reason"] = "not started by dispatch, unfinished work remains: " + "; ".join(left[:3])
        row["left"] = left
        return row
    if apply is True or (apply == "tick" and sub):
        row.update(action="archive", reason="not started by dispatch, ended, its work saved and merged or none "
                   "left" + (" (titled as a sub)" if sub else ""))
    elif apply == "tick":
        row["reason"] = (f"not started by dispatch, ended, no unfinished work, but not titled as a sub, so it may be "
                         f"your own session: {UNRECORDED_HOW}")
    else:
        row["reason"] = f"not started by dispatch, ended: {UNRECORDED_HOW}"
    return row


def days_setting(explicit=None) -> float:
    """The age to use: an explicit `--older-than`, else dispatch.archive_after_days, else (for the command
    only) the default. 0 from the setting means off for automatic use."""
    if explicit is not None:
        return float(explicit)
    return float(R.setting("archive_after_days")) or float(DEFAULT_COMMAND_DAYS)


def summary(rows: list, applied: bool) -> str:
    n = sum(r["action"] == "archive" for r in rows)
    shut = sum(r["action"] == "close" for r in rows)
    done = sum(r.get("result") == "archived" for r in rows)
    failed = sum(str(r.get("result", "")).startswith("error") for r in rows)
    closed = (f", {shut} record(s) of sessions no longer listed {'closed' if applied else 'would be closed'}"
              if shut else "")
    if applied:
        return f"{done} archived, {failed} failed, {len(rows) - n - shut} kept{closed}."
    return f"{n} would be archived, {len(rows) - n - shut} kept{closed} (dry run: nothing changed)."


def kept_reasons(rows: list) -> dict:
    """{short reason: count} over the kept rows, for the tick's report: the reason up to its first colon or
    comma, so twenty `still running` rows are one line."""
    out: dict = {}
    for r in rows:
        if r.get("action") in ("archive", "close") and r.get("result") in (None, "archived", "closed"):
            continue
        why = str(r.get("reason") or "kept")
        short = why.split(":")[0].split(",")[0].strip() or "kept"
        out[short] = out.get(short, 0) + 1
    return out


KEPT_HOW = {          # short reason -> what clears that group, for `archive --all`
    "not started by dispatch": UNRECORDED_HOW,
    "not in the session list": "a record whose session is gone; closed once it is finished and left no work",
    "its project's newest primary": "kept until a newer primary or a handoff retires it",
    "an interactive session": "close its tab yourself",
}


def kept_lines(rows: list) -> list:
    """`Kept (N), by reason:` and one line per short reason, largest first, with what clears it."""
    groups = kept_reasons(rows)
    if not groups:
        return []
    out = [f"Kept ({sum(groups.values())}), by reason:"]
    for why, n in sorted(groups.items(), key=lambda x: (-x[1], x[0])):
        how = next((h for k, h in KEPT_HOW.items() if why.startswith(k)), "")
        out.append(f"  {n}  {why}" + (f" ({how})" if how else ""))
    return out
