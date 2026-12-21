"""Synthetic transcripts and ledger records for the work-cost, estimate and planner tests.

Every session id, repository and number here is made up. A turn of MODEL with OUT output tokens and no
input costs exactly USD_PER_TURN at the effectiveness table's list price, so expected figures are plain.
"""
import json
import os
import time

MODEL = "claude-opus-5-5"
OUT = 50_000            # 50k output tokens at $20 per million: $1.00
USD_PER_TURN = 1.0


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def turn(mid: str, t: float, model: str = MODEL, out: int = OUT, command: str | None = None) -> dict:
    content = [{"type": "text", "text": "working"}]
    if command:
        content.append({"type": "tool_use", "id": "tu-" + mid, "name": "Bash", "input": {"command": command}})
    return {"type": "assistant", "timestamp": iso(t), "cwd": "/synthetic/project",
            "message": {"id": mid, "model": model, "content": content,
                        "usage": {"input_tokens": 0, "output_tokens": out, "cache_creation_input_tokens": 0,
                                  "cache_read_input_tokens": 0}}}


def write_transcript(projects, sid: str, turns: list, subagents: dict | None = None, slug: str = "synthetic-app"):
    """projects/<slug>/<sid>.jsonl, and projects/<slug>/<sid>/subagents/agent-<name>.jsonl per subagent."""
    folder = os.path.join(str(projects), slug)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, sid + ".jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        for t in turns:
            fh.write(json.dumps(t) + "\n")
    for name, rows in (subagents or {}).items():
        sub = os.path.join(folder, sid, "subagents")
        os.makedirs(sub, exist_ok=True)
        with open(os.path.join(sub, "agent-%s.jsonl" % name), "w", encoding="utf-8") as fh:
            for t in rows:
                fh.write(json.dumps(t) + "\n")
    return path


def ledger_record(ref: str, usd: float, size=None, closed_days_ago: float = 3, repo=None, complete=True,
                  sid: str = "0000aaaa-0000-4000-8000-000000000000") -> dict:
    """A ledger line for a finished item that cost `usd`."""
    repo = repo or ref.split("#")[0]
    closed = time.time() - closed_days_ago * 86400
    return {"v": 1, "ref": ref, "repo": repo, "number": int(ref.split("#")[1]), "title": "synthetic item",
            "milestone": None, "labels": [], "size": size, "created": iso(closed - 86400), "closed": iso(closed),
            "state": "closed", "saved_at": iso(closed),
            "sessions": {sid: {"usd": usd, "by_model": {MODEL: usd}, "turns": 1, "active_s": 60,
                               "source": "transcript" if complete else "samples", "why": "work"}}}
