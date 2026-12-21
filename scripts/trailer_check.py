#!/usr/bin/env python3
"""trailer_check -- a commit that changes a published path carries its release trailers.

The release changelog is built from two trailers in a commit's last paragraph (docs/RELEASING.md):

  Origin: owner item [#N]  |  maintenance  |  third-party review [(<who>)]
  Release-Note: One plain sentence a user would understand.

A commit touching a path `release/public-manifest.txt` publishes needs both. Without them the release
needs a manual origin pass for every commit. This check refuses the commit when either is missing,
or the origin is not one of the three forms. A commit that touches nothing published needs neither.

A commit that also changes a plugin's version (plugins/<name>/.claude-plugin/plugin.json) must carry the
release-notes file `scripts/release_notes.py add` writes from its message, matching its Release-Note and
the optional Release-Attention and Release-Ask trailers: that file is what users are shown after an update.
On a branch without scripts/release_notes.py this part is skipped.

Nothing in a message is printed back; findings are `<where>: trailers/<problem>`.

Where the manifest is absent (a copy without release/, such as the public repository) there is nothing
to check and it exits 0.

Modes
  --message FILE      the commit message in FILE, against the staged files (the commit-msg hook)
  --range BASE..HEAD  every non-merge commit in the range (CI)
  --pr-author LOGIN   with --range: skip the whole range when the pull request itself was opened by a
                      bot account (a login ending in `[bot]`, such as dependabot); their origin is recorded
                      at release time with `release_public.py origin`. The login is the one GitHub
                      authenticated for the pull request; a commit's author e-mail is never trusted.
Exit codes: 0 clean, 1 findings, 2 usage error.

The trailer parser and manifest matcher mirror scripts/release_public.py (private, so not importable
here); tests/test_trailer_check.py keeps them equal where both exist.
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "release", "public-manifest.txt")

TRAILER_RE = re.compile(r"^(Origin|Release-Note):[ \t]*(.+?)\s*$", re.I | re.M)
ORIGIN_RES = (
    re.compile(r"^owner item(?:\s*#\d+)?$", re.I),
    re.compile(r"^maintenance$", re.I),
    re.compile(r"^third[- ]party review(?:\s*\(.+\))?$", re.I),
)
BOT_RE = re.compile(r"\[bot\]$", re.I)
PLUGIN_JSON_RE = re.compile(r"^plugins/([^/]+)/\.claude-plugin/plugin\.json$")


def glob_re(pattern):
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
    return allow, deny


def published(path, manifest):
    allow, deny = manifest
    if path.startswith('"'):
        return True  # a quoted (unparseable) path cannot be matched; fail closed
    return any(rx.match(path) for rx in allow) and not any(rx.match(path) for rx in deny)


def parse_trailers(body):
    """Trailers of the message's last paragraph only, so an example quoted in the body does not count."""
    paras = [p for p in re.split(r"\n\s*\n", (body or "").strip()) if p.strip()]
    out = {}
    for m in TRAILER_RE.finditer(paras[-1] if len(paras) > 1 else ""):
        out[m.group(1).lower()] = m.group(2)
    return out


def _version(text):
    try:
        v = json.loads(text or "").get("version")
    except (ValueError, AttributeError):
        return None
    return v if isinstance(v, str) else None


def bumped_versions(paths, read_file, read_old):
    """{plugin: new version} for each plugin.json whose `version` changed in this commit; an edit to its
    description or keywords alone is not a bump. A new plugin.json counts as a bump."""
    out = {}
    for p in paths:
        m = PLUGIN_JSON_RE.match(p)
        if not m:
            continue
        new, old = _version(read_file(p)), _version(read_old(p)) if read_old else None
        if new and new != old:
            out[m.group(1)] = new
    return out


