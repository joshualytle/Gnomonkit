#!/usr/bin/env python3
"""release_notes -- the release notes users see after an update, written from each commit's trailers.

A commit that bumps a plugin version carries, in its last paragraph (docs/RELEASING.md):

  Release-Note: One plain sentence a user would understand.            (required, as before)
  Release-Attention: behaviour-change | new-refusal | action-needed    (optional: listed first)
  Release-OS: windows | macos | linux (one or more)                    (optional: the note is shown only there)
  Release-Ask: <profile setting key> [windows] [macos] [linux]         (optional, repeatable: a new setting
                                                                         that needs the user's choice; the
                                                                         update notice asks it, on those OSes)

`add` turns that message into one file in plugins/core/whats-new/ (the core plugin carries every note, so
an installed plugin can show them; commit messages never leave the development repository). The file is
named after the versions the subject names, so parallel pull requests never touch the same file:

  python scripts/release_notes.py add --message-file msg.txt     then `git add` the file it prints and
                                                                   commit with `git commit -F msg.txt`
  python scripts/release_notes.py check --message-file msg.txt   what trailer_check runs for the commit-msg hook
  python scripts/release_notes.py seed v0.0.5 origin/main        one file with the notes of every commit in
                                                                   the range (the notes that predate `add`)

The subject names the versions the way every release commit does: "core 1.74.0, interjector 1.74.0: ...".
Exit codes: 0 clean, 1 findings, 2 usage error. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOTES_REL = "plugins/core/whats-new"
PLUGINS = ("core", "interjector", "supply-chain", "portal")
ATTENTION_KINDS = ("behaviour-change", "new-refusal", "action-needed")
OSES = ("windows", "macos", "linux")
VERSION_RE = re.compile(r"\b(core|interjector|supply-chain|portal)\s+(?:and\s+)?v?(\d+\.\d+\.\d+)\b")
TRAILER_RE = re.compile(r"^(Release-Note|Release-Attention|Release-OS|Release-Ask):[ \t]*(.+?)\s*$", re.I | re.M)
KEY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
# Seeded history only: commits that changed nothing a user sees besides version numbers.
NOISE_RE = re.compile(r"^(Version bump|Bump |Versions for|No change beyond|Fix two test)", re.I)


def strip_comments(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.startswith("#"))


ATTRIBUTION_RE = re.compile(r"^(Co-Authored-By|Claude-Session|Signed-off-by):", re.I)


def last_paragraph(body: str) -> str:
    """The trailer paragraph: the last one, passing over a final paragraph that only holds attribution
    lines (some older commits put those after a blank line)."""
    paras = [p for p in re.split(r"\n\s*\n", body.strip()) if p.strip()]
    while len(paras) > 1 and all(ATTRIBUTION_RE.match(l.strip()) for l in paras[-1].splitlines() if l.strip()):
        paras.pop()
    return paras[-1] if paras else ""


def versions_from_subject(subject: str) -> dict:
    """{plugin: version} from the part of the subject before its first colon."""
    head = subject.split(":", 1)[0] if ":" in subject else ""
    return {p: v for p, v in VERSION_RE.findall(head)}


def parse(message: str) -> dict:
    """{"subject", "versions", "note", "attention", "ask", "problems"} for a commit message."""
    message = strip_comments(message).strip()
    subject = message.splitlines()[0].strip() if message else ""
    found = {"note": None, "attention": None, "os": [], "ask": []}
    problems = []
    for name, value in TRAILER_RE.findall(last_paragraph(message)):
        name = name.lower()
        if name == "release-note":
            found["note"] = value.strip()
        elif name == "release-attention":
            kind = value.strip().lower().replace(" ", "-")
            if kind not in ATTENTION_KINDS:
                problems.append("Release-Attention must be one of %s" % ", ".join(ATTENTION_KINDS))
            found["attention"] = kind
        elif name == "release-os":
            oses = [o.lower() for o in value.split()]
            if not oses or any(o not in OSES for o in oses):
                problems.append("Release-OS takes one or more of %s" % ", ".join(OSES))
            found["os"] = [o for o in oses if o in OSES]
        else:
            parts = value.split()
            key, oses = parts[0], [o.lower() for o in parts[1:]]
            if not KEY_RE.match(key) or any(o not in OSES for o in oses):
                problems.append("Release-Ask takes a setting key and optional OS names (%s)" % ", ".join(OSES))
            found["ask"].append({"key": key, "os": oses})
    return {"subject": subject, "versions": versions_from_subject(subject), "problems": problems, **found}


def entry(parsed: dict, date: str) -> dict:
    note = parsed["note"]
    if not note:     # older commits without the trailer: the subject's text, as a sentence
        note = parsed["subject"].split(":", 1)[-1].strip()
        note = (note[:1].upper() + note[1:]).rstrip(".") + "." if note else note
    e = {"versions": parsed["versions"], "date": date, "note": note}
    if parsed["attention"]:
        e["attention"] = parsed["attention"]
    if parsed["os"]:
        e["os"] = parsed["os"]
    if parsed["ask"]:
        e["ask"] = parsed["ask"]
    return e


def file_name(versions: dict) -> str:
    return "_".join("%s-%s" % (p, versions[p]) for p in PLUGINS if p in versions) + ".json"


def dumps(entries: list) -> str:
    return json.dumps({"format": 1, "entries": entries}, indent=1, ensure_ascii=False) + "\n"


def same(a: dict, b: dict) -> bool:
    keys = ("versions", "note", "attention", "os", "ask")
    return all((a.get(k) or None) == (b.get(k) or None) for k in keys)


def schema_keys():
    """The profile setting keys a Release-Ask may name, from the core plugin in this checkout; None when
    it cannot be read (then any well-formed key passes)."""
    core = os.path.join(ROOT, "plugins", "core")
    try:
        if core not in sys.path:
            sys.path.insert(0, core)
        from gnomonkit_cmds import _common
        return set(_common.SCHEMA_BY_KEY)
    except Exception:  # noqa: BLE001
        return None


def check(message: str, read_file, bumped: dict | None = None) -> list:
    """Problems with the notes file for this message. `read_file(rel_path)` returns its text or None.
    Called only for a commit that changes a plugin's version; `bumped` is {plugin: version} as its
    plugin.json files say, which the subject must name exactly."""
    p = parse(message)
    out = list(p["problems"])
    known = schema_keys()
    if known is not None:
        for a in p["ask"]:
            if KEY_RE.match(a["key"]) and a["key"] not in known:
                out.append("Release-Ask names %s, which is not a profile setting (a typo is never asked)" % a["key"])
    if not p["versions"]:
        return out + ["the subject names no plugin version (\"core 1.74.0: ...\"), so no release note file "
                      "can be matched to it"]
    if bumped is not None and p["versions"] != bumped:
        out.append("the subject names %s but plugin.json bumps %s: the notes would never be shown" % (
            ", ".join("%s %s" % kv for kv in sorted(p["versions"].items())),
            ", ".join("%s %s" % kv for kv in sorted(bumped.items()))))
    rel = "%s/%s" % (NOTES_REL, file_name(p["versions"]))
    text = read_file(rel)
    fix = ("run `python scripts/release_notes.py add --message-file <your message file>`, `git add %s`, then "
           "commit with `git commit -F <your message file>`" % rel)
    if text is None:
        return out + ["no release note file %s for this version bump: %s" % (rel, fix)]
    try:
        entries = json.loads(text).get("entries") or []
    except (ValueError, AttributeError):
        return out + ["%s is not valid JSON: %s" % (rel, fix)]
    want = entry(p, "")
    if not any(isinstance(e, dict) and same(e, want) for e in entries):
        out.append("%s does not match this message's Release-Note / Release-Attention / Release-Ask: %s"
                   % (rel, fix))
    return out


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout


def cmd_add(a) -> int:
    with open(a.message_file, encoding="utf-8") as fh:
        p = parse(fh.read())
    if p["problems"]:
        print("\n".join("release_notes: " + x for x in p["problems"]), file=sys.stderr)
        return 1
    if not p["versions"]:
        print("release_notes: the subject names no plugin version (\"core 1.74.0: ...\")", file=sys.stderr)
        return 1
    if not p["note"]:
        print("release_notes: no Release-Note: trailer in the message's last paragraph", file=sys.stderr)
        return 1
    date = a.date or datetime.date.today().isoformat()
    path = os.path.join(ROOT, NOTES_REL, file_name(p["versions"]))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(dumps([entry(p, date)]))
    print(os.path.relpath(path, ROOT).replace(os.sep, "/"))
    return 0


def cmd_check(a) -> int:
    with open(a.message_file, encoding="utf-8") as fh:
        message = fh.read()

    def staged(rel):
        r = subprocess.run(["git", "show", ":" + rel], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        return r.stdout if r.returncode == 0 else None

    problems = check(message, staged)
    for x in problems:
        print("release_notes: " + x)
    return 1 if problems else 0


def vtuple(v: str):
    return tuple(int(x) for x in v.split("."))


def released_versions(ref: str) -> dict:
    """{plugin: version} in the release `ref` (a tag on the public lineage, which shares no history with
    development, so the range is cut by version rather than by ancestry)."""
    out = {}
    for p in PLUGINS:
        try:
            out[p] = json.loads(git("show", "%s:plugins/%s/.claude-plugin/plugin.json" % (ref, p)))["version"]
        except (subprocess.CalledProcessError, ValueError, KeyError):
            pass
    return out


def cmd_seed(a) -> int:
    released = released_versions(a.since)
    out = git("log", "--reverse", "--date=short", "--format=%ad%x00%B%x1e", a.to)
    entries = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if "\x00" not in rec:
            continue
        date, body = rec.split("\x00", 1)
        p = parse(body)
        if NOISE_RE.match(entry(p, "")["note"]):
            continue
        if p["versions"] and any(q not in released or vtuple(v) > vtuple(released[q])
                                 for q, v in p["versions"].items()):
            entries.append(entry(p, date.strip()))
    entries.reverse()
    seen, kept = set(), []
    for e in entries:          # newest first: a note repeated by a later review round is kept once, newest
        if e["note"] not in seen:
            seen.add(e["note"])
            kept.append(e)
    entries = kept
    marks_path = a.marks or os.path.join(ROOT, "scripts", "release_notes_seed.json")
    try:
        with open(marks_path, encoding="utf-8") as fh:
            marks = json.load(fh).get("marks") or {}
    except (OSError, ValueError):
        marks = {}
    try:
        with open(marks_path, encoding="utf-8") as fh:
            rewrites = json.load(fh).get("rewrites") or {}
    except (OSError, ValueError):
        rewrites = {}
    used, rewritten = set(), set()
    for e in entries:
        original = e["note"]
        rw = rewrites.get(original)
        if isinstance(rw, dict):
            rewritten.add(original)
            if rw.get("note"):
                e["note"] = rw["note"]
            if rw.get("maintenance") is True:
                e["maintenance"] = True
                e.pop("attention", None)
            elif rw.get("attention") in ATTENTION_KINDS:
                e["attention"] = rw["attention"]
            elif "attention" in rw:
                e.pop("attention", None)
            if rw.get("os"):
                e["os"] = [o for o in rw["os"] if o in OSES]
        first = next(p for p in PLUGINS if p in e["versions"])
        key = "%s %s" % (first, e["versions"][first])
        m = marks.get(key)
        if not m or (m.get("match") and m["match"] not in original):
            continue
        used.add(key)
        if m.get("note"):
            e["note"] = m["note"]
        if m.get("attention") in ATTENTION_KINDS:
            e["attention"] = m["attention"]
        if m.get("os"):
            e["os"] = [o for o in m["os"] if o in OSES]
        if isinstance(m.get("ask"), list):
            e["ask"] = [{"key": a["key"], "os": [o for o in a.get("os") or [] if o in OSES]}
                        for a in m["ask"] if isinstance(a, dict) and KEY_RE.match(str(a.get("key")))]
    problems = ["seed mark %s matched no entry" % key for key in sorted(set(marks) - used)]
    problems += ["seed rewrite matched no note: %s" % text[:80] for text in sorted(set(rewrites) - rewritten)]
    known = schema_keys()
    for e in entries:
        for ask in e.get("ask") or []:
            if known is not None and ask["key"] not in known:
                problems.append("seeded Release-Ask %s is not a profile setting" % ask["key"])
    if problems:
        print("\n".join("release_notes: " + x for x in problems), file=sys.stderr)
        if not a.allow_unused:
            print("release_notes: nothing written (pass --allow-unused to write anyway)", file=sys.stderr)
            return 1
    name =a.name or "history-%s.json" % a.since
    path = os.path.join(ROOT, NOTES_REL, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(dumps(entries))
    print("%s: %d entries" % (os.path.relpath(path, ROOT).replace(os.sep, "/"), len(entries)))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("--message-file", required=True)
    p.add_argument("--date", help="YYYY-MM-DD (default today)")
    p.set_defaults(func=cmd_add)
    p = sub.add_parser("check")
    p.add_argument("--message-file", required=True)
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("seed")
    p.add_argument("since")
    p.add_argument("to")
    p.add_argument("--name")
    p.add_argument("--marks", help="hand marks (default scripts/release_notes_seed.json)")
    p.add_argument("--allow-unused", action="store_true",
                   help="write even when a hand mark matched nothing or names an unknown setting")
    p.set_defaults(func=cmd_seed)
    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
