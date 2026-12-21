"""`dispatch.py reconcile`: a read-only check for work that looks finished but was never closed out.

Every rule about closing out (merge with --delete-branch, `done`, release the claim, close the item) is
something a session can skip. When it does, the leftover is silent: a merged branch still on the remote,
a worktree nobody will come back to, an item that looks taken, a pull request green for days. This pass
finds them, per project, and says the one command that settles each. It changes nothing; the only write
to a repository is `git fetch --prune` (skipped with --no-fetch).

Kinds:
  pr-green        an open pull request, not a draft, every check passed and GitHub says it merges cleanly
                  (an UNKNOWN merge state is never reported, so the finding does not flicker)
  issue-done      an open issue a merged pull request names without a closing keyword
  remote-branch   a remote branch whose pull request merged into the default branch at that same head, or that
                  is contained in the default branch; never one an open pull request uses as head or base (one
                  closed without merging, or merged into another branch, is a branch-orphan)
  local-branch    a local branch merged into the default branch, or whose pull request merged at its head
  worktree        a linked worktree whose branch is finished as above, or whose folder is gone; never
                  one a running session works in. Whether it has changes is read from its files
                  (gitfiles.changes): no git command runs in a worktree
  branch-orphan   a local or remote branch with commits not on the default branch, no pull request merged at
                  its head and none open, checked out nowhere: nobody can be shown to have finished it. The
                  close-out pass hands each to the project's session once (settle.hand_orphans), never deletes it
  branch-count    a project holding more branches than dispatch.branch_limit (local or on origin, the default
                  branch left out); every project's counts are in the result's `counts`
  item-orphaned   a work item claimed on this machine by a session no longer running (core's `work list`)
  sub-undone      a sub dispatch started whose session ended without `done` and that nothing settled
  retired-open    a primary a handoff retired that is still open
  queue-stale     a heavy-job queue entry waiting or running in a folder that no longer exists

Projects: the folders of dispatch's session records and the current folder, plus every repository under
the projects root with --all. Each finding is keyed project|kind|item; `new` marks one the last run did not
have. The result is written to $GNOMONKIT_HOME/dispatch/reconcile.json, which `poll` and the SessionStart
hook read. Exit 0 nothing found, 1 findings or a partial result (a list hit its cap: the note says which),
2 a check could not run.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gk_grants as GR  # noqa: E402
from interjector import gitfiles as GF  # noqa: E402
from interjector import roles as R  # noqa: E402

KINDS = ("pr-green", "issue-done", "item-orphaned", "sub-undone", "retired-open", "remote-branch",
         "local-branch", "worktree", "branch-orphan", "branch-count", "queue-stale")
PR_LIMIT = 200
ISSUE_LIMIT = 500
MERGED_WITHIN_DAYS = 30
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_REF = re.compile(r"(?<![\w/])#(\d{1,7})\b")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PR_FIELDS = ("number,title,state,headRefName,headRefOid,baseRefName,isDraft,mergeable,statusCheckRollup,"
             "isCrossRepository,body,closingIssuesReferences,mergedAt")


def result_path() -> Path:
    return Path(GR.gnomonkit_home()) / "dispatch" / "reconcile.json"


def load_result() -> dict:
    try:
        data = json.loads(result_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def git(cwd, *args, timeout: float = 120) -> tuple:
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return 1, "", e.__class__.__name__
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def _gh_json(args, cwd, cache: bool = False):
    rc, out, err = R.gh(args, cwd=cwd, timeout=120, cache=cache)
    if rc != 0:
        return None, (err or f"gh exited {rc}").splitlines()[-1][:200] if (err or rc) else "gh failed"
    try:
        return json.loads(out or "null"), None
    except ValueError:
        return None, "gh printed something that is not JSON"


class Result:
    def __init__(self):
        self.findings, self.partial, self.errors = [], [], []
        self.counts: dict = {}              # project -> {path, branches, worktrees}

    def add(self, project, kind, item, evidence, suggest, path=None, **facts):
        """`facts`: what the tick needs to settle a finding by itself (interjector/settle.py): `how` a branch is
        finished (contained, merged, closed), its `branch`, `sha`, the `target` and its `tip`, a worktree's
        `dirty` count or `prunable`."""
        f = {"project": project, "path": path, "kind": kind, "item": str(item), "evidence": evidence,
             "suggest": suggest}
        if facts:
            f["facts"] = facts
        self.findings.append(f)

    def extend(self, other: "Result"):
        self.findings += other.findings
        self.partial += other.partial
        self.errors += other.errors
        self.counts.update(other.counts)


# ---- which projects -------------------------------------------------------------------------------------------
def projects(store: dict, cwd: str, extra=(), all_root: bool = False) -> list:
    """Repository roots to check: dispatch's records, the current folder, --project, and with all_root every
    repository directly under the projects root. A linked worktree counts as its main repository."""
    cands = [str(r.get("project")) for r in store.values() if isinstance(r, dict) and r.get("project")]
    cands += [cwd, *extra]
    if all_root:
        root = os.path.expanduser(os.environ.get("CLAUDE_PLUGIN_OPTION_PROJECTS_ROOT")
                                  or os.environ.get("GNOMONKIT_PROJECTS_ROOT") or "")
        if root and os.path.isdir(root):
            cands += [os.path.join(root, d) for d in sorted(os.listdir(root))
                      if os.path.exists(os.path.join(root, d, ".git"))]
    out, seen = [], set()
    for c in cands:
        if not c or not os.path.isdir(c):
            continue
        rc, common, _ = git(c, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if rc != 0:
            continue
        top = os.path.dirname(common.rstrip("/\\")) if common.rstrip("/\\").endswith(".git") else None
        if not top:
            continue
        key = GR.norm(top)
        if key not in seen:
            seen.add(key)
            out.append(top)
    return out


# ---- one repository -------------------------------------------------------------------------------------------
def _lines(out: str) -> list:
    return [x for x in out.splitlines() if x.strip()]


def _worktrees(path) -> list:
    rc, out, _ = git(path, "worktree", "list", "--porcelain")
    wts, cur = [], {}
    for line in (out.splitlines() if rc == 0 else []) + [""]:
        if not line.strip():
            if cur:
                wts.append(cur)
            cur = {}
            continue
        k, _, v = line.partition(" ")
        cur[k] = v or True
    return wts


def _green(pr: dict) -> bool:
    checks = pr.get("statusCheckRollup") or []
    if not checks or pr.get("mergeable") != "MERGEABLE" or pr.get("isDraft"):
        return False
    for c in checks:
        st = c.get("conclusion") or c.get("state") or ""
        if st not in GREEN:
            return False
    return True


def _age_s(iso, now: float | None = None) -> float | None:
    """Seconds since a UTC ISO time (GitHub's and dispatch's `...Z` stamps)."""
    try:
        t = calendar.timegm(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError, OverflowError):
        return None
    return (time.time() if now is None else now) - t


def _age_days(iso) -> float | None:
    s = _age_s(iso)
    return None if s is None else s / 86400


def age_text(iso, now: float | None = None) -> str | None:
    s = _age_s(iso, now)
    if s is None or s < 0:
        return None
    if s < 3600:
        return f"{int(s // 60)} min"
    if s < 2 * 86400:
        return f"{int(s // 3600)} h"
    return f"{int(s // 86400)} days"


def check_repo(path: str, live_cwds: list, fetch: bool = True) -> Result:
    res = Result()
    name = os.path.basename(path.rstrip("/\\"))
    if fetch:
        git(path, "fetch", "-q", "--prune", "origin", timeout=180)
    rc, head, _ = git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    default = head.split("/", 1)[1] if rc == 0 and "/" in head else None
    # The name and the default branch do not change with the work: the pace keeps this answer for hours.
    repo, err = _gh_json(["repo", "view", "--json", "nameWithOwner,defaultBranchRef"], path, cache=True)
    on_github = repo is not None
    if on_github:
        default = ((repo.get("defaultBranchRef") or {}).get("name")) or default
    if not default:
        rc, _, _ = git(path, "rev-parse", "--verify", "-q", "refs/remotes/origin/main")
        default = "main" if rc == 0 else None
    if not default:
        return res                          # no remote default branch: nothing can be called finished
    target = f"origin/{default}"
    prs, open_prs = [], []
    if on_github:
        # Open pull requests are listed on their own: missing one would call its branch finished, so a list that
        # hits its cap is a partial result. The recent merged and closed ones only add evidence (a branch whose
        # pull request is older is still caught by being contained in the default branch).
        open_prs, err = _gh_json(["pr", "list", "--state", "open", "--limit", str(PR_LIMIT), "--json", PR_FIELDS],
                                 path)
        if open_prs is None:
            res.errors.append({"project": name, "check": "pull requests", "error": err})
            return res                      # without the open ones, no branch can safely be called finished
        if len(open_prs) >= PR_LIMIT:
            res.partial.append({"project": name, "note": f"more than {PR_LIMIT} open pull requests: branches were "
                                "not checked"})
            return res
        prs, err = _gh_json(["pr", "list", "--state", "all", "--limit", str(PR_LIMIT), "--json", PR_FIELDS], path)
        prs = prs or []
    own = [p for p in prs if not p.get("isCrossRepository")]
    open_prs = [p for p in open_prs if not p.get("isCrossRepository")]
    open_heads = {p.get("headRefName") for p in open_prs}
    # Permanent branches of a promotion chain (dev, test, beta, main...) are never finished work: the keep list
    # (setting keep_branches), and any branch that is the base of an open or merged pull request.
    keep = {b.strip() for b in str(R.setting("keep_branches")).split(",") if b.strip()}
    bases = {p.get("baseRefName") for p in open_prs} | {p.get("baseRefName") for p in own} | keep
    by_head = {}
    for p in sorted(own, key=lambda p: p.get("number") or 0):
        by_head[p.get("headRefName")] = p

    for p in open_prs:
        if _green(p):
            res.add(name, "pr-green", f"PR #{p['number']}", "open, not a draft, every check passed, merges cleanly",
                    f"merge it (`dispatch.py merge {p['number']}`) or say why not", path)

    if on_github:
        named = {}
        for p in own:
            if p.get("state") != "MERGED":
                continue
            age = _age_days(p.get("mergedAt"))
            if age is not None and age > MERGED_WITHIN_DAYS:
                continue
            closes = {str(c.get("number")) for c in p.get("closingIssuesReferences") or [] if isinstance(c, dict)}
            for n in _REF.findall(f"{p.get('title') or ''}\n{p.get('body') or ''}"):
                if n not in closes and n != str(p.get("number")):
                    named.setdefault(n, p["number"])
        if named:
            issues, err = _gh_json(["issue", "list", "--state", "open", "--limit", str(ISSUE_LIMIT), "--json",
                                    "number"], path)
            if issues is None:
                res.errors.append({"project": name, "check": "issues", "error": err})
            else:
                if len(issues) >= ISSUE_LIMIT:
                    res.partial.append({"project": name, "note": f"only {ISSUE_LIMIT} open issues were read"})
                open_n = {str(i.get("number")) for i in issues}
                for n, by in sorted(named.items(), key=lambda kv: int(kv[0])):
                    if n in open_n:
                        res.add(name, "issue-done", f"#{n}", f"merged PR #{by} names it without closing it",
                                f"if PR #{by} finished it, close it (`gnomonkit work close {n}` or `gh issue close "
                                f"{n}`); if not, leave it", path)

    rc, out, _ = git(path, "for-each-ref", "refs/remotes/origin", "--format=%(refname:short)%09%(objectname)")
    remote = dict(x.split("\t", 1) for x in _lines(out) if "\t" in x) if rc == 0 else {}
    rc, out, _ = git(path, "branch", "-r", "--merged", target, "--format=%(refname:short)")
    rmerged = set(_lines(out)) if rc == 0 else set()
    rc, out, _ = git(path, "branch", "--merged", target, "--format=%(refname:short)")
    lmerged = set(_lines(out)) if rc == 0 else set()

    rc, tip, _ = git(path, "rev-parse", "--verify", "-q", target)
    tip = tip if rc == 0 else None
    hows: dict = {}

    def finished(branch, sha, merged_set, ref):
        if ref in merged_set:
            hows[ref] = "contained"
            return f"contained in {target}"
        # Merged counts only into the default branch at this very head: one merged into another branch of a stack
        # (by squash, its commits then live only on that base) is not finished, and one closed without merging is
        # unfinished work, listed as a branch-orphan for the project's session (#996 review).
        p = by_head.get(branch)
        if (p and p.get("state") == "MERGED" and sha and sha == p.get("headRefOid")
                and p.get("baseRefName") == default):
            hows[ref] = "merged"
            return f"its PR #{p['number']} merged at this head"
        return None

    def facts(ref, branch, sha, **more):
        return dict(how=hows.get(ref), branch=branch, sha=sha, target=target, tip=tip, **more)

    wts = _worktrees(path)
    # The branch of a worktree a running session (or a queue job: live_cwds holds both) works in is its work,
    # contained in the default branch or not: a branch cut a minute ago has no commits of its own yet.
    in_use = {str(w.get("branch", ""))[len("refs/heads/"):] for w in wts
              if str(w.get("branch", "")).startswith("refs/heads/") and w.get("worktree")
              and any(c == GR.norm(str(w["worktree"])) or GR._under(c, GR.norm(str(w["worktree"])))
                      for c in live_cwds or ())}
    for ref, sha in sorted(remote.items()):
        br = ref.split("/", 1)[1] if "/" in ref else ref
        if br in (default, "HEAD") or br in open_heads or br in bases or br in in_use or ref == "origin":
            continue
        why = finished(br, sha, rmerged, ref)
        if why:
            res.add(name, "remote-branch", br, why, f"delete it: `git push origin --delete {br}`", path,
                    **facts(ref, br, sha))

    main = GR.norm(path)
    checked_out = {str(w.get("branch", ""))[len("refs/heads/"):] for w in wts
                   if str(w.get("branch", "")).startswith("refs/heads/")}
    rc, out, _ = git(path, "for-each-ref", "refs/heads", "--format=%(refname:short)%09%(objectname)")
    for line in _lines(out) if rc == 0 else []:
        br, _, sha = line.partition("\t")
        if br == default or br in checked_out or br in open_heads or br in bases:
            continue
        why = finished(br, sha, lmerged, br)
        if why:
            res.add(name, "local-branch", br, why, f"delete it: `git branch -D {br}`", path, **facts(br, br, sha))

    for w in wts:
        wpath = str(w.get("worktree") or "")
        if not wpath or GR.norm(wpath) == main:
            continue
        nw = GR.norm(wpath)
        if live_cwds is None:
            continue                        # the session list could not be read: any worktree may be in use
        if any(c == nw or GR._under(c, nw) for c in live_cwds):
            continue                        # a running session works in it
        if w.get("prunable"):
            res.add(name, "worktree", wpath, "its folder is gone", "`git worktree prune`", path, prunable=True)
            continue
        br = str(w.get("branch", ""))
        br = br[len("refs/heads/"):] if br.startswith("refs/heads/") else None
        if br and (br in open_heads or br == default or br in bases):
            continue                        # someone's work, or a permanent branch: never a finished worktree
        if w.get("locked"):
            continue                        # locked (`git worktree lock`): its owner keeps it; prune would skip it
        sha = str(w.get("HEAD") or "")
        if br:
            why = finished(br, sha, lmerged, br)
        else:
            rc, _, _ = git(path, "merge-base", "--is-ancestor", sha, target) if sha else (1, "", "")
            why = f"a detached head already in {target}" if rc == 0 else None
            if why:
                hows[sha] = "contained"
        if not why:
            continue
        # Read from its files (gitfiles.changes), never `git status` in it: a worktree's own config can name a
        # command git would run there (#991, #996). Anything it cannot read for certain counts as unknown.
        found, unsure = GF.changes(wpath)
        n = len(found)
        res.add(name, "worktree", wpath, f"branch {br or '(detached)'}: {why}"
                + (f"; {n} uncommitted change(s)" if n else "") + (f"; could not be read for certain: {unsure}"
                                                                    if unsure and not n else ""),
                ("commit or discard the changes, then " if n else "")
                + f"`git worktree remove \"{wpath}\"`" + (f" and `git branch -D {br}`" if br else ""), path,
                **facts(br or sha, br, sha, dirty=None if unsure and not n else n))

    # Branches nobody can be shown to have finished: not on the default branch, no pull request merged at their
    # head, none open, checked out nowhere, not a permanent branch. They are someone's, or nobody's: the close-out
    # pass lists each once to the project's session (settle.hand_orphans), never deletes it.
    listed = {(f["kind"], f["item"]) for f in res.findings if f["kind"] in ("local-branch", "remote-branch")}
    rc, out, _ = git(path, "for-each-ref", "refs/heads", "refs/remotes/origin",
                     "--format=%(refname)%09%(objectname)%09%(committerdate:unix)%09%(subject)")
    orphans: dict = {}
    for line in _lines(out) if rc == 0 else []:
        ref, _, rest = line.partition("\t")
        sha, _, rest = rest.partition("\t")
        when, _, subject = rest.partition("\t")
        if ref.startswith("refs/heads/"):
            br, where = ref[len("refs/heads/"):], "local"
        else:
            br, where = ref[len("refs/remotes/origin/"):], "origin"
        if (br in (default, "HEAD") or ("local-branch" if where == "local" else "remote-branch", br) in listed
                or br in open_heads or br in bases or br in in_use or br in checked_out):
            continue
        if finished(br, sha, lmerged if where == "local" else rmerged,
                    br if where == "local" else f"origin/{br}"):
            continue
        o = orphans.setdefault(br, {"where": [], "sha": sha, "when": 0, "subject": ""})
        o["where"].append(where)
        try:
            t = int(when)
        except ValueError:
            t = 0
        if t >= o["when"]:
            o.update(sha=sha, when=t, subject=subject)
    for br, o in sorted(orphans.items()):
        p = by_head.get(br)
        if p and p.get("state") == "CLOSED":
            pr = f"; its PR #{p['number']} was closed without merging"
        elif p and p.get("state") == "MERGED" and p.get("baseRefName") != default:
            pr = f"; its PR #{p['number']} merged into {p.get('baseRefName')}, not the default branch"
        elif p and p.get("state") == "MERGED":
            pr = f"; its PR #{p['number']} merged at an older head"
        else:
            pr = "; no pull request"
        age = (time.time() - o["when"]) / 86400 if o["when"] else None
        where = " and ".join("local" if w == "local" else "on origin" for w in o["where"])
        res.add(name, "branch-orphan", br,
                f"{where}, commits not on {target}{pr}; last commit "
                + (f"{age:.0f} day(s) ago" if age is not None else "of unknown age") + f": {o['subject'][:120]}",
                "carry it on or open a pull request; if it is not wanted, delete it "
                f"(`git branch -D {br}`" + (f", `git push origin --delete {br}`" if "origin" in o["where"] else "")
                + ")", path, branch=br, sha=o["sha"], where=o["where"], age_days=age,
                subject=o["subject"][:200], target=target)

    names = {br for br in (r.split("/", 1)[1] for r in remote if "/" in r) if br not in (default, "HEAD")}
    rc, out, _ = git(path, "for-each-ref", "refs/heads", "--format=%(refname:short)")
    names |= {b for b in _lines(out) if b != default} if rc == 0 else set()
    res.counts[name] = {"path": path, "branches": len(names),
                        "worktrees": sum(1 for w in wts if w.get("worktree") and GR.norm(str(w["worktree"])) != main)}
    limit = branch_limit()
    if limit and len(names) > limit:
        res.add(name, "branch-count", f"{len(names)} branches",
                f"{len(names)} branches (local or on origin, the default branch left out) and "
                f"{res.counts[name]['worktrees']} worktree(s), over the limit of {limit} (dispatch.branch_limit)",
                "`dispatch.py reconcile` lists the finished ones the close-out pass removes and the orphans to "
                "decide on", path, branches=len(names), limit=limit)
    return res


def branch_limit() -> int:
    """dispatch.branch_limit: how many branches a project may hold before it is a finding; 0 turns it off."""
    try:
        return max(0, int(R.setting("branch_limit")))
    except (TypeError, ValueError):
        return 0


# ---- sessions, items, the queue -------------------------------------------------------------------------------
def session_findings(store: dict, entries) -> Result:
    res = Result()
    for key, rec in sorted(store.items()):
        if not isinstance(rec, dict) or rec.get("stopped"):
            continue
        e = R.entry_for(entries, key, rec)
        project = os.path.basename(str(rec.get("project") or "").rstrip("/\\")) or "?"
        who = rec.get("name") or key
        if rec.get("role") == R.SUB and rec.get("bg") and not (rec.get("done") or rec.get("merged")):
            if e is not None and R._live(e):
                continue
            if e is None and str(key).startswith(R.PENDING):
                continue                    # its start was never confirmed: nothing to call ended
            work = f", holding {rec['work']}" if rec.get("work") else ""
            res.add(project, "sub-undone", who, f"its session ended without `done`{work}",
                    f"`dispatch.py stop-finished` hands it to the primary; or `dispatch.py close {key}`",
                    rec.get("project"))
        elif rec.get("role") == R.PRIMARY and rec.get("retired") and e is not None and R._live(e):
            res.add(project, "retired-open", who, "a handoff retired it, and it is still open",
                    "close its tab, or `claude stop` it once its successor runs", rec.get("project"))
    return res


def item_findings(paths: list, work_list, deadline: float | None = None, mono=time.monotonic,
                  skipped: list | None = None) -> Result:
    """Orphaned claims from core's `work list --json`, run once per project folder; a project with no work
    repository is simply skipped. Past `deadline` no further project is read; those are added to `skipped`."""
    res, seen = Result(), set()
    for p in paths:
        if deadline is not None and mono() >= deadline:
            if skipped is not None:
                skipped.append(p)
            continue
        rows = work_list(p)
        for r in rows or []:
            if isinstance(r, dict) and r.get("orphaned") and r.get("ref") not in seen:
                seen.add(r.get("ref"))
                res.add(os.path.basename(p.rstrip("/\\")), "item-orphaned", r.get("ref"),
                        f"claimed by {r.get('claimed_by') or '?'} on this machine; that session no longer runs",
                        f"take it over (`gnomonkit work claim {r.get('ref')} --take`) or release it "
                        f"(`gnomonkit work state {r.get('ref')} open`)", p)
    return res


def queue_findings(snap) -> Result:
    res = Result()
    if not isinstance(snap, dict):
        return res
    for group in ("waiting", "running"):
        for j in snap.get(group) or []:
            cwd = j.get("cwd")
            if cwd and not os.path.isdir(str(cwd)):
                res.add(os.path.basename(str(cwd).rstrip("/\\")) or "?", "queue-stale", f"queue job #{j.get('id')}",
                        f"{group} in a folder that no longer exists",
                        f"release it: `gnomonkit queue release {j.get('id')}`")
    return res


# ---- the pass -------------------------------------------------------------------------------------------------
def run(store: dict, entries, cwd: str, extra=(), all_root=False, fetch=True, work_list=None, queue=None,
        only=(), workers: int = 4, deadline: float | None = None, mono=time.monotonic) -> dict:
    """The whole pass; returns {at, findings, partial, errors, skipped} with `new` set against the last result, and
    writes it to reconcile.json.

    `deadline` (a time.monotonic() value; the detached watcher's budget): no repository starts after it. Those left
    are named in `skipped`, keep their findings from the last result, and are checked first next time."""
    res = Result()
    prev = load_result()
    if entries is None:   # without the session list, no session is known ended and no worktree known unused
        res.errors.append({"project": "-", "check": "session list", "error": "`claude agents` could not be read; "
                           "sessions, subs and worktrees were not checked"})
        live = None
    else:
        live = [GR.norm(str(e.get("cwd"))) for e in entries if isinstance(e, dict) and e.get("cwd") and R._live(e)]
        # A folder a queue job runs or waits in is in use as much as one a session works in.
        try:
            from interjector import jobq as JQ
            jobs = JQ.load()
            live += [GR.norm(str(j["cwd"])) for st in ("running", "waiting") for j in jobs.get(st) or []
                     if isinstance(j, dict) and j.get("cwd")]
        except Exception:  # noqa: BLE001 - no readable queue is no jobs
            pass
    paths = projects(store, cwd, extra, all_root)
    first = {str(x) for x in prev.get("skipped") or []} if not only else set()
    paths.sort(key=lambda p: _name(p) not in first)          # stable: what the last run left goes first
    skipped: list = []

    def one(p):
        if deadline is not None and mono() >= deadline:
            skipped.append(p)
            return Result()
        return _safe_repo(p, live, fetch)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for r in pool.map(one, paths):
            res.extend(r)
    if entries is not None:
        res.extend(session_findings(store, entries))
    if work_list is not None:
        # The work list runs a program per project: it stops at the same deadline, and the projects left wait.
        res.extend(item_findings([p for p in paths if p not in skipped], work_list, deadline, mono, skipped))
    if queue is not None:
        res.extend(queue_findings(queue()))
    names_skipped = sorted({_name(p) for p in skipped})
    for n in names_skipped:               # one row each: the settle pass leaves a partly checked project alone
        res.partial.append({"project": n, "note": "not checked this run: the time budget ran out; checked first next run"})
    found = [f for f in res.findings if not only or f["kind"] in only]
    if names_skipped:
        # A project not checked (or not wholly) this run keeps what the last run found there: not checked is not
        # cleared. What this run found again is not doubled.
        keep, have = set(names_skipped), {key(f) for f in found}
        found += [dict(f) for f in prev.get("findings") or [] if isinstance(f, dict) and f.get("project") in keep
                  and key(f) not in have and (not only or f.get("kind") in only)]
    rank = {k: i for i, k in enumerate(KINDS)}
    found.sort(key=lambda f: (str(f.get("project", "")).lower(), rank.get(f.get("kind"), 99), str(f.get("item", ""))))
    had = {key(f) for f in prev.get("findings") or [] if isinstance(f, dict)} if prev else None
    for f in found:
        f["new"] = had is not None and key(f) not in had
    out = {"at": R.now_iso(), "findings": found, "partial": res.partial, "errors": res.errors,
           "projects": [_name(p) for p in paths], "skipped": names_skipped, "counts": res.counts}
    if not only:
        try:
            p = result_path()
            GR._private_dir(str(p.parent))
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass
    return out


def _name(path) -> str:
    return os.path.basename(str(path).rstrip("/\\"))


def _safe_repo(path, live, fetch) -> Result:
    try:
        return check_repo(path, live, fetch)
    except Exception as e:  # noqa: BLE001 - one repository that can't be read is a listed error, not a crash
        r = Result()
        r.errors.append({"project": os.path.basename(path.rstrip("/\\")), "check": "repository",
                         "error": e.__class__.__name__})
        return r


def key(f: dict) -> str:
    return f"{f.get('project')}|{f.get('kind')}|{f.get('item')}"


def exit_code(out: dict) -> int:
    if out.get("errors"):
        return 2
    return 1 if out.get("findings") or out.get("partial") else 0


def text(out: dict) -> str:
    lines = []
    if not out["findings"]:
        lines.append(f"nothing left to close out in {len(out.get('projects') or [])} project(s)")
    last = None
    for f in out["findings"]:
        if f["project"] != last:
            last = f["project"]
            n = sum(1 for x in out["findings"] if x["project"] == last)
            lines.append(f"{last}: {n} to close out")
        lines.append(f"  {'*' if f.get('new') else ' '} {f['kind']:<14} {f['item']}: {f['evidence']} => {f['suggest']}")
    for p in out.get("partial") or []:
        lines.append(f"partial: {p['project']}: {p['note']}")
    for e in out.get("errors") or []:
        lines.append(f"could not check: {e['project']} {e['check']}: {e['error']}")
    if any(f.get("new") for f in out["findings"]):
        lines.append("* new since the last run")
    return "\n".join(lines)


def counts_for(cwd: str, data: dict | None = None) -> dict:
    """{kind: count} of the last result's findings for the repository `cwd` is in: what SessionStart names.
    Kinds only (a fixed list), never the findings' text, so nothing from a branch name or an issue reaches the
    session as instructions."""
    data = load_result() if data is None else data
    here = GR.repo_root(cwd)
    out = {}
    for f in data.get("findings") or []:
        if not isinstance(f, dict) or f.get("kind") not in KINDS:
            continue
        p = f.get("path")
        if p and here and R.same_project(str(p), here):
            out[f["kind"]] = out.get(f["kind"], 0) + 1
    return out

