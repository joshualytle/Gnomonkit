"""The start-load review: what each project's sessions load before the first prompt, with sizes, and what to trim.

A session that starts with a large share of its budget already used has little room before it must hand off. The health check measures the
start load (MEASURED, from the transcripts); this module says what makes it up, per project, from the files that
feed it. Sizes are ESTIMATED as characters / 4 (a token is about four characters) and are labelled so.

Parts, each with its size and a proposal where it is large:

- instructions: the project's CLAUDE.md files (project, .claude/, CLAUDE.local.md) and the user's own;
- memory index: the project's auto-memory MEMORY.md, loaded into every session;
- skills: the name and description of every skill an enabled plugin, the project or the user offers (the list
  every session carries);
- tools: MCP servers the project's .mcp.json starts (their tool lists load on demand, so the count is shown, not
  a size);
- handoff: the newest handoff file written for the project (a successor reads it, and what it names, first).

It calls no model and writes nothing but the dictionary the health pass keeps in health.json. Standard library only;
nothing here raises on a missing or broken file.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

CHARS_PER_TOKEN = 4
MAX_FILE_BYTES = 2_000_000
FILE_TRIM_TOKENS = 3_000        # an instruction or memory file larger than this gets a trim proposal
SKILLS_TRIM_TOKENS = 6_000      # a skill list larger than this gets a proposal
HANDOFF_TRIM_TOKENS = 4_000     # a handoff larger than this gets a proposal
MCP_TRIM_SERVERS = 4            # more servers than this gets a proposal
TOP = 3                         # parts named in a start-heavy finding


def _tok(text: str) -> int:
    return -(-len(text) // CHARS_PER_TOKEN)


def _read(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _json(path: Path) -> dict:
    try:
        d = json.loads(_read(path) or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def config_dir() -> Path:
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return Path(os.path.expanduser(raw)) if raw else Path.home() / ".claude"


def _slug(folder: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(folder or ""))


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---", re.S)


def _skill_line(path: Path) -> int:
    """Tokens one skill adds to the list: its name and description from the front matter."""
    m = _FRONT.match(_read(path))
    if not m:
        return 0
    keep = [ln for ln in m.group(1).splitlines() if ln.split(":", 1)[0].strip() in ("name", "description")]
    return _tok("\n".join(keep))


def _skills_under(root: Path) -> list:
    out = []
    try:
        for p in sorted(root.glob("*/SKILL.md")):
            out.append((p.parent.name, _skill_line(p)))
    except OSError:
        pass
    return out


def _enabled_plugins(folder: Path) -> list:
    on = {}
    for f in (config_dir() / "settings.json", folder / ".claude" / "settings.json",
              folder / ".claude" / "settings.local.json"):
        ep = _json(f).get("enabledPlugins")
        if isinstance(ep, dict):
            on.update({str(k): bool(v) for k, v in ep.items()})
    return sorted(k for k, v in on.items() if v)


def _plugin_skills(plugin: str) -> list:
    """The skills of an installed plugin ("name@marketplace"), newest installed version."""
    name, _, market = plugin.partition("@")
    base = config_dir() / "plugins" / "cache" / market / name
    try:
        versions = sorted((d for d in base.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime)
    except OSError:
        return []
    return _skills_under(versions[-1] / "skills") if versions else []


def _instructions(folder: Path) -> list:
    parts = []
    for label, p in (("CLAUDE.md", folder / "CLAUDE.md"), (".claude/CLAUDE.md", folder / ".claude" / "CLAUDE.md"),
                     ("CLAUDE.local.md", folder / "CLAUDE.local.md"),
                     ("user CLAUDE.md", config_dir() / "CLAUDE.md")):
        t = _read(p)
        if t:
            parts.append({"name": label, "tokens": _tok(t), "estimated": True})
    return parts


def _handoff(project: str, dispatch: Path | None) -> dict | None:
    if dispatch is None or not dispatch.is_dir():
        return None
    try:
        files = [p for p in dispatch.glob("*handoff*.md") if project.lower() in p.name.lower()]
        p = max(files, key=lambda x: x.stat().st_mtime) if files else None
    except (OSError, ValueError):
        return None
    if p is None:
        return None
    t = _read(p)
    refs = len(set(re.findall(r"(?:[A-Za-z]:[\\/]|~[\\/]|\./|[\w.-]+/)[\w./\\-]+\.\w{1,5}", t)))
    return {"name": "newest handoff", "file": p.name, "tokens": _tok(t), "named_files": refs, "estimated": True}


def _proposals(parts: list, mcp_servers: int, skill_count: int, plugins: list, start: int | None) -> list:
    out = []
    for p in parts:
        if p["name"] in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md", "user CLAUDE.md", "memory index") \
                and p["tokens"] > FILE_TRIM_TOKENS:
            out.append(f"{p['name']} is about {p['tokens']:,} tokens, loaded by every session: move what is only "
                       f"sometimes needed into a skill or a file read on demand, and keep rules short")
        if p["name"] == "skill list" and p["tokens"] > SKILLS_TRIM_TOKENS:
            out.append(f"{skill_count} skills add about {p['tokens']:,} tokens to every session: turn off the "
                       f"plugins this project does not use (enabledPlugins in its .claude/settings.json), or shorten "
                       f"the longest descriptions")
        if p["name"] == "newest handoff" and p["tokens"] > HANDOFF_TRIM_TOKENS:
            out.append(f"the newest handoff is about {p['tokens']:,} tokens and names {p.get('named_files', 0)} files "
                       f"to read: keep it to state, decisions and the next step, and name only what the next "
                       f"step needs")
    if mcp_servers > MCP_TRIM_SERVERS:
        out.append(f"{mcp_servers} MCP servers start with each session: drop the ones this project does not use")
    if not out and start:
        out.append("nothing measurable here is large; the rest of the start load is the harness's own prompt, tool "
                   "definitions and hook text, which this review cannot size")
    return out


def project_review(name: str, folder: str, start: dict, dispatch: Path | None = None) -> dict:
    """One project's review. `start` maps a session kind to its MEASURED median start load (tokens)."""
    f = Path(folder) if folder else None
    if f is None or not f.is_dir():
        return {"measured_start": start, "parts": [], "proposals": [], "note": "the project's folder is gone"}
    parts = _instructions(f)
    mem = _read(config_dir() / "projects" / _slug(str(f)) / "memory" / "MEMORY.md")
    if mem:
        parts.append({"name": "memory index", "tokens": _tok(mem), "estimated": True})
    skills = []
    plugins = _enabled_plugins(f)
    for pl in plugins:
        skills += _plugin_skills(pl)
    skills += _skills_under(f / ".claude" / "skills") + _skills_under(config_dir() / "skills")
    if skills:
        parts.append({"name": "skill list", "tokens": sum(t for _, t in skills), "estimated": True,
                      "count": len(skills), "largest": [n for n, _ in sorted(skills, key=lambda x: -x[1])[:3]]})
    servers = _json(f / ".mcp.json").get("mcpServers")
    n_mcp = len(servers) if isinstance(servers, dict) else 0
    if n_mcp:
        parts.append({"name": "mcp servers", "tokens": None, "count": n_mcp})
    h = _handoff(name, dispatch)
    if h:
        parts.append(h)
    parts.sort(key=lambda p: -(p["tokens"] or 0))
    top = max((v for v in start.values() if v), default=None)
    return {"measured_start": start, "parts": parts, "estimated_total": sum(p["tokens"] or 0 for p in parts),
            "proposals": _proposals(parts, n_mcp, len(skills), plugins, top)}


