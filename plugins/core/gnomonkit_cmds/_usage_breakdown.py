"""`gnomonkit usage breakdown`: where the use went, from Claude Code's transcripts (reads only).

Answers "why is this project so high" with a script instead of an agent run. For each project, each session role
and each wake source it counts the model turns, the tokens each kind of input cost, the share that was cache
re-reads, and the average context a turn carried.

- **Project**: the transcript's working folder, a worktree counted as its repository (`<name>.worktrees/x` and
  `.claude/worktrees/x` both count as `<name>`).
- **Role**: `primary` or `sub` from the session-dispatch record ($GNOMONKIT_HOME/dispatch/roles.json), `subagent`
  for a transcript under a session's `subagents/` folder, `other` for a session dispatch did not start.
- **Wake source**: what started the turn, from the prompt's `turnOrigin` (or `origin.kind`): `owner` (typed by a
  person), `tick` (a background task whose notice carries the poll's `WAKE` line or whose summary names the poll,
  the tick or the watcher, or a scheduled wake-up), `notification`
  (any other background task's end), `relayed` (a message from another session), `other`. Every assistant turn
  counts against the prompt that started it; a subagent's turns count against the subagent's own prompt.

Only usage numbers and the fields above are read; no prompt text leaves the reader except the test for `WAKE`.
"""
from __future__ import annotations

import json
import os
import re
import time

SOURCES = ("owner", "tick", "notification", "relayed", "other")
ROLES = ("primary", "sub", "subagent", "other")
_WAKE = re.compile(r"(?m)^\s*WAKE \d{1,2}:\d{2} ")
# A background task's end counts as the tick when its summary names the poll, the tick or the watcher (how the
# orchestrator describes the poll it runs in the background).
_TICK = re.compile(r"(?i)\b(poll|tick|watcher)\b")
_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.S)


def _summary(t: str) -> str:
    m = _SUMMARY.search(t or "")
    return m.group(1) if m else ""


_WT = re.compile(r"[\\/](?:\.claude[\\/]worktrees|[^\\/]+\.worktrees)[\\/].*$")


def project_of(cwd: str) -> str:
    """The project folder's name for a working folder; a worktree counts as its repository."""
    s = str(cwd or "").rstrip("\\/")
    m = re.search(r"[\\/]([^\\/]+)\.worktrees(?:[\\/]|$)", s)
    if m:
        return m.group(1)
    s = _WT.sub("", s)
    return re.split(r"[\\/]", s)[-1] if s else "unknown"


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def source_of(entry: dict) -> str | None:
    """The wake source a user entry starts, or None when it starts no turn (a tool result, a hook's addition)."""
    if entry.get("type") != "user" or "toolUseResult" in entry:
        return None
    msg = entry.get("message") if isinstance(entry.get("message"), dict) else {}
    content = msg.get("content")
    if isinstance(content, list) and content and all(isinstance(b, dict) and b.get("type") == "tool_result"
                                                     for b in content):
        return None
    origin = str(entry.get("turnOrigin") or (entry.get("origin") or {}).get("kind") or "").lower()
    if not origin:
        if entry.get("isMeta") or entry.get("isCompactSummary"):
            return None
        return "owner" if _text(content).strip() else None
    if origin == "human":
        return "owner"
    if origin == "peer":
        return "relayed"
    if origin == "scheduled":
        return "tick"
    if origin in ("task_notification", "task-notification"):
        t = _text(content)
        return "tick" if _WAKE.search(t) or _TICK.search(_summary(t)) else "notification"
    return "other"


def _usage(entry: dict):
    if entry.get("type") != "assistant":
        return None
    msg = entry.get("message")
    u = msg.get("usage") if isinstance(msg, dict) else None
    return u if isinstance(u, dict) else None


def _n(v) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def read_roles(home: str | None = None) -> dict:
    """{session id: role} from session-dispatch's records."""
    base = home or os.environ.get("GNOMONKIT_HOME") or os.path.join(os.path.expanduser("~"), ".gnomonkit")
    try:
        with open(os.path.join(base, "dispatch", "roles.json"), encoding="utf-8") as f:
            store = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for key, rec in (store.items() if isinstance(store, dict) else ()):
        if isinstance(rec, dict) and rec.get("role") in ("primary", "sub"):
            for sid in (key, rec.get("sessionId")):
                if sid:
                    out[str(sid)] = rec["role"]
    return out


def transcripts(projects_dir: str, since: float) -> list:
    """[(path, session id, is_subagent)] for main and subagent transcripts changed since `since`."""
    out = []
    try:
        pdirs = [e.path for e in os.scandir(projects_dir) if e.is_dir()]
    except OSError:
        return out
    for pd in pdirs:
        try:
            entries = list(os.scandir(pd))
        except OSError:
            continue
        for e in entries:
            try:
                if e.name.endswith(".jsonl") and e.is_file() and e.stat().st_mtime >= since:
                    out.append((e.path, e.name[:-6], False))
                elif e.is_dir():
                    sub = os.path.join(e.path, "subagents")
                    for s in (os.scandir(sub) if os.path.isdir(sub) else ()):
                        if s.name.endswith(".jsonl") and s.stat().st_mtime >= since:
                            out.append((s.path, e.name, True))
            except OSError:
                continue
    return out