def notes_problems(body, read_file, bumped=None):
    """Short problem names for the release-notes file a version bump carries (scripts/release_notes.py).
    [] when that script is absent (an older branch), so the check never breaks a commit for a missing file."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import release_notes
    except ImportError:
        return []
    found = []
    for problem in release_notes.check(body, read_file, bumped=bumped):
        if problem.startswith("Release-"):
            found.append("bad-release-trailer")
        elif problem.startswith("the subject names"):
            found.append("release-notes-version-mismatch")
        elif problem.startswith("no release note file") or "names no plugin version" in problem:
            found.append("missing-release-notes-file")
        else:
            found.append("release-notes-mismatch")
    return sorted(set(found))


def problems(body, paths, manifest, read_file=None, read_old=None):
    """[] when the message is fine for the files it changes, else short problem names. With `read_file`
    (a reader of the commit's tree) and `read_old` (of its parent's), a version bump must also carry its
    release-notes file, for the versions it really bumps."""
    if not any(published(p, manifest) for p in paths):
        return []
    tr = parse_trailers(body)
    found = []
    origin = " ".join(tr.get("origin", "").split())
    if not origin:
        found.append("missing-origin")
    elif not any(rx.match(origin) for rx in ORIGIN_RES):
        found.append("bad-origin")
    if not tr.get("release-note", "").strip():
        found.append("missing-release-note")
    elif read_file is not None:
        bumped = bumped_versions(paths, read_file, read_old)
        if bumped:
            found += notes_problems(body, read_file, bumped)
    return found


def git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        raise RuntimeError("git %s failed" % args[0])
    return r.stdout


def strip_comments(text):
    return "\n".join(l for l in text.splitlines() if not l.startswith("#"))


def check_message(path, manifest):
    with open(path, encoding="utf-8") as f:
        body = strip_comments(f.read())
    files = nul_split(git("diff", "--cached", "--name-only", "--no-renames", "-z"))
    return [("commit-message", p) for p in problems(body, files, manifest, lambda rel: show(":" + rel),
                                                    lambda rel: show("HEAD:" + rel))]


def show(spec):
    """A file of a tree (`:path` for the index, `<sha>:path`), or None when it is not there."""
    r = subprocess.run(["git", "show", spec], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    return r.stdout if r.returncode == 0 else None


def nul_split(text):
    return [p for p in text.split("\0") if p]


def check_range(rng, manifest):
    out = []
    for sha in git("log", "--no-merges", "--format=%H", rng).split():
        body = git("show", "-s", "--format=%B", sha)
        paths = nul_split(git("diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "--no-renames",
                              "-z", sha))
        out += [(sha[:10], p) for p in problems(body, paths, manifest,
                                                 lambda rel, sha=sha: show("%s:%s" % (sha, rel)),
                                                 lambda rel, sha=sha: show("%s^:%s" % (sha, rel)))]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--message", metavar="FILE")
    g.add_argument("--range", metavar="BASE..HEAD")
    ap.add_argument("--pr-author", metavar="LOGIN", default="")
    a = ap.parse_args(argv)
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            manifest = load_manifest(f.read())
    except OSError:
        print("trailer_check: no release/public-manifest.txt here; nothing to check")
        return 0
    if a.range and BOT_RE.search(a.pr_author.strip()):
        print("trailer_check: pull request opened by a bot account; origin is recorded at release time")
        return 0
    try:
        found = check_message(a.message, manifest) if a.message else check_range(a.range, manifest)
    except (RuntimeError, OSError) as e:
        print("trailer_check: %s" % e, file=sys.stderr)
        return 2
    for where, problem in found:
        print("%s: trailers/%s" % (where, problem))
    if found:
        print("A commit touching a published path ends with `Origin: owner item #N` (or maintenance, or "
              "third-party review (<who>)) and `Release-Note: <one plain sentence>` trailers "
              "(docs/RELEASING.md).", file=sys.stderr)
        if any(p in ("missing-release-notes-file", "release-notes-mismatch", "bad-release-trailer",
                     "release-notes-version-mismatch")
               for _, p in found):
            print("A commit that bumps a plugin version also adds its notes file, the one users are shown after "
                  "an update: `python scripts/release_notes.py add --message-file <message file>`, `git add` the "
                  "file it prints, then `git commit -F <message file>`. `python scripts/release_notes.py check "
                  "--message-file <message file>` says what is wrong (docs/RELEASING.md).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
