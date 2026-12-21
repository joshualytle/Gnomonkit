"""What a git checkout holds that is not committed, read from its files alone: no git process in it.

Archive never runs git in a session's folder: a folder can name a command for git in more places than any list
covers (its config, included files, a worktree's config, a submodule's, attributes that name a filter). So the
close-out pass reads the checkout from disk: the index file (formats 2, 3 and 4), the files' sizes and times,
and for a file whose time cannot be trusted its content hashed as git hashes a blob. Which untracked files are
ignored is git's own answer, never a copy of its rules (a copy is wrong in some corner, and wrong there archives
unsaved work): `git check-ignore --no-index`, run from outside the folder, which never reads or refreshes the
index and so runs no fsmonitor, filter or other command a folder can name (ignored_by_git). If it fails, nothing
is ignored. Anything it cannot read for certain (a split or sparse index, a submodule, a repository or worktree
inside it, a link, a repository with another object format, too many entries or too long a read) is reported as
unsure, which keeps the session. Keeping too much is fine; calling unsaved work saved is not.

changes(top) -> (what is not committed, unsure reason or None). Standard library only.
"""
from __future__ import annotations

import hashlib
import os
import stat
import struct
import subprocess
import tempfile
import time

WALK_LIMIT = 20000
WALK_BUDGET_S = 20.0
HASH_LIMIT = 50 * 1024 * 1024
_REPARSE = 0x400
GITLINK = 0o160000
CHECK_IGNORE_TIMEOUT_S = 30
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# The one file Claude Code itself writes into a checkout while a session runs (a permission it granted): never the
# session's work. Nothing else is left out (its worktrees under .claude/worktrees are repositories: unsure).
TOOL_FILES = (".claude/settings.local.json",)


def admin_of(worktree: str) -> str | None:
    """The git folder of a checkout: `<top>/.git` when it is a folder, the `gitdir:` a linked worktree's `.git`
    file names. None when neither can be read."""
    dot = os.path.join(worktree, ".git")
    if os.path.isdir(dot) and not os.path.islink(dot):
        return dot
    try:
        with open(dot, encoding="utf-8") as fh:
            first = fh.readline().strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not first.startswith("gitdir:"):
        return None
    d = first[len("gitdir:"):].strip()
    d = os.path.normpath(d if os.path.isabs(d) else os.path.join(worktree, d))
    return d if os.path.isdir(d) else None


def common_of(git_dir: str) -> str:
    """The repository's common folder: `commondir` in a linked worktree's admin folder, else the folder itself."""
    try:
        with open(os.path.join(git_dir, "commondir"), encoding="utf-8") as fh:
            c = fh.readline().strip()
    except (OSError, UnicodeDecodeError):
        return git_dir
    return os.path.normpath(c if os.path.isabs(c) else os.path.join(git_dir, c))


def main_checkout(git_dir: str) -> str | None:
    """The main checkout of the repository a git folder belongs to: the folder holding its common `.git`."""
    common = common_of(git_dir)
    return os.path.dirname(common) if os.path.basename(common) == ".git" else None


def head_of(git_dir: str) -> tuple:
    """(branch, commit) from the checkout's HEAD file: (name, None) on a branch, (None, sha) detached."""
    try:
        with open(os.path.join(git_dir, "HEAD"), encoding="utf-8") as fh:
            s = fh.readline().strip()
    except (OSError, UnicodeDecodeError):
        return None, None
    if s.startswith("ref: refs/heads/"):
        return s[len("ref: refs/heads/"):], None
    ok = len(s) in (40, 64) and all(c in "0123456789abcdef" for c in s)
    return (None, s) if ok else (None, None)


IN_PROGRESS = (("rebase-merge", "rebase"), ("rebase-apply", "rebase or patch series"), ("MERGE_HEAD", "merge"),
               ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"), ("BISECT_LOG", "bisect"),
               ("sequencer", "cherry-pick or revert series"))


def in_progress(git_dir: str) -> str | None:
    """What git operation the checkout is in the middle of (a rebase, merge, cherry-pick, revert or bisect), from
    the files git leaves in its folder while one runs; None when none is."""
    for name, what in IN_PROGRESS:
        if os.path.lexists(os.path.join(git_dir, name)):
            return what
    return None


