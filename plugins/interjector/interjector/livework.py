"""What a running session's work is, so nothing that removes a worktree or deletes a branch touches it.

The close-out pass (`tick-closeout`), `sweep`, `close`, `done`, `merge` and the tick's settling of `reconcile`
findings all remove worktrees and delete local or remote branches. Each asks a Guard first, and keeps what it
names, with the reason in its own "kept" line. The guard keeps:

  - a worktree in which a queue job runs or waits (the queue knows the job's folder);
  - a worktree that is the working folder of a live session, or of a live session's sub (a folder inside it
    counts), and one labelled for a live session;
  - a branch checked out in such a worktree, recorded by a running session (a `branch` in its record, or the
    label of its worktree), or with an open pull request;
  - everything, when the session list could not be read: any worktree may be in use then.

"Contained in the default branch" says nothing here: a branch cut a minute ago has no commits of its own and is
contained too. Standard library only.
"""
from __future__ import annotations

import gk_grants as GR  # noqa: E402
import ij_labels as L  # noqa: E402
from interjector import jobq as JQ  # noqa: E402
from interjector import roles as R  # noqa: E402

UNREADABLE = "the session list could not be read, so any worktree may be in use"


def _ids(e: dict) -> set:
    return {str(e.get("id") or ""), str(e.get("sessionId") or "")} - {""}


def _inside(folder: str, path: str) -> bool:
    """`folder` is `path` or a folder under it."""
    return folder == path or GR._under(folder, path)


def _alive(e) -> bool:
    from interjector import cleanup as C
    return C.listed_alive(e)


def _who(e: dict) -> str:
    return str(e.get("name") or e.get("id") or e.get("sessionId") or "a session")


def _linked(repo: str) -> list:
    """The linked worktrees of a repository, each with its label (what cleanup.Ctx.worktrees gives)."""
    rows = []
    for wt in L.linked_worktrees(repo):
        if wt["main"] or wt.get("bare"):
            continue
        wt["label"] = None if wt["missing"] else L.read(wt["path"])
        rows.append(wt)
    return rows


class Guard:
    """One pass's picture of the live work. `entries` is the session list (None when it could not be read),
    `store` the roles store, `jobs` the queue ({"running": [...], "waiting": [...]}, read when not given).
    `ignore` on each check is a set of session ids whose own work the caller is acting for (the session being
    closed): they never count as another session's."""

    def __init__(self, entries, store=None, jobs=None, alive=None, open_prs=None, worktrees=None):
        self.entries = None if entries is None else [e for e in entries if isinstance(e, dict)]
        self.store = R.load() if store is None else store
        self._jobs = jobs
        self.alive = alive or _alive
        self._open_prs = open_prs or R.open_prs_from       # (branch, repo) -> (count, error)
        self._worktrees = worktrees or _linked              # repo -> [{path, branch, label, missing}]
        self._pr_cache: dict = {}

    @classmethod
    def current(cls, entries) -> "Guard":
        return cls(entries)

    # ---- the queue ------------------------------------------------------------------------------------
    def jobs(self) -> list:
        if self._jobs is None:
            try:
                self._jobs = JQ.load()
            except Exception:  # noqa: BLE001 - an unreadable queue is an empty one, as the queue itself treats it
                self._jobs = {"running": [], "waiting": []}
        return [(state, j) for state in ("running", "waiting") for j in self._jobs.get(state) or []
                if isinstance(j, dict) and j.get("cwd")]

    def job_reason(self, path: str) -> str | None:
        n = GR.norm(path)
        for state, j in self.jobs():
            if _inside(GR.norm(str(j["cwd"])), n):
                return f"a queue job is {state} in it (#{j.get('id')} {j.get('label') or 'job'})"
        return None

    # ---- sessions -------------------------------------------------------------------------------------
    def live(self, ignore=()) -> list:
        return [e for e in self.entries or () if self.alive(e) and not (_ids(e) & set(ignore or ()))]

    def session_reason(self, path: str, ignore=()) -> str | None:
        if self.entries is None:
            return UNREADABLE
        n = GR.norm(path)
        for e in self.live(ignore):
            if e.get("cwd") and _inside(GR.norm(str(e["cwd"])), n):
                return f"a running session works in it ({_who(e)})"
        return None

    def label_reason(self, label, ignore=()) -> str | None:
        """A worktree labelled for a session that runs (the label is how dispatch knows whose it is)."""
        who = str((label or {}).get("session") or "")
        if not who or who in set(ignore or ()):
            return None
        for e in self.live(ignore):
            if who in _ids(e) or who == str(e.get("name") or ""):
                return f"it is labelled for the running session {_who(e)}"
        for key, rec in self.store.items():
            if isinstance(rec, dict) and who in (key, str(rec.get("sessionId") or "")) and self.entries:
                e = R.entry_for(self.entries, key, rec)
                if e is not None and self.alive(e) and not (_ids(e) & set(ignore or ())):
                    return f"it is labelled for the running session {_who(e)}"
        return None

    def worktree_reason(self, path: str, label=None, ignore=()) -> str | None:
        """Why a worktree must stay, or None. Queue first: that is the work a stopped session leaves running."""
        return self.job_reason(path) or self.session_reason(path, ignore) or self.label_reason(label, ignore)

    # ---- branches -------------------------------------------------------------------------------------
    def recorded_by(self, branch: str, ignore=()) -> str | None:
        """A running session whose record names `branch` as its own."""
        for key, rec in self.store.items():
            if not isinstance(rec, dict) or branch not in (rec.get("branch"), rec.get("head")):
                continue
            e = R.entry_for(self.entries or [], key, rec) if self.entries else None
            if e is not None and self.alive(e) and not (_ids(e) & set(ignore or ())):
                return f"{_who(e)}, a running session, recorded it as its branch"
        return None

    def open_pr_reason(self, repo: str, branch: str) -> str | None:
        key = (GR.norm(repo), branch)
        if key not in self._pr_cache:
            self._pr_cache[key] = self._open_prs(branch, repo)
        n, err = self._pr_cache[key]
        if n is None:
            return f"could not check its pull requests ({err})"
        return f"{n} open pull request{'s' if n != 1 else ''} come{'' if n != 1 else 's'} from it" if n else None

    def branch_reason(self, repo: str, branch: str, worktrees=None, ignore=()) -> str | None:
        """Why a local or remote branch must stay, or None: checked out in a worktree that stays, recorded by a
        running session, or with an open pull request. `worktrees`: [{path, branch, label}] of its repository."""
        if not branch:
            return None
        if self.entries is None:
            return UNREADABLE
        rows = worktrees if worktrees is not None else self._worktrees(repo)
        for w in rows:
            if w.get("branch") == branch and not w.get("missing"):
                why = self.worktree_reason(w["path"], w.get("label"), ignore)
                if why:
                    return f"checked out in {w['path']}, where {why}"
        return self.recorded_by(branch, ignore) or self.open_pr_reason(repo, branch)