def _bucket() -> dict:
    return {"turns": 0, "input": 0, "cache_read": 0, "cache_write": 0, "output": 0, "context": 0}


def _add(b: dict, u: dict) -> None:
    inp, cr, cw = _n(u.get("input_tokens")), _n(u.get("cache_read_input_tokens")), _n(u.get("cache_creation_input_tokens"))
    b["turns"] += 1
    b["input"] += inp
    b["cache_read"] += cr
    b["cache_write"] += cw
    b["output"] += _n(u.get("output_tokens"))
    b["context"] += inp + cr + cw


def scan(files: list, roles: dict, since_iso: str = "") -> dict:
    """{project: {role: {source: bucket}}} from the transcripts."""
    out: dict = {}
    for path, sid, is_sub in files:
        role = "subagent" if is_sub else roles.get(sid, "other")
        source, project, seen = "other", None, set()
        try:
            f = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with f:
            for line in f:
                if '"type":"user"' not in line and '"type":"assistant"' not in line \
                        and '"type": "user"' not in line and '"type": "assistant"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                if project is None and e.get("cwd"):
                    project = project_of(e["cwd"])
                s = source_of(e)
                if s:
                    source = s
                    continue
                u = _usage(e)
                if u is None:
                    continue
                if since_iso and str(e.get("timestamp") or "") < since_iso:
                    continue
                mid = (e.get("message") or {}).get("id")
                if mid:                      # one API response can be written as several entries
                    if mid in seen:
                        continue
                    seen.add(mid)
                _add(out.setdefault(project or "unknown", {}).setdefault(role, {}).setdefault(source, _bucket()), u)
    return out


def _sum(buckets) -> dict:
    t = _bucket()
    for b in buckets:
        for k in t:
            t[k] += b[k]
    return t


def view(data: dict) -> dict:
    """The report: per project its totals, per role and per wake source, each with cache-read share and average
    context; projects ordered by total tokens."""
    def shape(b: dict) -> dict:
        total = b["input"] + b["cache_read"] + b["cache_write"] + b["output"]
        return {"turns": b["turns"], "tokens": total, "cache_read": b["cache_read"],
                "cache_read_share": round(b["cache_read"] / total, 3) if total else 0.0,
                "avg_context": int(b["context"] / b["turns"]) if b["turns"] else 0}
    projects = []
    for p, by_role in data.items():
        all_b = [b for r in by_role.values() for b in r.values()]
        projects.append({"project": p, **shape(_sum(all_b)),
                         "roles": {r: shape(_sum(by_role[r].values())) for r in ROLES if r in by_role},
                         "sources": {s: shape(_sum(by_role[r][s] for r in by_role if s in by_role[r]))
                                     for s in SOURCES if any(s in by_role[r] for r in by_role)},
                         "role_source": {r: {s: shape(by_role[r][s]) for s in SOURCES if s in by_role[r]}
                                         for r in ROLES if r in by_role}})
    projects.sort(key=lambda x: -x["tokens"])
    grand = sum(x["tokens"] for x in projects)
    for x in projects:
        x["share"] = round(x["tokens"] / grand, 3) if grand else 0.0
    return {"projects": projects, "tokens": grand}


def _k(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1_000_000 else f"{n / 1e3:.0f}k" if n >= 1000 else str(n)


def text(rep: dict, days: float, top: int = 0) -> str:
    rows = rep["projects"][:top] if top else rep["projects"]
    if not rows:
        return f"usage breakdown, last {days:g} days: no transcripts with usage"
    out = [f"usage breakdown, last {days:g} days: {_k(rep['tokens'])} tokens in all (reads only; transcripts)"]
    for x in rows:
        out.append(f"\n{x['project']}: {x['share']:.0%} of all, {x['turns']} turns, cache re-reads "
                   f"{x['cache_read_share']:.0%}, average context {_k(x['avg_context'])}")
        for r, v in x["roles"].items():
            out.append(f"  {r:<9} {v['turns']:>6} turns  {_k(v['tokens']):>7}  cache {v['cache_read_share']:>4.0%}  "
                       f"avg ctx {_k(v['avg_context'])}")
            for s, w in x["role_source"].get(r, {}).items():
                out.append(f"    {s:<13} {w['turns']:>6} turns  {_k(w['tokens']):>7}  avg ctx {_k(w['avg_context'])}")
    return "\n".join(out)


def run(days: float, projects_dir: str | None = None, home: str | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    since = now - days * 86400
    base = projects_dir or os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(
        os.path.expanduser("~"), ".claude"), "projects")
    since_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(since))
    return view(scan(transcripts(base, since), read_roles(home), since_iso))
