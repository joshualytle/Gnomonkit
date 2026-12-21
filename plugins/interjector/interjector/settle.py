"""The tick settles what `reconcile` finds safe, instead of listing it for a session to settle.

`reconcile` (interjector/reconcile.py) finds work that looks finished but was never closed out. Most of it needs a
judgement (a green pull request, an issue a merged pull request names, a claim). Three kinds do not, when the
evidence is the strongest kind, and the tick's close-out pass (dispatch.py `tick_closeout`) settles them:

  worktree        its folder is gone (`git worktree prune`), or it is clean (nothing uncommitted, nothing
                  untracked, no ignored file but caches and build output), its branch is contained in the
                  default branch or its pull request merged at this head, no running session works in it
                  (reconcile already leaves those out), and its HEAD has not moved for QUIET_S: `git worktree
                  remove` (never --force), then its branch as below;
  local-branch    its pull request merged at this head, or it is contained in the default branch and is not
                  the default branch's own tip (a branch just cut, with no commits yet), and it is checked out
                  nowhere (reconcile leaves those out): `git branch -D`;
  remote-branch   only one whose own pull request merged at this head: deleted with a lease on that sha, so a
                  push since the check makes the remote refuse. A remote branch merely contained in the default
                  branch (a long-lived branch behind it, someone's fresh branch) stays listed.

Never settled: a branch whose pull request was closed without merging (its commits are on no branch), a
worktree with any change or with ignored files that are not a cache, one used in the last QUIET_S, a project
whose reconcile check failed or hit a cap, and anything git cannot re-check just before the act. Every act is
re-checked against the repository first and written to the audit log with the sha. dispatch.cleanup = off or
ask settles nothing (report only). Standard library only.
"""
from __future__ import annotations

import os

import gk_grants as GR  # noqa: E402
from interjector import cleanup as C
from interjector import gitfiles as GF

QUIET_S = 3600          # a worktree whose HEAD moved in the last hour may be someone's work in progress
KINDS = ("worktree", "local-branch", "remote-branch")
SAFE_HOW = ("contained", "merged")


def _contained(repo: str, ref: str, target: str) -> bool:
    return C.git(repo, "merge-base", "--is-ancestor", ref, target)[0] == 0


def moved_at(path: str) -> float | None:
    """When a worktree's HEAD last moved, from its admin folder's files (logs/HEAD, else HEAD): no git runs in it."""
    gd = GF.admin_of(path)
    if not gd:
        return None
    for name in ("logs/HEAD", "HEAD"):
        try:
            return os.path.getmtime(os.path.join(gd, name))
        except OSError:
            continue
    return None


def head_ref(path: str) -> str | None:
    """What a worktree's HEAD names, from its HEAD file: refs/heads/<branch>, or the commit when detached. Resolved
    by git in the main checkout, never in the worktree."""
    gd = GF.admin_of(path)
    if not gd:
        return None
    br, sha = GF.head_of(gd)
    return "refs/heads/" + br if br else sha


def permanent(repo: str, branch: str, target: str | None) -> bool:
    """The default branch (`target`'s name, or the remote's HEAD) or one on dispatch.keep_branches: never settled."""
    from interjector import roles as R
    keep = {b.strip() for b in str(R.setting("keep_branches")).split(",") if b.strip()}
    if target:
        keep.add(target.split("/", 1)[-1])
    rc, head, _ = C.git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if rc == 0 and "/" in head:
        keep.add(head.split("/", 1)[1])
    return branch in keep


def chain_reason(repo: str, branch: str, sha: str | None, target: str | None, remote: bool = False) -> str | None:
    """The owner's condition (#991, #996): a branch whose going could break a chain of branches stays. Read with git
    in the main checkout (archive.chain_left): a stash entry made on it, an open pull request based on it, and, when
    its head is not on the default branch (a squash merge), another branch built on it or a branch under it that is
    out of step with its upstream. For a remote branch, also a local branch of the same name with commits the remote
    lacks. Anything git or GitHub cannot say keeps it."""
    from interjector import archive as A
    if not sha or not target:
        return "its head or the default branch could not be read"
    on_target = _contained(repo, sha, target)
    left = A.chain_left(None, repo, branch, sha, target, on_target)
    if remote and C._ref_exists(repo, "refs/heads/" + branch):
        if C.git(repo, "merge-base", "--is-ancestor", "refs/heads/" + branch, sha)[0] != 0:
            left.append(f"the local branch {branch} has commits that were never pushed to it")
    return "; ".join(left) if left else None


def worktree_keepers(path: str) -> tuple:
    """(changes, ignored files that are not a cache, unsure reason or None) of a worktree, read from its files
    (gitfiles.changes; git is asked only `check-ignore --no-index` and `diff-index --cached`, from outside it, with
    the fsmonitor off). A worktree's own config can name a command git would run in it: git never runs there."""
    ignored: list = []
    found, unsure = GF.changes(path, kept_ignored=ignored)
    keep = []
    for rel in ignored:
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        if not parts or not any(p in CACHE_DIRS for p in parts) and not rel.endswith((".pyc", ".pyo")):
            keep.append(rel)
    return found, keep, unsure