def _varint(data: bytes, i: int) -> tuple:
    c = data[i]
    i += 1
    val = c & 0x7F
    while c & 0x80:
        val += 1
        c = data[i]
        i += 1
        val = (val << 7) + (c & 0x7F)
    return val, i


def read_index(path: str, hash_len: int = 20) -> tuple:
    """({path: (mtime seconds, size, mode, skip-worktree, blob sha)}, unsure reason or None) from an index file."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        return {}, None                           # a checkout with nothing staged yet
    except OSError as e:
        return {}, f"its index could not be read ({e.__class__.__name__})"
    if len(data) < 12 or data[:4] != b"DIRC":
        return {}, "its index is not in a form this reads"
    version, count = struct.unpack(">II", data[4:12])
    if version not in (2, 3, 4):
        return {}, f"its index is version {version}"
    out, i, prev = {}, 12, b""
    try:
        for _ in range(count):
            start = i
            fields = struct.unpack(">10I", data[i:i + 40])
            sha = data[i + 40:i + 40 + hash_len].hex()
            i += 40 + hash_len
            flags = struct.unpack(">H", data[i:i + 2])[0]
            i += 2
            skip = False
            if version >= 3 and flags & 0x4000:
                ext = struct.unpack(">H", data[i:i + 2])[0]
                i += 2
                skip = bool(ext & 0x4000)
            if version == 4:
                strip, i = _varint(data, i)
                end = data.index(b"\0", i)
                name = prev[:len(prev) - strip] + data[i:end]
                i = end + 1
            else:
                end = data.index(b"\0", i)
                name = data[i:end]
                i = start + ((end - start) // 8 + 1) * 8   # NUL-padded to a multiple of eight
            prev = name
            out[name.decode("utf-8", "surrogateescape")] = (fields[2], fields[9], fields[6], skip, sha)
        while i + 8 <= len(data) - hash_len:          # extensions
            sig = data[i:i + 4]
            size = struct.unpack(">I", data[i + 4:i + 8])[0]
            if sig in (b"link", b"sdir"):
                return out, "its index is split or sparse"
            i += 8 + size
    except (struct.error, ValueError, IndexError):
        return out, "its index could not be parsed"
    return out, None


def same_blob(path: str, size: int, sha: str) -> bool:
    """Whether the file's content is the blob the index names: as it is, or with CRLF line ends read as LF (a
    Windows checkout with autocrlf). False when it cannot be read or is too large to hash."""
    if size > HASH_LIMIT or len(sha) != 40:
        return False
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return False
    for body in (data, data.replace(b"\r\n", b"\n")):
        if hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest() == sha:
            return True
    return False


def _is_link(path: str, st) -> bool:
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) or 0) & _REPARSE:
        return True
    isj = getattr(os.path, "isjunction", None)
    return bool(isj and isj(path))


def ignored_by_git(top: str, git_dir: str, paths: list, runner=None) -> set:
    """Which of `paths` (relative to `top`, forward slashes) git's own ignore rules cover, asked of git itself with
    `check-ignore --no-index`: it never reads or refreshes the index, so no fsmonitor, filter or other command a
    folder can name is run. git runs from outside the folder (`--git-dir`/`--work-tree`, a neutral working
    folder), with no optional locks, no pager, no prompt. Any failure means nothing is ignored (more is work).
    The git folder is the one the checkout's own `.git` names, so its `info/exclude` and config (core.excludesFile)
    are read as git would read them: a checkout built to declare its own work ignored can hide it, as it can from
    `git status`; that is accepted (it needs a planted git folder, not a mistake)."""
    if not paths:
        return set()
    argv = ["git", "--no-optional-locks", "--no-pager", f"--git-dir={git_dir}", f"--work-tree={top}",
            "-c", "core.fsmonitor=false", "check-ignore", "--no-index", "--stdin", "-z"]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", PAGER="cat", GIT_EDITOR="true",
               GIT_ASKPASS="", SSH_ASKPASS="", GIT_OPTIONAL_LOCKS="0")
    data = ("\0".join(paths) + "\0").encode("utf-8", "surrogateescape")
    try:
        r = (runner or subprocess.run)(argv, input=data, capture_output=True, timeout=CHECK_IGNORE_TIMEOUT_S,
                                       cwd=tempfile.gettempdir(), env=env, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()
    if r.returncode not in (0, 1):            # 1: none ignored; anything else: git could not say
        return set()
    out = (r.stdout or b"").decode("utf-8", "surrogateescape")
    return {p for p in out.split("\0") if p} & set(paths)


def changes(top: str, git_dir: str | None = None, since: float | None = None,
            budget_s: float = WALK_BUDGET_S, ignored=None, staged=None, kept_ignored=None) -> tuple:
    """(what is not committed, unsure reason or None) for the checkout at `top`: tracked files changed or
    deleted, and untracked files git's own ignore rules do not cover (ignored_by_git, or `ignored(top, git_dir,
    paths)` a test passes), and what is staged but not committed (staged_by_git, or `staged`). Folders are read one level at a time and an untracked folder git ignores is not read
    (build outputs). `since`: only what changed at or after this time counts (a shared checkout, where older changes
    are not the session's; a deletion cannot be dated there and is left out). `kept_ignored`: a list that gets every
    untracked file or folder git ignores (what removing the checkout would delete with it). No process runs in the
    folder."""
    ignored = ignored or ignored_by_git
    git_dir = git_dir or admin_of(top)
    if not git_dir:
        return [], "its git folder could not be found from its files"
    common = common_of(git_dir)
    try:
        with open(os.path.join(common, "config"), encoding="utf-8", errors="replace") as fh:
            if "objectformat" in fh.read().replace(" ", "").lower():
                return [], "a repository with another object format"
    except OSError:
        pass
    idx_path = os.path.join(git_dir, "index")
    index, why = read_index(idx_path)
    if why:
        return [], why
    try:
        idx_time = os.stat(idx_path).st_mtime
    except OSError:
        idx_time = None
    if any((v[2] & 0o170000) == GITLINK for v in index.values()):
        return [], "it holds a submodule"
    tracked_dirs = set()
    for p in index:
        parts = p.split("/")[:-1]
        tracked_dirs.update("/".join(parts[:k]) for k in range(1, len(parts) + 1))
    found, seen, level = [], set(), [""]
    loose = []                              # untracked files: (rel, mtime), asked about once at the end
    deadline = time.monotonic() + budget_s
    count = 0
    try:
        while level:
            nxt, untracked_dirs, odd = [], [], {}
            for rel_dir in level:
                d = os.path.join(top, rel_dir) if rel_dir else top
                with os.scandir(d) as it:
                    for e in it:
                        count += 1
                        if count > WALK_LIMIT:
                            return found, f"more than {WALK_LIMIT} entries to read"
                        if time.monotonic() >= deadline:
                            return found, f"it could not be read in time ({budget_s:g} s)"
                        rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
                        if e.name == ".git" or rel in TOOL_FILES:
                            continue          # the top's own; the coding agent's own permission file
                        st = e.stat(follow_symlinks=False)
                        if _is_link(e.path, st):
                            if rel in index:
                                seen.add(rel)
                                if not _same_link(e.path, index[rel]) and (since is None or st.st_mtime >= since):
                                    found.append(f"changed {rel}")   # a different target, or a file made a link
                                continue
                            odd[rel] = f"a link or junction in it, not followed ({rel})"
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            if os.path.lexists(os.path.join(e.path, ".git")):
                                odd[rel] = f"a repository below it ({rel})"   # a session's own worktree may be one
                            elif rel in tracked_dirs:
                                nxt.append(rel)
                            else:
                                untracked_dirs.append(rel)
                            continue
                        t = index.get(rel)
                        if t is None:
                            loose.append((rel, st.st_mtime))
                            continue
                        seen.add(rel)
                        if t[3]:
                            continue          # skip-worktree: git does not look at it either
                        if (t[2] & 0o170000) != 0o100000:
                            changed = True    # the index holds a link (or another kind) where a file now is
                        elif os.name != "nt" and bool(t[2] & 0o111) != bool(st.st_mode & 0o111):
                            changed = True    # the executable bit changed (git sees it where the file system has it)
                        elif t[1] != (st.st_size & 0xFFFFFFFF):
                            changed = True
                        elif t[0] != int(st.st_mtime) or (idx_time is not None and int(st.st_mtime) >= int(idx_time)):
                            changed = not same_blob(e.path, st.st_size, t[4])   # touched, or written with the index
                        else:
                            changed = False
                        if changed and (since is None or st.st_mtime >= since):
                            found.append(f"changed {rel}")
            skip = ignored(top, git_dir, untracked_dirs + sorted(odd)) if (untracked_dirs or odd) else set()
            if kept_ignored is not None:
                kept_ignored += sorted(skip)
            for rel, why in odd.items():
                if rel not in skip:           # a link or repository git does not ignore: not read for certain
                    return found, why
            nxt += [r for r in untracked_dirs if r not in skip]
            level = nxt
        skip = ignored(top, git_dir, [r for r, _m in loose]) if loose else set()
        if kept_ignored is not None:
            kept_ignored += sorted(skip)
        found += [f"untracked {r}" for r, m in loose if r not in skip and (since is None or m >= since)]
    except OSError as ex:
        return found, f"it could not be read ({ex.__class__.__name__})"
    if since is None:
        found += [f"deleted {p}" for p, t in index.items() if p not in seen and not t[3]]
    held = (staged or staged_by_git)(git_dir, index)
    if held is None:
        return found, "git could not say whether anything is staged"
    found += [f"staged {p}" for p in held]
    return found, None


def staged_by_git(git_dir: str, index: dict, runner=None):
    """What the index holds that HEAD does not (staged but not committed), asked of git with `diff-index --cached`
    and only `--git-dir` (no work tree): it compares the index with HEAD's tree by object ids, so it reads no
    working file and runs no filter, textconv or external diff (switched off as well). Reading the index WOULD run
    a configured fsmonitor (a test proves it), so `-c core.fsmonitor=false` turns it off: a command-line value
    outranks every config file, an included or worktree one too. None when
    git cannot say: then the session is kept. A HEAD with no commit yet and an empty index has nothing staged."""
    argv = ["git", "--no-optional-locks", "--no-pager", f"--git-dir={git_dir}", "-c", "core.fsmonitor=false",
            "-c", "core.untrackedCache=false", "diff-index", "--cached",
            "--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "--name-only", "-z", "HEAD", "--"]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat", PAGER="cat", GIT_EDITOR="true",
               GIT_ASKPASS="", SSH_ASKPASS="", GIT_OPTIONAL_LOCKS="0")
    env.pop("GIT_WORK_TREE", None)
    try:
        r = (runner or subprocess.run)(argv, capture_output=True, timeout=CHECK_IGNORE_TIMEOUT_S,
                                       cwd=tempfile.gettempdir(), env=env, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:                   # a branch with no commit yet: everything in the index is staged
        return sorted(index) if not _has_commit(git_dir) else None
    return [p for p in (r.stdout or b"").decode("utf-8", "surrogateescape").split("\0") if p]


def _has_commit(git_dir: str) -> bool:
    """Whether HEAD's branch has a commit, from files: its loose ref or a packed-refs line."""
    branch, _sha = head_of(git_dir)
    if not branch:
        return True
    common = common_of(git_dir)
    if os.path.isfile(os.path.join(common, "refs", "heads", *branch.split("/"))):
        return True
    try:
        with open(os.path.join(common, "packed-refs"), encoding="utf-8", errors="replace") as fh:
            return any(ln.rstrip().endswith(" refs/heads/" + branch) for ln in fh)
    except OSError:
        return False


def _same_link(path: str, entry) -> bool:
    """Whether a link on disk is the link the index holds: the entry is a link (mode 120000) and the link's target
    is the blob's content. A junction, or a link where the index holds a file, is a change."""
    if (entry[2] & 0o170000) != 0o120000:
        return False
    try:
        target = os.readlink(path)
    except (OSError, ValueError):
        return False
    body = target.replace("\\", "/").encode("utf-8", "surrogateescape")
    return hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest() == entry[4]
