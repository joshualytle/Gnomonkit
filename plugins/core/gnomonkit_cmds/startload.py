"""gnomonkit start-load: what a session's start context is made of, read from its own transcript.

    gnomonkit start-load [--session ID | --transcript PATH] [--json]

A session pays its start context on every turn and again at every replacement, so an orchestrating primary
that is replaced several times a day pays it many times. This reads one transcript up to its first assistant
turn and splits what that turn was sent into parts: the system prompt, the skill list, the deferred-tool and
MCP-server lists, the agent list, the instruction files (CLAUDE.md, memory), each session-start hook's text
(split again by its headed blocks, such as the skill routing map), the first prompt (the brief or handoff),
and the rest (tool definitions and framing, which the transcript does not show). Sizes are characters, with
tokens estimated at four characters each; the total is the first turn's real token count.

Which session: --transcript names the file; --session (default: this session, CLAUDE_CODE_SESSION_ID) finds
<config folder>/projects/*/<id>.jsonl. Nothing is stored and nothing leaves the machine: the numbers are this
session's own, printed for you, never written to the repository. `context.orchestrator_start` (lean by
default) leaves the routing map and the unpinned always-load lessons out of the orchestrator's start; the
output marks the parts that setting covers. Read-only.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys

CHARS_PER_TOKEN = 4
# Transcript attachment kinds and the part each one is.
PARTS = {
    "skill_listing": "skill list",
    "deferred_tools_delta": "deferred tool names",
    "mcp_instructions_delta": "MCP server instructions",
    "agent_listing_delta": "agent list",
    "instructions": "instruction files (CLAUDE.md, memory)",
    "session_context": "session context",
    "environment": "environment",
    "auto_mode": "mode text",
}
# A headed block in a hook's text: a paragraph opening with a capitalised word and a short heading that ends in
# '.' or ':' (SKILL ROUTING MAP., USER PROFILE (...)., LESSONS from your history: ...).
HEADING = re.compile(r"^([A-Z][A-Z0-9'&/-]{2,}(?: [^\n.:]{1,60})?)[.:]")
# The map's own sections, which belong to the map's block rather than starting their own.
MAP = "SKILL ROUTING MAP"
MAP_SECTIONS = ("HOW TO USE IT", "WHY")
# What the orchestrator's lean start leaves out (core's own headings: the routing map, the always-load lessons).
LEAN_COVERS = (MAP, "LESSONS from your history: the always-load")


def transcript_for(session: str, home: str | None = None) -> str | None:
    from gnomonkit_cmds import _common as C
    base = home or C.claude_home()
    sid = re.sub(r"[^A-Za-z0-9_-]", "", session or "")
    if not sid:
        return None
    hits = glob.glob(os.path.join(base, "projects", "*", sid + ".jsonl"))
    return max(hits, key=os.path.getmtime) if hits else None


def _usage(entry: dict) -> int:
    u = (entry.get("message") or {}).get("usage") or {}
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def _text(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, list):
        return "\n".join(_text(x) for x in v)
    if isinstance(v, dict):
        return _text(v.get("text") if "text" in v else v.get("content", ""))
    return ""


def _blocks(text: str) -> list:
    """(heading, chars) per headed block of a hook's text; text before the first heading is 'other'."""
    out, head, size = [], "other", 0
    for para in re.split(r"\n\s*\n", text):
        m = HEADING.match(para.strip())
        if m and not (head == MAP and m.group(1).strip() in MAP_SECTIONS):
            if size:
                out.append((head, size))
            head, size = m.group(1).strip(), 0
        size += len(para) + 2
    if size:
        out.append((head, size))
    return out


def measure(path: str) -> dict:
    """The start load of the transcript at `path`: {"total": tokens, "parts": [{part, chars, tokens, lean}]}."""
    parts: dict = {}

    def add(name, chars, lean=False):
        p = parts.setdefault(name, {"part": name, "chars": 0, "lean": lean})
        p["chars"] += chars

    total = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict) or e.get("isSidechain"):
                continue
            kind = e.get("type")
            if kind == "assistant":
                total = _usage(e)
                if total:
                    break
                continue
            if kind == "attachment":
                a = e.get("attachment") or {}
                t = a.get("type")
                if t == "prompt_snapshot":
                    add("system prompt", len(_text(a.get("systemPrompt"))))
                elif t == "hook_additional_context":
                    event = str(a.get("hookEvent") or a.get("hookName") or "hook")
                    content = a.get("content")       # one string per hook, or one string
                    pieces = content if isinstance(content, list) else [content]
                    for head, size in [b for piece in pieces for b in _blocks(_text(piece))]:
                        add(f"{event} hook: {head[:60]}", size, any(head.startswith(x) for x in LEAN_COVERS))
                elif t in PARTS:
                    a2 = {k: v for k, v in a.items() if k not in ("type", "isInitial", "skillCount")}
                    add(PARTS[t], len(json.dumps(a2, ensure_ascii=False)))
            elif kind == "user" and not any(p.startswith("first prompt") for p in parts):
                add("first prompt (brief or handoff)", len(_text((e.get("message") or {}).get("content"))))
    rows = sorted(parts.values(), key=lambda p: -p["chars"])
    for r in rows:
        r["tokens"] = r["chars"] // CHARS_PER_TOKEN
    seen = sum(r["tokens"] for r in rows)
    if total:
        rows.append({"part": "rest (tool definitions, framing)", "chars": None, "tokens": max(0, total - seen),
                     "lean": False})
    return {"transcript": path, "total": total, "parts": rows}


def render(m: dict) -> str:
    total = m["total"] or sum(r["tokens"] for r in m["parts"]) or 1
    lines = [f"Start load of {m['transcript']}",
             f"first turn: {m['total']} tokens" if m["total"] else "no assistant turn yet: sizes only", ""]
    for r in m["parts"]:
        share = 100.0 * r["tokens"] / total
        mark = "  (left out of the orchestrator's lean start)" if r["lean"] else ""
        lines.append(f"{r['tokens']:>8}  {share:5.1f}%  {r['part']}{mark}")
    lines += ["", "tokens are estimated at %d characters each, except the first turn's total" % CHARS_PER_TOKEN]
    return "\n".join(lines)


def cmd_start_load(args) -> int:
    path = args.transcript or transcript_for(args.session or os.environ.get("CLAUDE_CODE_SESSION_ID", ""))
    if not path or not os.path.isfile(path):
        print("no transcript found: pass --transcript PATH or --session ID", file=sys.stderr)
        return 2
    m = measure(path)
    print(json.dumps(m, indent=2) if args.json else render(m))
    return 0


def register(sub) -> None:
    p = sub.add_parser("start-load", help="what a session's start context is made of, from its own transcript",
                       description=__doc__.split("\n\n", 1)[1] if "\n\n" in __doc__ else None)
    p.add_argument("--session", help="session id (default: this session)")
    p.add_argument("--transcript", help="a transcript file instead")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_start_load)