def _still_finished(repo: str, ref: str, f: dict) -> bool:
    """Re-check the finding's evidence against the repository now: the ref still points at the sha reconcile
    saw, and (when it was `contained`) it is still contained in the target."""
    facts = f.get("facts") or {}
    rc, sha, _ = C.git(repo, "rev-parse", "--verify", "-q", ref)
    if rc != 0 or (facts.get("sha") and sha != facts["sha"]):
        return False
    if facts.get("how") == "contained":
        return bool(facts.get("target")) and _contained(repo, ref, facts["target"])
    return facts.get("how") == "merged"


def plan(findings: list, now: float | None = None) -> list:
    """[(finding, action)] for the findings the tick may settle; action is what it would do."""
    import time
    now = time.time() if now is None else now
    out = []
    for f in findings or []:
        if not isinstance(f, dict) or f.get("kind") not in KINDS or not f.get("path"):
            continue
        facts = f.get("facts") or {}
        if f["kind"] == "worktree":
            if facts.get("prunable"):
                out.append((f, "prune"))
                continue
            if facts.get("how") not in SAFE_HOW or facts.get("dirty") != 0:
                continue
            moved = moved_at(f["item"])
            if moved is None or now - moved < QUIET_S:
                continue
            out.append((f, "remove worktree"))
        elif f["kind"] == "local-branch":
            how = facts.get("how")
            if facts.get("branch") and (how == "merged" or (how == "contained" and facts.get("sha")
                                                            and facts["sha"] != facts.get("tip"))):
                out.append((f, "delete branch"))
        elif f["kind"] == "remote-branch":
            # Only a branch whose own pull request merged at this very head: a branch merely contained in the
            # default branch may be a long-lived one that sits behind it, or someone's freshly cut branch.
            if facts.get("how") == "merged" and facts.get("sha") and facts.get("branch"):
                out.append((f, "delete remote branch"))
    return out


CACHE_DIRS = {"__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv",
              "venv", "dist", "build", "target", ".gradle", ".dart_tool", ".next", ".turbo", ".cache", "coverage"}


def ignored_keepers(path: str) -> list | None:
    """Ignored files removing the worktree would delete that are not a known cache or build folder (a .env, local
    notes): such a worktree is kept. None when its files could not be read for certain."""
    _found, keep, unsure = worktree_keepers(path)
    return None if unsure else keep


def _act(f: dict, action: str, guard=None, holder=None) -> str:
    repo, facts = f["path"], f.get("facts") or {}
    br = facts.get("branch")
    if action == "prune":
        rc, _, err = C.git(repo, "worktree", "prune")
        return "pruned" if rc == 0 else "error: " + err[:200]
    if guard is not None:
        # A running session's work is never settled: a queue job or a live session in the worktree, a branch a
        # running session recorded or an open pull request carries ("contained in the default branch" says
        # nothing about a branch cut a minute ago). The queue is read again here, not as of the plan.
        guard._jobs = None
        if action == "remove worktree":
            why = guard.worktree_reason(f["item"], C.L.read(f["item"]) if os.path.isdir(f["item"]) else None)
        elif br and action in ("delete branch", "delete remote branch"):
            why = guard.branch_reason(repo, br)
        else:
            why = None
        if why:
            return "kept: " + why
    if action == "remove worktree":
        # Every check reads the worktree's files; git runs only in the main checkout (`repo`). The folder goes to the
        # holding area (a rename, so it can be put back) and `git worktree prune` drops its record: never `git
        # worktree remove`, which runs `git status` inside it.
        wpath = f["item"]
        gd = GF.admin_of(wpath)
        if not gd:
            return "kept: its git folder could not be found from its files"
        if os.path.exists(os.path.join(gd, "locked")):
            return "kept: it is locked (`git worktree lock`)"
        if os.path.exists(os.path.join(gd, "index.lock")):
            return "kept: git is writing its index (index.lock): a commit or an add is under way"
        if br and permanent(repo, br, facts.get("target")):
            return f"kept: {br} is the default branch or on the keep_branches list"
        found, extra, unsure = worktree_keepers(wpath)
        if found:
            return "kept: it has changes now"
        if unsure:
            return "kept: its files could not be read for certain (" + unsure[:120] + ")"
        if extra:
            return "kept: ignored files that are not a cache would go with it: " + ", ".join(extra[:3])
        busy = GF.in_progress(GF.admin_of(wpath) or "")
        if busy:
            return f"kept: a {busy} is in progress in it"
        ref = head_ref(wpath)
        if not ref or not _still_finished(repo, ref, f):
            return "kept: its head moved since the check"
        why = chain_reason(repo, br, facts.get("sha"), facts.get("target")) if br else None
        if why:
            return "kept: " + why
        dest = (holder or C.Holder()).hold(wpath)
        rc, _, err = C.git(repo, "worktree", "prune")
        still = [w for w in C.L.linked_worktrees(repo) if C._norm(w["path"]) == C._norm(wpath)]
        if rc != 0 or still:
            why = (f"`git worktree prune` exited {rc}: {err[:120]}" if rc != 0 else
                   f"git kept its record ({'locked: ' + str(still[0]['locked']) if still[0].get('locked') else 'still registered'})")
            return f"error: its folder was moved to {dest}, but {why}; move it back or prune by hand"
        # The files can be put back; the worktree record (index, HEAD, its own config) was pruned with it, so a
        # restored folder is re-attached with `git worktree add`, not `repair`.
        out = "removed: folder moved to " + dest + " (files restorable; the worktree record was pruned)"
        why = guard.branch_reason(repo, br) if guard is not None and br else None
        if why:
            out += f", branch {br} kept ({why})"
        elif br and _still_finished(repo, "refs/heads/" + br, f):
            rc, _, err = C.git(repo, "branch", "-D", br)
            out += f", branch {br} deleted" if rc == 0 else f", branch {br} kept ({err[:120]})"
        return out
    if action in ("delete branch", "delete remote branch") and permanent(repo, br, facts.get("target")):
        return f"kept: {br} is the default branch or on the keep_branches list"
    if action == "delete branch":
        if not _still_finished(repo, "refs/heads/" + br, f):
            return "kept: it changed since the check"
        why = chain_reason(repo, br, facts.get("sha"), facts.get("target"))
        if why:
            return "kept: " + why
        rc, _, err = C.git(repo, "branch", "-D", br)
        return "deleted" if rc == 0 else "error: " + err[:200]
    if action == "delete remote branch":
        why = chain_reason(repo, br, facts.get("sha"), facts.get("target"), remote=True)
        if why:
            return "kept: " + why
        # The remote is asked, not the last fetch: already gone (the merge removed it) is settled, a tip that is
        # not the one reconcile saw is kept, and a delete the remote refuses is kept, never a failed step. The
        # delete carries a lease on the tip just read.
        return C.delete_remote_branch(repo, "origin", br, expect=facts["sha"])
    return "skipped"


