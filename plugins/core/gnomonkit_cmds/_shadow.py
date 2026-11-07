"""Overlay skills that shadow a core skill: finding them, recording where they came from, comparing.

A private overlay may carry a skill with the same bare name as a core skill. Claude Code namespaces
skills by plugin (core:x, overlay:x), so both stay installed; the overlay's wins because core's router
and skill map name `overlay:x` where they would have named `core:x`.

A shadow records the core text it was taken from in its SKILL.md frontmatter:

    shadows: core
    shadows-core-version: 1.11.1
    shadows-hash: <16 hex digits of the sha256 of core's SKILL.md, line endings as LF>

`gnomonkit skills drift` compares that hash with core's SKILL.md today. Standard library only; every
reader here fails soft (a hook imports it), returning an empty answer rather than raising.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

from . import _common as C

PLUGIN_ROOT = "plugins/overlay"
RECORD_KEYS = ("shadows", "shadows-core-version", "shadows-hash")
_FM = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*$")


def read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeError):
        return None


def text_hash(text: str) -> str:
    """16 hex digits of the sha256 of `text` with CRLF/CR read as LF, so a checkout's line endings don't matter."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def frontmatter(text: str) -> dict:
    """The `key: value` lines of a SKILL.md frontmatter block ({} when there is none). Keys are lower-cased."""
    m = _FM.match(text or "")
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() and not k.startswith((" ", "\t")):
            out[k.strip().lower()] = v.strip().strip("'\"")
    return out


def with_record(text: str, version: str, digest: str) -> str:
    """`text` with the shadow record set in its frontmatter (replacing an older record)."""
    m = _FM.match(text)
    record = ["shadows: core", "shadows-core-version: %s" % version, "shadows-hash: %s" % digest]
    if not m:
        return "---\n" + "\n".join(record) + "\n---\n" + text
    kept = [ln for ln in m.group(1).splitlines()
            if ln.partition(":")[0].strip().lower() not in RECORD_KEYS]
    return "---\n" + "\n".join(kept + record) + "\n---\n" + text[m.end():]


def core_skills_dir() -> str:
    return os.path.join(C.core_dir(), "skills")


def core_skill_path(name: str) -> str:
    return os.path.join(core_skills_dir(), name, "SKILL.md")


def overlay_plugin_dir(overlay: str) -> str:
    return os.path.join(overlay, *PLUGIN_ROOT.split("/"))


def overlay_plugin_name(overlay: str) -> str:
    """The overlay plugin's name from its manifest ("overlay" when it can't be read)."""
    text = read_text(os.path.join(overlay_plugin_dir(overlay), ".claude-plugin", "plugin.json"))
    try:
        return re.sub(r"[^A-Za-z0-9_-]", "", str(json.loads(text).get("name") or "")) or "overlay"
    except (TypeError, ValueError, AttributeError):
        return "overlay"


def overlay_skill_names(overlay: str) -> list:
    """Names of the skills in the overlay plugin that have a SKILL.md, sorted."""
    base = os.path.join(overlay_plugin_dir(overlay), "skills")
    try:
        names = [n for n in os.listdir(base) if _NAME.match(n) and os.path.isfile(os.path.join(base, n, "SKILL.md"))]
    except OSError:
        return []
    return sorted(names)


def shadow_names(overlay: str | None) -> list:
    """Overlay skills whose name is also a core skill's, sorted."""
    if not overlay:
        return []
    return [n for n in overlay_skill_names(overlay) if os.path.isfile(core_skill_path(n))]


def classify(overlay: str, name: str) -> dict:
    """What `name`'s shadow says and where it stands against core's text today.

    status: current (core is unchanged since the copy), changed (core's text differs from the copy's
    source), unrecorded (no record, so nothing to compare), gone (core no longer has the skill)."""
    mine = frontmatter(read_text(os.path.join(overlay_plugin_dir(overlay), "skills", name, "SKILL.md")) or "")
    core_text = read_text(core_skill_path(name))
    taken = mine.get("shadows-hash", "")
    row = {"name": name, "taken_from": mine.get("shadows-core-version", ""), "taken_hash": taken,
           "core_version": C.core_version()}
    if core_text is None:
        row["status"] = "gone"
    elif not taken:
        row["status"] = "unrecorded"
    else:
        row["status"] = "current" if taken == text_hash(core_text) else "changed"
    return row


def overlay_for_hooks() -> str | None:
    """The overlay to look for shadows in from a hook: the one the personal profile lives in, else None."""
    try:
        from . import overlay as O
        return O.configured_overlay()
    except Exception:  # noqa: BLE001 - a hook must never fail over this
        return None
