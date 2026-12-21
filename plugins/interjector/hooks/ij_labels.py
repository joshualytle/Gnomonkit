"""Session labels on worktrees, so cleanup can tell which session a worktree was made for.

A worktree's label is gnomonkit-session.json in the worktree's own git admin folder
(`<repo>/.git/worktrees/<name>/`), never in the worktree itself: the label can't show as a change, can't be
committed, and goes with the worktree when it is removed. A scratch folder's label is the `session` field of
its .gnomonkit-made.json, written by core's make_scratch.py.

    write(worktree, session, name)      label one worktree (an existing label is kept unless force)
    read(worktree)                      its label, or None
    linked_worktrees(repo)              every worktree git knows for a repository, the main checkout marked
    label_new(cwd, session, name)       label the worktrees made in the last few minutes that have none

The PostToolUse hook calls label_new after a Bash command that ran `git worktree add`, so a session's
worktrees carry its id without the session doing anything. Standard library only; never raises.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time

LABEL = "gnomonkit-session.json"
GIT_TIMEOUT_S = 10
RECENT_S = 900                                  # a worktree made this recently, with no label, is labelled
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WORKTREE_ADD = re.compile(r"\bworktree\s+add\b")


def _git(cwd, *args, timeout: float = GIT_TIMEOUT_S) -> tuple:
    """(returncode, stdout). (1, "") when git can't run."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 1, ""
    return r.returncode, r.stdout or ""


def _admin_from_file(worktree) -> str | None:
    """The admin folder a linked worktree's `.git` file points at, when it is one (`gitdir: <x>` where <x>
    holds a `commondir`): read from disk, no git process. None when that can't be told this way."""
    try:
        with open(os.path.join(str(worktree), ".git"), encoding="utf-8") as fh:
            first = fh.readline().strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not first.startswith("gitdir:"):
        return None
    d = first[len("gitdir:"):].strip()
    if not os.path.isabs(d):
        d = os.path.join(str(worktree), d)
    d = os.path.normpath(d)
    if os.path.basename(os.path.dirname(d)) == "worktrees" and os.path.isfile(os.path.join(d, "commondir")):
        return d
    return None


def admin_dir(worktree) -> str | None:
    """The git admin folder of a linked worktree (`.git/worktrees/<name>`); None for a main checkout, a folder
    that is not a worktree, or one git can't read."""
    if not os.path.isdir(str(worktree)):
        return None
    fast = _admin_from_file(worktree)
    if fast:
        return fast
    rc, out = _git(worktree, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    if rc != 0 or len(lines) < 2:
        return None
    own, common = os.path.normcase(os.path.normpath(lines[0])), os.path.normcase(os.path.normpath(lines[1]))
    return lines[0] if own != common else None


def read(worktree) -> dict | None:
    d = admin_dir(worktree)
    if not d:
        return None
    try:
        with open(os.path.join(d, LABEL), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("session") else None


def write(worktree, session: str, name: str | None = None, by: str = "dispatch", force: bool = False) -> bool:
    """Label a linked worktree with the session it was made for. False for a main checkout, a folder git can't
    read, an existing label (unless `force`), or a write that failed."""
    session = str(session or "").strip()
    d = admin_dir(worktree)
    if not d or not session:
        return False
    path = os.path.join(d, LABEL)
    if os.path.exists(path) and not force:
        return False
    data = {"session": session, "name": name or None, "by": by, "created": time.time()}
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
    except OSError:
        return False
    return True


def linked_worktrees(repo) -> list:
    """[{path, head, branch, main, missing}] from `git worktree list --porcelain`; the first is the main
    checkout. `branch` is the short name, or None on a detached HEAD. [] when git can't say."""
    rc, out = _git(repo, "worktree", "list", "--porcelain")
    if rc != 0:
        return []
    rows, cur = [], None
    for line in out.splitlines() + [""]:
        if line.startswith("worktree "):
            cur = {"path": line[len("worktree "):].strip(), "head": None, "branch": None, "missing": False,
                   "bare": False}
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:].strip()
        elif line.startswith("branch "):
            ref = line[7:].strip()
            cur["branch"] = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        elif line.startswith("prunable"):
            cur["missing"] = True
        elif line == "locked" or line.startswith("locked "):    # `git worktree prune` leaves a locked record
            cur["locked"] = line[len("locked"):].strip() or "no reason given"
        elif line.strip() == "bare":
            cur["bare"] = True
        elif not line.strip():
            rows.append(cur)
            cur = None
    for i, r in enumerate(rows):
        r["main"] = i == 0
        if not r["missing"] and not os.path.isdir(r["path"]):
            r["missing"] = True
    return rows


def _made_at(worktree) -> float | None:
    """When git made the worktree: its admin folder's `commondir` file, written once by `worktree add`."""
    d = admin_dir(worktree)
    try:
        return os.path.getmtime(os.path.join(d, "commondir")) if d else None
    except OSError:
        return None


def dirs_from_command(command: str, cwd: str) -> list:
    """The folders a `git worktree add` may have run in: the session's folder, and any `git -C <dir>`."""
    out = [cwd] if cwd else []
    try:
        parts = shlex.split(command, posix=os.name != "nt")
    except ValueError:
        parts = command.split()
    for i, p in enumerate(parts[:-1]):
        if p == "-C":
            d = parts[i + 1].strip("\"'")
            out.append(d if os.path.isabs(d) else os.path.join(cwd or ".", d))
    return out


def label_new(cwd, session: str, name: str | None = None, within_s: float = RECENT_S, now: float | None = None) -> list:
    """Label every linked worktree of `cwd`'s repository that has no label and was made within `within_s`
    seconds, with `session`. Returns the folders labelled."""
    now = time.time() if now is None else now
    done = []
    for wt in linked_worktrees(cwd):
        if wt["main"] or wt["missing"] or read(wt["path"]) is not None:
            continue
        made = _made_at(wt["path"])
        if made is not None and now - made <= within_s and write(wt["path"], session, name, by="hook"):
            done.append(wt["path"])
    return done


def after_bash(command: str, cwd: str, session: str, name: str | None = None) -> list:
    """The PostToolUse step: after a Bash command that ran `git worktree add`, label what it made."""
    if not command or not session or not WORKTREE_ADD.search(command):
        return []
    done = []
    for d in dirs_from_command(command, cwd):
        if os.path.isdir(d):
            done += [p for p in label_new(d, session, name) if p not in done]
    return done
