"""A small orchestrator brief: the standing sections of a handoff live in a file, read when needed.

An orchestrator primary's handoff tends to carry the same long standing sections every time (the owner's standing
orders, the rules it keeps): loaded at every successor's start and re-read on every turn, they keep its context
large. At handoff, `split` moves each `## ` section whose heading holds one of dispatch.standing_headings (words,
case ignored) into $GNOMONKIT_HOME/dispatch/standing/<project>.md, replacing that file, and leaves one pointer
line in the brief. A handoff with no such section leaves the file as it was, so the standing text carries over.

The brief then tells the successor to work from a fixed small context: the work log's newest state line, the
board and the digest, and to read the standing file only when a decision needs it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_HEAD = re.compile(r"^(#{2,3})\s+(.+?)\s*$")


def path(project: str) -> Path:
    base = os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", project or "project")[:80]
    return Path(base) / "dispatch" / "standing" / f"{safe}.md"


def words(setting) -> list:
    if isinstance(setting, list):
        items = setting
    else:
        items = str(setting or "").split(",")
    return [w.strip().lower() for w in items if w.strip()]


def split(body: str, heads) -> tuple:
    """(the brief without the standing sections, the standing text, the headings moved). A section runs from its
    `## ` (or `### `) heading to the next heading of the same or a higher level."""
    keys = words(heads)
    if not keys:
        return body, "", []
    lines = (body or "").splitlines(keepends=True)
    keep, moved, names = [], [], []
    take_level = 0
    for ln in lines:
        m = _HEAD.match(ln.rstrip("\n"))
        if m:
            level = len(m.group(1))
            if take_level and level <= take_level:
                take_level = 0
            if not take_level and any(k in m.group(2).lower() for k in keys):
                take_level = level
                names.append(m.group(2).strip())
        (moved if take_level else keep).append(ln)
    return "".join(keep), "".join(moved).strip(), names


def save(project: str, text: str) -> Path:
    p = path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(text.rstrip() + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def pointer(project: str, names: list, dispatch_cmd: str) -> str:
    p = path(project)
    moved = f" ({', '.join(names)})" if names else ""
    return (f"\n## Work from a small context\n\nYou orchestrate: keep your context small. Work from the work log's newest "
            f"state line, the board (`{dispatch_cmd} list`) and the digest (`{dispatch_cmd} digest`); routine reports "
            f"and settled tick findings wait there, not in your chat. The standing sections{moved} are in `{p}`: "
            "read it when a decision needs them, not at every start.\n")


def apply(project: str, body: str, heads, dispatch_cmd: str) -> tuple:
    """(the brief body to use, what was done in one line). Writes the standing file when sections moved."""
    rest, text, names = split(body, heads)
    if text:
        save(project, text)
        return rest + pointer(project, names, dispatch_cmd), f"moved {len(names)} standing section(s) to {path(project)}"
    if path(project).is_file():
        return body + pointer(project, [], dispatch_cmd), "kept the standing file from the last handoff"
    return body + pointer(project, [], dispatch_cmd).split(" The standing sections")[0] + "\n", ""
