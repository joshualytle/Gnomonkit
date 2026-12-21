#!/usr/bin/env python3
"""How far a development repository's main branch has run ahead of its last public release.

WHY. A project developed privately and published as signed release snapshots (release_public.py,
docs/RELEASING.md) can merge feature after feature with nothing reaching users, and nothing says so.
This measures that gap from local git refs alone, so it is cheap enough for session start.

WHAT IT COUNTS. Commits on the source ref (release/config.json `source_ref`, e.g. origin/main) since
the commit the last release was built from, that touch a path release/public-manifest.txt publishes;
a commit outside the manifest never reaches the public side, so it never counts. The release is the
tip of the public lineage the development repository holds (`<dev_remote>/<public_branch>`), named
by the newest `vX.Y.Z` tag on it. When the published files are byte-for-byte what the source holds,
the gap is zero whatever the commits did.

Used two ways:
  - `release_public.py status` imports compute() and prints or returns the result;
  - as a SessionStart hook (via dispatch.py): only in a checkout that has release/config.json, at
    most once a day per repository, it adds one line when public-facing changes have waited longer
    than `release_after_days` (config, default 7). No network: the refs are whatever the last fetch
    left. GNOMONKIT_RELEASE_GAP=off silences it. Fail-soft: any error prints nothing, exit 0.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_DAYS = 7
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
PLUGIN_JSON = re.compile(r"^plugins/([^/]+)/\.claude-plugin/plugin\.json$")


class GapError(Exception):
    pass


def _git(root, *args, timeout=10, check=True):
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, creationflags=NO_WINDOW)
    if check and r.returncode != 0:
        raise GapError("git %s failed: %s" % (args[0], (r.stderr or r.stdout).strip()[-300:]))
    return r.stdout


# ---- manifest (the same rules as release_public.py) ---------------------------------------------

def glob_re(pattern):
    """`**` matches across directories, `*` and `?` within one path segment."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile("^" + out + "$")


def load_manifest(text):
    allow, deny = [], []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            (deny if line.startswith("!") else allow).append(glob_re(line.lstrip("!")))
    if not allow:
        raise GapError("the manifest allows nothing")
    return allow, deny


def allowed(path, manifest):
    allow, deny = manifest
    return any(rx.match(path) for rx in allow) and not any(rx.match(path) for rx in deny)


# ---- reading refs --------------------------------------------------------------------------------