def review(state: dict, rows=None, dispatch: Path | None = None) -> dict:
    """The review for every project in a health pass's `state` (its "projects" and their kinds)."""
    if dispatch is None:
        try:
            from interjector import health as HL
            dispatch = HL.dispatch_dir()
        except Exception:  # noqa: BLE001
            dispatch = None
    out = {}
    for name, p in (state.get("projects") or {}).items():
        start = {k: v["start_median"] for k, v in (p.get("kinds") or {}).items() if v.get("start_median")}
        out[name] = project_review(name, p.get("folder") or "", start, dispatch)
    return out


def summary(rev: dict) -> str:
    """The parts of one project's review, biggest first, as a clause for a finding."""
    bits = [f"{p['name']} ~{p['tokens']:,}" for p in (rev or {}).get("parts", []) if p.get("tokens")][:TOP]
    return ", ".join(bits)


def lines(start_load: dict) -> list:
    """The review as text lines (`health-check --start-load`)."""
    if not start_load:
        return ["start-load review: none yet; run `health-check` first"]
    out = []
    for name, r in sorted(start_load.items()):
        m = ", ".join(f"{k} {v:,}" for k, v in (r.get("measured_start") or {}).items()) or "not measured"
        out.append(f"{name}: measured start load {m} tokens; the parts below add about "
                   f"{r.get('estimated_total', 0):,} (ESTIMATED, characters / {CHARS_PER_TOKEN})")
        for p in r.get("parts") or []:
            size = f"~{p['tokens']:,} tokens" if p.get("tokens") else f"{p.get('count', 0)} servers"
            extra = f", {p['count']} skills" if p.get("count") and p.get("tokens") else ""
            out.append(f"    {p['name']}: {size}{extra}")
        out += [f"    trim: {t}" for t in r.get("proposals") or []]
    return out