def run(findings: list, apply: bool, by: str = "tick", guard=None) -> list:
    """Rows {project, kind, item, action, result} for every finding the tick may settle; with `apply`, each is
    acted on (one failure never stops the rest) and audited. `guard` (livework.Guard) says what a running
    session's work is; without one, the session list is read now (an unreadable list keeps everything)."""
    rows = []
    if apply and guard is None:
        from interjector import livework as LW
        guard = LW.Guard(GR.fetch_sessions())
    holder = C.Holder()
    for f, action in plan(findings):
        row = {"project": f.get("project"), "kind": f["kind"], "item": f["item"], "action": action}
        if apply:
            try:
                row["result"] = _act(f, action, guard, holder)
            except Exception as e:  # noqa: BLE001 - one failure never stops the rest
                row["result"] = f"error: {e.__class__.__name__}"
            GR.audit_append({"event": "settle", "by": by, "kind": f["kind"], "item": f["item"],
                             "project": f.get("project"), "action": action, "result": row["result"],
                             "evidence": f.get("evidence"), "sha": (f.get("facts") or {}).get("sha"),
                             "branch": (f.get("facts") or {}).get("branch")})
        else:
            row["result"] = "would " + action
        rows.append(row)
    return rows


def settled(rows: list) -> int:
    return sum(str(r.get("result", "")).startswith(("removed", "moved", "pruned", "deleted")) for r in rows)


def hand_orphans(findings: list, entries, store=None) -> list:
    """Hand each branch nobody can be shown to have finished (reconcile's `branch-orphan`) to its project's session,
    once per branch head: a brief in dispatch/handoffs/ and a note to the project's running primary, else pending
    for its next session (cleanup.hand_off and its ledger). Nothing is deleted. Rows {project, item, result}."""
    orphans = [f for f in findings or [] if isinstance(f, dict) and f.get("kind") == "branch-orphan" and f.get("path")]
    if not orphans:
        return []
    ctx = C.Ctx(entries=entries, store=store, fetch=False, by="settle")
    rows = []
    for f in orphans:
        facts = f.get("facts") or {}
        it = C._item("branch-orphan", C.HANDOFF, f.get("evidence") or "", None, None, f["path"],
                     branch=facts.get("branch") or f["item"], repo=f["path"], head=facts.get("sha"),
                     where=facts.get("where"), age_days=facts.get("age_days"), suggest=f.get("suggest"))
        try:
            res = C.hand_off(ctx, it)
        except Exception as e:  # noqa: BLE001 - one failure never stops the rest
            res = f"error: {e.__class__.__name__}"
        rows.append({"project": f.get("project"), "item": f["item"], "result": res})
    return rows