def read_config(root):
    try:
        with open(os.path.join(root, "release", "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise GapError("cannot read release/config.json (%s)" % e)
    for key in ("dev_remote", "public_branch", "source_ref"):
        if not cfg.get(key):
            raise GapError("release/config.json has no %r" % key)
    return cfg


def _rev(root, ref):
    out = _git(root, "rev-parse", "--verify", "-q", ref + "^{commit}", check=False).strip()
    return out or None


def _entries(root, commit):
    """{path: (mode, blob)} for every file in COMMIT."""
    out = {}
    for line in _git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
        if line:
            meta, path = line.split("\t", 1)
            mode, _kind, sha = meta.split()
            out[path] = (mode, sha)
    return out


def _blobs(root, specs):
    """Read several `rev:path` objects in one git call; a missing one comes back as None."""
    if not specs:
        return {}
    r = subprocess.run(["git", "cat-file", "--batch"], cwd=root, input=("\n".join(specs) + "\n").encode(),
                       capture_output=True, timeout=10, creationflags=NO_WINDOW)
    data, out, pos = r.stdout, {}, 0
    for spec in specs:
        nl = data.index(b"\n", pos)
        header = data[pos:nl].decode("utf-8", "replace").split()
        pos = nl + 1
        if len(header) == 3 and header[1] == "blob":
            size = int(header[2])
            out[spec] = data[pos:pos + size].decode("utf-8", "replace")
            pos += size + 1
        else:
            out[spec] = None
    return out


def _version_key(tag):
    m = TAG_RE.match(tag)
    return tuple(int(x) for x in m.groups()) if m else None


def _plugin_versions(root, commit, paths):
    names = {PLUGIN_JSON.match(p).group(1): p for p in paths if PLUGIN_JSON.match(p)}
    texts = _blobs(root, ["%s:%s" % (commit, p) for p in names.values()])
    out = {}
    for name, p in names.items():
        try:
            out[name] = json.loads(texts["%s:%s" % (commit, p)] or "{}").get("version", "?")
        except ValueError:
            out[name] = "?"
    return out


def _headings(text):
    return [l.strip()[3:].strip() for l in (text or "").splitlines() if l.startswith("## ")]


# ---- the gap -------------------------------------------------------------------------------------

def compute(root, cfg=None, now=None):
    """The gap between the source ref and the last public release, as a dict (see `verdict`)."""
    cfg = cfg or read_config(root)
    now = time.time() if now is None else now
    days = cfg.get("release_after_days", DEFAULT_DAYS)
    source_ref = cfg["source_ref"]
    public_ref = "%s/%s" % (cfg["dev_remote"], cfg["public_branch"])
    source = _rev(root, source_ref)
    if not source:
        raise GapError("%s does not exist here; fetch %s first" % (source_ref, cfg["dev_remote"]))
    public = _rev(root, "refs/remotes/" + public_ref)

    tag = None
    if public:
        tags = [t for t in _git(root, "tag", "--list", "v*", "--merged", public).split() if _version_key(t)]
        tag = max(tags, key=_version_key) if tags else None
    last_version = tag[1:] if tag else None

    texts = _blobs(root, [source + ":release/public-manifest.txt", source + ":CHANGELOG.md"]
                   + ([public + ":CHANGELOG.md"] if public else []))
    manifest_text = texts[source + ":release/public-manifest.txt"]
    if manifest_text is None:
        try:
            with open(os.path.join(root, "release", "public-manifest.txt"), encoding="utf-8") as f:
                manifest_text = f.read()
        except OSError:
            raise GapError("no release/public-manifest.txt in %s or the working tree" % source_ref)
    manifest = load_manifest(manifest_text)

    src_all = _entries(root, source)
    src_pub = {p: v for p, v in src_all.items() if allowed(p, manifest)}
    pub = _entries(root, public) if public else {}
    differ = sorted(p for p in set(src_pub) | set(pub) if src_pub.get(p) != pub.get(p))

    # The commit the release was built from: the newest first-parent commit no newer than the release
    # commit, confirmed when its published files are exactly the release's (else the date alone decides).
    base, exact, released_at = None, False, None
    if public:
        released_at = int(_git(root, "log", "-1", "--format=%ct", public).strip())
        hist = [l.split() for l in _git(root, "rev-list", "--first-parent", "--format=%H %ct", "-n", "5000",
                                          source).splitlines() if not l.startswith("commit ")]
        idx = next((i for i, (_, ct) in enumerate(hist) if int(ct) <= released_at), None)
        if idx is not None:
            base = hist[idx][0]
            for i in (idx, idx + 1, idx - 1):
                if 0 <= i < len(hist):
                    cand = hist[i][0]
                    ents = src_all if cand == source else _entries(root, cand)
                    # Compare with the manifest the candidate itself held: a later manifest that
                    # publishes more would never match the release that was built before it.
                    own = _blobs(root, [cand + ":release/public-manifest.txt"])[cand + ":release/public-manifest.txt"]
                    try:
                        cand_manifest = load_manifest(own) if own else manifest
                    except GapError:
                        cand_manifest = manifest
                    if {p: v for p, v in ents.items() if allowed(p, cand_manifest)} == pub:
                        base, exact = cand, True
                        break

    commits = []
    if differ:
        rng = ["%s..%s" % (base, source)] if base else [source]
        log = _git(root, "log", "--first-parent", "--no-renames", "--name-only",
                   "--format=%x1e%H%x1f%ct%x1f%s", *rng)
        for rec in log.split("\x1e")[1:]:
            head, _, files = rec.partition("\n")
            sha, ct, subject = head.split("\x1f", 2)
            if any(allowed(f, manifest) for f in files.split("\n") if f):
                commits.append({"sha": sha, "time": int(ct), "subject": subject})
        commits.reverse()  # oldest first

    oldest = min((c["time"] for c in commits), default=None)
    oldest_days = int((now - oldest) // 86400) if oldest is not None else None
    if last_version:
        a, b, c = (int(x) for x in last_version.split("."))
        next_version = "%d.%d.%d" % (a, b, c + 1)
    else:
        next_version = "0.1.0"
    old_heads = set(_headings(texts.get(public + ":CHANGELOG.md") if public else ""))
    changelog = [h for h in _headings(texts[source + ":CHANGELOG.md"]) if h not in old_heads]
    dev_v = _plugin_versions(root, source, src_pub)
    pub_v = _plugin_versions(root, public, pub) if public else {}
    plugins = {n: {"dev": dev_v.get(n), "public": pub_v.get(n)} for n in sorted(set(dev_v) | set(pub_v))}

    gap = {
        "source_ref": source_ref, "source": source,
        "public_ref": public_ref, "public": public,
        "last_tag": tag, "last_version": last_version,
        "released_at": released_at,
        "base": base, "base_exact": exact,
        "changes": len(commits), "files_differ": len(differ),
        "oldest_time": oldest, "oldest_days": oldest_days,
        "threshold_days": days,
        "due": bool(commits) and oldest_days is not None and oldest_days >= days,
        "next_version": next_version,
        "changelog": changelog, "plugins": plugins,
        "commits": [dict(c, sha=c["sha"][:10]) for c in commits],
    }
    gap["verdict"] = verdict(gap)
    return gap


def verdict(gap):
    since = gap["last_tag"] or "the start (nothing released yet)"
    n = gap["changes"]
    if not n:
        return "0 public-facing changes since %s: the public repository is current" % since
    age = gap["oldest_days"]
    when = "today" if age == 0 else "1 day ago" if age == 1 else "%d days ago" % age
    return ("%d public-facing change%s since %s (oldest %s); next release %s: run release_public.py build %s"
            % (n, "" if n == 1 else "s", since, when, gap["next_version"], gap["next_version"]))


# ---- the SessionStart nudge ----------------------------------------------------------------------

def find_root(cwd):
    """The checkout holding CWD, when it carries release/config.json; else None."""
    d = os.path.abspath(cwd or os.getcwd())
    while True:
        if os.path.exists(os.path.join(d, ".git")):
            return d if os.path.isfile(os.path.join(d, "release", "config.json")) else None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _state_path():
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    return os.path.join(base, "release-gap.json")


def _repo_key(root):
    """One key for every worktree of a repository: its shared git directory."""
    common = _git(root, "rev-parse", "--git-common-dir", timeout=5).strip()
    return os.path.normcase(os.path.normpath(os.path.join(root, common)))


def nudge(cwd, today=None, now=None):
    """The one line to show at session start, or None. Records the check so it runs once a day."""
    root = find_root(cwd)
    if not root:
        return None
    today = today or datetime.date.today().isoformat()
    key = _repo_key(root)
    path = _state_path()
    try:
        with open(path, encoding="utf-8") as f:
            seen = json.load(f)
        seen = seen if isinstance(seen, dict) else {}
    except (OSError, ValueError):
        seen = {}
    if seen.get(key) == today:
        return None
    seen[key] = today
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=1)
    os.replace(path + ".tmp", path)
    gap = compute(root, now=now)
    if not gap["due"]:
        return None
    return ("Release waiting: %s. From local refs as of the last fetch; "
            "`python scripts/release_public.py status` has the detail." % gap["verdict"])


def main() -> int:
    try:
        if os.environ.get("GNOMONKIT_RELEASE_GAP", "").lower() == "off":
            return 0
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except ValueError:
            payload = {}
        cwd = payload.get("cwd") if isinstance(payload, dict) and isinstance(payload.get("cwd"), str) else None
        line = nudge(cwd)
        if line:
            print(json.dumps({"systemMessage": line,
                              "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": line}}))
    except Exception:  # noqa: BLE001 - a hook must never break session start
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
